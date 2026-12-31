"""Redo an open pull request's changes on the newest base branch, for the owner to approve again."""
import secrets
import time
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from foundation.routes.github_verification import approved_pull
from foundation.store import AuditEvent, GitHubProposalRecord
from foundation.v3.change_review import syntax_problems
from foundation.v3.combine_changes import combine
from foundation.v3.github_engineering import GitHubChangeProposal, prepare_github_change_proposal


def install_change_update_routes(router: APIRouter, *, auth, get_db, authorize_owner, engine_for, stopped,
                                 record_audit) -> None:
    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/update")
    def update_from_base(workspace_id: str, project_id: str, proposal_id: str,
                         session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Reads GitHub and saves a new proposal. It writes nothing to GitHub."""
        actor = authorize_owner(db, session, workspace_id, project_id)
        row = db.get(GitHubProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        cut_off = row.status == "RECONCILIATION_REQUIRED"  # a restart ended the opening, and GitHub has no such pull request
        if not cut_off and (row.status != "EXECUTED" or db.scalar(select(AuditEvent.id).where(
                AuditEvent.workspace_id == workspace_id, AuditEvent.action == "github.pull.merge",
                AuditEvent.decision == "allowed", AuditEvent.target == proposal_id).limit(1))):
            raise HTTPException(409, "Only an open pull request can be updated.")
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        old = GitHubChangeProposal.model_validate_json(row.proposal_json)
        engine, installation, repo_id = engine_for(db, session, workspace_id, project_id)
        if installation != old.installation_id or repo_id != old.repository_id:
            raise HTTPException(403, "Access to the approved repository was removed or changed.")

        def read(path, commit):
            return engine.provider.read_file_pinned(installation, repo_id, path, commit)

        files, before, conflicts, same_place = {}, {}, [], []
        try:
            if cut_off and approved_pull(engine, old):
                raise HTTPException(409, "The pull request is on GitHub after all. Press Check GitHub again.")
            head = engine.inspect_repo(installation, repo_id).head_commit
            if head == old.base_commit and not cut_off:
                raise HTTPException(409, f"{old.base_branch} has not changed since this was prepared.")
            for item in old.files:
                base, current = read(item.path, old.base_commit), read(item.path, head)
                if current in (base, item.content):
                    merged = item.content
                elif base is None or current is None or (found := combine(base, item.content, current)) is None:
                    conflicts.append(item.path)
                    continue
                else:
                    merged = found[0]
                    if found[1]:
                        same_place.append(item.path)
                if merged != current:
                    files[item.path] = merged
                    before[item.path] = current
            if conflicts:
                raise HTTPException(409, f"Both changed the same lines of {', '.join(conflicts)}. "
                                         "Ask in chat to make this change again on the latest code.")
            if not files:
                raise HTTPException(409, f"{old.base_branch} already has these changes.")
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
                repository_name=old.repository_name, installation_id=installation, base_branch=old.base_branch,
                base_commit=head, proposed_files=files, provider=engine.provider,
                target_branch=f"{old.target_branch.split('-updated-')[0]}-updated-{secrets.token_hex(3)}")
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as exc:
            raise HTTPException(409, f"GitHub could not be read, so nothing was changed. {str(exc)[:120]}") from None
        problems = syntax_problems(before, files) + [
            f"{path}: both added lines at the same place. Check their order." for path in same_place]
        prop = prop.model_copy(update={
            "plan_id": old.plan_id, "conversation_id": old.conversation_id, "title": old.title,
            "summary": old.summary if cut_off else
                       f"{(old.summary or '').split(' Redone on')[0]} Redone on the latest {old.base_branch}. "
                       "It replaces the earlier pull request, which you can close on GitHub.",
            "review_checked": False, "review_problems": problems})
        row.status = "SUPERSEDED"
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
            installation_id=installation, base_commit=head, target_branch=prop.target_branch,
            proposal_digest=prop.proposal_digest, status="PROPOSED",
            proposal_json=prop.model_dump_json(), created_at=int(time.time())))
        record_audit(db, workspace_id, actor, "github.proposal.create", prop.proposal_id, "allowed",
                     f"updated_from={proposal_id}", conversation_id=old.conversation_id)
        db.commit()
        return {"proposal_id": prop.proposal_id}
