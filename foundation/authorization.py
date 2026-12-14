"""Canonical, current-state principal and tenant/resource decisions.

No credential material, inferred LLM role, or permission cache is accepted here.
Provider-specific policy and exact approval remain additional requirements.
"""

import secrets
import time
from dataclasses import dataclass, field

from sqlalchemy import select

from foundation.store import (
    Conversation,
    Member,
    OrganizationMember,
    Project,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
    WorkspaceControl,
)

ROLES = frozenset({"owner", "admin", "member", "viewer"})
READ = {
    "workspace.read",
    "project.read",
    "conversation.read",
    "repository.read",
    "evidence.read",
    "memory.read",
    "connection.read",
    "chat.use",
}
WRITE = {
    "workspace.write",
    "project.write",
    "conversation.write",
    "connection.manage",
    "connection.share",
    "capability.invoke",
    "proposal.create",
}
ADMIN = {"workspace.admin", "approval.approve", "operation.execute", "membership.manage"}
ACTIONS = READ | WRITE | ADMIN


@dataclass(frozen=True)
class Principal:
    user_id: str
    principal_id: str
    kind: str = "human"
    credential_id: str | None = None
    authentication_method: str = "local"
    channel: str = "web"
    expires_at: int | None = None
    scoped_workspace_id: str | None = None
    assurance: str = "authenticated"
    account_status: str = "ACTIVE"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    tenant_id: str | None = None
    workspace_id: str | None = None
    role: str | None = None
    evidence: tuple[str, ...] = ()
    restrictions: tuple[str, ...] = ()
    correlation_id: str = field(default_factory=lambda: secrets.token_hex(12))


def current_membership(db, user_id, workspace_id):
    user = db.get(User, user_id, populate_existing=True)
    workspace = db.get(Workspace, workspace_id, populate_existing=True)
    member = db.get(Member, (workspace_id, user_id), populate_existing=True)
    org = (
        db.get(OrganizationMember, (workspace.organization_id, user_id), populate_existing=True) if workspace else None
    )
    if (
        not user
        or user.status != "ACTIVE"
        or not workspace
        or not member
        or not org
        or member.status != "ACTIVE"
        or org.status != "ACTIVE"
        or member.role not in ROLES
        or org.role not in ROLES
    ):
        return None
    return member


def authorize(db, principal, *, workspace_id, action, resource_type="workspace", resource_id=None, project_id=None):
    if not isinstance(principal, Principal) or principal.kind not in {"human", "service", "worker", "device"} or action not in ACTIONS:
        return Decision(False, "UNKNOWN_ACTION_OR_PRINCIPAL")
    if principal.expires_at is not None and principal.expires_at <= int(time.time()):
        return Decision(False, "CREDENTIAL_EXPIRED")
    if principal.scoped_workspace_id and principal.scoped_workspace_id != workspace_id:
        return Decision(False, "SCOPE_MISMATCH")
    member = current_membership(db, principal.user_id, workspace_id)
    if member is None:
        return Decision(False, "MEMBERSHIP_UNAVAILABLE")
    workspace = db.get(Workspace, workspace_id)
    scope = dict(tenant_id=workspace.organization_id, workspace_id=workspace_id, role=member.role)
    if (member.role == "viewer" and action not in READ) or (action in ADMIN and member.role not in {"owner", "admin"}):
        return Decision(False, "ROLE_DENIED", **scope)
    if project_id:
        project = db.get(Project, project_id, populate_existing=True)
        if not project or project.workspace_id != workspace_id:
            return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
    if resource_type == "workspace":
        if resource_id not in {None, workspace_id}:
            return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
    elif resource_type in {"project", "conversation", "repository", "connection"}:
        model = {
            "project": Project,
            "conversation": Conversation,
            "repository": Repository,
            "connection": SelfServiceConnectionRecord,
        }[resource_type]
        row = db.get(model, resource_id, populate_existing=True) if resource_id else None
        if not row or row.workspace_id != workspace_id:
            return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
        if resource_type == "conversation" and row.user_id != principal.user_id:
            return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
        if resource_type == "repository" and (row.connected_by != principal.user_id or row.revoked):
            return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
        if resource_type == "connection":
            if row.owner_id != principal.user_id and action in {"connection.manage", "connection.share"}:
                return Decision(False, "OWNER_REQUIRED", **scope)
            if row.owner_id != principal.user_id and not connection_visible(db, row, principal.user_id):
                return Decision(False, "RESOURCE_UNAVAILABLE", **scope)
    else:
        return Decision(False, "UNKNOWN_RESOURCE", **scope)
    return Decision(
        True,
        "ALLOW",
        **scope,
        evidence=("current_user", "organization_membership", "workspace_membership"),
        restrictions=("provider_policy_required", "exact_approval_for_mutation"),
    )


def connection_visible(db, row, user_id):
    if not current_membership(db, user_id, row.workspace_id):
        return False
    if row.owner_id == user_id:
        return True
    if row.ownership_scope == "PERSONAL":
        return False
    if not current_membership(db, row.owner_id, row.workspace_id):
        return False
    # Explicit PROJECT scope publishes metadata to that project's members.
    # This is not a capability grant and never resolves a credential.
    if row.ownership_scope == "PROJECT" and row.project_id:
        project = db.get(Project, row.project_id, populate_existing=True)
        return bool(project and project.workspace_id == row.workspace_id)
    if row.status != "CONNECTED":
        return False
    from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView

    try:
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
    except ValueError:
        return False
    for stored in db.scalars(
        select(ResourceGrantRecord)
        .where(
            ResourceGrantRecord.connection_id == row.id,
            ResourceGrantRecord.workspace_id == row.workspace_id,
            ResourceGrantRecord.status == "ACTIVE",
        )
        .execution_options(populate_existing=True)
    ):
        try:
            grant = ResourceGrantView.model_validate_json(stored.grant_json)
        except ValueError:
            continue
        if any(
            authorize_grant(
                db,
                actor_id=user_id,
                workspace_id=row.workspace_id,
                connection=view,
                grant=grant,
                operation_id=operation,
            )[0]
            for operation in grant.permitted_operations
        ):
            return True
    return False


def authorize_grant(
    db, *, actor_id, workspace_id, connection, grant, operation_id, kill_switch_state="normal", **_claims
):
    """Compatibility adapter for current provider/worker grant consumers."""
    from foundation.v3.connection_broker import (
        ResourceGrantView,
        SelfServiceConnectionView,
        compute_effective_authority,
    )

    member = current_membership(db, actor_id, workspace_id)
    if member is None:
        return False, "MEMBERSHIP_UNAVAILABLE"
    if member.role == "viewer" and operation_id.split(".")[-1] not in {
        "read",
        "inspect",
        "list",
        "status",
        "logs",
        "observe",
        "search",
        "describe_instances",
        "describe_vpcs",
        "describe_subnets",
        "describe_security_groups",
        "get",
        "inventory",
    }:
        return False, "ROLE_DENIED"
    control = db.get(WorkspaceControl, workspace_id, populate_existing=True)
    if control is not None and control.kill_switch_state != "normal":
        return False, "WORKSPACE_CONTROL_BLOCKED"
    row = db.get(SelfServiceConnectionRecord, connection.connection_id, populate_existing=True)
    stored = db.get(ResourceGrantRecord, grant.grant_id, populate_existing=True) if grant else None
    if not row or not stored or not current_membership(db, row.owner_id, workspace_id):
        return False, "AUTHORITY_UNAVAILABLE"
    if row.status != "CONNECTED":
        return False, "CONNECTION_UNAVAILABLE"
    try:
        current = SelfServiceConnectionView.model_validate_json(row.connection_json)
        effective = ResourceGrantView.model_validate_json(stored.grant_json)
    except ValueError:
        return False, "INVALID_AUTHORITY"
    if (row.workspace_id, row.owner_id, row.provider_id, row.status, row.ownership_scope, row.project_id) != (
        current.workspace_id,
        current.owner_id,
        current.provider_id,
        current.status,
        current.ownership_scope,
        current.project_id,
    ) or (
        stored.id,
        stored.connection_id,
        stored.workspace_id,
        stored.actor_id,
        stored.resource_id,
        stored.status,
        stored.project_id,
    ) != (
        effective.grant_id,
        effective.connection_id,
        effective.workspace_id,
        effective.actor_id,
        effective.resource_id,
        effective.status,
        effective.project_id,
    ):
        return False, "AUTHORITY_MISMATCH"
    if (
        connection.model_dump() != current.model_dump()
        or grant.model_dump() != effective.model_dump()
        or current.workspace_id != workspace_id
        or effective.provider_id != current.provider_id
    ):
        return False, "STALE_OR_SUBSTITUTED_AUTHORITY"
    if effective.project_id:
        project = db.get(Project, effective.project_id, populate_existing=True)
        if not project or project.workspace_id != workspace_id:
            return False, "RESOURCE_UNAVAILABLE"
    if current.ownership_scope == "PROJECT" and current.project_id is not None and effective.project_id != current.project_id:
        return False, "PROJECT_SCOPE_MISMATCH"
    if effective.subject_scope == "ORGANIZATION" and current.ownership_scope != "ORGANIZATION":
        return False, "ORG_SCOPE_MISMATCH"
    source = None
    if actor_id != row.owner_id and effective.source_grant_id is None and effective.granted_by != row.owner_id:
        return False, "EXPLICIT_OWNER_GRANT_REQUIRED"
    if effective.source_grant_id:
        parent = db.get(ResourceGrantRecord, effective.source_grant_id, populate_existing=True)
        if (
            parent is None
            or parent.status != "ACTIVE"
            or (parent.connection_id, parent.workspace_id, parent.actor_id)
            != (
                row.id,
                workspace_id,
                row.owner_id,
            )
        ):
            return False, "PARENT_AUTHORITY_UNAVAILABLE"
        try:
            source = ResourceGrantView.model_validate_json(parent.grant_json)
        except ValueError:
            return False, "INVALID_PARENT_AUTHORITY"
        if (
            source.grant_id != parent.id
            or source.workspace_id != workspace_id
            or source.connection_id != row.id
            or source.status != parent.status
            or source.source_grant_id is not None
            or source.actor_id != row.owner_id
            or effective.granted_by != row.owner_id
            or source.resource_id != effective.resource_id
            or not set(effective.permitted_operations) <= set(source.permitted_operations)
            or (source.project_id is not None and effective.project_id != source.project_id)
        ):
            return False, "DELEGATION_EXCEEDS_PARENT"
    return compute_effective_authority(
        actor_id=actor_id,
        actor_role=member.role,
        workspace_id=workspace_id,
        connection=current,
        grant=effective,
        source_grant=source,
        operation_id=operation_id,
        kill_switch_state=kill_switch_state,
    )
