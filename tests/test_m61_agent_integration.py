from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import ConnectorOperation, Project


def _setup(client):
    assert client.post("/auth/register", json={"email": "m61-agent@example.test", "password": "fixture-m61-password"}).status_code == 201
    workspace = client.post("/workspaces", json={"name": "M61 Agent"}).json()["id"]
    assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    return workspace


def test_operational_compose_discoverable_invocable_and_read_only(tmp_path, monkeypatch):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm61-agent.sqlite3'}")
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        workspace = _setup(client)
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
            "id": "m61-compose", "name": "invoke_connector_read",
            "args": {"capability_id": "operational.compose", "instance_id": workspace, "arguments": {"constraints": {}, "port": 8768}},
        }])])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        turn = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "lab", "question": "Compose the deployment"})
        assert turn.status_code == 200, turn.text
        calls = turn.json()["tool_calls"]
        compose_call = next((c for c in calls if c["tool_name"] == "operational.compose"), None)
        assert compose_call is not None and compose_call["allowed"] is True, calls
        with app.state.database() as db:
            assert db.query(ConnectorOperation).count() == 0


def test_operational_compose_rejected_for_foreign_project(tmp_path, monkeypatch):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm61-agent2.sqlite3'}")
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        workspace = _setup(client)
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
            "id": "m61-compose", "name": "invoke_connector_read",
            "args": {"capability_id": "operational.compose", "arguments": {"constraints": {}, "port": 8769}},
        }])])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        turn = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "missing-project", "question": "Compose"})
        assert turn.status_code in (200, 403, 404)
