"""M61.1 scoped Mage agent reads through the real Deep Agents runtime graph."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import Project

MENTOR = "https://mage.example.test"
PASSWORD = "fixture-mage-agent-password"


def _responder(seen):
    def responder(request):
        path = request.url.path
        seen["api_key"] = request.url.params.get("api_key")
        if path.endswith("/api/pipelines"):
            return httpx.Response(200, json={
                "pipelines": [{"uuid": "p1", "name": "orders", "blocks": []},
                              {"uuid": "p2", "name": "payments", "blocks": []}]})
        if path.endswith("/api/pipelines/p1"):
            return httpx.Response(200, json={"pipeline": {"uuid": "p1", "name": "orders", "blocks": [{"type": "loader"}]}})
        if path.endswith("/api/pipeline_runs"):
            return httpx.Response(200, json={"pipeline_runs": [{"id": 9001, "status": "success"}]})
        return httpx.Response(200, json={})

    return responder


def _setup(tmp_path, monkeypatch, email):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    seen: dict[str, str] = {}
    app = app_module.create_app(f"sqlite:///{tmp_path / 'agent.sqlite3'}")
    app.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
    workspace = client.post("/workspaces", json={"name": "MageAgent"}).json()["id"]
    assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
    base = f"/workspaces/{workspace}/projects/lab/mage/connections"
    created = client.post(base, json={"api_server": MENTOR, "display_name": "MageAgent", "api_key": "agent-secret"}).json()
    connection = created["connection_id"]
    assert client.post(base + "/" + connection + "/verify").status_code == 200
    return client, workspace, connection, base, seen


def _run(client, workspace, scripted, monkeypatch):
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
    resp = client.post(f"/workspaces/{workspace}/agent/run", json={"question": "Inspect the orders pipeline", "project_id": "lab"})
    assert resp.status_code == 200, resp.text
    return resp.json()["tool_calls"]


def test_agent_scoped_mage_inspect_with_grant(tmp_path, monkeypatch):
    client, workspace, connection, base, seen = _setup(tmp_path, monkeypatch, "agent-inspect@example.test")
    try:
        assert client.post(base + "/" + connection + "/grants",
                           json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]}).status_code == 201
        scripted = ScriptedToolChatModel(script=[
            AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
            AIMessage(content="", tool_calls=[{"id": "i", "name": "invoke_connector_read", "args": {
                "capability_id": "mage.pipeline.inspect", "arguments": {"pipeline_uuid": "p1"},
                "instance_id": connection, "schema_version": 1}}]),
        ])
        calls = _run(client, workspace, scripted, monkeypatch)
        assert any(t["tool_name"] == "mage.pipeline.inspect" and t["allowed"] for t in calls), calls
        # Credential resolved through the production broker from durable storage.
        assert seen.get("api_key") == "agent-secret"
    finally:
        client.__exit__(None, None, None)


def test_agent_denied_foreign_pipeline(tmp_path, monkeypatch):
    client, workspace, connection, base, _seen = _setup(tmp_path, monkeypatch, "agent-deny@example.test")
    try:
        # Grant authorizes p1 only.
        assert client.post(base + "/" + connection + "/grants",
                           json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]}).status_code == 201
        scripted = ScriptedToolChatModel(script=[
            AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
            AIMessage(content="", tool_calls=[{"id": "i", "name": "invoke_connector_read", "args": {
                "capability_id": "mage.pipeline.inspect", "arguments": {"pipeline_uuid": "p2"},
                "instance_id": connection, "schema_version": 1}}]),
        ])
        calls = _run(client, workspace, scripted, monkeypatch)
        assert any(t["tool_name"] == "mage.pipeline.inspect" and not t["allowed"] for t in calls), calls
    finally:
        client.__exit__(None, None, None)


def test_agent_list_filtered_to_granted_pipelines(tmp_path, monkeypatch):
    client, workspace, connection, base, _seen = _setup(tmp_path, monkeypatch, "agent-list@example.test")
    try:
        assert client.post(base + "/" + connection + "/grants",
                           json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]}).status_code == 201
        scripted = ScriptedToolChatModel(script=[
            AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
            AIMessage(content="", tool_calls=[{"id": "l", "name": "invoke_connector_read", "args": {
                "capability_id": "mage.pipeline.list", "arguments": {}, "instance_id": connection, "schema_version": 1}}]),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
        resp = client.post(f"/workspaces/{workspace}/agent/run", json={"question": "List authorized pipelines", "project_id": "lab"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert any(t["tool_name"] == "mage.pipeline.list" and t["allowed"] for t in body["tool_calls"]), body
        answer = body["answer"]
        assert "p1" in answer
        assert "p2" not in answer
    finally:
        client.__exit__(None, None, None)
