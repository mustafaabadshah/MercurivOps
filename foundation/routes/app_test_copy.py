"""Try the version of an open pull request beside the live app, before it is merged.

The copy is an app of its own: another key, so other names, another network and another data folder, and another address. It starts
with a copy of the live data. It never backs up, never alerts and never counts as the app. It is thrown away on purpose: after the
merge, after ``HOURS``, or when the owner says so. Only ``discard`` removes data, and only a copy is ever given to it.
"""
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from foundation.execution.app_services import needed, new_address, owned
from foundation.execution.local_app import AppRunError
from foundation.store import AuditEvent, GitHubProposalRecord, Project

logger = logging.getLogger(__name__)
HOURS = 4
STARTED, WATCHER = "app.test_copy.approve", "app-watch"
COPY_HOST = "127.0.0.3"  # not the live app's: a browser shares the cookies of an address between its ports
COPY_SECONDS = 600
_DATABASE = re.compile(r"(?:postgres|mysql|mariadb|mongodb|redis|rediss|amqps?|mssql|sqlserver|oracle|cockroachdb|clickhouse)[\w+]*://", re.IGNORECASE)


class CopyRequest(BaseModel):
    proposal: str = Field(min_length=1, max_length=200)


def copy_key(workspace_id: str, project_id: str) -> str:
    return hashlib.sha256(f"{workspace_id}:{project_id}:test".encode()).hexdigest()[:12]


def typed_databases(settings: dict[str, str]) -> list[str]:
    """Settings that lead to a database MercurivOps did not make. A copy using one would write to the real data."""
    ours = owned(settings)
    return sorted(name for name, value in settings.items() if name not in ours and _DATABASE.match(value.strip()))


def test_copy_note(found: dict[str, Any] | None) -> str:
    """For the chat: whether a test copy is there, so it never guesses. Empty when nothing can be tried."""
    if not found:
        return ""
    head, offer = "[Test copy beside the live app (authoritative, checked just now)]\n", found["offer"]
    can = f" Pull request {offer['pull']} ({offer['title']}) is not merged and can be tried with 'Try it first'." if offer else " No pull request from here waits for its merge, so there is nothing to try."
    if found["state"] == "NONE":
        return f"{head}None is running.{can}"
    words = {"BUILDING": "is being started", "RUNNING": f"is running at {found['url']}", "FAILED": f"did not start: {found['detail'][-300:]}",
             "STOPPED": "stopped by itself", "NOT_ANSWERING": "runs but does not answer"}
    return f"{head}The test copy of pull request {found['pull']} ({found['title']}) {words[found['state']]}. This is not the live app."


def discard(copy: Any) -> None:
    """Remove a test copy with its data."""
    copy._docker("rm", "--force", copy.name, check=False)
    copy._docker("rm", "--force", copy.worker, check=False)
    copy.services.delete()
    copy._docker("volume", "rm", "--force", f"{copy.name}-data")
    copy._forget_old_versions()


def copy_files(live: Any, copy: Any) -> None:
    """What the live app keeps in /data. Its own image copies it, with the live folder read-only and without a network.

    shortcut: copied while the app writes, so a file that is being written can arrive half done. Stop the app for it if that ever shows.
    """
    running, folder = live.current(), f"{live.name}-data"
    if running and live._docker("volume", "inspect", folder, check=False).returncode == 0:
        live._docker("run", "--rm", "--network", "none", "--user", "0", "--memory", "256m", "--volume", f"{folder}:/from:ro",
                     "--volume", f"{copy.name}-data:/to", "--entrypoint", "sh", running["image"], "-c", "cp -a /from/. /to/", timeout=COPY_SECONDS)


def make(live: Any, copy: Any, files: dict[str, bytes], commit: str) -> dict[str, Any]:
    """Build the version and start it on copied data."""
    saved = live.settings()
    if typed := typed_databases(saved):
        raise AppRunError(f"{', '.join(typed)} leads to your own database, and a test copy would write to it. Nothing was started.")
    # Its own databases with new passwords, also one that this version asks for and the live app does not have yet.
    mine = {name: new_address(name) for name in {*owned(saved), *needed(files)} if name not in saved or name in owned(saved)}
    copy.settings = lambda: {**saved, **mine}
    copy.services.check_room()
    image = copy.build(files, commit)
    if copy._keeps_data(image):
        copy_files(live, copy)
    for name, password in owned(mine).items():
        copy.services.create(name, password)
    if "DATABASE_URL" in owned(saved):
        if not live.services.backups():
            live.services.backup()
        copy.services.restore(live.services.backups()[0]["name"], live.services.folder())
    return copy.deploy(image)


def install_test_copy_routes(router: APIRouter, *, base: str, auth: Callable, get_db: Callable, authorize_owner: Callable, record_audit: Callable,
                             session_factory: Callable, require_place: Callable, key_for: Callable, head_of: Callable, start: Callable,
                             app_factory: Callable, builder: threading.Lock, jobs: Callable[[], dict[str, dict[str, str]]], progress: Callable) -> Callable[[set[str]], None]:
    """Returns the look that removes the copies whose time is over. ``progress`` gives pulls, steps, commits and merges of a project."""
    def copy_of(workspace_id: str, project_id: str) -> Any:
        copy = app_factory(copy_key(workspace_id, project_id))
        copy.publish_on = COPY_HOST
        return copy

    def last_start(db, workspace_id: str, project_id: str) -> AuditEvent | None:
        return db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id, AuditEvent.action == STARTED, AuditEvent.receipt_json.contains(f'"{project_id}"', autoescape=True),
        ).order_by(AuditEvent.id.desc()).limit(1))

    def waiting(db, workspace_id: str, project_id: str) -> dict[str, dict[str, Any]]:
        """The open pull requests MercurivOps made here, newest first, with the exact commit of each."""
        pulls, _steps, commits, merged = progress(db, workspace_id, project_id)
        rows = db.scalars(select(GitHubProposalRecord).where(
            GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
            GitHubProposalRecord.status == "EXECUTED").order_by(GitHubProposalRecord.created_at.desc()))
        return {row.id: {"proposal": row.id, "title": json.loads(row.proposal_json)["title"], "commit": commits[row.approval_digest],
                         "pull": pulls[row.approval_digest]["number"]}
                for row in rows if row.id not in merged and row.approval_digest in commits and row.approval_digest in pulls}

    def view(db, workspace_id: str, project_id: str) -> dict[str, Any]:
        job = jobs().get(copy_key(workspace_id, project_id), {})
        copy = copy_of(workspace_id, project_id)
        found, began = copy.current(), last_start(db, workspace_id, project_id)
        state = "NONE"
        if job.get("state") == "BUILDING":
            state = "BUILDING"
        elif found:
            state = "STOPPED" if not found["running"] else "RUNNING" if copy.healthy(found["port"]) else "NOT_ANSWERING"
        elif job.get("state") == "TEST_COPY_FAILED":
            state = "FAILED"
        about = json.loads(began.receipt_json) if began and state != "NONE" else {}
        return {"state": state, "detail": job.get("detail", "") if state == "FAILED" else "",
                "url": copy.address(found["port"]) + "/" if found and found["running"] and state != "BUILDING" else "",
                "proposal": about.get("proposal", ""), "title": about.get("title", ""), "pull": about.get("pull"), "commit": about.get("commit", ""),
                "ends_at": began.recorded_at + HOURS * 3600 if about else None,
                "offer": next(iter(waiting(db, workspace_id, project_id).values()), None)}

    def allow(db, session, workspace_id: str, project_id: str) -> str:
        actor = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        return actor

    @router.get(base + "/test-copy")
    def test_copy_read(workspace_id: str, project_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        allow(db, session, workspace_id, project_id)
        try:
            return view(db, workspace_id, project_id)
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    @router.get(base + "/test-copy/logs")
    def test_copy_logs(workspace_id: str, project_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)],
                       part: Literal["app", "worker", "db", "cache"] = "app"):
        allow(db, session, workspace_id, project_id)
        copy = copy_of(workspace_id, project_id)
        try:
            parts = ["app", *copy.services.states()]
            return {"parts": parts, "lines": copy.log_lines(f"mercurivops-{part}-{copy.services.key}") if part in parts else []}
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    @router.post(base + "/test-copy", status_code=202)
    def test_copy_start(workspace_id: str, project_id: str, body: CopyRequest,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Start the exact commit of an open pull request. An older copy of this project is replaced."""
        actor = allow(db, session, workspace_id, project_id)
        chosen = waiting(db, workspace_id, project_id).get(body.proposal)
        if not chosen:
            raise HTTPException(409, "Only an open pull request that MercurivOps made for this project can be tried.")
        live, copy = app_factory(key_for(workspace_id, project_id)), copy_of(workspace_id, project_id)
        try:
            present = copy.names()
            if typed := typed_databases(live.settings()):
                raise AppRunError(f"{', '.join(typed)} leads to your own database, and a test copy would write to it. Nothing was started.")
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        for other in db.execute(select(Project.workspace_id, Project.id, Project.name)).all():
            if (other.workspace_id, other.id) != (workspace_id, project_id) and f"mercurivops-app-{copy_key(other.workspace_id, other.id)}" in present:
                where = f"of {other.name}" if other.workspace_id == workspace_id else "in another workspace"
                raise HTTPException(409, f"A test copy {where} is running. Only one fits on this computer, so remove that one first.")
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        commit = chosen["commit"]

        def action(copy: Any) -> dict[str, Any]:
            copy.publish_on = COPY_HOST
            try:
                discard(copy)
                done = make(live, copy, engine.provider.read_source_tree(installation_id, repository_id, commit), commit)
            except (AppRunError, ValueError, PermissionError, OSError) as error:
                done = {"state": "FAILED", "detail": str(error)}
            except Exception:
                logger.exception("test_copy.failed project=%s", project_id)
                done = {"state": "FAILED", "detail": "It stopped unexpectedly. See the server log."}
            if done["state"] == "HEALTHY":
                return {"state": "TEST_COPY", "detail": ""}
            with suppress(AppRunError):
                discard(copy)
            return {"state": "TEST_COPY_FAILED", "detail": done.get("detail", "")}

        # In the same transaction as the record that ``start`` writes, so what runs can always be told.
        return start(db, workspace_id, actor, copy.services.key, f"{repo['full_name']}@{commit}", action, STARTED,
                     f"pull={chosen['pull']}", receipt_json=json.dumps({"project": project_id, **chosen}))

    def remove(workspace_id: str, project_id: str, actor: str, why: str) -> None:
        """The caller holds the builder, so nothing is being started."""
        discard(copy_of(workspace_id, project_id))
        jobs().pop(copy_key(workspace_id, project_id), None)
        with session_factory() as db:
            record_audit(db, workspace_id, actor, "app.test_copy.remove", project_id, "allowed", why)
            db.commit()

    @router.post(base + "/test-copy/remove")
    def test_copy_remove(workspace_id: str, project_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = allow(db, session, workspace_id, project_id)
        db.rollback()  # no transaction is held while Docker works
        if not builder.acquire(blocking=False):
            raise HTTPException(409, "An app is being built or started. Try again when it finishes.")
        try:
            remove(workspace_id, project_id, actor, "Removed by the owner")
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        finally:
            builder.release()
        return view(db, workspace_id, project_id)

    def tidy(present: set[str]) -> None:
        with session_factory() as db:
            projects = [(one.workspace_id, one.id) for one in db.execute(select(Project.workspace_id, Project.id))
                        if f"mercurivops-app-{copy_key(one.workspace_id, one.id)}" in present]
            over = []
            for workspace_id, project_id in projects:
                began = last_start(db, workspace_id, project_id)
                if began and json.loads(began.receipt_json)["proposal"] not in waiting(db, workspace_id, project_id):
                    over.append((workspace_id, project_id, "Its pull request was merged"))
                elif not began or time.time() - began.recorded_at > HOURS * 3600:
                    over.append((workspace_id, project_id, f"Its {HOURS} hours were over"))
        for workspace_id, project_id, why in over:
            if builder.acquire(blocking=False):
                try:
                    remove(workspace_id, project_id, WATCHER, why)
                finally:
                    builder.release()

    tidy.view = view
    return tidy
