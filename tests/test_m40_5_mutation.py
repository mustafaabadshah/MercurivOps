import hashlib

import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.connector_contract import ConnectorRegistry
from foundation.v3.connector_gateway import ConnectorDenied, ConnectorGateway
from foundation.v3.local_mutation import PatchIntent, PatchProposal
from services.local_agent.agent import LocalAgentClient


@pytest.mark.parametrize(("writes", "status"), [(0, "FAILED"), (1, "RECONCILIATION_REQUIRED"), (2, "SUCCEEDED")])
def test_lost_patch_outcome_reconciles_without_replay(tmp_path, monkeypatch, writes, status):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("one.txt", "two.txt"):
        (source / name).write_bytes(b"before")
    db = f"sqlite:///{tmp_path / 'gateway.sqlite3'}"
    app = app_module.create_app(db)
    with TestClient(app,
                    headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "mutation@example.test", "password": "disposable-mutation-test",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Patch trial"}).json()["id"]
        base = f"/workspaces/{workspace}"
        project = "sdk-recovery-fixture" if writes == 2 else None
        if project:
            with app.state.database.begin() as state:
                state.add(Project(id=project, workspace_id=workspace, name="SDK recovery fixture", created_at=1, updated_at=1))
        device_token = client.post(base + "/devices/enroll/start", json={"device_name": "Patch fixture"}).json()["enrollment_token"]
        opts = {"api_url": "http://testserver", "state_file": tmp_path / "agent.json", "http_client": client,
                "allowed_roots": (source,), "allow_execution": True}
        worker = LocalAgentClient(**opts)
        dev = worker.enroll(workspace_id=workspace, enrollment_token=device_token)["device_id"]
        device = base + f"/devices/{dev}"
        grant = client.post(device + "/grants", json={
            "canonical_root": str(source), "project_id": project, "capabilities": ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE"],
        }).json()["grant_id"]
        operations = device + "/operations"
        target = client.post(operations, json={
            "operation_type": "create_exec_workspace", "grant_id": grant,
        }).json()["operation_id"]
        worker.poll_once(include_env=False)
        before = hashlib.sha256(b"before").hexdigest()
        edits = [{"path": name, "operation": "modify", "content": "after", "expected_base_sha256": before}
                 for name in ("one.txt", "two.txt")]
        request = {"operation_type": "apply_patch", "grant_id": grant, "lease_seconds": 15,
                   "payload": {"workspace_operation_id": target, "idempotency_key": "lost-outcome", "edits": edits}}
        if project:
            reply = client.post(base + "/connectors/invoke", json={
                "connector_id": "local-agent", "instance_id": dev, "project_id": project, "mode": "plan",
                "capability_id": "local-agent.workspace.patch", "arguments": request["payload"],
            })
        else:
            reply = client.post(operations, json=request)
        assert reply.status_code == 200, reply.text
        proposal = reply.json()
        action = f"{operations}/{proposal['operation_id']}"
        approval = {"operation_digest": proposal["operation_digest"]}
        if writes == 0:
            readonly = client.post(base + "/tokens", json={"name": "readonly", "scopes": ["read"]}).json()["token"]
            bearer = {"Authorization": f"Bearer {readonly}"}
            assert client.post(operations, json=request, headers=bearer).status_code == 403
            assert client.post(action + "/approve", json=approval, headers=bearer).status_code == 403
            foreign = client.post("/workspaces", json={"name": "Foreign workspace"}).json()["id"]
            assert client.post(action.replace(workspace, foreign, 1) + "/approve", json=approval).status_code == 404
            assert client.put(base + "/control", json={"kill_switch_state": "emergency_halt", "max_autonomy": "L2"}).status_code == 200
            assert client.post(action + "/approve", json=approval).status_code == 423
            assert client.put(base + "/control", json={"kill_switch_state": "normal", "max_autonomy": "L2"}).status_code == 200
            clock = app_module.now
            with monkeypatch.context() as frozen:
                frozen.setattr(app_module, "now", lambda: clock() + 20)
                assert client.post(action + "/approve", json=approval).status_code == 403
        assert client.post(action + "/approve", json=approval).status_code == 200
        apply = worker.exec_manager.apply_patch

        def interrupted(execution_id, operations, **limits):
            if writes:
                apply(execution_id, operations[:writes], **limits)
            raise SystemExit("simulated process loss at the patch boundary")

        monkeypatch.setattr(worker.exec_manager, "apply_patch", interrupted)
        with pytest.raises(SystemExit):
            worker.poll_once(include_env=False)
        assert client.get(action).json()["status"] == "DISPATCHED"
        result_path = f"/devices/{dev}/operations/{proposal['operation_id']}/result"
        assert client.post(result_path, headers=worker._auth_headers(), json={
            "status": "SUCCEEDED", "result": {"operation_digest": proposal["operation_digest"]},
        }).status_code == 409
        if writes == 2:
            assert client.post(device + f"/grants/{grant}/revoke").status_code == 200
        clock = app_module.now
        monkeypatch.setattr(app_module, "now", lambda: clock() + (130 if project else 20))
        assert client.get(action).json()["status"] == "RECONCILIATION_REQUIRED"
        restarted = LocalAgentClient(**opts)
        assert restarted.poll_once(include_env=False)["processed"] == [
            {"operation_id": proposal["operation_id"], "status": status},
        ]
        stored = client.get(action).json()
        assert stored["status"] == status
        assert stored["result"]["result"]["verification"]["post_hashes"] == {
            name: hashlib.sha256(b"after" if index < writes else b"before").hexdigest()
            for index, name in enumerate(("one.txt", "two.txt"))
        }
        assert all((source / name).read_bytes() == b"before" for name in ("one.txt", "two.txt"))
        assert restarted.poll_once(include_env=False)["processed"] == []
        cookies = dict(client.cookies)
    with TestClient(app_module.create_app(db), cookies=cookies) as restarted_server:
        assert restarted_server.get(action).json() == stored


def test_shared_gateway_rejects_changes_to_exact_binding():
    proposal = PatchProposal.model_validate({
        "workspace_operation_id": "execution-1", "idempotency_key": "patch-key",
        "edits": [{"path": "one.txt", "operation": "modify", "expected_base_sha256": "a" * 64, "content": "after"}],
    })
    intent = PatchIntent(
        operation_id="op", workspace_id="workspace", project_id="project", actor_id="owner",
        device_id="device", grant_id="grant", grant_revision=1, exec_workspace_id="ew_012345abcdef",
        source_snapshot="b" * 64, deadline=200, proposal=proposal,
    )
    gateway = ConnectorGateway(ConnectorRegistry())
    authority = {"actor_role": "owner", "permissions": frozenset({"WRITE_EXECUTION_WORKSPACE"}),
                 "control": {"kill_switch_state": "normal", "max_autonomy": "L2"}, "now": 100}
    approval = intent.digest()
    gateway.authorize_patch(intent, approval, **authority)
    for mutation in (
        {"source_snapshot": "c" * 64}, {"project_id": "other"}, {"workspace_id": "other"},
        {"device_id": "other"}, {"capability_id": "other"}, {"capability_version": "2.0.0"},
        {"max_files": 11}, {"exec_workspace_id": "ew_112345abcdef"}, {"grant_revision": 2},
        {"sdk_instance_id": "other-instance"}, {"sdk_schema_version": 2}, {"sdk_mode": "execute"},
    ):
        with pytest.raises(ConnectorDenied):
            gateway.authorize_patch(intent.model_copy(update=mutation), approval, **authority)
    with pytest.raises(ConnectorDenied):
        gateway.authorize_patch(intent, approval, **{**authority, "permissions": frozenset()})
    with pytest.raises(ConnectorDenied):
        gateway.authorize_patch(intent, approval, **{**authority, "now": 200})
