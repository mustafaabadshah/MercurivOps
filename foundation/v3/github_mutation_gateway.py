"""Canonical server-side GitHub mutation authorization gateway (WP-9).

Every reachable GitHub branch, commit, pull-request and workflow mutation must
pass the same server-side enforcement sequence:

1. sealed server-verified human principal;
2. approver identity/role bound to that principal;
3. authoritative approval status, expiry, revocation and digest integrity;
4. workspace/project/repository/installation/grant/operation scope;
5. policy, kill-switch and autonomy restrictions;
6. atomic one-time operation lease consumption before provider execution.

Engine methods refuse to execute without a gateway-issued lease.  The engine
never treats ``approval.actor_role='owner'`` as proof of human authority.
"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Sequence

from foundation import policy
from foundation.approval_binding import ApprovalBindingError, validate_approval_actor
from foundation.trusted_principal import (
    PrincipalTrustError,
    VerifiedHumanPrincipal,
    require_verified_human_principal,
)

GITHUB_APPROVAL_ROLES = ("owner", "admin")
GATEWAY_OPERATION_TYPES = frozenset(
    {
        "github.branch.create",
        "github.commit.create",
        "github.pull.create",
        "github.actions.workflow.dispatch",
        "github.actions.workflow.rerun",
        "github.actions.workflow.cancel",
        "github.legacy.branch_pr",
    }
)
BRANCH_PR_REQUIRED_OPERATIONS = (
    "github.branch.create",
    "github.commit.create",
    "github.pull.create",
)
REVOKED_APPROVAL_STATUSES = frozenset({"REVOKED", "DENIED", "CANCELLED", "CANCELED", "EXPIRED"})

_LEASE_SEAL = object()
_LEASE_LOCK = threading.RLock()
_ACTIVE_LEASES: dict[str, dict[str, Any]] = {}

_CONSUMPTION_LOCK = threading.RLock()
_EXECUTION_CONSUMPTIONS: dict[str, dict[str, Any]] = {}
_REVOKED_APPROVAL_IDS: set[str] = set()
_REVOKED_APPROVAL_DIGESTS: set[str] = set()

_LEGACY_GRANT_SEAL = object()
_LEGACY_CONSUMED: set[str] = set()
_LEGACY_GRANT: ContextVar[Any] = ContextVar("mercurivops_legacy_github_mutation_grant", default=None)


def canonical_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_sha256_hex(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdefABCDEF" for ch in value)
    )


def build_proposal_digest_payload(proposal: Any) -> dict[str, Any]:
    files = getattr(proposal, "files", None)
    if not isinstance(files, list) or not files:
        raise PermissionError("Proposal digest cannot be verified: proposal files are missing.")
    files_payload: list[dict[str, Any]] = []
    for item in files:
        if isinstance(item, dict):
            path = item.get("path")
            base = item.get("expected_base_sha256")
            proposed = item.get("proposed_sha256")
        else:
            path = getattr(item, "path", None)
            base = getattr(item, "expected_base_sha256", None)
            proposed = getattr(item, "proposed_sha256", None)
        files_payload.append({"path": path, "base": base, "proposed": proposed})
    return {
        "workspace_id": getattr(proposal, "workspace_id", None),
        "project_id": getattr(proposal, "project_id", None),
        "repository_id": getattr(proposal, "repository_id", None),
        "installation_id": getattr(proposal, "installation_id", None),
        "grant_revision": getattr(proposal, "grant_revision", None),
        "base_branch": getattr(proposal, "base_branch", None),
        "base_commit": getattr(proposal, "base_commit", None),
        "target_branch": getattr(proposal, "target_branch", None),
        "files": files_payload,
    }


def compute_proposal_digest(proposal: Any) -> str:
    return canonical_digest(build_proposal_digest_payload(proposal))


def verify_proposal_integrity(proposal: Any) -> dict[str, Any]:
    """Recompute the exact proposal digest and verify file contents were not altered."""

    if proposal is None:
        raise PermissionError("GitHub change proposal is required.")
    for name in ("proposal_id", "workspace_id", "project_id", "base_branch", "base_commit", "target_branch", "proposal_digest"):
        value = getattr(proposal, name, None)
        if not isinstance(value, str) or not value.strip():
            raise PermissionError(f"Proposal digest cannot be verified: missing {name}.")
    for name in ("repository_id", "installation_id", "grant_revision"):
        value = getattr(proposal, name, None)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise PermissionError(f"Proposal digest cannot be verified: invalid {name}.")
    expires_at = getattr(proposal, "expires_at", None)
    if not isinstance(expires_at, int) or isinstance(expires_at, bool):
        raise PermissionError("Proposal expiry is missing or malformed.")
    files = getattr(proposal, "files", None)
    if not isinstance(files, list) or not files:
        raise PermissionError("Proposal digest cannot be verified: proposal files are missing.")
    from foundation import github as github_module
    from foundation.v3.github_engineering import validate_safe_repo_path

    for item in files:
        path = item.get("path") if isinstance(item, dict) else getattr(item, "path", None)
        content = item.get("content") if isinstance(item, dict) else getattr(item, "content", None)
        proposed = item.get("proposed_sha256") if isinstance(item, dict) else getattr(item, "proposed_sha256", None)
        expected_base = (
            item.get("expected_base_sha256")
            if isinstance(item, dict)
            else getattr(item, "expected_base_sha256", None)
        )
        if not isinstance(path, str) or not isinstance(content, str) or not isinstance(proposed, str):
            raise PermissionError("Proposal digest cannot be verified: malformed file change.")
        safe_path = validate_safe_repo_path(path)
        if safe_path != path:
            raise PermissionError("Proposal digest mismatch: unsafe or non-canonical repository path.")
        if proposed.lower() != _sha256_text(content).lower():
            raise PermissionError("Proposal file content does not match its approved digest.")
        if not github_module.safe_text(content):
            raise PermissionError("Proposal file content rejected by credential filter.")
        if expected_base is not None and not _is_sha256_hex(expected_base):
            raise PermissionError("Proposal base file digest is malformed.")
    recomputed = compute_proposal_digest(proposal)
    if recomputed != getattr(proposal, "proposal_digest", None):
        raise PermissionError("Proposal digest mismatch: proposal was altered after approval.")
    return {"proposal_digest": recomputed}


def build_approval_digest_payload(
    *,
    approval_id: Any,
    workspace_id: Any,
    project_id: Any,
    repository_id: Any,
    installation_id: Any,
    grant_revision: Any,
    actor_id: Any,
    actor_role: Any,
    base_commit: Any,
    target_branch: Any,
    proposal_id: Any,
    proposal_digest: Any,
    approved_operations: Any,
    expires_at: Any,
    status: str = "APPROVED",
    revoked: bool = False,
) -> dict[str, Any]:
    if not isinstance(approved_operations, (list, tuple, set, frozenset)):
        raise PermissionError("Approval operations are malformed.")
    operations = [str(op) for op in approved_operations if isinstance(op, str)]
    if len(operations) != len(list(approved_operations)):
        raise PermissionError("Approval operations are malformed.")
    return {
        "approval_id": approval_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "repository_id": repository_id,
        "installation_id": installation_id,
        "grant_revision": grant_revision,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "base_commit": base_commit,
        "target_branch": target_branch,
        "proposal_id": proposal_id,
        "proposal_digest": proposal_digest,
        "approved_operations": sorted(set(operations)),
        "expires_at": expires_at,
        "status": status,
        "revoked": bool(revoked),
    }


def approval_envelope_digest(approval: Any) -> str:
    return canonical_digest(
        build_approval_digest_payload(
            approval_id=getattr(approval, "approval_id", None),
            workspace_id=getattr(approval, "workspace_id", None),
            project_id=getattr(approval, "project_id", None),
            repository_id=getattr(approval, "repository_id", None),
            installation_id=getattr(approval, "installation_id", None),
            grant_revision=getattr(approval, "grant_revision", None),
            actor_id=getattr(approval, "actor_id", None),
            actor_role=getattr(approval, "actor_role", None),
            base_commit=getattr(approval, "base_commit", None),
            target_branch=getattr(approval, "target_branch", None),
            proposal_id=getattr(approval, "proposal_id", None),
            proposal_digest=getattr(approval, "proposal_digest", None),
            approved_operations=getattr(approval, "approved_operations", None),
            expires_at=getattr(approval, "expires_at", None),
            status=str(getattr(approval, "status", "APPROVED") or "").upper(),
            revoked=bool(getattr(approval, "revoked", False)),
        )
    )


def revoke_github_approval(approval_or_id: Any) -> None:
    """Server-side revocation registry for approvals in addition to persisted status checks."""

    approval_id = (
        getattr(approval_or_id, "approval_id", None)
        if not isinstance(approval_or_id, str)
        else approval_or_id
    )
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise PermissionError("Approval identifier is required for revocation.")
    with _CONSUMPTION_LOCK:
        _REVOKED_APPROVAL_IDS.add(approval_id)
        digest = getattr(approval_or_id, "approval_digest", None) if not isinstance(approval_or_id, str) else None
        if isinstance(digest, str) and digest:
            _REVOKED_APPROVAL_DIGESTS.add(digest)


def is_github_approval_revoked(approval: Any) -> bool:
    approval_id = getattr(approval, "approval_id", None) if not isinstance(approval, str) else approval
    digest = getattr(approval, "approval_digest", None) if not isinstance(approval, str) else None
    with _CONSUMPTION_LOCK:
        if isinstance(approval_id, str) and approval_id in _REVOKED_APPROVAL_IDS:
            return True
        if isinstance(digest, str) and digest in _REVOKED_APPROVAL_DIGESTS:
            return True
    return False


def reset_github_mutation_gateway_state_for_tests() -> None:
    """Clear in-memory leases/consumptions/revocations for isolated deterministic tests."""

    with _LEASE_LOCK:
        _ACTIVE_LEASES.clear()
    with _CONSUMPTION_LOCK:
        _EXECUTION_CONSUMPTIONS.clear()
        _REVOKED_APPROVAL_IDS.clear()
        _REVOKED_APPROVAL_DIGESTS.clear()
        _LEGACY_CONSUMED.clear()


def _validate_actor_strings(approval: Any) -> None:
    try:
        validate_approval_actor(
            getattr(approval, "actor_id", None),
            getattr(approval, "actor_role", None),
            allowed_roles=GITHUB_APPROVAL_ROLES,
            human_required_message="Model or agent identity cannot approve external GitHub mutations.",
            role_required_message="Only workspace owner/admin may approve external GitHub mutations.",
        )
    except ApprovalBindingError as exc:
        raise PermissionError(exc.message) from None


def verify_github_approval(
    proposal: Any,
    approval: Any,
    *,
    principal: VerifiedHumanPrincipal,
    required_operations: Sequence[str] | None = None,
    operation_type: str | None = None,
    workspace_id: str | None = None,
    project_id: str | None = None,
    repository_id: int | None = None,
    installation_id: int | None = None,
    approval_status: str | None = None,
    allowed_statuses: Sequence[str] = ("APPROVED",),
    approval_revoked: bool = False,
    kill_switch_state: str = "normal",
    max_autonomy: str = "L2",
    repo_revoked: bool = False,
    now: int | None = None,
    verify_proposal_digest: bool = True,
    enforce_policy: bool = True,
) -> dict[str, Any]:
    """Enforce the canonical approval sequence and return verified binding metadata."""

    if proposal is None:
        raise PermissionError("GitHub change proposal is required.")
    if approval is None:
        raise PermissionError("Explicit owner/admin approval is required before any GitHub mutation.")
    _validate_actor_strings(approval)
    try:
        require_verified_human_principal(
            principal,
            workspace_id=getattr(proposal, "workspace_id", None),
            project_id=getattr(proposal, "project_id", None),
            allowed_roles=GITHUB_APPROVAL_ROLES,
            actor_id=getattr(approval, "actor_id", None),
            actor_role=getattr(approval, "actor_role", None),
        )
    except (PrincipalTrustError, ApprovalBindingError) as exc:
        raise PermissionError(getattr(exc, "message", str(exc))) from None

    proposal_workspace = getattr(proposal, "workspace_id", None)
    proposal_project = getattr(proposal, "project_id", None)
    proposal_repo_id = getattr(proposal, "repository_id", None)
    proposal_installation_id = getattr(proposal, "installation_id", None)
    proposal_grant_rev = getattr(proposal, "grant_revision", None)
    if workspace_id is not None and proposal_workspace != workspace_id:
        raise PermissionError("Approval scope mismatch with workspace.")
    if project_id is not None and proposal_project != project_id:
        raise PermissionError("Approval scope mismatch with project.")
    if repository_id is not None and proposal_repo_id != repository_id:
        raise PermissionError("Approval scope mismatch with repository.")
    if installation_id is not None and proposal_installation_id != installation_id:
        raise PermissionError("Approval scope mismatch with installation.")
    if (
        getattr(approval, "workspace_id", None) != proposal_workspace
        or getattr(approval, "project_id", None) != proposal_project
        or getattr(approval, "repository_id", None) != proposal_repo_id
        or getattr(approval, "installation_id", None) != proposal_installation_id
        or getattr(approval, "grant_revision", None) != proposal_grant_rev
        or getattr(approval, "proposal_id", None) != getattr(proposal, "proposal_id", None)
        or getattr(approval, "proposal_digest", None) != getattr(proposal, "proposal_digest", None)
        or getattr(approval, "base_commit", None) != getattr(proposal, "base_commit", None)
        or getattr(approval, "target_branch", None) != getattr(proposal, "target_branch", None)
    ):
        raise PermissionError("Approval scope or proposal digest mismatch.")

    approved_ops_raw = getattr(approval, "approved_operations", None)
    if not isinstance(approved_ops_raw, (list, tuple)) or any(not isinstance(op, str) for op in approved_ops_raw):
        raise PermissionError("Approval operations are malformed.")
    approved_ops = set(approved_ops_raw)
    if required_operations is None:
        required = [operation_type] if operation_type else []
    else:
        required = [op for op in required_operations if op]
    missing_ops = [op for op in required if op not in approved_ops]
    if missing_ops:
        if len(required) == 1:
            raise PermissionError(f"Approval does not authorize '{required[0]}'.")
        raise PermissionError(
            f"Approval must authorize all required GitHub operations before any mutation: missing {missing_ops}."
        )

    status = str(getattr(approval, "status", "APPROVED") or "").upper()
    if (
        approval_revoked
        or bool(getattr(approval, "revoked", False))
        or getattr(approval, "revoked_at", None) is not None
        or status in REVOKED_APPROVAL_STATUSES
        or is_github_approval_revoked(approval)
    ):
        raise PermissionError("Approval has been revoked.")
    if status not in {"APPROVED", "ACTIVE"}:
        raise PermissionError(f"Approval is not approved (status={status}).")
    if approval_status is not None:
        row_status = str(approval_status).upper()
        if row_status in REVOKED_APPROVAL_STATUSES:
            raise PermissionError("Approval has been revoked.")
        allowed_set = {str(item).upper() for item in allowed_statuses}
        if row_status not in allowed_set:
            raise PermissionError(f"Approval is not executable in status '{approval_status}'.")

    cur = now if now is not None else int(time.time())
    try:
        approval_expires = int(getattr(approval, "expires_at"))
        proposal_expires = int(getattr(proposal, "expires_at"))
    except (TypeError, ValueError):
        raise PermissionError("Approval or proposal expiry is malformed.") from None
    if cur >= approval_expires or cur >= proposal_expires:
        raise PermissionError("Approval or proposal has expired.")
    if repo_revoked:
        raise PermissionError("Repository grant is revoked.")

    if verify_proposal_digest:
        verify_proposal_integrity(proposal)
    try:
        recomputed_approval_digest = approval_envelope_digest(approval)
    except PermissionError:
        raise
    except Exception:  # noqa: BLE001 - any malformed approval fails closed
        raise PermissionError("Approval digest cannot be verified.") from None
    if not isinstance(getattr(approval, "approval_digest", None), str) or recomputed_approval_digest != getattr(
        approval, "approval_digest"
    ):
        raise PermissionError("Approval digest mismatch or approval was altered after issuance.")
    for name in ("approval_id", "base_commit", "target_branch", "proposal_id", "proposal_digest"):
        value = getattr(approval, name, None)
        if not isinstance(value, str) or not value.strip():
            raise PermissionError(f"Approval digest cannot be verified: missing {name}.")

    verified_role = principal.role
    if verified_role != getattr(approval, "actor_role", None):
        raise PermissionError("Approval role does not match verified human principal role.")
    if principal.user_id != getattr(approval, "actor_id", None):
        raise PermissionError("Approval actor does not match verified human principal.")
    if enforce_policy:
        decision = policy.evaluate(
            action="github.branch_pr",
            actor_role=verified_role,
            plan_approved=True,
            digest_matches=True,
            approval_expired=False,
            repo_revoked=repo_revoked,
            kill_switch_state=kill_switch_state,
            max_autonomy=max_autonomy,
        )
        if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
            raise PermissionError(decision.reason)

    return {
        "approval_id": getattr(approval, "approval_id"),
        "approval_digest": recomputed_approval_digest,
        "proposal_digest": getattr(proposal, "proposal_digest"),
        "actor_id": principal.user_id,
        "actor_role": verified_role,
        "workspace_id": proposal_workspace,
        "project_id": proposal_project,
        "repository_id": proposal_repo_id,
        "installation_id": proposal_installation_id,
        "grant_revision": proposal_grant_rev,
        "operations": sorted(approved_ops),
    }


class GitHubMutationAuthorization:
    """Opaque, sealed, single-use gateway lease for one GitHub engine mutation."""

    __slots__ = (
        "lease_id",
        "engine_id",
        "operation_type",
        "approval_id",
        "approval_digest",
        "proposal_digest",
        "actor_id",
        "actor_role",
        "workspace_id",
        "project_id",
        "repository_id",
        "installation_id",
        "expires_at",
        "_seal",
    )

    def __init__(self, *args: Any, **kwargs: Any):
        raise PermissionError("GitHub mutation authorization leases must be issued by the canonical gateway.")

    def __repr__(self) -> str:  # pragma: no cover - defensive minimal repr
        return f"GitHubMutationAuthorization(lease_id={getattr(self, 'lease_id', None)!r})"


def _is_valid_lease(lease: Any) -> bool:
    return type(lease) is GitHubMutationAuthorization and getattr(lease, "_seal", None) is _LEASE_SEAL


def issue_github_mutation_authorization(
    engine: Any,
    *,
    principal: VerifiedHumanPrincipal,
    proposal: Any,
    approval: Any,
    operation_type: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "L2",
    repo_revoked: bool = False,
    approval_status: str | None = None,
    allowed_statuses: Sequence[str] = ("APPROVED",),
    approval_revoked: bool = False,
    now: int | None = None,
    ttl_seconds: int = 60,
) -> GitHubMutationAuthorization:
    """Validate the exact approved mutation and mint a single-use engine lease."""

    if operation_type not in GATEWAY_OPERATION_TYPES:
        raise PermissionError(f"Unsupported GitHub gateway operation '{operation_type}'.")
    if ttl_seconds <= 0 or ttl_seconds > 300:
        raise ValueError("GitHub mutation lease TTL must be between 1 and 300 seconds.")
    cur = now if now is not None else int(time.time())
    verified = verify_github_approval(
        proposal,
        approval,
        principal=principal,
        required_operations=[operation_type],
        approval_status=approval_status,
        allowed_statuses=allowed_statuses,
        approval_revoked=approval_revoked,
        kill_switch_state=kill_switch_state,
        max_autonomy=max_autonomy,
        repo_revoked=repo_revoked,
        now=cur,
    )
    lease = object.__new__(GitHubMutationAuthorization)
    lease_id = f"ghm_{secrets.token_hex(12)}"
    object.__setattr__(lease, "lease_id", lease_id)
    object.__setattr__(lease, "engine_id", id(engine))
    object.__setattr__(lease, "operation_type", operation_type)
    object.__setattr__(lease, "approval_id", verified["approval_id"])
    object.__setattr__(lease, "approval_digest", verified["approval_digest"])
    object.__setattr__(lease, "proposal_digest", verified["proposal_digest"])
    object.__setattr__(lease, "actor_id", verified["actor_id"])
    object.__setattr__(lease, "actor_role", verified["actor_role"])
    object.__setattr__(lease, "workspace_id", verified["workspace_id"])
    object.__setattr__(lease, "project_id", verified["project_id"])
    object.__setattr__(lease, "repository_id", verified["repository_id"])
    object.__setattr__(lease, "installation_id", verified["installation_id"])
    object.__setattr__(lease, "expires_at", cur + int(ttl_seconds))
    object.__setattr__(lease, "_seal", _LEASE_SEAL)
    with _LEASE_LOCK:
        _ACTIVE_LEASES[lease_id] = {
            "engine_id": id(engine),
            "operation_type": operation_type,
            "approval_id": verified["approval_id"],
            "approval_digest": verified["approval_digest"],
            "proposal_digest": verified["proposal_digest"],
            "actor_id": verified["actor_id"],
            "actor_role": verified["actor_role"],
            "workspace_id": verified["workspace_id"],
            "project_id": verified["project_id"],
            "repository_id": verified["repository_id"],
            "installation_id": verified["installation_id"],
            "expires_at": cur + int(ttl_seconds),
        }
    return lease


def consume_github_mutation_authorization(
    engine: Any,
    lease: Any,
    *,
    operation_type: str,
    proposal: Any,
    approval: Any,
    now: int | None = None,
) -> dict[str, Any]:
    """Atomically consume a gateway lease and recheck binding before engine execution."""

    if approval is None or proposal is None:
        raise PermissionError("Explicit owner/admin approval is required before any GitHub mutation.")
    _validate_actor_strings(approval)
    if not _is_valid_lease(lease):
        raise PermissionError(
            "Canonical GitHub mutation gateway authorization is required before any GitHub mutation."
        )
    cur = now if now is not None else int(time.time())
    with _LEASE_LOCK:
        record = _ACTIVE_LEASES.pop(getattr(lease, "lease_id", ""), None)
    if record is None:
        raise PermissionError("GitHub mutation authorization lease is invalid or already consumed.")
    if record["engine_id"] != id(engine):
        raise PermissionError("GitHub mutation authorization lease is bound to a different engine.")
    if record["operation_type"] != operation_type:
        raise PermissionError("GitHub mutation authorization lease is for a different operation.")
    if cur >= int(record["expires_at"]):
        raise PermissionError("GitHub mutation authorization lease has expired.")
    try:
        recomputed_proposal = compute_proposal_digest(proposal)
        recomputed_approval = approval_envelope_digest(approval)
    except PermissionError:
        raise
    except Exception:  # noqa: BLE001
        raise PermissionError("GitHub mutation authorization binding cannot be verified.") from None
    if (
        recomputed_proposal != record["proposal_digest"]
        or getattr(proposal, "proposal_digest", None) != record["proposal_digest"]
        or recomputed_approval != record["approval_digest"]
        or getattr(approval, "approval_digest", None) != record["approval_digest"]
        or getattr(approval, "approval_id", None) != record["approval_id"]
    ):
        raise PermissionError("GitHub mutation authorization scope or digest mismatch.")
    if (
        getattr(proposal, "workspace_id", None) != record["workspace_id"]
        or getattr(proposal, "project_id", None) != record["project_id"]
        or getattr(proposal, "repository_id", None) != record["repository_id"]
        or getattr(proposal, "installation_id", None) != record["installation_id"]
        or getattr(approval, "workspace_id", None) != record["workspace_id"]
        or getattr(approval, "project_id", None) != record["project_id"]
        or getattr(approval, "repository_id", None) != record["repository_id"]
        or getattr(approval, "installation_id", None) != record["installation_id"]
    ):
        raise PermissionError("GitHub mutation authorization scope mismatch.")
    if (
        getattr(approval, "actor_id", None) != record["actor_id"]
        or getattr(approval, "actor_role", None) != record["actor_role"]
    ):
        raise PermissionError("GitHub mutation authorization actor mismatch.")
    status = str(getattr(approval, "status", "APPROVED") or "").upper()
    if (
        bool(getattr(approval, "revoked", False))
        or getattr(approval, "revoked_at", None) is not None
        or status in REVOKED_APPROVAL_STATUSES
        or is_github_approval_revoked(approval)
    ):
        raise PermissionError("Approval has been revoked.")
    if status not in {"APPROVED", "ACTIVE"}:
        raise PermissionError(f"Approval is not approved (status={status}).")
    try:
        if cur >= int(getattr(approval, "expires_at")) or cur >= int(getattr(proposal, "expires_at")):
            raise PermissionError("Approval or proposal has expired.")
    except (TypeError, ValueError):
        raise PermissionError("Approval or proposal expiry is malformed.") from None
    return record


def begin_github_approval_execution(
    approval: Any,
    *,
    operation_prefix: str,
    params_digest: str,
) -> tuple[str, dict[str, Any] | None]:
    """Atomically claim one approval execution attempt; return cached exact replay if any."""

    approval_id = getattr(approval, "approval_id", None)
    approval_digest = getattr(approval, "approval_digest", None)
    if not isinstance(approval_id, str) or not approval_id:
        raise PermissionError("Approval identifier is required.")
    if not isinstance(operation_prefix, str) or not operation_prefix:
        raise PermissionError("Operation prefix is required.")
    key = f"{approval_id}:{approval_digest}"
    with _CONSUMPTION_LOCK:
        existing = _EXECUTION_CONSUMPTIONS.get(key)
        if existing is None:
            _EXECUTION_CONSUMPTIONS[key] = {
                "operation_prefix": operation_prefix,
                "params_digest": params_digest,
                "state": "EXECUTING",
                "result": None,
            }
            return "claimed", None
        if existing["operation_prefix"] != operation_prefix:
            raise PermissionError("Approval has already been consumed for a different GitHub operation.")
        if existing["params_digest"] != params_digest:
            raise PermissionError("Approval has already been consumed with different mutation parameters.")
        if existing["state"] == "SUCCEEDED" and isinstance(existing.get("result"), dict):
            return "cached", copy.deepcopy(existing["result"])
        raise PermissionError("Approval execution is already in progress or has already been consumed.")


def complete_github_approval_execution(
    approval: Any,
    *,
    operation_prefix: str,
    state: str,
    result: dict[str, Any] | None = None,
) -> None:
    key = f"{getattr(approval, 'approval_id', None)}:{getattr(approval, 'approval_digest', None)}"
    with _CONSUMPTION_LOCK:
        existing = _EXECUTION_CONSUMPTIONS.get(key)
        if existing is None or existing.get("operation_prefix") != operation_prefix:
            return
        existing["state"] = state
        existing["result"] = result


class LegacyGitHubBranchPRGrant:
    """Sealed single-use grant allowing only the exact legacy branch+PR mutation."""

    __slots__ = (
        "grant_id",
        "workspace_id",
        "project_id",
        "plan_id",
        "plan_digest",
        "installation_id",
        "repo_id",
        "base_commit",
        "branch_name",
        "files",
        "title",
        "body",
        "actor_id",
        "actor_role",
        "_seal",
    )

    def __init__(self, *args: Any, **kwargs: Any):
        raise PermissionError("Legacy GitHub mutations require canonical gateway authorization.")

    def validate_and_consume(
        self,
        *,
        installation_id: Any,
        repo_id: Any,
        base_commit: Any,
        branch_name: Any,
        files: Any,
        title: Any,
        body: Any,
    ) -> None:
        if (
            installation_id != self.installation_id
            or repo_id != self.repo_id
            or base_commit != self.base_commit
            or branch_name != self.branch_name
            or not isinstance(files, dict)
            or files != self.files
            or title != self.title
            or body != self.body
        ):
            raise PermissionError("GitHub branch/PR mutation does not match the gateway-authorized request.")
        with _CONSUMPTION_LOCK:
            if self.grant_id in _LEGACY_CONSUMED:
                raise PermissionError("Legacy GitHub mutation authorization has already been consumed.")
            _LEGACY_CONSUMED.add(self.grant_id)


def require_legacy_github_mutation_grant() -> LegacyGitHubBranchPRGrant:
    grant = _LEGACY_GRANT.get()
    if type(grant) is not LegacyGitHubBranchPRGrant or getattr(grant, "_seal", None) is not _LEGACY_GRANT_SEAL:
        raise PermissionError(
            "Canonical GitHub mutation gateway authorization is required before creating branches or pull requests."
        )
    return grant


@contextmanager
def legacy_github_branch_pr_authorization(
    *,
    principal: VerifiedHumanPrincipal,
    workspace_id: str,
    project_id: str | None,
    plan_id: str,
    plan_digest: str,
    installation_id: int,
    repo_id: int,
    base_commit: str,
    branch_name: str,
    files: dict[str, str],
    title: str,
    body: str,
):
    """Authorize exactly one legacy ``github.create_branch_and_pr`` call."""

    require_verified_human_principal(
        principal,
        workspace_id=workspace_id,
        project_id=project_id,
        allowed_roles=GITHUB_APPROVAL_ROLES,
    )
    from foundation import github as github_module
    from foundation.v3.github_engineering import validate_safe_repo_path

    if not isinstance(files, dict) or not files:
        raise PermissionError("Legacy GitHub mutation requires at least one proposed file.")
    checked_files: dict[str, str] = {}
    for path, content in files.items():
        if not isinstance(path, str) or not isinstance(content, str):
            raise PermissionError("Legacy GitHub mutation files are malformed.")
        safe_path = validate_safe_repo_path(path)
        if safe_path != path:
            raise PermissionError("Legacy GitHub mutation path is unsafe.")
        if not github_module.safe_text(content):
            raise PermissionError("Legacy GitHub mutation content rejected by credential filter.")
        checked_files[path] = content
    for label, value in (("plan_id", plan_id), ("plan_digest", plan_digest), ("base_commit", base_commit), ("branch_name", branch_name), ("title", title)):
        if not isinstance(value, str) or not value.strip():
            raise PermissionError(f"Legacy GitHub mutation {label} is missing.")
    if not github_module.safe_text(branch_name) or not github_module.safe_text(title) or (body and not github_module.safe_text(body)):
        raise PermissionError("Legacy GitHub mutation metadata rejected by credential filter.")
    if not isinstance(installation_id, int) or installation_id <= 0 or not isinstance(repo_id, int) or repo_id <= 0:
        raise PermissionError("Legacy GitHub mutation repository scope is invalid.")
    grant = object.__new__(LegacyGitHubBranchPRGrant)
    grant_id = f"legacy_{secrets.token_hex(12)}"
    object.__setattr__(grant, "grant_id", grant_id)
    object.__setattr__(grant, "workspace_id", workspace_id)
    object.__setattr__(grant, "project_id", project_id)
    object.__setattr__(grant, "plan_id", plan_id)
    object.__setattr__(grant, "plan_digest", plan_digest)
    object.__setattr__(grant, "installation_id", installation_id)
    object.__setattr__(grant, "repo_id", repo_id)
    object.__setattr__(grant, "base_commit", base_commit)
    object.__setattr__(grant, "branch_name", branch_name)
    object.__setattr__(grant, "files", dict(checked_files))
    object.__setattr__(grant, "title", title)
    object.__setattr__(grant, "body", body)
    object.__setattr__(grant, "actor_id", principal.user_id)
    object.__setattr__(grant, "actor_role", principal.role)
    object.__setattr__(grant, "_seal", _LEGACY_GRANT_SEAL)
    token = _LEGACY_GRANT.set(grant)
    try:
        yield grant
    finally:
        _LEGACY_GRANT.reset(token)
        with _CONSUMPTION_LOCK:
            _LEGACY_CONSUMED.discard(grant_id)
