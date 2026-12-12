"""Current-state permission, delegation, memory and tool-boundary qualification."""

import json
import time

import pytest

from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.authorization import Principal, authorize, authorize_grant, connection_visible
from foundation.store import (
    Base,
    Conversation,
    Member,
    Organization,
    OrganizationMember,
    Project,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
    WorkspaceControl,
    database,
)
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView


@pytest.fixture
def authority(tmp_path):
    engine, factory = database("sqlite:///" + str(tmp_path / "authority.sqlite3"))
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        db.add_all([User(id=u, identity=u, label=u, password=None) for u in ["alice", "bob", "viewer", "outsider"]])
        db.add_all(
            [Organization(id="t1", name="First", kind="TEAM"), Organization(id="t2", name="Second", kind="TEAM")]
        )
        db.flush()
        db.add_all(
            [
                Workspace(id="w1", organization_id="t1", name="First"),
                Workspace(id="w2", organization_id="t2", name="Second"),
            ]
        )
        db.add_all(
            [
                OrganizationMember(organization_id="t1", user_id=u, role=r)
                for u, r in [("alice", "owner"), ("bob", "member"), ("viewer", "viewer")]
            ]
        )
        db.add(OrganizationMember(organization_id="t2", user_id="outsider", role="owner"))
        db.flush()
        db.add_all(
            [
                Member(workspace_id="w1", user_id=u, role=r)
                for u, r in [("alice", "owner"), ("bob", "member"), ("viewer", "viewer")]
            ]
        )
        db.add(Member(workspace_id="w2", user_id="outsider", role="owner"))
        db.add_all(
            [Project(id=p, workspace_id=w, name=p, created_at=1, updated_at=1) for p, w in [("p1", "w1"), ("p2", "w2")]]
        )
        db.flush()
        db.add(Conversation(id="c1", workspace_id="w1", user_id="alice", title="Private", updated_at=1))
        connection = SelfServiceConnectionView(
            connection_id="connection",
            provider_id="fixture",
            display_name="Synthetic",
            owner_id="alice",
            workspace_id="w1",
            project_id="p1",
            ownership_scope="PROJECT",
            auth_strategy="synthetic",
            status="CONNECTED",
        )
        db.add(
            SelfServiceConnectionRecord(
                id="connection",
                workspace_id="w1",
                project_id="p1",
                owner_id="alice",
                provider_id="fixture",
                ownership_scope="PROJECT",
                status="CONNECTED",
                connection_json=connection.model_dump_json(),
                updated_at=1,
            )
        )
        db.flush()
        source = ResourceGrantView(
            grant_id="source",
            connection_id="connection",
            workspace_id="w1",
            project_id="p1",
            actor_id="alice",
            provider_id="fixture",
            resource_id="resource",
            permitted_operations=["fixture.resource.read", "fixture.resource.run"],
            expires_at=int(time.time()) + 600,
        )
        delegated = ResourceGrantView(
            grant_id="delegated",
            connection_id="connection",
            workspace_id="w1",
            project_id="p1",
            actor_id="bob",
            provider_id="fixture",
            resource_id="resource",
            permitted_operations=["fixture.resource.read"],
            expires_at=int(time.time()) + 300,
            granted_by="alice",
            source_grant_id="source",
            subject_scope="USER",
        )
        for grant in [source, delegated]:
            db.add(
                ResourceGrantRecord(
                    id=grant.grant_id,
                    connection_id="connection",
                    workspace_id="w1",
                    project_id="p1",
                    actor_id=grant.actor_id,
                    resource_id="resource",
                    grant_json=grant.model_dump_json(),
                    updated_at=1,
                )
            )
    yield factory
    engine.dispose()


@pytest.mark.parametrize(
    "user,action,kind,resource,expected",
    [
        ("alice", "workspace.read", "workspace", "w1", True),
        ("bob", "project.read", "project", "p1", True),
        ("viewer", "project.read", "project", "p1", True),
        ("viewer", "project.write", "project", "p1", False),
        ("bob", "membership.manage", "workspace", "w1", False),
        ("outsider", "workspace.read", "workspace", "w1", False),
        ("alice", "project.read", "project", "p2", False),
        ("alice", "conversation.read", "conversation", "c1", True),
        ("bob", "conversation.read", "conversation", "c1", False),
        ("alice", "connection.manage", "connection", "connection", True),
        ("bob", "connection.manage", "connection", "connection", False),
        ("bob", "connection.read", "connection", "connection", True),
        ("viewer", "connection.read", "connection", "connection", True),
        ("alice", "invented_action", "workspace", "w1", False),
        ("alice", "workspace.read", "unknown_resource", "w1", False),
    ],
)
def test_permission_oracles(authority, user, action, kind, resource, expected):
    with authority() as db:
        decision = authorize(
            db, Principal(user, user), workspace_id="w1", action=action, resource_type=kind, resource_id=resource
        )
        assert decision.allowed is expected
        assert decision.reason and decision.correlation_id
        if expected:
            assert decision.tenant_id == "t1" and "provider_policy_required" in decision.restrictions


@pytest.mark.parametrize("change", ["account", "workspace_member", "organization_member", "unknown_role"])
def test_membership_current_without_permission_cache(authority, change):
    with authority() as stale:
        assert authorize(stale, Principal("bob", "bob"), workspace_id="w1", action="workspace.read").allowed
        with authority.begin() as writer:
            if change == "account":
                writer.get(User, "bob").status = "SUSPENDED"
            elif change == "workspace_member":
                writer.get(Member, ("w1", "bob")).status = "REVOKED"
            elif change == "organization_member":
                writer.get(OrganizationMember, ("t1", "bob")).status = "REVOKED"
            elif change == "unknown_role":
                writer.get(Member, ("w1", "bob")).role = "superuser"
            else:
                pytest.fail("Unhandled oracle")
        assert not authorize(stale, Principal("bob", "bob"), workspace_id="w1", action="workspace.read").allowed


@pytest.mark.parametrize(
    "change",
    [
        "parent_revoked",
        "parent_expired",
        "owner_suspended",
        "child_expired",
        "widened_ops",
        "parent_project",
        "connection_revoked",
        "workspace_halted",
    ],
)
def test_delegation_revalidation(authority, change):
    with authority() as db:
        row = db.get(SelfServiceConnectionRecord, "connection")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        grant = ResourceGrantView.model_validate_json(db.get(ResourceGrantRecord, "delegated").grant_json)
        assert authorize_grant(
            db,
            actor_id="bob",
            actor_role="owner",
            workspace_id="w1",
            connection=view,
            grant=grant,
            operation_id="fixture.resource.read",
        )[0]
    with authority.begin() as db:
        parent = db.get(ResourceGrantRecord, "source")
        child = db.get(ResourceGrantRecord, "delegated")
        source = ResourceGrantView.model_validate_json(parent.grant_json)
        delegated = ResourceGrantView.model_validate_json(child.grant_json)
        if change == "parent_revoked":
            parent.status = source.status = "REVOKED"
        elif change == "parent_expired":
            source.expires_at = 1
        elif change == "owner_suspended":
            db.get(User, "alice").status = "SUSPENDED"
        elif change == "child_expired":
            delegated.expires_at = 1
        elif change == "widened_ops":
            delegated.permitted_operations.append("fixture.resource.delete")
        elif change == "parent_project":
            source.project_id = "p2"
        elif change == "connection_revoked":
            row = db.get(SelfServiceConnectionRecord, "connection")
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            row.status = view.status = "REVOKED"
            row.connection_json = view.model_dump_json()
        elif change == "workspace_halted":
            db.add(
                WorkspaceControl(
                    workspace_id="w1", kill_switch_state="emergency_halt", updated_by="alice", updated_at=1
                )
            )
        else:
            pytest.fail("Unhandled oracle")
        parent.grant_json = source.model_dump_json()
        child.grant_json = delegated.model_dump_json()
    with authority() as db:
        assert not authorize_grant(
            db,
            actor_id="bob",
            actor_role="owner",
            workspace_id="w1",
            connection=view,
            grant=grant,
            operation_id="fixture.resource.read",
        )[0]
        metadata_visible = connection_visible(db, db.get(SelfServiceConnectionRecord, "connection"), "bob")
        assert metadata_visible is (change != "owner_suspended")


def test_service_scope_and_expired_principal(authority):
    with authority() as db:
        principal = Principal("alice", "api:token", kind="service", credential_id="token", scoped_workspace_id="w2")
        assert not authorize(db, principal, workspace_id="w1", action="workspace.read").allowed
        assert not authorize(
            db, Principal("alice", "alice", expires_at=1), workspace_id="w1", action="workspace.read"
        ).allowed


def test_tool_boundary_rechecks_after_discovery():
    current = {"allowed": True}
    ctx = ToolRuntimeContext(workspace_id="w1", actor_id="alice", authority_fn=lambda: current["allowed"])
    offered = build_governed_tools(ctx)
    assert "inspect_resource_meter" in offered
    current["allowed"] = False
    answer = offered["inspect_resource_meter"].invoke({})
    assert "no longer authorized" in json.loads(answer)["error"]
    assert not ctx.tool_log


def test_unconfigured_broker_cannot_store_production_credentials(monkeypatch):
    from foundation.v3.connection_broker import UniversalCredentialBroker
    broker=UniversalCredentialBroker()
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE","production")
    with pytest.raises(PermissionError,match="private credential store"):
        broker.store_secret(workspace_id="w1",owner_id="alice",connection_id="connection",provider_id="fixture",
                            plaintext_secret="synthetic-only")


def test_project_metadata_does_not_grant_capability_access(authority):
    with authority() as db:
        row = db.get(SelfServiceConnectionRecord, "connection")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        assert connection_visible(db, row, "viewer")
        assert not authorize_grant(db, actor_id="viewer", workspace_id="w1", connection=view, grant=None,
                                   operation_id="fixture.resource.read")[0]
        row.ownership_scope = view.ownership_scope = "PERSONAL"
        row.connection_json = view.model_dump_json()
        assert not connection_visible(db, row, "viewer")
