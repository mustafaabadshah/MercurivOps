"""MLflow from the Connectors page. Starting, stopping and recording the example each need their own approval."""
import hashlib
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from foundation.execution.local_app import AppRunError
from foundation.execution.model_tracking import NAME, ModelTracking


def install_model_tracking_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                                  record_audit: Callable, hosted: bool, tracking: ModelTracking) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/model-tracking"

    def act(work: Callable[[], Any]) -> Any:
        if hosted:
            raise HTTPException(409, "MLflow can be managed only when MercurivOps runs on your own computer.")
        try:
            return work()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    @router.get(base)
    def tracking_status(workspace_id: str, project_id: str,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        return act(tracking.status)

    def approved(path: str, action: str, work: Callable[[], None]) -> None:
        @router.post(base + path)
        def endpoint(workspace_id: str, project_id: str,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
            actor_id = authorize_owner(db, session, workspace_id, project_id)
            act(lambda: None)
            record_audit(db, workspace_id, actor_id, f"{action}.approve", NAME, "allowed", "owner_approved")
            db.commit()  # recorded first, and no transaction is held while Docker works
            outcome = "done"
            try:
                act(work)
            except HTTPException as error:
                outcome = str(error.detail)[:300]
                raise
            finally:
                record_audit(db, workspace_id, actor_id, f"{action}.result", NAME, "allowed", outcome)
                db.commit()
            return act(tracking.status)

    @router.post(base + "/record")
    def record_running_model(workspace_id: str, project_id: str,
                             session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        key = hashlib.sha256(f"{workspace_id}:{project_id}".encode()).hexdigest()[:12]

        def work() -> dict[str, Any]:
            app = tracking.app_factory(key)
            found = app.current()
            if not (found and found["running"]):
                raise AppRunError("Run the app first. Only a running model can be recorded.")
            return tracking.record(app.address(found["port"]) + "/", found["commit"])

        act(lambda: None)
        record_audit(db, workspace_id, actor_id, "model_tracking.record.approve", NAME, "allowed", "owner_approved")
        db.commit()
        outcome = "done"
        try:
            recorded = act(work)
            outcome = f"{recorded['name']} version {recorded['version']}"
        except HTTPException as error:
            outcome = str(error.detail)[:300]
            raise
        finally:
            record_audit(db, workspace_id, actor_id, "model_tracking.record.result", NAME, "allowed", outcome)
            db.commit()
        return recorded

    approved("/start", "model_tracking.start", tracking.start)
    approved("/stop", "model_tracking.stop", tracking.stop)
    approved("/example", "model_tracking.example", tracking.example)
