"""Prometheus and Grafana from the Connectors page. Starting and stopping each need their own approval."""
import hashlib
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from foundation.execution.local_app import AppRunError
from foundation.execution.monitoring import Monitoring
from foundation.store import Project


def install_monitoring_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                              record_audit: Callable, hosted: bool, monitoring: Monitoring) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/monitoring"

    def act(work: Callable[[], Any]) -> Any:
        if hosted:
            raise HTTPException(409, "Monitoring can be managed only when MercurivOps runs on your own computer.")
        try:
            return work()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    def app_names(db, workspace_id: str) -> dict[str, str]:
        names = {}
        for project_id, name in db.execute(select(Project.id, Project.name).where(Project.workspace_id == workspace_id)):
            for place in ("", "server"):
                text = f"{workspace_id}:{project_id}" + (f":{place}" if place else "")
                key = hashlib.sha256(text.encode()).hexdigest()[:12]
                names[f"{key}:{place or 'this computer'}"] = f"{name} ({place or 'this computer'})"
        monitoring.name_apps({key.replace(":", " ", 1): name for key, name in names.items()})
        return names

    def view(db, workspace_id: str) -> dict[str, Any]:
        """Measurements are labelled with the app's short id. Only this workspace's apps are returned, by name."""
        result = act(monitoring.status)
        names = app_names(db, workspace_id)
        apps = [{"name": names[key], **values} for key, values in result["apps"].items() if key in names]
        return {**result, "apps": apps}

    @router.get(base)
    def monitoring_status(workspace_id: str, project_id: str,
                          session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        return view(db, workspace_id)

    def approved(path: str, action: str, work: Callable[[], None]) -> None:
        @router.post(base + path)
        def endpoint(workspace_id: str, project_id: str,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
            actor_id = authorize_owner(db, session, workspace_id, project_id)
            act(lambda: None)
            app_names(db, workspace_id)
            record_audit(db, workspace_id, actor_id, f"{action}.approve", "monitoring", "allowed", "owner_approved")
            db.commit()  # recorded first, and no transaction is held while Docker works
            outcome = "done"
            try:
                act(work)
            except HTTPException as error:
                outcome = str(error.detail)[:300]
                raise
            finally:
                record_audit(db, workspace_id, actor_id, f"{action}.result", "monitoring", "allowed", outcome)
                db.commit()
            return view(db, workspace_id)

    approved("/start", "monitoring.start", monitoring.start)
    approved("/stop", "monitoring.stop", monitoring.stop)
