"""Independent read-back of an approved proposal: its CI, and its pull request after an interrupted opening (M50).

Nothing here dispatches, re-runs or writes anything on GitHub.
"""
import hashlib
import json
import time
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from foundation.store import GitHubOperationRecord, GitHubProposalRecord
from foundation.v3.github_engineering import GitHubApprovalEnvelope, GitHubChangeProposal, GitHubOperationReceipt
from foundation.v3.github_mutation_gateway import canonical_digest

STARTED = time.time()
LAST_WRITE_SECONDS = 120  # a write that GitHub already received before the restart may still show up this long
RUN_PAGE_SIZE = 20  # the provider returns at most one page of runs
PASSING = frozenset({"success", "skipped", "neutral"})


def _failed(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [run for run in runs if run.get("status") == "completed" and run.get("conclusion") not in PASSING]


def failure_reason(failed: list[dict[str, Any]], base_runs: list[dict[str, Any]] | None) -> str:
    """Name what failed, and say whether it was already failing before the change.

    ``base_runs`` are the runs of the commit the change started from; ``None`` means they were not read.
    """
    names = sorted({str(run.get("name") or "unnamed workflow") for run in failed})
    reason = ", ".join(f'"{name}"' for name in names) + " did not succeed."
    if base_runs is None:
        return reason
    before = {str(run.get("name") or "unnamed workflow") for run in _failed(base_runs)}
    ran = {str(run.get("name") or "unnamed workflow") for run in base_runs if run.get("status") == "completed"}
    if set(names) <= before:
        return reason + " It was already failing before your change."
    if set(names) <= ran - before:
        return reason + " It passed before your change."
    return reason


def ci_verdict(expected_sha: str, pull_head_sha: str, runs: list[dict[str, Any]],
               base_runs: list[dict[str, Any]] | None = None) -> tuple[str, str]:
    """VERIFIED only when every run for the exact commit finished and at least one succeeded."""
    if pull_head_sha != expected_sha:
        return "DRIFTED", "The pull request head is no longer the approved commit."
    exact = [run for run in runs if run.get("head_sha") == expected_sha]
    failed = _failed(exact)
    if failed:
        return "FAILED", failure_reason(failed, base_runs)
    if any(run.get("status") != "completed" for run in exact):
        return "PENDING", "Workflow runs are still in progress."
    if not any(run.get("conclusion") == "success" for run in exact):
        return "NOT_RUN", "No successful workflow run exists for this commit."
    if len(runs) >= RUN_PAGE_SIZE:
        return "INCOMPLETE", "More runs may exist than one page can show."
    return "VERIFIED", "All workflow runs for the approved commit succeeded."


def approved_pull(engine: Any, proposal: GitHubChangeProposal) -> dict[str, Any] | None:
    """The pull request that holds exactly the approved files, or ``None``.

    The branch name alone proves nothing: every approved file must read back byte for byte, and no other file may differ.
    """
    installation_id, repository_id = proposal.installation_id, proposal.repository_id
    for found in engine.list_pulls(installation_id, repository_id, "all", 50).pulls:
        if (found["head_branch"], found["base_branch"]) != (proposal.target_branch, proposal.base_branch):
            continue
        pull = engine.inspect_pull(installation_id, repository_id, int(found["pr_number"]))
        changed = sorted(item["filename"] for item in pull.changed_files)
        if changed != sorted(item.path for item in proposal.files):
            continue
        for item in proposal.files:
            text = engine.provider.read_file_pinned(installation_id, repository_id, item.path, pull.head_sha)
            if text is None or hashlib.sha256(text.encode("utf-8")).hexdigest() != item.proposed_sha256:
                break
        else:
            return {"number": pull.pr_number, "url": pull.html_url, "state": pull.state,
                    "head_sha": pull.head_sha, "files": changed}
    return None


def _recovered_receipts(proposal: GitHubChangeProposal, approval_digest: str,
                        pull: dict[str, Any]) -> list[GitHubOperationReceipt]:
    """The commit and pull records the interrupted request never saved, rebuilt from what GitHub shows now."""
    def receipt(kind: str, target: str, refs: dict[str, Any], verification: dict[str, Any]) -> GitHubOperationReceipt:
        return GitHubOperationReceipt(
            operation_id=f"recovered:{proposal.proposal_id}:{kind}", workspace_id=proposal.workspace_id,
            project_id=proposal.project_id, repository_id=proposal.repository_id,
            installation_id=proposal.installation_id, operation_type=f"github.{kind}.create", target=target,
            params_digest=canonical_digest({"op": f"recovered.{kind}", "proposal_digest": proposal.proposal_digest}),
            base_revision=proposal.base_commit, approval_digest=approval_digest, state="SUCCEEDED",
            external_refs=refs, verification={"verified": True, **verification},
            reconciliation={"recovered_from": "interrupted_execution"},
        )

    return [
        receipt("commit", proposal.target_branch, {"commit_sha": pull["head_sha"]},
                {"verified_paths": pull["files"]}),
        receipt("pull", f"pr#{pull['number']}",
                {"pr_number": pull["number"], "html_url": pull["url"], "head_sha": pull["head_sha"],
                 "pr_state": pull["state"]}, {"changed_files": pull["files"]}),
    ]


def install_github_verification_routes(
    router: APIRouter,
    *,
    auth: Callable,
    get_db: Callable,
    authorize_read: Callable,
    engine_for: Callable,
    authorize_owner: Callable,
    record_audit: Callable,
) -> None:
    """``authorize_read(db, session, workspace_id, project_id)`` raises when access is refused;
    ``engine_for(db, session, workspace_id, project_id)`` returns (engine, installation_id, repository_id);
    ``authorize_owner`` takes the same arguments as ``authorize_read`` and returns the verified owner's user id."""

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/reconcile")
    def reconcile_proposal(workspace_id: str, project_id: str, proposal_id: str,
                           session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Settle a pull request whose opening was cut off (a restart, a crash, a lost reply). Reads GitHub only."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        row = db.get(GitHubProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        if row.status not in {"EXECUTING", "RECONCILIATION_REQUIRED"} or not row.approval_json:
            return {"status": row.status, "reason": ""}
        proposal = GitHubChangeProposal.model_validate_json(row.proposal_json)
        approval = GitHubApprovalEnvelope.model_validate_json(row.approval_json)
        engine, installation_id, repository_id = engine_for(db, session, workspace_id, project_id)
        if ((installation_id, repository_id) != (row.installation_id, row.repository_id)
                or (proposal.installation_id, proposal.repository_id) != (installation_id, repository_id)):
            raise HTTPException(403, "Configured GitHub engine does not match the approved repository.")
        try:
            pull = approved_pull(engine, proposal)
        except Exception:
            raise HTTPException(409, "GitHub could not be read, so nothing was changed. Try again.") from None
        db.refresh(row, with_for_update=True)  # the interrupted request may have finished while GitHub was read
        if row.status not in {"EXECUTING", "RECONCILIATION_REQUIRED"}:
            return {"status": row.status, "reason": ""}
        if pull:
            for receipt in _recovered_receipts(proposal, row.approval_digest, pull):
                db.merge(GitHubOperationRecord(
                    id=receipt.operation_id, workspace_id=workspace_id, project_id=project_id,
                    repository_id=receipt.repository_id, operation_type=receipt.operation_type,
                    params_digest=receipt.params_digest, state=receipt.state,
                    receipt_json=receipt.model_dump_json(), updated_at=int(time.time())))
            row.status = "EXECUTED"
            record_audit(db, workspace_id, actor_id, "github.proposal.reconcile", proposal_id, "allowed",
                         f"pr#{pull['number']} {pull['head_sha'][:12]}", conversation_id=proposal.conversation_id)
            db.commit()
            return {"status": row.status, "reason": ""}
        # Until the approval runs out, the original request may still be writing, unless it ended with this computer's
        # only server: SQLite means one process, and this one started after the approval.
        ended = (db.get_bind().dialect.name == "sqlite" and time.time() > STARTED + LAST_WRITE_SECONDS
                 and datetime.fromisoformat(approval.approved_at).timestamp() < STARTED)
        if time.time() < min(approval.expires_at, proposal.expires_at) and not ended:
            return {"status": row.status, "reason": "No finished pull request is on GitHub yet. Look again in a few minutes."}
        if row.status == "EXECUTING":
            row.status = "RECONCILIATION_REQUIRED"
            record_audit(db, workspace_id, actor_id, "github.proposal.reconcile", proposal_id, "allowed",
                         "no_matching_pull_request", conversation_id=proposal.conversation_id)
            db.commit()
        return {"status": row.status, "reason": "No pull request with exactly the approved files is on GitHub."}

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
        if verdict == "FAILED":
            # Only worth a second read when something failed, and the verdict stands if it cannot be made.
            try:
                base_runs = engine.list_runs(installation_id, repository_id, head_sha=row.base_commit).items
            except (PermissionError, KeyError, ValueError, RuntimeError):
                base_runs = None
            verdict, reason = ci_verdict(commit, pull.head_sha, runs, base_runs)
        return {
            "proposal_id": proposal_id, "commit_sha": commit, "pr_number": int(number),
            "verdict": verdict, "reason": reason, "observed_at": int(time.time()),
            "runs": [{key: run.get(key) for key in ("id", "name", "status", "conclusion", "html_url")}
                     for run in runs if run.get("head_sha") == commit],
        }
