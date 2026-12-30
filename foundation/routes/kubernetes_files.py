"""Prepare a Helm chart and image workflow as normal changes for the owner to approve. Writes nothing to GitHub."""
import secrets
import time
from collections.abc import Callable
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from foundation.store import GitHubProposalRecord
from foundation.v3.github_engineering import prepare_github_change_proposal
from foundation.v3.kubernetes_files import kubernetes_files


class ChartRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


def install_kubernetes_file_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                                   engine_for: Callable, conversation_of: Callable, stopped: Callable,
                                   record_audit: Callable) -> None:
    @router.post("/workspaces/{workspace_id}/projects/{project_id}/helm/proposal")
    def prepare(workspace_id: str, project_id: str, body: ChartRequest,
                session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = authorize_owner(db, session, workspace_id, project_id)
        conversation = conversation_of(db, session, workspace_id, body.conversation_id)
        if conversation.project_id != project_id:
            raise HTTPException(409, "This chat belongs to another project.")
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        engine, installation, repo_id = engine_for(db, session, workspace_id, project_id)
        try:
            repo = engine.provider.get_repo(installation, repo_id)
            head, branch = str(repo["head_commit"]), repo["default_branch"]
            wanted = kubernetes_files(repo["full_name"], branch,
                                      engine.provider.read_file_pinned(installation, repo_id, "Dockerfile", head))
            files = {path: text for path, text in wanted.items()
                     if engine.provider.read_file_pinned(installation, repo_id, path, head) != text}
            if not files:
                return {"proposal_id": None, "detail": f"{branch} already has these files."}
            check = getattr(engine.provider, "workflow_permission_problem", None)
            if check and (problem := check(files)):
                raise HTTPException(409, problem)
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
                repository_name=repo["full_name"], installation_id=installation, base_branch=branch,
                base_commit=head, proposed_files=files, provider=engine.provider,
                target_branch=f"mercurivops/helm-{head[:8]}-{secrets.token_hex(3)}")
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(409, str(error)) from None
        prop = prop.model_copy(update={
            "plan_id": f"helm-{head[:12]}", "conversation_id": conversation.id,
            "title": "Add a Helm chart and publish the app's image",
            "summary": "A chart to run this app on Kubernetes, and a GitHub workflow that publishes its image "
                       "after each merge. Nothing is deployed by this change."})
        for row in db.scalars(select(GitHubProposalRecord).where(
                GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
                GitHubProposalRecord.status == "PROPOSED")):
            if f'"conversation_id":"{conversation.id}"' in row.proposal_json and '"plan_id":"helm-' in row.proposal_json:
                row.status = "SUPERSEDED"
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
            installation_id=installation, base_commit=head, target_branch=prop.target_branch,
            proposal_digest=prop.proposal_digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_at=int(time.time())))
        record_audit(db, workspace_id, actor, "github.proposal.create", prop.proposal_id, "allowed",
                     "helm_chart", conversation_id=conversation.id)
        db.commit()
        return {"proposal_id": prop.proposal_id, "detail": "Review the files below, then open the pull request."}
