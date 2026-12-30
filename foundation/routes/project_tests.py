"""Run the tests of one exact commit of a project here, and read what they said."""
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution import project_tests
from foundation.execution.local_app import AppRunError

logger = logging.getLogger(__name__)
_last: dict[str, dict[str, str]] = {}  # the last result of each app; a restart drops it, so it is run again


class TestRequest(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


def install_project_test_routes(router: APIRouter, *, base: str, auth: Callable, get_db: Callable,
                                authorize_owner: Callable, require_place: Callable, key_for: Callable,
                                head_of: Callable, start: Callable, app_factory: Callable) -> None:
    def allow(db, session, workspace_id: str, project_id: str) -> tuple[str, str]:
        actor = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        return actor, key_for(workspace_id, project_id)

    @router.get(base + "/tests")
    def tests_read(workspace_id: str, project_id: str,
                   session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        _actor, key = allow(db, session, workspace_id, project_id)
        return _last.get(key, {"state": "", "detail": "", "commit": ""})

    @router.post(base + "/tests", status_code=202)
    def tests_start(workspace_id: str, project_id: str, body: TestRequest,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)

        def action(_app: Any) -> dict[str, Any]:
            try:
                files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
                result = project_tests.run_tests(app_factory(key), files, body.commit)
            except (AppRunError, ValueError, PermissionError) as error:
                result = {"state": "NOT_RUN", "detail": str(error)}
            except Exception:
                logger.exception("project_tests.failed key=%s", key)
                result = {"state": "NOT_RUN", "detail": "The tests stopped unexpectedly. See the server log."}
            _last[key] = {**result, "commit": body.commit}
            return {**result, "own": True}

        # Marked as running before the work starts, so a fast finish is never written over.
        before, _last[key] = _last.get(key), {"state": "RUNNING", "detail": "", "commit": body.commit}
        try:
            start(db, workspace_id, actor, key, f"{repo['full_name']}@{body.commit}", action, "app.tests.approve")
        except HTTPException:
            _last.pop(key, None)
            if before:
                _last[key] = before
            raise
        return {"state": "RUNNING", "detail": "", "commit": body.commit}
