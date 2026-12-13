"""M61.1 project-context propagation: /chat agent runtime binds the authoritative project."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import MageProposalRecord, Project, ProjectSourceRecord
from foundation.v3.mage_controlled import DEFAULT_STATE, _write

PASSWORD = "fixture-chat-ctx-password"
EMAIL = "chat-ctx@example.test"


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(tmp_path / "mage_state.json"))
    _write(tmp_path / "mage_state.json", dict(DEFAULT_STATE))
    app = app_module.create_app(f"sqlite:///{tmp_path / 'chatctx.sqlite3'}")
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    client.post("/auth/register", json={"email": EMAIL, "password": PASSWORD})
    ws = client.post("/workspaces", json={"name": "ChatCtx"}).json()["id"]
    assert client.put(f"/workspaces/{ws}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=ws, name="Lab", created_at=1, updated_at=1, active_source_id="src1"))
        db.add(ProjectSourceRecord(id="src1", project_id="lab", workspace_id=ws, source_type="upload", label="seed",
                                   commit_sha="rev1", created_at=1, updated_at=1,
                                   snapshot_json=json.dumps([{"path": "README.md", "blob": "b", "text": "# DataOps\n"}])))
    base = f"/workspaces/{ws}/projects/lab/mage/connections"
    conn = client.post(base, json={"api_server": "https://mage.example.test", "display_name": "Ctx", "api_key": "s"}).json()["connection_id"]
    assert client.post(base + "/" + conn + "/verify").status_code == 200
    client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/grants",
                json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect", "mage.pipeline.runs.list"]})
    client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
    script = [
        AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
        AIMessage(content="", tool_calls=[{"id": "i", "name": "invoke_connector_read", "args": {
            "capability_id": "mage.pipeline.inspect", "arguments": {"pipeline_uuid": "p1"}, "instance_id": conn, "schema_version": 1}}]),
        AIMessage(content="", tool_calls=[{"id": "p", "name": "prepare_mage_pipeline_run", "args": {
            "pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{}", "connection_id": conn}}]),
    ]
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: ScriptedToolChatModel(script=script))
    return app, client, ws


def test_chat_agent_binds_authoritative_project(tmp_path, monkeypatch):
    app, client, ws = _setup(tmp_path, monkeypatch)
    try:
        res = client.post(f"/workspaces/{ws}/chat", json={
            "question": "Inspect and prepare a Mage run", "project_id": "lab",
            "use_agent_runtime": True, "mode": "execute", "new_conversation": True,
        })
        assert res.status_code == 200, res.text
        with app.state.database.begin() as db:
            row = db.scalar(select(MageProposalRecord).where(MageProposalRecord.workspace_id == ws))
            project_id = row.project_id if row else None
        assert project_id == "lab", "proposal must be bound to the selected project"
    finally:
        client.__exit__(None, None, None)


def test_chat_agent_missing_project_does_not_persist(tmp_path, monkeypatch):
    app, client, ws = _setup(tmp_path, monkeypatch)
    try:
        res = client.post(f"/workspaces/{ws}/chat", json={
            "question": "Inspect and prepare a Mage run",
            "use_agent_runtime": True, "mode": "execute", "new_conversation": True,
        })
        assert res.status_code == 200, res.text
        with app.state.database.begin() as db:
            exists = db.scalar(select(MageProposalRecord).where(MageProposalRecord.workspace_id == ws)) is not None
        assert exists is False, "missing project context must fail closed (no proposal)"
    finally:
        client.__exit__(None, None, None)


def test_chat_agent_unauthorized_project_denied(tmp_path, monkeypatch):
    _app, client, ws = _setup(tmp_path, monkeypatch)
    try:
        res = client.post(f"/workspaces/{ws}/chat", json={
            "question": "Inspect and prepare a Mage run", "project_id": "not-in-workspace",
            "use_agent_runtime": True, "mode": "execute", "new_conversation": True,
        })
        assert res.status_code in (403, 404), res.text
    finally:
        client.__exit__(None, None, None)

