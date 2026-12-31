"""Run a project's tests here: of one exact commit, or of a prepared change before its pull request opens."""
import json
import logging
import threading
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution import project_tests
from foundation.execution.local_app import AppRunError
from foundation.store import GitHubProposalRecord

logger = logging.getLogger(__name__)
_last: dict[str, dict[str, str]] = {}  # the last result of each app; a restart drops it, so it is run again
_changes: dict[str, dict[str, str]] = {}  # the same for each prepared change, by proposal id


class TestRequest(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class ChangeRequest(BaseModel):
    proposal: str = Field(min_length=1, max_length=200)


def change_result(proposal_id: str) -> dict[str, str] | None:
    return _changes.get(proposal_id)


def remember_change(proposal_id: str, result: dict[str, str]) -> None:
    while len(_changes) >= 200:  # old results are only shown again after a new run
        _changes.pop(next(iter(_changes)))
    _changes[proposal_id] = result


def install_project_test_routes(router: APIRouter, *, base: str, auth: Callable, get_db: Callable,
                                authorize_owner: Callable, require_place: Callable, key_for: Callable,
                                head_of: Callable, start: Callable, app_factory: Callable, builder: threading.Lock,
                                unavailable: Callable[[], str]) -> Callable[..., dict[str, str] | None]:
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

    def tested(key: str, read_tree: Callable[[], dict[str, bytes]], base: str, changed: dict[str, bytes],
               quick: bool = False) -> dict[str, str] | None:
        try:
            if reason := project_tests.change_reason(list(changed)):
                return {"state": "NOT_RUN", "detail": reason}
            return project_tests.run_tests(app_factory(key), read_tree(), base, changed, quick)
        except (AppRunError, ValueError, PermissionError) as error:
            return {"state": "NOT_RUN", "detail": str(error)}
        except Exception:
            logger.exception("project_tests.change_failed key=%s", key)
            return {"state": "NOT_RUN", "detail": "The tests stopped unexpectedly. See the server log."}

    @router.post(base + "/tests/change", status_code=202)
    def change_start(workspace_id: str, project_id: str, body: ChangeRequest,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Test a prepared change on top of the code it was made for. Nothing is written to GitHub."""
        actor, key = allow(db, session, workspace_id, project_id)
        row = db.get(GitHubProposalRecord, body.proposal)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        if known := _changes.get(row.id):
            return known
        if row.status not in ("PROPOSED", "APPROVED"):
            raise HTTPException(409, "Only changes that wait for approval are tested here.")
        engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
        if (installation_id, repository_id) != (row.installation_id, row.repository_id):
            raise HTTPException(403, "Access to the repository was removed or changed.")
        proposal, commit = row.id, row.base_commit
        changed = {item["path"]: item["content"].encode() for item in json.loads(row.proposal_json)["files"]}

        def action(_app: Any) -> dict[str, Any]:
            result = tested(key, lambda: engine.provider.read_source_tree(installation_id, repository_id, commit),
                            commit, changed)
            remember_change(proposal, result)
            return {**result, "own": True}

        if reason := project_tests.change_reason(list(changed)):  # known at once, so it does not wait for its turn
            remember_change(proposal, {"state": "NOT_RUN", "detail": reason})
            return {"state": "NOT_RUN", "detail": reason}
        # The change card and Auto-approve can both ask at the same moment. Only the first one starts the run.
        running = {"state": "RUNNING", "detail": ""}
        if (known := _changes.setdefault(proposal, running)) is not running:
            return known
        try:
            start(db, workspace_id, actor, key, f"{repo['full_name']}@{proposal}", action, "app.tests.change",
                  "before_the_pull_request")
        except HTTPException:
            _changes.pop(proposal, None)
            raise
        return {"state": "RUNNING", "detail": ""}

    def test_now(workspace_id: str, project_id: str, read_tree: Callable[[], dict[str, bytes]], base: str,
                 changed: dict[str, bytes], seconds: float) -> dict[str, str] | None:
        """Test while the chat still prepares the change, but only when that is quick: the version is already built.

        The chat waits at most ``seconds``. What takes longer ends by itself, and the change card runs it again.
        """
        if reason := project_tests.change_reason(list(changed)):
            return {"state": "NOT_RUN", "detail": reason}
        if seconds <= 0 or unavailable() or not builder.acquire(blocking=False):
            return None
        found: list[dict[str, str] | None] = []

        def work() -> None:
            try:
                key = key_for(workspace_id, project_id)
                if app_factory(key).has(base):
                    found.append(tested(key, read_tree, base, changed, quick=True))
            except AppRunError:
                pass
            finally:
                builder.release()

        try:
            worker = threading.Thread(target=work, name="change-tests", daemon=True)
            worker.start()
        except RuntimeError:
            builder.release()
            return None
        worker.join(seconds)
        return found[0] if found else None

    return test_now
