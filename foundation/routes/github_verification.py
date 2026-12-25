"""Independent read-back of CI for the exact commit an approved proposal created (M50).

Read-only: nothing here dispatches, re-runs or writes anything on GitHub.
"""
import json
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from foundation.store import GitHubOperationRecord, GitHubProposalRecord

RUN_PAGE_SIZE = 20  # the provider returns at most one page of runs
PASSING = frozenset({"success", "skipped", "neutral"})


def ci_verdict(expected_sha: str, pull_head_sha: str, runs: list[dict[str, Any]]) -> tuple[str, str]:
    """VERIFIED only when every run for the exact commit finished and at least one succeeded."""
    if pull_head_sha != expected_sha:
        return "DRIFTED", "The pull request head is no longer the approved commit."
    exact = [run for run in runs if run.get("head_sha") == expected_sha]
    failed = [run for run in exact if run.get("status") == "completed" and run.get("conclusion") not in PASSING]
    if failed:
        return "FAILED", f"{len(failed)} workflow run(s) did not succeed."
    if any(run.get("status") != "completed" for run in exact):
        return "PENDING", "Workflow runs are still in progress."
    if not any(run.get("conclusion") == "success" for run in exact):
        return "NOT_RUN", "No successful workflow run exists for this commit."
    if len(runs) >= RUN_PAGE_SIZE:
        return "INCOMPLETE", "More runs may exist than one page can show."
    return "VERIFIED", "All workflow runs for the approved commit succeeded."


def install_github_verification_routes(
    router: APIRouter,
    *,
    auth: Callable,
    get_db: Callable,
    authorize_read: Callable,
    engine_for: Callable,
) -> None:
    """``authorize_read(db, session, workspace_id, project_id)`` raises when access is refused;
    ``engine_for(db, session, workspace_id, project_id)`` returns (engine, installation_id, repository_id)."""

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/verification")
    def verify_proposal_ci(workspace_id: str, project_id: str, proposal_id: str,
                           session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_read(db, session, workspace_id, project_id)
        row = db.get(GitHubProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        receipts: dict[str, dict[str, Any]] = {}
        for record in db.scalars(select(GitHubOperationRecord).where(
                GitHubOperationRecord.workspace_id == workspace_id,
                GitHubOperationRecord.project_id == project_id)):
            receipt = json.loads(record.receipt_json)
            if receipt.get("approval_digest") == row.approval_digest and receipt.get("state") == "SUCCEEDED":
                receipts[record.operation_type] = receipt
        commit = receipts.get("github.commit.create", {}).get("external_refs", {}).get("commit_sha")
        number = receipts.get("github.pull.create", {}).get("external_refs", {}).get("pr_number")
        if not row.approval_digest or not commit or not number:
            raise HTTPException(409, "This proposal has no verified commit and pull request to check.")
        engine, installation_id, repository_id = engine_for(db, session, workspace_id, project_id)
        if (installation_id, repository_id) != (row.installation_id, row.repository_id):
            raise HTTPException(403, "Configured GitHub engine does not match the approved repository.")
        try:
            pull = engine.inspect_pull(installation_id, repository_id, int(number))
            runs = engine.list_runs(installation_id, repository_id, head_sha=commit).items
        except (PermissionError, KeyError, ValueError, RuntimeError):
            raise HTTPException(409, "GitHub could not be read; no verdict was recorded.") from None
        verdict, reason = ci_verdict(commit, pull.head_sha, runs)
        return {
            "proposal_id": proposal_id, "commit_sha": commit, "pr_number": int(number),
            "verdict": verdict, "reason": reason, "observed_at": int(time.time()),
            "runs": [{key: run.get(key) for key in ("id", "name", "status", "conclusion", "html_url")}
                     for run in runs if run.get("head_sha") == commit],
        }
