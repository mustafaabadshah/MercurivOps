"""Data versions for one project: see them, train on the current data, go back to an earlier version.

Training prepares a normal change proposal in the chat, so nothing reaches GitHub without the usual approval.
"""
import hashlib
import json
import logging
import secrets
import threading
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from foundation.execution.data_drift import DataDrift
from foundation.execution.data_versions import DATA, DataVersions, drifted, proposed_files
from foundation.execution.local_app import AppRunError, LocalApp
from foundation.execution.model_tracking import ModelTracking
from foundation.store import ChatGoalRecord, GitHubProposalRecord, Project
from foundation.v3.github_engineering import prepare_github_change_proposal

logger = logging.getLogger(__name__)
_training = threading.Lock()  # one at a time: this computer has little memory


class TrackRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


class RestoreRequest(BaseModel):
    md5: str = Field(pattern=r"^[0-9a-f]{32}$")


def _contents(files: list[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(item["path"], item["proposed_sha256"]) for item in files}


def install_data_version_routes(
    router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable, engine_for: Callable,
    conversation_of: Callable, control: Callable, record_audit: Callable, hosted: bool,
    tracking: Callable[[], ModelTracking], now: Callable[[], int],
    versions: Callable[[str], DataVersions] = DataVersions, app_factory: Callable[[str], Any] = LocalApp,
    session_factory: Callable, warn: Callable[[str, str, bool, str, str], None], drift: DataDrift,
) -> Callable[[], None]:
    """Returns the daily look at what people send to each trained app."""
    base = "/workspaces/{workspace_id}/projects/{project_id}/data"

    def allow(db, session, workspace_id: str, project_id: str) -> tuple[str, str]:
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        if hosted:
            raise HTTPException(409, "Data versions work only when MercurivOps runs on your own computer.")
        return actor_id, hashlib.sha256(f"{workspace_id}:{project_id}".encode()).hexdigest()[:12]

    def view(store: DataVersions) -> dict[str, Any]:
        store.prepare()
        history = store.history()
        # Compared with the data of the last training; a version trained before this check has nothing to compare.
        before = history[-1].get("columns") if history else None
        return {"file": str(store.data), "has_data": store.data.is_file(),
                "drift": drifted(before, store.stats()) if before and store.data.is_file() else None,
                "versions": [{k: item.get(k) for k in ("md5", "rows", "accuracy", "at")}
                             for item in reversed(history)]}

    @router.get(base)
    def data_status(workspace_id: str, project_id: str,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        _actor, key = allow(db, session, workspace_id, project_id)
        return view(versions(key))

    @router.get(base + "/incoming")
    def incoming(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """The last comparison of what the app received with what its model learned from."""
        _actor, key = allow(db, session, workspace_id, project_id)
        store = versions(key)
        return {"trained": bool(store.history()), "last": drift.last(store), "columns": list(store.stats())}

    def compare(workspace_id: str, project_id: str, name: str, key: str, actor_id: str) -> dict[str, Any]:
        if not _training.acquire(blocking=False):
            raise AppRunError("Training or another check is running. Try again when it finishes.")
        try:
            result = drift.check(app_factory(key), versions(key))
        finally:
            _training.release()
        with session_factory() as later:
            record_audit(later, workspace_id, actor_id, "data.drift", project_id, "allowed", result["detail"])
            later.commit()
        if result["state"] in ("SAME", "CHANGED"):
            warn(workspace_id, f"{key}:drift", result["state"] == "CHANGED",
                 f"🟡 {name}: people send other data than the model learned from, so its answers may get worse. {result['detail']}",
                 f"🟢 {name}: the data looks like the training data again.")
        return result

    @router.post(base + "/incoming/check")
    def incoming_check(workspace_id: str, project_id: str,
                       session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id, key = allow(db, session, workspace_id, project_id)
        name = db.get(Project, project_id).name
        db.rollback()  # no transaction is held while Docker works
        try:
            return {"trained": True, "last": compare(workspace_id, project_id, name, key, actor_id),
                    "columns": list(versions(key).stats())}
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    def daily() -> None:
        if _training.locked():
            return
        with session_factory() as db:
            projects = db.execute(select(Project.workspace_id, Project.id, Project.name)).all()
        for workspace_id, project_id, name in projects:
            key = hashlib.sha256(f"{workspace_id}:{project_id}".encode()).hexdigest()[:12]
            store = versions(key)
            if not store.history() or not drift.due(store):
                continue
            try:
                found = app_factory(key).current()
                if found and found["running"]:
                    compare(workspace_id, project_id, name, key, "data-watch")
            except AppRunError as error:  # said on the card, and the next project is still looked at
                drift.keep(store, {"state": "FAILED", "detail": str(error)[:300]})

    @router.post(base + "/restore")
    def data_restore(workspace_id: str, project_id: str, body: RestoreRequest,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id, key = allow(db, session, workspace_id, project_id)
        store = versions(key)
        if not _training.acquire(blocking=False):
            raise HTTPException(409, "Training is running. Try again when it finishes.")
        try:
            store.restore(body.md5)
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        finally:
            _training.release()
        record_audit(db, workspace_id, actor_id, "data.restore", project_id, "allowed", body.md5)
        db.commit()
        return view(store)

    @router.post(base + "/train")
    def data_train(workspace_id: str, project_id: str, body: TrackRequest,
                   session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Store the data version, train on it in a container and prepare the pull request's exact files."""
        actor_id, key = allow(db, session, workspace_id, project_id)
        conversation = conversation_of(db, session, workspace_id, body.conversation_id)
        if conversation.project_id != project_id:
            raise HTTPException(409, "This chat belongs to another project.")
        if control(db, workspace_id)["kill_switch_state"] != "normal":
            raise HTTPException(403, "Changes are stopped by the kill switch.")
        engine, installation_id, repository_id = engine_for(db, session, workspace_id, project_id)
        db.commit()  # no transaction is held while Docker and DVC work
        if not _training.acquire(blocking=False):
            raise HTTPException(409, "Training is already running. Try again when it finishes.")
        try:
            repo = engine.provider.get_repo(installation_id, repository_id)
            commit = str(repo["head_commit"])
            store = versions(key)
            store.check()
            files = engine.provider.read_source_tree(installation_id, repository_id, commit)
            version = store.track()
            app = app_factory(key)
            image = f"{app.name}:{commit}" if app.has(commit) else app.build(files, commit)
            result = store.train(app, image)
            measured = result["metrics"]
            store.remember({**version, "rows": measured["rows"], "accuracy": measured["accuracy"],
                            "columns": store.stats()})
            changed = proposed_files(files, version["pointer"], result)
            proposal = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=repository_id,
                repository_name=repo["full_name"], installation_id=installation_id,
                base_branch=repo["default_branch"], base_commit=commit, proposed_files=changed,
                provider=engine.provider, target_branch=f"mercurivops/data-{version['md5'][:8]}-{secrets.token_hex(3)}",
            ) if changed else None
        except (AppRunError, ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from None
        except HTTPException:
            raise
        except Exception:
            logger.exception("data.train_failed key=%s", key)
            raise HTTPException(409, "Training stopped unexpectedly. See the server log.") from None
        finally:
            _training.release()
        recorded = "Start MLflow to keep a record of scores."
        try:
            name = tracking().record_training(measured["accuracy"], commit, version["md5"])
            recorded = f"Saved in MLflow as {name}."
        except AppRunError:
            pass
        summary = f"Data version {version['md5'][:8]}, {measured['rows']} rows, accuracy {measured['accuracy']}."
        rows = [(row, json.loads(row.proposal_json)) for row in db.scalars(select(GitHubProposalRecord).where(
            GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
            GitHubProposalRecord.status.in_(("PROPOSED", "APPROVED", "EXECUTING", "EXECUTED"))))]
        rows = [(row, kept) for row, kept in rows if str(kept.get("plan_id", "")).startswith("data-")]
        # The same files on the same code already went to GitHub: asking again must not make a twin.
        sent = next((row.id for row, kept in rows if proposal
                     and row.status in ("EXECUTING", "EXECUTED") and row.base_commit == commit
                     and _contents(kept["files"]) == _contents([item.model_dump() for item in proposal.files])), None)
        if proposal:
            for row, _kept in rows:
                if row.status == "PROPOSED":
                    row.status = "SUPERSEDED"
        if proposal and not sent:
            saved = proposal.model_copy(update={
                "plan_id": f"data-{version['md5']}", "conversation_id": conversation.id,
                "title": f"Model trained on data {version['md5'][:8]}", "summary": summary})
            db.add(GitHubProposalRecord(
                id=saved.proposal_id, workspace_id=workspace_id, project_id=project_id, repository_id=repository_id,
                installation_id=installation_id, base_commit=saved.base_commit, target_branch=saved.target_branch,
                proposal_digest=saved.proposal_digest, status="PROPOSED", proposal_json=saved.model_dump_json(),
                created_at=now()))
        record_audit(db, workspace_id, actor_id, "data.train", f"{repo['full_name']}@{commit}", "allowed",
                     f"{DATA}={version['md5']} accuracy={measured['accuracy']}", conversation_id=conversation.id)
        # A waiting goal notes the result here, so its tick does not depend on the page staying open.
        goal = db.get(ChatGoalRecord, conversation.id)
        if goal and goal.project_id == project_id:
            goal.trained = sent or (proposal.proposal_id if proposal else "")
            goal.updated_at = now()
        db.commit()
        if sent:
            detail = f"{summary} These exact changes are already in a pull request. Merge that one. {recorded}"
        elif proposal:
            detail = f"{summary} Review the changes below, then open the pull request. {recorded}"
        else:
            detail = f"{summary} GitHub already has exactly this model, so there is nothing to change. {recorded}"
        # ``proposed`` also tells the chat to read its changes again, so a replaced one disappears.
        return {**view(versions(key)), "proposed": bool(proposal), "detail": detail,
                "proposal_id": sent or (proposal.proposal_id if proposal else None)}

    return daily
