"""M63.1 Chat Tools: per-conversation connector inclusion and exclusion."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import Project

MENTOR = "https://mage.example.test"
PASSWORD = "fixture-chat-tools-password"


def _responder(seen):
    def responder(request):
        seen["api_key"] = request.url.params.get("api_key")
        if request.url.path.endswith("/api/pipelines"):
            return httpx.Response(200, json={"pipelines": [{"uuid": "p1", "name": "orders", "blocks": []}]})
        if request.url.path.endswith("/api/pipeline_runs"):
            return httpx.Response(200, json={"pipeline_runs": [{"id": 9001, "status": "success"}]})
        return httpx.Response(200, json={})

    return responder


def _setup(tmp_path, monkeypatch, email):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    seen: dict[str, str] = {}
    app = app_module.create_app(f"sqlite:///{tmp_path / 'chat-tools.sqlite3'}")
    app.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
    workspace = client.post("/workspaces", json={"name": "ChatTools"}).json()["id"]
    assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
    base = f"/workspaces/{workspace}/projects/lab/mage/connections"
    created = client.post(base, json={"api_server": MENTOR, "display_name": "Mage", "api_key": "tool-secret"}).json()
    connection = created["connection_id"]
    assert client.post(base + "/" + connection + "/verify").status_code == 200
    assert client.post(base + "/" + connection + "/grants",
                       json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.list"]}).status_code == 201
    return client, workspace, connection, seen


def _scripted(connection):
    return ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
        AIMessage(content="", tool_calls=[{"id": "l", "name": "invoke_connector_read", "args": {
            "capability_id": "mage.pipeline.list", "arguments": {}, "instance_id": connection, "schema_version": 1}}]),
    ])


def _run(client, workspace, monkeypatch, scripted, **extra):
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
    resp = client.post(f"/workspaces/{workspace}/agent/run",
                       json={"question": "List authorized pipelines", "project_id": "lab", **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_chat_tools_exclusion_removes_connector(tmp_path, monkeypatch):
    client, workspace, connection, _seen = _setup(tmp_path, monkeypatch, "tools-exclude@example.test")
    try:
        body = _run(client, workspace, monkeypatch, _scripted(connection),
                    exclude_connection_ids=[connection])
        assert not any(t["tool_name"] == "mage.pipeline.list" and t["allowed"] for t in body["tool_calls"]), body
        assert any(t["tool_name"] == "connector.invoke_read" and not t["allowed"] for t in body["tool_calls"]), body
        assert "p1" not in body["answer"]
    finally:
        client.__exit__(None, None, None)


def test_chat_tools_unrelated_exclusion_keeps_connector(tmp_path, monkeypatch):
    client, workspace, connection, _seen = _setup(tmp_path, monkeypatch, "tools-include@example.test")
    try:
        body = _run(client, workspace, monkeypatch, _scripted(connection),
                    exclude_connection_ids=["00000000000000000000000000000000"])
        assert any(t["tool_name"] == "mage.pipeline.list" and t["allowed"] for t in body["tool_calls"]), body
        assert "p1" in body["answer"]
    finally:
        client.__exit__(None, None, None)
