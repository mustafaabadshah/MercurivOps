import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from foundation.app import ORIGIN, create_app
from foundation.store import ProjectSourceRecord
from foundation.v3 import github_connector
from foundation.v3.connector_gateway import ConnectorDenied, ConnectorGateway, ReadAuthority
from services.local_agent.agent import LocalAgentClient


def test_gateway_enforces_read_policy_schema_deadline_and_output_filter():
    gateway = ConnectorGateway(github_connector.built_in_connectors())
    key = (github_connector.CONNECTOR_ID, github_connector.VERSION, github_connector.CAPABILITY_ID)
    snapshot = github_connector.AuthorizedSnapshot("a" * 40, 1, False, ("README.md",))
    authorized = ReadAuthority("owner", "mercurivops.repository.read", frozenset({"contents:read"}), "normal")
    with pytest.raises(ValidationError):
        gateway.read(*key, {"target": "outside"}, context=snapshot, authority=authorized, revalidate=lambda: None)
    with pytest.raises(TimeoutError):
        gateway.read(*key, {}, context=snapshot, authority=authorized, deadline=time.monotonic() - 1,
                     revalidate=lambda: None)
    with pytest.raises(ConnectorDenied, match="grant"):
        gateway.read(*key, {}, context=snapshot,
                     authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset(), "normal"),
                     revalidate=lambda: None)
    with pytest.raises(ConnectorDenied, match="emergency halt"):
        gateway.read(*key, {}, context=snapshot,
                     authority=ReadAuthority("owner", "mercurivops.repository.read", authorized.permissions, "emergency_halt"),
                     revalidate=lambda: None)

    def revalidate_revoked_grant():
        raise ConnectorDenied("Test grant revoked before release.")

    with pytest.raises(ConnectorDenied, match="revoked before release"):
        gateway.read(*key, {}, context=snapshot, authority=authorized, revalidate=revalidate_revoked_grant)
    with pytest.raises(ConnectorDenied, match="credential filtering"):
        safe_fixture = "ghp_" + "fixture" * 5
        sensitive = github_connector.AuthorizedSnapshot("a" * 40, 1, False, (safe_fixture,))
        gateway.read(*key, {}, context=sensitive, authority=authorized, revalidate=lambda: None)


def test_local_agent_connector_reuses_device_scope_and_revocation(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'local-connector.sqlite3'}")
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "local-connector@example.test", "password": "fixture-device-password",
        }).status_code == 201
        first = "/workspaces/" + client.post("/workspaces", json={"name": "First"}).json()["id"]
        second = "/workspaces/" + client.post("/workspaces", json={"name": "Second"}).json()["id"]
        token = client.post(first + "/devices/enroll/start", json={"device_name": "Fixture device"}).json()["enrollment_token"]
        source = tmp_path / "approved-project"
        source.mkdir()
        (source / "README.md").write_text("unsent content", encoding="utf-8")
        worker = LocalAgentClient(api_url="http://testserver", state_file=tmp_path / "device.json",
                                  http_client=client, allowed_roots=(source,))
        device_id = worker.enroll(workspace_id=first.removeprefix("/workspaces/"), enrollment_token=token)["device_id"]
        generic = f"/connectors/instances/local-agent/{device_id}"
        assert client.get(first + generic).json()["status"] == "active"
        assert client.get(second + generic).status_code == 404
        assert client.post(first + generic + "/connect").status_code == 409
        connector = f"/connectors/local-agent/{device_id}"
        suffix = connector + "/inventory"
        assert client.get(second + suffix).status_code == 404
        inventory = client.get(first + suffix)
        assert inventory.status_code == 200 and "snapshot" in inventory.json()["capabilities"]
        assert worker.state["device_session_token"] not in inventory.text
        device = f"{first}/devices/{device_id}"
        grant = client.post(device + "/grants", json={
            "canonical_root": str(source), "capabilities": ["READ_PROJECT"],
        }).json()["grant_id"]
        instances = client.get(first + "/connectors/instances", params={"include_all": True}).json()
        agent = next(row for row in instances if row["target_id"] == device_id)
        assert agent["status"] == "active" and "local-agent.project.snapshot" in agent["capabilities"]
        assert all(row["target_id"] != device_id for row in
                   client.get(second + "/connectors/instances", params={"include_all": True}).json())
        operation = client.post(device + "/operations", json={
            "operation_type": "snapshot", "grant_id": grant,
        }).json()["operation_id"]
        worker.poll_once(include_env=False)
        snapshot = client.get(first + connector + "/snapshot")
        assert snapshot.status_code == 200, snapshot.text
        assert snapshot.json()["paths"] == ["README.md"] and snapshot.json()["operation_id"] == operation
        assert "unsent content" not in snapshot.text
        state = client.get(device + "/operations/" + operation).json()
        result_endpoint = f"/devices/{device_id}/operations/{operation}/result"
        credentials = {"Authorization": "Bearer " + worker.state["device_session_token"]}
        returned = {"status": state["status"], **state["result"]}
        assert client.post(result_endpoint, headers=credentials, json=returned).status_code == 200
        assert client.post(result_endpoint, headers=credentials, json={**returned, "status": "FAILED"}).status_code == 409
        project = next(item for item in client.get(first + "/projects").json() if item["name"].startswith("local:"))
        local_project = first + "/projects/" + project["id"]
        assert client.get(local_project + "/intelligence").json()["files_count"] == 1
        with app.state.database.begin() as db:
            db.get(ProjectSourceRecord, project["active_source_id"]).local_grant_id = None
        assert client.get(local_project + "/intelligence").json()["files_count"] == 1
        outstanding = client.post(device + "/operations", json={
            "operation_type": "snapshot", "grant_id": grant,
        }).json()["operation_id"]
        claimed = client.post(f"/devices/{device_id}/heartbeat", headers=credentials, json={}).json()["queued_operations"]
        assert any(item["id"] == outstanding for item in claimed)
        assert client.post(device + f"/grants/{grant}/revoke").status_code == 200
        withheld = client.post(f"/devices/{device_id}/operations/{outstanding}/result", headers=credentials, json=returned)
        assert withheld.status_code == 200 and withheld.json()["status"] == "BLOCKED"
        assert client.get(device + "/operations/" + operation).status_code == 404
        assert client.get(local_project + "/intelligence").json()["files_count"] == 0
        assert client.get(first + connector + "/snapshot").status_code == 404
        assert client.post(first + generic + "/revoke").json()["status"] == "revoked"
        assert client.get(first + suffix).status_code == 404


def test_knowledge_connection_revocation_survives_restart(tmp_path):
    url = f"sqlite:///{tmp_path / 'knowledge-connections.sqlite3'}"
    with TestClient(create_app(url), headers={"Origin": ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "knowledge-connector@example.test", "password": "fixture-knowledge-password",
        }).status_code == 201
        first = "/workspaces/" + client.post("/workspaces", json={"name": "First"}).json()["id"]
        second = "/workspaces/" + client.post("/workspaces", json={"name": "Second"}).json()["id"]
        catalogue = "/knowledge/catalogue?q=Kubernetes"
        lookup = "/knowledge/kubernetes"
        connection = "/connectors/knowledge/"
        assert client.get(first + catalogue).status_code == 200
        assert client.get(first + lookup).status_code == 200
        target = first.rsplit("/", 1)[-1]
        endpoint = first + "/connectors/instances/knowledge/" + target
        assert client.get(endpoint).json()["target_id"] == target
        assert client.post(second + "/connectors/instances/knowledge/" + target + "/revoke").status_code == 404
        response = client.post(endpoint + "/revoke")
        assert response.status_code == 200 and response.json()["status"] == "revoked"
        assert response.json()["capabilities"] == []
        assert client.get(first + catalogue).status_code == 403
        assert client.get(first + lookup).status_code == 403
        assert client.get(second + lookup).status_code == 200
        assert client.get(second + catalogue).status_code == 200
        cookies = dict(client.cookies)

    with TestClient(create_app(url), headers={"Origin": ORIGIN}, cookies=cookies) as client:
        rows = client.get(first + "/connectors/instances", params={"include_all": True}).json()
        assert len(rows) == 1 and rows[0]["status"] == "revoked" and rows[0]["target_kind"] == "workspace"
        assert client.get(first + catalogue).status_code == 403
        connected = client.post(first + connection + "connect")
        assert connected.status_code == 200 and connected.json()["availability"] == "available"
        assert client.get(first + catalogue).status_code == 200
