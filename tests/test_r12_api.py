"""New R1.2 API/device/privacy checks; no provider effects are simulated as success."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from foundation.store import ConnectorOperation, Member, Project, SshConnectionRecord, User
from foundation.worker_authority import WorkerScope, current_worker_principal, install_worker_boundaries
from tests.test_r12_authorization import authority as authority
from tests.test_r12_identity import ORIGIN, PASSWORD, register
from tests.test_r12_identity import identity_app as identity_app
from tests.test_r12_identity import signing as signing


@pytest.fixture
def team(identity_app):
    app, owner, _state = identity_app
    owner_id = register(owner)
    with TestClient(
        app, base_url="https://api.example.test", headers={"Origin": ORIGIN}, follow_redirects=False
    ) as member:
        member_id = register(member, "member@example.test")
        org = owner.post("/organizations", json={"name": "Team"}).json()["id"]
        assert owner.put(f"/organizations/{org}/members/{member_id}", json={"role": "member"}).status_code == 200
        workspace = owner.post("/workspaces", json={"name": "Engineering", "organization_id": org}).json()["id"]
        root = "/workspaces/" + workspace
        assert owner.put(root + "/members/" + member_id, json={"role": "member"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="project", workspace_id=workspace, name="Engineering", created_at=1, updated_at=1))
        yield app, owner, member, owner_id, member_id, org, root


def test_private_memory_custom_mcp_and_cross_scope_identifiers(team):
    _app, owner, member, _owner_id, _member_id, _org, root = team
    memory = root + "/projects/project/working-memory"
    assert owner.post(memory, json={"content": "Owner-only finding", "thread_id": "same-thread"}).status_code == 200
    assert member.get(memory, params={"thread_id": "same-thread"}).json()["entries"] == []
    assert member.post(memory, json={"content": "Member-only finding", "thread_id": "same-thread"}).status_code == 200
    assert "Owner-only finding" in owner.get(memory, params={"thread_id": "same-thread"}).text
    assert "Member-only finding" not in owner.get(memory, params={"thread_id": "same-thread"}).text
    assert (
        owner.post(
            root + "/connections/v31/mcp",
            json={
                "name": "Private MCP",
                "project_id": "project",
                "endpoint_or_command": "https://mcp.example.test",
                "ownership_scope": "PERSONAL",
            },
        ).json()["status"]
        == "REVIEW_REQUIRED"
    )
    assert member.get(root + "/connections/v31/mcp").json() == {"servers": []}
    assert (
        owner.post(
            root + "/connections/v31/mcp",
            json={
                "name": "Mismatched",
                "project_id": "unknown-project",
                "endpoint_or_command": "https://mcp.example.test",
            },
        ).status_code
        == 404
    )


def test_personal_ssh_is_not_a_workspace_administrator_credential(team):
    app, owner, member, owner_id, member_id, _org, root = team
    assert owner.put(root + "/members/" + member_id, json={"role": "owner"}).status_code == 200
    with app.state.database.begin() as db:
        db.add(
            SshConnectionRecord(
                id="private",
                workspace_id=root.split("/")[-1],
                owner_id=owner_id,
                host="ssh.example.test",
                username="engineer",
                host_fingerprint="SHA256:synthetic-pin",
                host_verified=True,
                config_json="{}",
                created_at=1,
                updated_at=1,
            )
        )
    assert member.get(root + "/ssh/connections").json()["connections"] == []
    assert member.post(root + "/projects/project/ssh/inspect", json={"connection_id": "private"}).status_code == 404
    assert member.post(root + "/ssh/connections/private/revoke").status_code == 404
    with app.state.database() as db:
        assert not db.get(SshConnectionRecord, "private").revoked


def test_enrollment_and_device_access_end_after_membership_revocation(team):
    app, owner, member, owner_id, member_id, _org, root = team
    assert owner.put(root + "/members/" + member_id, json={"role": "owner"}).status_code == 200

    def enrollment():
        return owner.post(root + "/devices/enroll/start", json={"device_name": "Test device"}).json()[
            "enrollment_token"
        ]

    def complete(token):
        return owner.post(
            root + "/devices/enroll/complete",
            json={
                "enrollment_token": token,
                "display_name": "Test device",
                "os_family": "windows",
                "arch": "amd64",
                "agent_version": "test",
            },
        )

    device = complete(enrollment()).json()
    pending = enrollment()
    headers = {"Authorization": "Bearer " + device["device_session_token"]}
    path = "/devices/" + device["device_id"] + "/heartbeat"
    assert member.post(path, headers=headers, json={}).status_code == 200
    assert owner.put(root + "/members/" + owner_id, json={"role": "owner", "status": "REVOKED"}).status_code == 200
    assert complete(pending).status_code == 401
    assert member.post(path, headers=headers, json={}).status_code == 401
    with app.state.database() as db:
        assert db.get(Member, (root.split("/")[-1], owner_id)).status == "REVOKED"


def test_password_change_and_expiring_api_tokens(team):
    app, owner, member, owner_id, _member_id, _org, root = team
    created = owner.post(root + "/tokens", json={"name": "Scoped API", "scopes": ["read"]})
    assert created.status_code == 201
    headers = {"Authorization": "Bearer " + created.json()["token"]}
    # A known read route works, mutation/self-grant routes do not.
    status = member.get(root + "/chat", headers=headers).status_code
    assert status == 401
    # Conflicting cookie identities are rejected; a credential-only client succeeds.
    with TestClient(app, base_url="https://api.example.test") as service:
        status = service.get(root + "/chat", headers=headers).status_code
        assert status == 200
        assert service.post(root + "/tokens", headers=headers, json={"name": "Escalate"}).status_code == 403
        assert (
            owner.post(
                "/account/password", json={"current_password": PASSWORD, "new_password": "synthetic-r12-replacement"}
            ).status_code
            == 200
        )
        status = service.get(root + "/chat", headers=headers).status_code
        assert status == 401
    assert owner.get("/me").status_code == 401
    assert owner.post("/auth/login", json={"email": "victim@example.test", "password": PASSWORD}).status_code == 401
    assert (
        owner.post(
            "/auth/login", json={"email": "victim@example.test", "password": "synthetic-r12-replacement"}
        ).status_code
        == 200
    )
    with app.state.database() as db:
        assert db.get(User, owner_id).auth_version == 1


def test_scoped_worker_rejects_foreign_operations_and_resets_context(authority):
    with authority.begin() as db:
        for operation, workspace, actor in [("owned", "w1", "alice"), ("foreign", "w2", "outsider")]:
            db.add(
                ConnectorOperation(
                    id=operation,
                    workspace_id=workspace,
                    project_id="p1" if workspace == "w1" else "p2",
                    connector_id="aws",
                    instance_id="connection",
                    capability_id="aws.ec2.stop_instance",
                    actor_id=actor,
                    operation_digest="synthetic",
                    idempotency_key=operation,
                    payload_json="{}",
                    result_json="{}",
                    status="QUEUED",
                    deadline=2000000000,
                    created_at=1,
                    updated_at=1,
                )
            )
    observed = []

    def dispatch(operation_id, worker_id, **_kwargs):
        principal = current_worker_principal()
        assert principal.kind == "worker" and principal.user_id == "alice" and principal.credential_id == operation_id
        assert principal.scoped_workspace_id == "w1"
        observed.append(operation_id)
        return {"status": "AUTHORIZATION_BOUNDARY_REACHED"}

    state = SimpleNamespace(
        database=authority,
        pending_cloud_stop_ids=lambda _worker, **_kwargs: ["owned", "foreign"],
        run_cloud_stop=dispatch,
    )
    app = SimpleNamespace(state=state)
    install_worker_boundaries(app, production=True)
    with pytest.raises(PermissionError):
        state.pending_cloud_stop_ids("worker")
    state.worker_scope = WorkerScope("worker", "w1", "aws")
    assert state.pending_cloud_stop_ids("worker") == ("owned",)
    with pytest.raises(PermissionError):
        state.run_cloud_stop("foreign", "worker")
    with pytest.raises(PermissionError):
        state.run_cloud_stop("owned", "wrong-worker")
    assert state.run_cloud_stop("owned", "worker")["status"] == "AUTHORIZATION_BOUNDARY_REACHED"
    assert current_worker_principal() is None and observed == ["owned"]
    with authority.begin() as db:
        db.get(User, "alice").status = "SUSPENDED"
    with pytest.raises(PermissionError):
        state.run_cloud_stop("owned", "worker")
    assert observed == ["owned"]
