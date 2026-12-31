"""Kubernetes on this computer: see the plan, approve that exact plan, install it, go back, remove."""
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution.kubernetes_app import KubernetesApp
from foundation.execution.local_app import AppRunError

logger = logging.getLogger(__name__)
_plans: dict[str, dict[str, Any]] = {}  # one waiting plan per app; a restart drops it, so make a new one
_last: dict[str, dict[str, str]] = {}


def current(last: dict[str, str], url: str) -> dict[str, str]:
    """A saved "runs and answers" must not be repeated once the app has stopped answering."""
    if last["state"] != "HEALTHY" or url:
        return last
    return {"state": "STOPPED", "detail": "The app on Kubernetes is not answering now. Make a new plan to run it again."}


class PlanRequest(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class PlanApproval(BaseModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


def install_kubernetes_app_routes(router: APIRouter, *, base: str, auth: Callable, get_db: Callable,
                                  authorize_owner: Callable, require_place: Callable, key_for: Callable,
                                  head_of: Callable, building: Callable, start: Callable,
                                  app_factory: Callable, no_settings: Callable[..., None],
                                  kubernetes: Callable = KubernetesApp) -> None:
    def allow(db, session, workspace_id: str, project_id: str) -> tuple[str, str]:
        actor = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        return actor, key_for(workspace_id, project_id)

    def job(key: str, action: Callable[[], dict[str, str]]) -> Callable[[Any], dict[str, Any]]:
        def run(_app: Any) -> dict[str, Any]:
            try:
                result = action()
            except AppRunError as error:
                result = {"state": "FAILED", "detail": str(error)}
            except Exception:
                logger.exception("kubernetes_app.failed key=%s", key)
                result = {"state": "FAILED", "detail": "Kubernetes work stopped unexpectedly. See the server log."}
            _last[key] = result
            return {**result, "own": True}
        return run

    @router.get(base + "/kubernetes")
    def status(workspace_id: str, project_id: str,
               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        _actor, key = allow(db, session, workspace_id, project_id)
        if building(key, "app.kubernetes"):
            return {"state": "WORKING", "detail": "", "plan": None, "url": "", "can_go_back": False, "missing": ""}
        try:
            found = kubernetes(app_factory(key)).status()
        except AppRunError as error:
            return {"state": "UNAVAILABLE", "detail": str(error), "plan": None, "url": "", "can_go_back": False,
                    "missing": ""}
        return {**found, **current(_last.get(key, {"state": "", "detail": ""}), found["url"]), "plan": _plans.get(key)}

    @router.post(base + "/kubernetes/plan", status_code=202)
    def plan(workspace_id: str, project_id: str, body: PlanRequest,
             session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        no_settings(db, workspace_id, project_id, "Kubernetes")
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        if body.commit != repo["head_commit"]:
            raise HTTPException(409, "The branch has a newer commit than the one shown. Look again.")

        def action() -> dict[str, str]:
            _plans.pop(key, None)
            app = app_factory(key)
            tool = kubernetes(app)
            if missing := tool.missing():
                raise AppRunError(f"The tool image {missing} is not downloaded on this computer.")
            if not app.has(body.commit):
                try:
                    files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
                except (ValueError, PermissionError) as error:
                    raise AppRunError(str(error)) from None
                app.build(files, body.commit, newest=True)
            app.refuse_worker(body.commit, "Kubernetes")
            _plans[key] = tool.plan(repo["full_name"], body.commit)
            return {"state": "PLANNED", "detail": ""}

        return start(db, workspace_id, actor, key, f"{repo['full_name']}@{body.commit}", job(key, action),
                     "app.kubernetes.plan")

    def change(db, workspace_id, actor, key, label, audit, act: Callable[[Any], dict[str, str]]):
        return start(db, workspace_id, actor, key, label,
                     job(key, lambda: act(kubernetes(app_factory(key)))), audit)

    @router.post(base + "/kubernetes/apply", status_code=202)
    def apply(workspace_id: str, project_id: str, body: PlanApproval,
              session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        waiting = _plans.get(key)
        if not waiting or waiting["digest"] != body.digest:
            raise HTTPException(409, "This plan is no longer the current one. Make a new plan.")
        label = f"{waiting['repository']}@{waiting['commit']}"
        started = change(db, workspace_id, actor, key, label, "app.kubernetes.approve",
                         lambda tool: tool.apply(waiting))
        _plans.pop(key, None)  # one approval, one use
        return started

    @router.post(base + "/kubernetes/rollback", status_code=202)
    def rollback(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        return change(db, workspace_id, actor, key, project_id, "app.kubernetes.rollback",
                      lambda tool: tool.rollback())

    @router.post(base + "/kubernetes/remove", status_code=202)
    def remove(workspace_id: str, project_id: str,
               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        _plans.pop(key, None)
        return change(db, workspace_id, actor, key, project_id, "app.kubernetes.remove",
                      lambda tool: tool.remove())
