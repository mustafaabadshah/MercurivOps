"""Central approval-plan binding validation for engineering plans.

A plan digest authorizes only the exact workspace, repository, project, actor,
commit, and evidence revision for which a human approval was recorded. Runtime
entry points and workflow approval paths share these rules so stale, foreign,
altered, expired, or replayed approvals fail closed before policy consumption.
"""
from __future__ import annotations

import json
import time
from typing import Any

from foundation import plans

APPROVAL_BOUND_ROLES = ("owner", "admin")
_NON_HUMAN_ACTORS = frozenset({
    "agent",
    "assistant",
    "autopilot",
    "bot",
    "model",
    "orchestrator",
    "system",
    "service",
    "tool",
    "worker",
    "scheduled_job",
    "scheduled-job",
    "scheduledjob",
    "scheduler",
    "cron",
    "job",
    "device",
    "unknown",
    "untrusted",
    "anonymous",
    "delegate",
    "delegated",
    "specialist",
    "subagent",
    "sub-agent",
    "child",
    "llm",
    "ai",
    "mcp",
    "api",
    "runner",
    "automation",
    "webhook",
    "daemon",
    "proxy",
    "machine",
    "robot",
    "external",
    "provider",
    "vendor",
    "github",
    "integration",
    "connector",
})
_NON_HUMAN_PREFIXES = tuple(
    f"{kind}{separator}"
    for kind in _NON_HUMAN_ACTORS
    for separator in (":", "-", "_", "/")
)


class ApprovalBindingError(RuntimeError):
    """Raised when an approval or plan digest is not valid for this execution context."""

    def __init__(self, message: str, *, code: str = "APPROVAL_INVALID", status_code: int = 409):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.reason = message


def is_human_approver(actor_id: Any) -> bool:
    """Return True only for a non-empty human actor identity.

    Non-human principal kinds and prefixes are rejected explicitly.  This is a
    legacy string guard; server-verified human authority uses
    ``foundation.trusted_principal.VerifiedHumanPrincipal``.
    """
    if not isinstance(actor_id, str) or not actor_id or actor_id != actor_id.strip():
        return False
    if any(ch in actor_id for ch in ("\x00", "\r", "\n", "\t")):
        return False
    normalized = actor_id.lower()
    if normalized in _NON_HUMAN_ACTORS:
        return False
    if normalized.endswith("[bot]"):
        return False
    if normalized.startswith(_NON_HUMAN_PREFIXES):
        return False
    return True


def validate_approval_actor(
    actor_id: Any,
    actor_role: Any,
    *,
    allowed_roles: tuple[str, ...] = APPROVAL_BOUND_ROLES,
    expected_actor_id: str | None = None,
    human_required_message: str | None = None,
    role_required_message: str | None = None,
) -> None:
    """Require a human actor in an authorized role across runtime and workflow approvals."""
    if not is_human_approver(actor_id):
        raise ApprovalBindingError(
            human_required_message
            or "An authorized human actor is required for approved plan execution.",
            code="APPROVAL_ACTOR_FORBIDDEN",
            status_code=403,
        )
    if not isinstance(actor_role, str) or actor_role not in allowed_roles:
        raise ApprovalBindingError(
            role_required_message
            or "Actor role is not authorized to consume approved plans.",
            code="APPROVAL_ACTOR_FORBIDDEN",
            status_code=403,
        )
    if expected_actor_id is not None:
        if not isinstance(expected_actor_id, str) or not expected_actor_id or actor_id != expected_actor_id:
            raise ApprovalBindingError(
                "Plan approval belongs to a different actor.",
                code="APPROVAL_ACTOR_FORBIDDEN",
                status_code=403,
            )


def approval_expires_at(plan: Any) -> int | None:
    approved_at = getattr(plan, "approved_at", None)
    if approved_at is None:
        return None
    return approved_at + plans.APPROVAL_TTL


def validate_plan_approval_binding(
    plan: Any,
    *,
    workspace_id: str,
    repository_record_id: str | None,
    repository_name: str | None = None,
    project_id: str | None = None,
    actor_id: str | None = None,
    actor_role: str | None = None,
    commit_sha: str | None = None,
    evidence_revision: str | None = None,
    repo: Any = None,
    now_ts: int | None = None,
    allowed_roles: tuple[str, ...] = APPROVAL_BOUND_ROLES,
    allowed_statuses: tuple[str, ...] = ("approved",),
    require_actor: bool = True,
    check_expiry: bool = True,
    require_repository_context: bool = True,
    verified_principal: Any = None,
) -> dict[str, Any]:
    """Validate a persisted engineering plan approval against the live execution context.

    The check is intentionally fail-closed: plans lacking binding metadata for a
    live project/evidence context are rejected rather than treated as wildcards.
    """
    if plan is None:
        raise ApprovalBindingError("Approved plan was not found.", code="APPROVAL_NOT_FOUND", status_code=404)
    if getattr(plan, "workspace_id", None) != workspace_id:
        raise ApprovalBindingError(
            "Approval plan belongs to a different workspace.",
            code="APPROVAL_WORKSPACE_MISMATCH",
            status_code=403,
        )
    if getattr(plan, "status", None) not in set(allowed_statuses):
        raise ApprovalBindingError(
            f"Plan is not approved (status={getattr(plan, 'status', 'unknown')}).",
            code="APPROVAL_STATUS_INVALID",
        )

    approved_by = getattr(plan, "approved_by", None)
    approved_at = getattr(plan, "approved_at", None)
    if not is_human_approver(approved_by) or approved_at is None or isinstance(approved_at, bool) or not isinstance(approved_at, (int, float)):
        raise ApprovalBindingError(
            "Plan approval is missing a human approver or approval timestamp.",
            code="APPROVAL_MISSING_APPROVAL",
        )
    if getattr(plan, "author_id", None) and getattr(plan, "author_id", None) != approved_by:
        raise ApprovalBindingError(
            "Plan approval does not match the plan author context.",
            code="APPROVAL_ACTOR_FORBIDDEN",
            status_code=403,
        )

    expires_at = approval_expires_at(plan)
    ts = int(time.time()) if now_ts is None else int(now_ts)
    if check_expiry and expires_at is not None and ts >= expires_at:
        raise ApprovalBindingError(
            "Plan approval has expired.",
            code="APPROVAL_EXPIRED",
        )

    # Actor context is mandatory on every approval consumption path.  Missing
    # actor identity/role must fail closed regardless of legacy flag values.
    validate_approval_actor(
        actor_id,
        actor_role,
        allowed_roles=allowed_roles,
        expected_actor_id=approved_by,
    )

    raw_payload = getattr(plan, "payload", None)
    if not isinstance(raw_payload, str) or not raw_payload:
        raise ApprovalBindingError("Plan payload is missing or malformed.", code="APPROVAL_INTEGRITY")
    try:
        payload = json.loads(raw_payload)
    except (TypeError, ValueError):
        raise ApprovalBindingError("Plan payload is not valid JSON.", code="APPROVAL_INTEGRITY") from None
    if not isinstance(payload, dict):
        raise ApprovalBindingError("Plan payload must be a JSON object.", code="APPROVAL_INTEGRITY")
    digest = getattr(plan, "digest", None)
    if not isinstance(digest, str) or not digest or plans.fingerprint(raw_payload) != digest:
        raise ApprovalBindingError("Plan digest does not match its payload.", code="APPROVAL_INTEGRITY")
    if payload.get("plan_id") != getattr(plan, "id", None):
        raise ApprovalBindingError("Plan payload id does not match the stored plan.", code="APPROVAL_INTEGRITY")
    if payload.get("workspace_id") != workspace_id or payload.get("workspace_id") != getattr(plan, "workspace_id", None):
        raise ApprovalBindingError("Plan payload workspace does not match.", code="APPROVAL_WORKSPACE_MISMATCH", status_code=403)
    if payload.get("revision") != getattr(plan, "revision", None):
        raise ApprovalBindingError("Plan payload revision does not match the stored plan.", code="APPROVAL_INTEGRITY")

    plan_repository_id = getattr(plan, "repository_id", None)
    if require_repository_context and not repository_record_id:
        raise ApprovalBindingError(
            "Approved plan execution requires a matching repository context.",
            code="APPROVAL_REPOSITORY_MISMATCH",
        )
    if repository_record_id is not None and plan_repository_id != repository_record_id:
        raise ApprovalBindingError(
            "Approval plan belongs to a different repository.",
            code="APPROVAL_REPOSITORY_MISMATCH",
        )
    if payload.get("repository_id") != plan_repository_id:
        raise ApprovalBindingError(
            "Plan payload repository id does not match the stored plan repository.",
            code="APPROVAL_REPOSITORY_MISMATCH",
        )
    payload_repository = payload.get("repository")
    if not isinstance(payload_repository, str) or not payload_repository.strip():
        raise ApprovalBindingError("Plan payload is missing a repository name.", code="APPROVAL_INTEGRITY")
    if repository_name is not None and payload_repository != repository_name:
        raise ApprovalBindingError(
            "Approval plan repository name does not match the execution repository.",
            code="APPROVAL_REPOSITORY_MISMATCH",
        )

    if repo is not None:
        if getattr(repo, "workspace_id", None) != workspace_id:
            raise ApprovalBindingError("Execution repository belongs to a different workspace.", code="APPROVAL_WORKSPACE_MISMATCH", status_code=403)
        if getattr(repo, "revoked", False):
            raise ApprovalBindingError("Repository grant was revoked after approval.", code="APPROVAL_REPOSITORY_REVOKED", status_code=403)
        if getattr(repo, "needs_index", False) and not plans.uses_project_snapshot(payload):
            raise ApprovalBindingError("Repository index changed after approval.", code="APPROVAL_REPOSITORY_STALE")
        if getattr(repo, "id", None) != plan_repository_id:
            raise ApprovalBindingError("Execution repository does not match the approved repository.", code="APPROVAL_REPOSITORY_MISMATCH")
        if not plans.matches_policy(plan, repo):
            raise ApprovalBindingError(
                "Plan no longer matches repository policy or indexed commit.",
                code="APPROVAL_STALE_COMMIT",
            )

    current_commit = commit_sha if commit_sha is not None else getattr(repo, "commit", None)
    if not isinstance(current_commit, str) or not current_commit:
        raise ApprovalBindingError("Approval plan requires a current repository commit.", code="APPROVAL_STALE_COMMIT")
    if payload.get("base_commit") != current_commit:
        raise ApprovalBindingError(
            "Approval plan was created for a stale repository commit.",
            code="APPROVAL_STALE_COMMIT",
        )

    payload_project = payload.get("project_id")
    if project_id:
        if not isinstance(payload_project, str) or payload_project != project_id:
            raise ApprovalBindingError(
                "Approval plan is not bound to the requested project.",
                code="APPROVAL_PROJECT_MISMATCH",
                status_code=403,
            )
    elif payload_project not in (None, ""):
        raise ApprovalBindingError(
            "Approval plan is bound to a different project context.",
            code="APPROVAL_PROJECT_MISMATCH",
            status_code=403,
        )

    payload_evidence = payload.get("evidence_revision")
    if evidence_revision:
        if not isinstance(payload_evidence, str) or payload_evidence != evidence_revision:
            raise ApprovalBindingError(
                "Repository evidence changed after plan approval.",
                code="APPROVAL_STALE_EVIDENCE",
            )
    elif payload_evidence not in (None, ""):
        raise ApprovalBindingError(
            "Approval plan evidence revision does not match current repository evidence.",
            code="APPROVAL_STALE_EVIDENCE",
        )

    if verified_principal is not None:
        from foundation.trusted_principal import require_verified_human_principal

        require_verified_human_principal(
            verified_principal,
            workspace_id=workspace_id,
            project_id=project_id if project_id is not None else payload_project,
            allowed_roles=allowed_roles,
            actor_id=approved_by,
            actor_role=actor_role,
        )

    return {
        "plan_id": plan.id,
        "plan_digest": digest,
        "workspace_id": workspace_id,
        "repository_id": plan_repository_id,
        "project_id": payload_project,
        "actor_id": approved_by,
        "approved_at": approved_at,
        "expires_at": expires_at,
        "commit_sha": current_commit,
        "evidence_revision": payload_evidence,
        "plan_type": payload.get("policy_version", plans.POLICY_VERSION),
    }


def validate_workflow_plan_approval(
    plan_record: Any,
    plan_document: dict[str, Any],
    workflow_row: Any,
    *,
    actor_id: Any,
    actor_role: Any,
    workspace_id: str | None = None,
    project_id: str | None = None,
    allowed_roles: tuple[str, ...] = APPROVAL_BOUND_ROLES,
    require_awaiting_approval: bool = True,
    verified_principal: Any = None,
) -> dict[str, Any]:
    """Bind a workflow approval decision to its plan, tenant, repository, and human actor."""
    if workflow_row is None or plan_record is None or not isinstance(plan_document, dict):
        raise ApprovalBindingError(
            "Workflow approval context is incomplete.", code="APPROVAL_INTEGRITY"
        )
    validate_approval_actor(actor_id, actor_role, allowed_roles=allowed_roles)

    row_workspace = getattr(workflow_row, "workspace_id", None)
    if not isinstance(row_workspace, str) or not row_workspace:
        raise ApprovalBindingError(
            "Workflow workspace context is missing.",
            code="APPROVAL_WORKSPACE_MISMATCH",
            status_code=403,
        )
    if workspace_id is not None and workspace_id != row_workspace:
        raise ApprovalBindingError(
            "Workflow belongs to a different workspace.",
            code="APPROVAL_WORKSPACE_MISMATCH",
            status_code=403,
        )
    if (
        getattr(plan_record, "workspace_id", None) != row_workspace
        or plan_document.get("workspace_id") != row_workspace
    ):
        raise ApprovalBindingError(
            "Execution plan belongs to a different workspace.",
            code="APPROVAL_WORKSPACE_MISMATCH",
            status_code=403,
        )

    row_status = getattr(workflow_row, "status", None)
    if require_awaiting_approval and row_status != "AWAITING_APPROVAL":
        raise ApprovalBindingError(
            f"Workflow is not awaiting approval (status={row_status}).",
            code="APPROVAL_STATUS_INVALID",
            status_code=409,
        )
    if (
        getattr(plan_record, "status", None) != "FINALIZED"
        or plan_document.get("status") != "FINALIZED"
    ):
        raise ApprovalBindingError(
            "Persisted execution plan is not finalized.",
            code="APPROVAL_STATUS_INVALID",
            status_code=409,
        )

    row_project = getattr(workflow_row, "project_id", None)
    if not isinstance(row_project, str) or not row_project:
        raise ApprovalBindingError(
            "Workflow project context is missing.",
            code="APPROVAL_PROJECT_MISMATCH",
            status_code=403,
        )
    if project_id is not None and project_id != row_project:
        raise ApprovalBindingError(
            "Workflow belongs to a different project.",
            code="APPROVAL_PROJECT_MISMATCH",
            status_code=403,
        )
    if (
        getattr(plan_record, "project_id", None) != row_project
        or plan_document.get("project_id") != row_project
    ):
        raise ApprovalBindingError(
            "Execution plan belongs to a different project.",
            code="APPROVAL_PROJECT_MISMATCH",
            status_code=403,
        )

    row_id = getattr(workflow_row, "id", None)
    if (
        not isinstance(row_id, str)
        or not row_id
        or getattr(plan_record, "workflow_id", None) != row_id
        or plan_document.get("workflow_id") != row_id
    ):
        raise ApprovalBindingError(
            "Execution plan belongs to a different workflow.",
            code="APPROVAL_INTEGRITY",
            status_code=409,
        )

    row_repo_record_id = getattr(workflow_row, "repository_record_id", None)
    row_github_repo_id = getattr(workflow_row, "github_repository_id", None)
    if (
        not isinstance(row_repo_record_id, str)
        or not row_repo_record_id
        or not isinstance(row_github_repo_id, int)
        or isinstance(row_github_repo_id, bool)
        or row_github_repo_id <= 0
    ):
        raise ApprovalBindingError(
            "Workflow repository identity context is missing.",
            code="APPROVAL_REPOSITORY_MISMATCH",
            status_code=403,
        )
    if getattr(plan_record, "repository_record_id", None) != row_repo_record_id:
        raise ApprovalBindingError(
            "Execution plan belongs to a different repository record.",
            code="APPROVAL_REPOSITORY_MISMATCH",
            status_code=403,
        )
    if getattr(plan_record, "github_repository_id", None) != row_github_repo_id:
        raise ApprovalBindingError(
            "Execution plan belongs to a different provider repository identity.",
            code="APPROVAL_REPOSITORY_MISMATCH",
            status_code=403,
        )
    repo_doc = plan_document.get("repository")
    if not isinstance(repo_doc, dict):
        raise ApprovalBindingError(
            "Persisted execution plan is missing repository identity.",
            code="APPROVAL_REPOSITORY_MISMATCH",
            status_code=409,
        )
    if (
        repo_doc.get("repository_record_id") != row_repo_record_id
        or repo_doc.get("github_repository_id") != row_github_repo_id
        or repo_doc.get("installation_id") != getattr(workflow_row, "installation_id", None)
        or repo_doc.get("full_name") != getattr(workflow_row, "repository_full_name", None)
    ):
        raise ApprovalBindingError(
            "Execution plan repository identity does not match the workflow.",
            code="APPROVAL_REPOSITORY_MISMATCH",
            status_code=409,
        )

    row_created_by = getattr(workflow_row, "created_by", None)
    row_created_by_role = getattr(workflow_row, "created_by_role", None)
    if (
        getattr(plan_record, "created_by", None) != row_created_by
        or plan_document.get("created_by") != row_created_by
    ):
        raise ApprovalBindingError(
            "Execution plan creator does not match the workflow actor context.",
            code="APPROVAL_ACTOR_FORBIDDEN",
            status_code=403,
        )
    if (
        getattr(plan_record, "created_by_role", None) != row_created_by_role
        or plan_document.get("created_by_role") != row_created_by_role
    ):
        raise ApprovalBindingError(
            "Execution plan creator role does not match the workflow actor context.",
            code="APPROVAL_ACTOR_FORBIDDEN",
            status_code=403,
        )

    base_commit = plan_document.get("base_commit")
    if (
        not isinstance(base_commit, str)
        or not base_commit
        or getattr(plan_record, "base_commit", None) != base_commit
    ):
        raise ApprovalBindingError(
            "Approval plan requires a bound current commit.",
            code="APPROVAL_STALE_COMMIT",
            status_code=409,
        )

    if verified_principal is not None:
        from foundation.trusted_principal import require_verified_human_principal

        require_verified_human_principal(
            verified_principal,
            workspace_id=row_workspace,
            project_id=row_project,
            allowed_roles=allowed_roles,
            actor_id=actor_id,
            actor_role=actor_role,
        )

    return {
        "workflow_id": row_id,
        "workspace_id": row_workspace,
        "project_id": row_project,
        "repository_record_id": row_repo_record_id,
        "github_repository_id": row_github_repo_id,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "plan_id": getattr(plan_record, "id", None),
        "plan_revision": getattr(plan_record, "revision", None),
        "plan_digest": getattr(plan_record, "content_digest", None),
        "base_commit": base_commit,
    }
