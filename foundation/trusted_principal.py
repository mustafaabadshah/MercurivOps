"""Trusted principal classification and server-verified human approval context.

Principal kinds are explicit and are never inferred from arbitrary actor strings or
model-supplied fields.  A :class:`VerifiedHumanPrincipal` is a sealed capability
minted only after the server rechecks the authenticated credential, current
workspace/organization membership, role and project scope.  It cannot be
constructed directly by callers, model output or request payloads.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from foundation.approval_binding import APPROVAL_BOUND_ROLES, ApprovalBindingError
from foundation.authorization import READ, Principal, authorize, current_membership
from foundation.identity import credential_current

PRINCIPAL_CLASSIFICATIONS = frozenset(
    {
        "human",
        "service",
        "agent",
        "model",
        "tool",
        "worker",
        "scheduled_job",
        "device",
        "unknown",
        "untrusted",
    }
)
HUMAN_PRINCIPAL_KIND = "human"
NON_HUMAN_PRINCIPAL_KINDS = frozenset(
    PRINCIPAL_CLASSIFICATIONS - {HUMAN_PRINCIPAL_KIND, "unknown", "untrusted"}
)
VERIFIED_HUMAN_ROLES = tuple(APPROVAL_BOUND_ROLES)

_VERIFIED_HUMAN_SEAL = object()


class PrincipalTrustError(ApprovalBindingError):
    """Raised when principal context is missing, forged, non-human or unverified."""

    def __init__(
        self,
        message: str = "An authenticated human principal is required.",
        *,
        code: str = "APPROVAL_ACTOR_FORBIDDEN",
        status_code: int = 403,
        reason: str | None = None,
    ):
        super().__init__(message, code=code, status_code=status_code)
        self.reason = reason or code


@dataclass(frozen=True, init=False)
class VerifiedHumanPrincipal:
    """Sealed server-verified human principal for approval/mutation boundaries.

    Direct construction is forbidden.  Use :func:`verify_human_principal` (from
    database-backed server authentication) or
    :func:`controlled_verified_human_principal` (explicit server-controlled
    internal construction) to obtain an instance.
    """

    user_id: str
    principal_id: str
    workspace_id: str
    role: str
    project_id: str | None
    credential_id: str | None = field(repr=False)
    authentication_method: str
    channel: str
    action: str
    verified_at: int
    _seal: object = field(default=None, repr=False, compare=False, hash=False)

    def __init__(self, *args: Any, **kwargs: Any):
        raise PrincipalTrustError(
            "VerifiedHumanPrincipal cannot be constructed directly; server verification is required.",
            code="UNTRUSTED_PRINCIPAL_CONSTRUCTION",
            status_code=403,
        )

    @property
    def kind(self) -> str:
        return HUMAN_PRINCIPAL_KIND


def classify_principal_kind(candidate: Any) -> str:
    """Classify a principal-like value into the explicit WP-9 taxonomy.

    Only an actual :class:`~foundation.authorization.Principal` with a known
    explicit kind or a sealed :class:`VerifiedHumanPrincipal` can classify as
    ``human``.  Arbitrary strings, dicts or duck-typed objects claiming
    ``human`` are classified as ``untrusted`` and never trusted.
    """

    if type(candidate) is VerifiedHumanPrincipal:
        if getattr(candidate, "_seal", None) is _VERIFIED_HUMAN_SEAL:
            return HUMAN_PRINCIPAL_KIND
        return "untrusted"
    if type(candidate) is Principal:
        kind = candidate.kind
        if not isinstance(kind, str) or not kind.strip():
            return "unknown"
        normalized = kind.strip().lower()
        if normalized in PRINCIPAL_CLASSIFICATIONS:
            return normalized
        return "untrusted"
    if isinstance(candidate, str):
        normalized = candidate.strip().lower()
        if normalized == HUMAN_PRINCIPAL_KIND:
            return "untrusted"
        if normalized in PRINCIPAL_CLASSIFICATIONS:
            return normalized
        return "unknown" if normalized else "untrusted"
    explicit_kind = candidate.get("kind") if isinstance(candidate, dict) else getattr(candidate, "kind", None)
    if isinstance(explicit_kind, str) and explicit_kind.strip():
        normalized = explicit_kind.strip().lower()
        if normalized == HUMAN_PRINCIPAL_KIND:
            return "untrusted"
        if normalized in PRINCIPAL_CLASSIFICATIONS:
            return normalized
        return "unknown"
    return "untrusted"


def _require_nonempty_str(value: Any, field_name: str, *, code: str = "UNTRUSTED_PRINCIPAL") -> str:
    if not isinstance(value, str) or not value.strip():
        raise PrincipalTrustError(
            f"Principal context is missing a valid {field_name}.",
            code=code,
            status_code=403,
        )
    return value


def _mint_verified_principal(
    *,
    user_id: str,
    principal_id: str,
    workspace_id: str,
    role: str,
    project_id: str | None,
    credential_id: str | None,
    authentication_method: str,
    channel: str,
    action: str,
    verified_at: int,
) -> VerifiedHumanPrincipal:
    instance = object.__new__(VerifiedHumanPrincipal)
    object.__setattr__(instance, "user_id", user_id)
    object.__setattr__(instance, "principal_id", principal_id)
    object.__setattr__(instance, "workspace_id", workspace_id)
    object.__setattr__(instance, "role", role)
    object.__setattr__(instance, "project_id", project_id)
    object.__setattr__(instance, "credential_id", credential_id)
    object.__setattr__(instance, "authentication_method", authentication_method)
    object.__setattr__(instance, "channel", channel)
    object.__setattr__(instance, "action", action)
    object.__setattr__(instance, "verified_at", verified_at)
    object.__setattr__(instance, "_seal", _VERIFIED_HUMAN_SEAL)
    return instance


def _validate_action_label(action: Any) -> str:
    if not isinstance(action, str) or not action.strip():
        raise PrincipalTrustError("Human approval action label is missing.", code="APPROVAL_ACTION_FORBIDDEN")
    normalized = action.strip()
    if normalized in READ or normalized.lower().endswith(".read"):
        raise PrincipalTrustError(
            "Read-scoped verification cannot authorize an approval or mutation.",
            code="APPROVAL_ACTION_FORBIDDEN",
        )
    return normalized


def verify_human_principal(
    db,
    principal: Any,
    *,
    workspace_id: str,
    project_id: str | None = None,
    allowed_roles: tuple[str, ...] = VERIFIED_HUMAN_ROLES,
    action: str = "approval.approve",
    now_ts: int | None = None,
) -> VerifiedHumanPrincipal:
    """Recheck server-side human authentication, membership, role and scope."""

    _require_nonempty_str(workspace_id, "workspace_id", code="APPROVAL_WORKSPACE_MISMATCH")
    if project_id is not None:
        _require_nonempty_str(project_id, "project_id", code="APPROVAL_PROJECT_MISMATCH")
    action_label = _validate_action_label(action)
    if type(principal) is not Principal:
        raise PrincipalTrustError(
            "A server-authenticated human principal is required.",
            code="UNTRUSTED_PRINCIPAL",
        )
    if principal.kind != HUMAN_PRINCIPAL_KIND:
        raise PrincipalTrustError(
            f"Principal kind '{principal.kind}' is not an authenticated human.",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    if principal.account_status != "ACTIVE":
        raise PrincipalTrustError("Principal account is not active.", code="APPROVAL_ACTOR_FORBIDDEN")
    user_id = _require_nonempty_str(principal.user_id, "user_id")
    _require_nonempty_str(principal.principal_id, "principal_id")
    _require_nonempty_str(principal.authentication_method, "authentication_method")
    ts = int(time.time()) if now_ts is None else int(now_ts)
    if principal.expires_at is not None:
        try:
            expires_at = int(principal.expires_at)
        except (TypeError, ValueError):
            raise PrincipalTrustError("Principal expiry is malformed.", code="CREDENTIAL_EXPIRED") from None
        if expires_at <= ts:
            raise PrincipalTrustError("Principal credential has expired.", code="CREDENTIAL_EXPIRED")
    if principal.scoped_workspace_id is not None and principal.scoped_workspace_id != workspace_id:
        raise PrincipalTrustError(
            "Principal is scoped to a different workspace.",
            code="APPROVAL_WORKSPACE_MISMATCH",
        )
    if not credential_current(db, principal):
        raise PrincipalTrustError(
            "Authenticated credential is no longer current.",
            code="CREDENTIAL_REVOKED",
        )
    member = current_membership(db, user_id, workspace_id)
    if member is None:
        raise PrincipalTrustError(
            "Principal is not an active member of this workspace.",
            code="MEMBERSHIP_UNAVAILABLE",
        )
    if member.role not in allowed_roles:
        raise PrincipalTrustError(
            "Principal role is not authorized for this approval action.",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    decision = authorize(
        db,
        principal,
        workspace_id=workspace_id,
        action="approval.approve",
        resource_type="project" if project_id else "workspace",
        resource_id=project_id if project_id else workspace_id,
        project_id=project_id,
    )
    if not decision.allowed:
        raise PrincipalTrustError(
            f"Principal is not authorized for this approval action ({decision.reason}).",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    if decision.role != member.role:
        raise PrincipalTrustError(
            "Principal role context does not match current membership.",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    return _mint_verified_principal(
        user_id=user_id,
        principal_id=principal.principal_id,
        workspace_id=workspace_id,
        role=member.role,
        project_id=project_id,
        credential_id=principal.credential_id,
        authentication_method=principal.authentication_method,
        channel=principal.channel,
        action=action_label,
        verified_at=ts,
    )


def is_verified_human_principal(candidate: Any) -> bool:
    """Return True only for a sealed, well-formed server-verified human principal."""

    if type(candidate) is not VerifiedHumanPrincipal:
        return False
    if getattr(candidate, "_seal", None) is not _VERIFIED_HUMAN_SEAL:
        return False
    return all(
        isinstance(getattr(candidate, name, None), str) and bool(getattr(candidate, name).strip())
        for name in (
            "user_id",
            "principal_id",
            "workspace_id",
            "role",
            "authentication_method",
            "channel",
            "action",
        )
    ) and (candidate.project_id is None or (isinstance(candidate.project_id, str) and bool(candidate.project_id.strip())))


def require_verified_human_principal(
    verified: Any,
    *,
    workspace_id: str,
    project_id: str | None = None,
    allowed_roles: tuple[str, ...] = VERIFIED_HUMAN_ROLES,
    actor_id: str | None = None,
    actor_role: str | None = None,
    action: str | None = None,
) -> VerifiedHumanPrincipal:
    """Enforce that a sealed human principal matches the expected approval scope."""

    _require_nonempty_str(workspace_id, "workspace_id", code="APPROVAL_WORKSPACE_MISMATCH")
    if not is_verified_human_principal(verified):
        raise PrincipalTrustError(
            "A server-verified human principal is required.",
            code="UNTRUSTED_PRINCIPAL",
        )
    if verified.workspace_id != workspace_id:
        raise PrincipalTrustError(
            "Verified human principal is bound to a different workspace.",
            code="APPROVAL_WORKSPACE_MISMATCH",
        )
    if verified.project_id != project_id:
        raise PrincipalTrustError(
            "Verified human principal is bound to a different project scope.",
            code="APPROVAL_PROJECT_MISMATCH",
        )
    if verified.role not in allowed_roles:
        raise PrincipalTrustError(
            "Verified human principal role is not authorized.",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    if actor_id is not None:
        if not isinstance(actor_id, str) or verified.user_id != actor_id:
            raise PrincipalTrustError(
                "Verified human principal does not match the approval actor.",
                code="APPROVAL_ACTOR_FORBIDDEN",
            )
    if actor_role is not None:
        if not isinstance(actor_role, str) or verified.role != actor_role:
            raise PrincipalTrustError(
                "Verified human principal role does not match the approval role.",
                code="APPROVAL_ACTOR_FORBIDDEN",
            )
    if action is not None:
        if not isinstance(action, str) or verified.action != action:
            raise PrincipalTrustError(
                "Verified human principal was not verified for this action.",
                code="APPROVAL_ACTION_FORBIDDEN",
            )
    return verified


def controlled_verified_human_principal(
    *,
    user_id: str,
    workspace_id: str,
    project_id: str | None = None,
    role: str = "owner",
    principal_id: str | None = None,
    credential_id: str | None = None,
    authentication_method: str = "controlled-server-construction",
    channel: str = "internal",
    action: str = "approval.approve",
    allowed_roles: tuple[str, ...] = VERIFIED_HUMAN_ROLES,
    now_ts: int | None = None,
) -> VerifiedHumanPrincipal:
    """Controlled server-side construction for internal callers and tests.

    Never populate these arguments from model output or request fields.
    """

    _require_nonempty_str(user_id, "user_id")
    _require_nonempty_str(workspace_id, "workspace_id")
    if project_id is not None:
        _require_nonempty_str(project_id, "project_id")
    _require_nonempty_str(role, "role")
    if role not in allowed_roles:
        raise PrincipalTrustError(
            "Controlled human principal role is not authorized.",
            code="APPROVAL_ACTOR_FORBIDDEN",
        )
    action_label = _validate_action_label(action)
    return _mint_verified_principal(
        user_id=user_id,
        principal_id=principal_id or user_id,
        workspace_id=workspace_id,
        role=role,
        project_id=project_id,
        credential_id=credential_id,
        authentication_method=_require_nonempty_str(authentication_method, "authentication_method"),
        channel=_require_nonempty_str(channel, "channel"),
        action=action_label,
        verified_at=int(time.time()) if now_ts is None else int(now_ts),
    )
