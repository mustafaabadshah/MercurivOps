"""Run the latest version of a project's default branch on this computer (see ``foundation.execution.local_app``).

The owner approves one exact commit; a newer commit needs a new approval. Nothing here writes to GitHub.
"""
import hashlib
import logging
import re
import threading
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution.local_app import AppRunError, LocalApp
from foundation.v3.container_engineering import audit_dockerfile

logger = logging.getLogger(__name__)
_building = threading.Lock()  # one build at a time: this computer has little memory
_jobs: dict[str, dict[str, str]] = {}  # progress and the last result; what runs is read from Docker


class CommitApproval(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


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
    enabled: bool,
    app_factory: Callable[[str], Any] = LocalApp,
) -> None:
    """The callables match ``install_github_verification_routes``. ``enabled`` is false on a hosted server."""
    base = "/workspaces/{workspace_id}/projects/{project_id}/app-run"

    def key_for(workspace_id: str, project_id: str) -> str:
        return hashlib.sha256(f"{workspace_id}:{project_id}".encode()).hexdigest()[:12]

    def require_local() -> None:
        if not enabled:
            raise HTTPException(409, "Running apps works only when MercurivOps runs on your own computer.")

    def view(key: str) -> dict[str, Any]:
        job = _jobs.get(key, {})
        app = app_factory(key)
        try:
            found = app.current()
        except AppRunError as error:
            return {"state": "UNAVAILABLE", "detail": str(error)}
        running = bool(found and found["running"])
        healthy = running and app.healthy(found["port"])
        state = job.get("state") or ("HEALTHY" if healthy else "UNHEALTHY" if found else "NOT_RUNNING")
        if state == "HEALTHY" and not healthy:
            state = "UNHEALTHY"
        return {
            "state": state, "detail": job.get("detail", ""), "commit": found["commit"] if found else "",
            "url": f"http://127.0.0.1:{found['port']}/" if running else "",
            "can_go_back": bool(found and found["previous"]) and state != "BUILDING",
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
                record_audit(db, workspace_id, actor_id, "app.run.result", label, "allowed", result["state"])
                db.commit()
        except Exception:
            logger.exception("app_run.audit_failed key=%s", key)
        finally:
            # Published last, so whoever sees the result also finds its audit record and a free builder.
            _building.release()
            _jobs[key] = {"state": result["state"], "detail": result.get("detail", "")}

    def start(db, workspace_id: str, actor_id: str, key: str, label: str,
              action: Callable[[Any], dict[str, Any]], audit_action: str) -> dict[str, str]:
        if not _building.acquire(blocking=False):
            raise HTTPException(409, "Another app is being built or started. Try again when it finishes.")
        try:
            record_audit(db, workspace_id, actor_id, audit_action, label, "allowed", "owner_approved")
            db.commit()
            _jobs[key] = {"state": "BUILDING", "detail": ""}
            threading.Thread(target=work, args=(key, workspace_id, actor_id, action, label), daemon=True).start()
        except Exception:
            _building.release()
            raise
        return {"state": "BUILDING"}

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
        require_local()
        return view(key_for(workspace_id, project_id))

    @router.get(base + "/preview")
    def app_preview(workspace_id: str, project_id: str,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """What would be run: the exact commit and what its Dockerfile asks for. Nothing is built."""
        authorize_owner(db, session, workspace_id, project_id)
        require_local()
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

    @router.post(base + "/run", status_code=202)
    def app_run(workspace_id: str, project_id: str, body: CommitApproval,
                session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_local()
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        if body.commit != repo["head_commit"]:
            raise HTTPException(409, "The branch has a newer commit than the one you approved. Look again.")

        def action(app: Any) -> dict[str, Any]:
            try:
                files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
            except (ValueError, PermissionError) as error:
                raise AppRunError(str(error)) from None
            return app.deploy(app.build(files, body.commit))

        label = f"{repo['full_name']}@{body.commit}"
        return start(db, workspace_id, actor_id, key_for(workspace_id, project_id), label, action, "app.run.approve")

    @router.post(base + "/go-back", status_code=202)
    def app_go_back(workspace_id: str, project_id: str, body: CommitApproval,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Return to the version that ran before. ``commit`` is the version being left."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_local()
        key = key_for(workspace_id, project_id)
        try:
            found = app_factory(key).current()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        if not found or found["commit"] != body.commit or not re.fullmatch(r"[\w.:-]+", found["previous"] or ""):
            raise HTTPException(409, "There is no earlier version to go back to.")
        return start(db, workspace_id, actor_id, key, found["previous"],
                     lambda app: app.deploy(found["previous"]), "app.run.go_back")

    @router.post(base + "/stop")
    def app_stop(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_local()
        key = key_for(workspace_id, project_id)
        if _jobs.get(key, {}).get("state") == "BUILDING":
            raise HTTPException(409, "A version is being built. Wait for it to finish.")
        try:
            app_factory(key).stop()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        _jobs.pop(key, None)
        record_audit(db, workspace_id, actor_id, "app.run.stop", project_id, "allowed", "owner_stopped")
        db.commit()
        return view(key)
