"""Run the latest version of a project's default branch, on this computer or the owner's server
(see ``foundation.execution.local_app``).

The owner approves one exact commit; a newer commit needs a new approval. Nothing here writes to GitHub.

A running app is also watched. A failure becomes an open incident that the chat shows; the watcher only looks,
so going back or fixing the code stays the owner's decision.
"""
import hashlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from foundation.execution import app_services, security_scan
from foundation.execution.app_services import AppServices
from foundation.execution.local_app import MEMORY_BYTES, AppRunError, LocalApp
from foundation.execution.slack_alerts import MEMORY_SHARE, SLOW_SECONDS, SlackAlerts
from foundation.observability.metrics import record_app
from foundation.project_repository import select_project_repository
from foundation.routes.app_services import install_app_services_routes
from foundation.routes.app_settings import setting_names
from foundation.routes.app_test_copy import install_test_copy_routes
from foundation.routes.chatbot import ask_questions, saved_questions
from foundation.routes.kubernetes_app import install_kubernetes_app_routes
from foundation.routes.project_tests import install_project_test_routes
from foundation.routes.terraform_app import install_terraform_app_routes
from foundation.store import AuditEvent, IncidentRecord, Project
from foundation.v3.container_engineering import audit_dockerfile
from foundation.v3.github_engineering import redact_ci_logs

logger = logging.getLogger(__name__)
_building = threading.Lock()  # one build at a time: this computer has little memory
_scanning = threading.Lock()
_jobs: dict[str, dict[str, str]] = {}  # progress and the last result; what runs is read from Docker
WATCH_SECONDS = 15.0
MISSES = 3  # failed checks in a row before a running app counts as broken; a stopped one counts at once
GONE = "gone"  # stands for the container id when the machine cannot be asked
WATCHER = "app-watch"



def mark_busy(label: str) -> None:
    """Tell scripts/start-local.ps1 that an app is being updated, so -Stop waits. An empty label means finished."""
    file = os.getenv("MERCURIVOPS_BUSY_FILE")
    if not file:
        return
    try:
        if label:
            Path(file).write_text(label, encoding="utf-8")
        else:
            Path(file).unlink(missing_ok=True)
    except OSError:
        logger.warning("app_run.busy_file_failed")


class CommitApproval(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class RunApproval(CommitApproval):
    create: bool = False  # also make the Postgres and Redis this version asks for


def install_app_run_routes(
    router: APIRouter,
    *,
    auth: Callable,
    get_db: Callable,
    authorize_read: Callable,
    authorize_owner: Callable,
    engine_for: Callable,
    record_audit: Callable,
    session_factory: Callable,
    unavailable: Callable[[], str],
    alerts: SlackAlerts,
    app_factory: Callable[[str], Any] = LocalApp,
    place: str = "",
    terraform: Callable[[str, Any], Any] | None = None,
    control: Callable[[Any, str], dict[str, str]] | None = None,
    settings: Callable[[str, str], dict[str, str]] = lambda _workspace, _project: {},
    save_settings: Callable[[str, str, dict[str, str | None]], None] = lambda _workspace, _project, _values: None,
    progress: Callable[[Any, str, str], tuple[dict, dict, dict, dict]] = lambda _db, _workspace, _project: ({}, {}, {}, {}),
) -> Callable[[], None]:
    """The callables match ``install_github_verification_routes``. ``unavailable`` says why apps cannot
    run in this place, or nothing. ``place`` is empty for this computer; each place has its own address and state.

    Returns the check that looks once at every app; ``watch_apps`` repeats it.
    """
    base = "/workspaces/{workspace_id}/projects/{project_id}/app-run" + (f"-{place}" if place else "")

    owners: dict[str, tuple[str, str]] = {}  # which project a key stands for, so its app gets only its own settings
    plain_app = app_factory

    def key_for(workspace_id: str, project_id: str) -> str:
        name = f"{workspace_id}:{project_id}" + (f":{place}" if place else "")
        key = hashlib.sha256(name.encode()).hexdigest()[:12]
        owners[key] = (workspace_id, project_id)
        return key

    def app_factory(key: str) -> Any:
        app = plain_app(key)
        if key in owners:
            app.settings = lambda: settings(*owners[key])
        if not place:
            app.services = AppServices(key, app._docker)
        return app

    def no_settings(db, workspace_id: str, project_id: str, where: str) -> None:
        """Keys go only to an app started by the Run button on this computer: the other ways would store them."""
        if names := setting_names(db, workspace_id, project_id):
            raise HTTPException(409, f"This app has saved keys ({', '.join(names)}), and {where} cannot keep them safe "
                                     "yet. Use the normal Run button on this computer.")

    def require_place() -> None:
        if reason := unavailable():
            raise HTTPException(409, reason)

    def building(key: str, tool: str = "") -> bool:
        """Whether work is running for this app; ``tool`` narrows it to one tool's own work."""
        job = _jobs.get(key, {})
        return job.get("state") == "BUILDING" and job.get("kind", "").startswith(tool)

    def open_incident(db, workspace_id: str, key: str) -> IncidentRecord | None:
        return db.scalar(select(IncidentRecord).where(
            IncidentRecord.workspace_id == workspace_id, IncidentRecord.source == f"app:{key}",
            IncidentRecord.status == "open").order_by(IncidentRecord.created_at.desc()).limit(1))

    def about(incident: IncidentRecord, found: dict[str, Any] | None) -> bool:
        """An incident belongs to one container: another version, or the same one started again, begins clean."""
        return bool(found) and incident.id.split("_")[2] == found["id"]

    app_memory: dict[str, float] = {}  # from the watcher's last look, because asking Docker takes seconds
    slow: dict[str, int] = {}
    misses: dict[str, int] = {}
    seen: dict[str, tuple[str, str]] = {}  # apps that were on the server, by key
    lost = [0]
    back = [True]  # apps that stopped with Docker are started once each time it comes back

    def name_of(db, project_id: str) -> str:
        project = db.get(Project, project_id)
        return f"{project.name if project else 'Your app'} ({place or 'this computer'})"

    def tell(messages: list[tuple[str, str]]) -> None:
        """Only after the incident is saved, so an alert always matches a record."""
        for workspace_id, text in messages:
            alerts.tell(workspace_id, text)

    def unreachable() -> None:
        """A server that stops answering is a failure of every app on it. Docker being off here is not."""
        lost[0] += 1
        back[0] = True
        if not place or lost[0] < MISSES:
            return
        told: list[tuple[str, str]] = []
        with session_factory() as db:
            for key, (workspace_id, project_id) in seen.items():
                if open_incident(db, workspace_id, key):
                    continue
                at = int(time.time())
                db.add(IncidentRecord(
                    id=f"inc_{key}_{GONE}_{at}", workspace_id=workspace_id, severity="high",
                    title="The server of the running app cannot be reached", source=f"app:{key}",
                    status="open", remediation_plan="The server cannot be reached.", attempts=0, created_at=at))
                record_audit(db, workspace_id, WATCHER, "app.watch.failed", project_id, "allowed", "unreachable")
                told.append((workspace_id, f"🔴 {name_of(db, project_id)}: the server of the app cannot be reached."))
            db.commit()
        tell(told)

    def measure(key: str, app: Any, found: dict[str, Any] | None, reason: str, seconds: float) -> dict[str, float]:
        """What Prometheus collects: the same look the watcher takes, plus the memory in use."""
        if not found:
            record_app(key, place or "this computer", None)
            return {}
        values = {"up": 0.0 if reason else 1.0}
        if not reason:
            values["seconds"] = round(seconds, 4)
        if found["running"] and (used := app.memory()) is not None:
            values["memory"] = used
            app_memory[key] = used
        record_app(key, place or "this computer", values)
        return values

    def warn(workspace_id: str, project_id: str, key: str, values: dict[str, float]) -> None:
        """Working, but too slow or nearly out of memory. A broken app has its own alert."""
        if values.get("up") != 1.0:
            return
        slow[key] = slow.get(key, 0) + 1 if values["seconds"] > SLOW_SECONDS else 0
        with session_factory() as db:
            name = name_of(db, project_id)
        if slow[key] == 0 or slow[key] >= MISSES:
            alerts.warn(workspace_id, f"{key}:slow", slow[key] > 0,
                        f"🟡 {name}: the app answers slowly, {values['seconds']:.1f} seconds.",
                        f"🟢 {name}: the app answers quickly again.")
        if "memory" in values:
            share = values["memory"] / MEMORY_BYTES
            alerts.warn(workspace_id, f"{key}:memory", share > MEMORY_SHARE,
                        f"🟡 {name}: the app uses {share:.0%} of its memory and may stop.",
                        f"🟢 {name}: memory use is normal again.")

    def check_apps() -> None:
        if unavailable():
            return
        try:
            look()
        finally:
            alerts.deliver()

    def look() -> None:
        try:
            present = app_factory("").names()  # raises when Docker is off: that says nothing about the apps
        except AppRunError:
            unreachable()
            raise
        lost[0] = 0
        woken: list[str] = []
        if back[0] and not place:  # Docker answers for the first time, or again
            back[0], woken = False, app_factory("").wake()
        with session_factory() as db:
            projects = db.execute(select(Project.workspace_id, Project.id)).all()
        for workspace_id, project_id in projects:
            key = key_for(workspace_id, project_id)
            app = app_factory(key)
            if app.name in woken:
                with session_factory() as db:
                    record_audit(db, workspace_id, WATCHER, "app.watch.woken", project_id, "allowed", "it had stopped together with Docker")
                    text = f"🟢 {name_of(db, project_id)}: Docker was off. The app is started again."
                    db.commit()
                tell([(workspace_id, text)])
            found = app.current() if app.name in present else None
            if found:
                seen[key] = (workspace_id, project_id)
            else:
                seen.pop(key, None)
            began = time.monotonic()
            reason = app.failure(found) if found else ""
            values = measure(key, app, found, reason, time.monotonic() - began)
            if building(key):  # looked at after the check: a version being replaced is not a failure
                misses.pop(key, None)
                continue
            misses[key] = misses.get(key, 0) + 1 if reason else 0
            warn(workspace_id, project_id, key, values)
            if found and found["beside"] and not place:
                services.watch(workspace_id, project_id, key, app)
            told: list[tuple[str, str]] = []
            with session_factory() as db:
                incident = open_incident(db, workspace_id, key)
                if incident and (not reason or not about(incident, found)):
                    incident.status = "resolved"
                    outcome = "answers again" if about(incident, found) else "was stopped or replaced"
                    record_audit(db, workspace_id, WATCHER, "app.watch.resolved", project_id, "allowed", outcome)
                    told.append((workspace_id, f"🟢 {name_of(db, project_id)}: the app {outcome}. "
                                 "This problem is closed."))
                    incident = None
                if reason and not incident and (not found["running"] or misses[key] >= MISSES):
                    at = int(time.time())
                    db.add(IncidentRecord(
                        id=f"inc_{key}_{found['id']}_{at}", workspace_id=workspace_id, severity="high",
                        title=f"Version {found['commit'][:7]} of the running app failed", source=f"app:{key}",
                        status="open", remediation_plan=reason, attempts=0, created_at=at))
                    record_audit(db, workspace_id, WATCHER, "app.watch.failed", project_id, "allowed",
                                 f"{found['commit']} {reason}")
                    told.append((workspace_id, f"🔴 {name_of(db, project_id)}: version {found['commit'][:7]} "
                                 f"failed. {reason}"))
                db.commit()
            tell(told)
        if not place:
            tidy_copies(present)

    def view(key: str, db=None, workspace_id: str = "") -> dict[str, Any]:
        job = _jobs.get(key, {})
        # Tests and the cluster do not change this app, so their work never reads as it starting.
        if job.get("state") == "BUILDING" and job.get("kind", "").startswith(("app.tests", "app.kubernetes")):
            job = {}
        app = app_factory(key)
        try:
            found = app.current()
        except AppRunError as error:
            gone = open_incident(db, workspace_id, key) if db is not None else None
            alert = {"id": gone.id, "reason": gone.remediation_plan, "since": gone.created_at, "logs": ""} if gone else None
            return {"state": "UNAVAILABLE", "detail": str(error), "commit": "", "url": "", "incident": alert}
        running = bool(found and found["running"])
        healthy = running and app.healthy(found["port"])
        state = job.get("state") or (
            "HEALTHY" if healthy else "UNHEALTHY" if running else "STOPPED" if found else "NOT_RUNNING")
        if state == "HEALTHY" and not healthy:
            state = "UNHEALTHY" if running else "STOPPED" if found else "NOT_RUNNING"
        incident = open_incident(db, workspace_id, key) if db is not None and found and state != "BUILDING" else None
        if incident and not about(incident, found):
            incident = None
        # The app can answer while its database or worker is gone.
        beside = app.services.trouble(found["beside"]) if healthy and state != "BUILDING" and app.services else ""
        return {
            "incident": {"id": incident.id, "reason": incident.remediation_plan, "since": incident.created_at,
                         "logs": app.logs(app.worker if beside.startswith(app_services.TITLES["worker"]) else "")} if incident else None,
            "beside": beside,
            "state": state, "detail": job.get("detail", ""), "commit": found["commit"] if found else "",
            "url": app.address(found["port"]) + "/" if running else "",
            "can_go_back": bool(found and found["previous"]) and state != "BUILDING",
            "back_to": found["previous"].rpartition(":")[2][:40] if found else "",
            "memory": app_memory.get(key) if running else None,
            "terraform": bool(found and found.get("managed_by") == "terraform"),
            # Stopping removes the container, which otherwise reads like an app that was never started.
            "stopped_by_owner": found is None and bool(job.get("stopped")),
        }

    def work(key: str, workspace_id: str, actor_id: str, action: Callable[[Any], dict[str, Any]], label: str) -> None:
        try:
            result = action(app_factory(key))
        except AppRunError as error:
            result = {"state": "FAILED", "detail": str(error)}
        except Exception:
            logger.exception("app_run.failed key=%s", key)
            result = {"state": "FAILED", "detail": "The run stopped unexpectedly. See the server log."}
        try:
            with session_factory() as db:
                # A failure keeps its reason, so it can still be read after a restart.
                said = result["state"] if result["state"] != "FAILED" \
                    else f"FAILED: {redact_ci_logs(result.get('detail', ''))[0][-500:]}"
                record_audit(db, workspace_id, actor_id, "app.run.result", label, "allowed", said)
                db.commit()
        except Exception:
            logger.exception("app_run.audit_failed key=%s", key)
        finally:
            # Published last, so whoever sees the result also finds its audit record and a free builder.
            mark_busy("")
            _building.release()
            if result.get("own"):  # Terraform shows its own result; what runs is read from Docker
                _jobs.pop(key, None)
            else:
                _jobs[key] = {"state": result["state"], "detail": result.get("detail", "")}

    def start(db, workspace_id: str, actor_id: str, key: str, label: str,
              action: Callable[[Any], dict[str, Any]], audit_action: str,
              detail: str = "owner_approved", receipt_json: str | None = None) -> dict[str, str]:
        if not _building.acquire(blocking=False):
            raise HTTPException(409, "Another app is being built or started. Try again when it finishes.")
        try:
            record_audit(db, workspace_id, actor_id, audit_action, label, "allowed", detail, receipt_json=receipt_json)
            db.commit()
            _jobs[key] = {"state": "BUILDING", "detail": "", "kind": audit_action}
            mark_busy(label)
            threading.Thread(target=work, args=(key, workspace_id, actor_id, action, label), daemon=True).start()
        except Exception:
            mark_busy("")
            _building.release()
            raise
        return {"state": "BUILDING"}

    def not_terraform(key: str) -> None:
        """One owner per app: what Terraform runs, only Terraform changes."""
        try:
            found = app_factory(key).current()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        if found and found.get("managed_by") == "terraform":
            raise HTTPException(409, "Terraform runs this app. Change or remove it with Terraform.")

    def head_of(db, session, workspace_id: str, project_id: str):
        engine, installation_id, repository_id = engine_for(db, session, workspace_id, project_id)
        try:
            repo = engine.provider.get_repo(installation_id, repository_id)
        except Exception:
            raise HTTPException(409, "GitHub could not be read. Try again.") from None
        return engine, installation_id, repository_id, repo

    @router.get(base)
    def app_status(workspace_id: str, project_id: str,
                   session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_read(db, session, workspace_id, project_id)
        require_place()
        seen = view(key_for(workspace_id, project_id), db, workspace_id)
        repo = select_project_repository(db, workspace_id, project_id)
        # The last version that was started, when it failed and the one before came back. Read from the records, so a restart keeps it.
        last = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id, AuditEvent.action == "app.run.result",
            AuditEvent.target.startswith(f"{repo.name}@", autoescape=True),
            AuditEvent.detail.in_(("HEALTHY", "ROLLED_BACK")) | AuditEvent.detail.startswith("FAILED"),
        ).order_by(AuditEvent.id.desc()).limit(1)) if repo else None
        failed = last.target.partition("@")[2] if last and last.detail == "ROLLED_BACK" else ""
        # The record may come from a start somewhere else, so the version that runs here never counts as failed.
        return {**seen, "failed_commit": failed if failed != seen["commit"] else ""}

    @router.get(base + "/logs")
    def app_logs(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)],
                 part: Literal["app", "worker", "db", "cache"] = "app"):
        """What the app or one of its parts printed. Only the owner's screen gets it; the AI model does not."""
        authorize_owner(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        app = app_factory(key)
        try:
            parts = ["app", *(app.services.states() if app.services else {})]
            return {"parts": parts, "lines": app.log_lines(f"mercurivops-{part}-{key}") if part in parts else []}
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    @router.get(base + "/preview")
    def app_preview(workspace_id: str, project_id: str,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """What would be run: the exact commit and what its Dockerfile asks for. Nothing is built."""
        authorize_owner(db, session, workspace_id, project_id)
        require_place()
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        commit = str(repo["head_commit"])
        try:
            dockerfile = engine.provider.read_file_pinned(installation_id, repository_id, "Dockerfile", commit)
        except Exception:
            raise HTTPException(409, "GitHub could not be read. Try again.") from None
        return {
            "commit": commit, "branch": repo["default_branch"], "repository": repo["full_name"],
            "has_dockerfile": dockerfile is not None,
            "warnings": [finding.message for finding in audit_dockerfile(dockerfile)] if dockerfile else [],
        }

    @router.post(base + "/scan")
    def app_scan(workspace_id: str, project_id: str, body: CommitApproval,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Check the previewed commit's files for secrets and known holes. Nothing from the repository is run."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        if body.commit != repo["head_commit"]:
            raise HTTPException(409, "The branch has a newer commit than the one shown. Look again.")
        db.rollback()  # no transaction is held while the tools work
        if not _scanning.acquire(blocking=False):
            raise HTTPException(409, "Another check is running. Try again when it finishes.")
        try:
            files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
            result = security_scan.scan(files)
        except (ValueError, PermissionError, AppRunError) as error:
            raise HTTPException(409, str(error)) from None
        finally:
            _scanning.release()
        ran = ",".join(tool["name"] for tool in result["tools"] if tool["ran"]) or "none"
        record_audit(db, workspace_id, actor_id, "app.scan", f"{repo['full_name']}@{body.commit}", "allowed",
                     f"ran={ran} findings={result['total']}")
        db.commit()
        return result

    @router.post(base + "/run", status_code=202)
    def app_run(workspace_id: str, project_id: str, body: RunApproval,
                session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        if body.commit != repo["head_commit"]:
            raise HTTPException(409, "The branch has a newer commit than the one you approved. Look again.")
        if place:
            no_settings(db, workspace_id, project_id, "an online server")
        not_terraform(key_for(workspace_id, project_id))

        def action(app: Any) -> dict[str, Any]:
            try:
                files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
            except (ValueError, PermissionError) as error:
                raise AppRunError(str(error)) from None
            questions = saved_questions(files)
            asked: list[int] = []

            def check(port: int) -> str:
                wrong, right = ask_questions(app.address(port), questions)
                asked.append(right)
                return wrong

            image = app.build(files, body.commit, newest=True)
            if place:
                app.refuse_worker(body.commit, "an online server")
            elif body.create:
                services.provide(app, app_services.needed(files), workspace_id, project_id, actor_id)
            done = app.deploy(image, check if questions else None)
            if asked:
                with session_factory() as later:
                    record_audit(later, workspace_id, actor_id, "app.chatbot.tests", project_id, "allowed",
                                 f"{asked[0]} of {len(questions)} test questions answered right")
                    if asked[0] and done["state"] == "HEALTHY":
                        record_audit(later, workspace_id, actor_id, "app.chatbot.answered", f"{project_id}@{body.commit}",
                                     "allowed", "answered_a_question")
                    later.commit()
                if asked[0] < len(questions) and not done["detail"]:
                    done["detail"] = ("Not all test questions could be asked. The chatbot has no key yet or has reached its "
                                      "daily limit.")
            return done

        label = f"{repo['full_name']}@{body.commit}"
        return start(db, workspace_id, actor_id, key_for(workspace_id, project_id), label, action, "app.run.approve")

    @router.post(base + "/go-back", status_code=202)
    def app_go_back(workspace_id: str, project_id: str, body: CommitApproval,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Return to the version that ran before. ``commit`` is the version being left."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        try:
            found = app_factory(key).current()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        if not found or found["commit"] != body.commit or not re.fullmatch(r"[\w.:-]+", found["previous"] or ""):
            raise HTTPException(409, "There is no earlier version to go back to.")
        return start(db, workspace_id, actor_id, key, f"{project_id}@{found['previous']}",
                     lambda app: app.deploy(found["previous"]), "app.run.go_back")

    @router.post(base + "/stop")
    def app_stop(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        if building(key):
            raise HTTPException(409, "A version is being built. Wait for it to finish.")
        not_terraform(key)
        try:
            app_factory(key).stop()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        _jobs[key] = {"stopped": True}
        record_audit(db, workspace_id, actor_id, "app.run.stop", project_id, "allowed", "owner_stopped")
        db.commit()
        return view(key)

    if terraform and control:
        install_terraform_app_routes(
            router, base=base, auth=auth, get_db=get_db, authorize_read=authorize_read,
            authorize_owner=authorize_owner, record_audit=record_audit, session_factory=session_factory,
            control=control, require_place=require_place, key_for=key_for, head_of=head_of, building=building,
            start=start, app_factory=app_factory, terraform=terraform, no_settings=no_settings)

    if not place:
        services = install_app_services_routes(
            router, base=base, auth=auth, get_db=get_db, authorize_owner=authorize_owner, record_audit=record_audit,
            session_factory=session_factory, require_place=require_place, key_for=key_for, building=building, builder=_building,
            start=start, app_factory=app_factory, save_settings=save_settings, tell=tell, name_of=name_of)
        check_apps.services = services.facts
        check_apps.test_change = install_project_test_routes(
            router, base=base, auth=auth, get_db=get_db, authorize_owner=authorize_owner,
            require_place=require_place, key_for=key_for, head_of=head_of, start=start, app_factory=app_factory,
            builder=_building, unavailable=unavailable)
        tidy_copies = install_test_copy_routes(
            router, base=base, auth=auth, get_db=get_db, authorize_owner=authorize_owner, record_audit=record_audit,
            session_factory=session_factory, require_place=require_place, key_for=key_for, head_of=head_of, start=start,
            app_factory=app_factory, builder=_building, jobs=lambda: _jobs, progress=progress)
        check_apps.test_copy = tidy_copies.view
        install_kubernetes_app_routes(
            router, base=base, auth=auth, get_db=get_db, authorize_owner=authorize_owner,
            require_place=require_place, key_for=key_for, head_of=head_of, building=building, start=start,
            app_factory=app_factory, no_settings=no_settings)

    # What runs for a project, for the chat: it must not guess whether the app is up or where.
    check_apps.status = lambda workspace_id, project_id: view(key_for(workspace_id, project_id))
    check_apps.app = lambda workspace_id, project_id: app_factory(key_for(workspace_id, project_id))
    return check_apps


LOOKS: dict[str, float] = {}  # when each thing that MercurivOps does by itself was last done, for the Automations page


def watch_apps(check: Callable[[], None], stop: threading.Event, seconds: float = WATCH_SECONDS, name: str = "") -> None:
    """Repeat ``check`` until ``stop``. One failed look is logged and never ends the watch."""
    while not stop.wait(seconds):
        try:
            check()
            if name:
                LOOKS[name] = time.time()
        except AppRunError as error:
            logger.info("app_watch.skipped %s", error)
        except Exception:
            logger.exception("app_watch.failed")
