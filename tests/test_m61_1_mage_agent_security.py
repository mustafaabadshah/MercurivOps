"""M61.1 Task 3 residual: agent security (scoping, revocation, no self-approval, no secret leak)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import MageProposalRecord, Project
from foundation.v3.mage_controlled import DEFAULT_STATE, _write

PASSWORD = "fixture-mage-agent-sec-password"


def _app(tmp_path, monkeypatch, tag):
    vault = tmp_path / f"vault_{tag}"
    state = tmp_path / f"state_{tag}.json"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(state))
    _write(state, dict(DEFAULT_STATE))
    app = app_module.create_app(f"sqlite:///{tmp_path / (tag + '.sqlite3')}")
    return app, TestClient(app, headers={"Origin": app_module.ORIGIN}), state


def _user_ws(client, app, email, tag, project_id="lab"):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    ws = client.post("/workspaces", json={"name": tag}).json()["id"]
    assert client.put(f"/workspaces/{ws}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        db.add(Project(id=project_id, workspace_id=ws, name="Lab", created_at=1, updated_at=1))
    return ws


def _mage(client, ws, tag, project_id="lab"):
    base = f"/workspaces/{ws}/projects/{project_id}/mage/connections"
    conn = client.post(base, json={"api_server": "https://mage.example.test", "display_name": tag, "api_key": "s"}).json()["connection_id"]
    assert client.post(base + "/" + conn + "/verify").status_code == 200
    return conn


def _script(monkeypatch, calls):
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: ScriptedToolChatModel(script=calls))


def test_agent_receipt_foreign_workspace_denied(tmp_path, monkeypatch):
    app, client, _state = _app(tmp_path, monkeypatch, "secforeign")
    client.__enter__()
    try:
        ws1 = _user_ws(client, app, "owner1@example.test", "W1", "lab1")
        conn = _mage(client, ws1, "One", "lab1")
        client.post(f"/workspaces/{ws1}/projects/lab1/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = client.post(f"/workspaces/{ws1}/projects/lab1/mage/executions", json={"connection_id": conn, "pipeline_uuid": "p1", "schedule_id": "7"}).json()
        client.post(f"/workspaces/{ws1}/projects/lab1/mage/executions/{prop['proposal_id']}/approve")
        client.post(f"/workspaces/{ws1}/projects/lab1/mage/executions/{prop['proposal_id']}/enqueue", json={"operation_id": "opF", "trigger_token": "t"})
        assert app.state.run_mage_pipeline_run("opF", "w")["status"] == "EXECUTED"

        ws2 = _user_ws(client, app, "owner2@example.test", "W2", "lab2")
        _script(monkeypatch, [AIMessage(content="", tool_calls=[{"id": "g", "name": "get_mage_operation_receipt", "args": {"operation_id": "opF"}}])])
        res = client.post(f"/workspaces/{ws2}/agent/run", json={"question": "show receipt", "project_id": "lab2"})
        assert res.status_code == 200, res.text
        assert "not_found" in res.json()["answer"]
        assert "EXECUTED" not in res.json()["answer"]
    finally:
        client.__exit__(None, None, None)


def test_agent_prepare_requires_live_execution_grant(tmp_path, monkeypatch):
    app, client, _state = _app(tmp_path, monkeypatch, "secgrant")
    client.__enter__()
    try:
        ws = _user_ws(client, app, "owner3@example.test", "W3")
        conn = _mage(client, ws, "Three")
        grant = client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"}).json()
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/grants/{grant['grant_id']}/revoke").status_code == 200
        _script(monkeypatch, [AIMessage(content="", tool_calls=[{"id": "p", "name": "prepare_mage_pipeline_run", "args": {
            "pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{}", "connection_id": conn}}])])
        res = client.post(f"/workspaces/{ws}/agent/run", json={"question": "prepare", "project_id": "lab"})
        assert res.status_code == 200, res.text
        assert "blocked" in res.json()["answer"]
        with app.state.database.begin() as db:
            assert db.scalar(select(MageProposalRecord).where(MageProposalRecord.workspace_id == ws)) is None
    finally:
        client.__exit__(None, None, None)


def test_agent_prepare_is_proposal_not_self_approved_and_secret_free(tmp_path, monkeypatch):
    app, client, _state = _app(tmp_path, monkeypatch, "secprep")
    client.__enter__()
    try:
        ws = _user_ws(client, app, "owner4@example.test", "W4")
        conn = _mage(client, ws, "Four")
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        _script(monkeypatch, [AIMessage(content="", tool_calls=[{"id": "p", "name": "prepare_mage_pipeline_run", "args": {
            "pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{\"k\": \"v\"}", "connection_id": conn}}])])
        res = client.post(f"/workspaces/{ws}/agent/run", json={"question": "prepare", "project_id": "lab"})
        assert res.status_code == 200, res.text
        answer = res.json()["answer"]
        assert "prepared" in answer
        assert "api_key" not in answer.lower() and "token" not in answer.lower()
        with app.state.database.begin() as db:
            row = db.scalar(select(MageProposalRecord).where(MageProposalRecord.workspace_id == ws))
            assert row is not None and row.status == "PROPOSED" and row.approval_json is None
    finally:
        client.__exit__(None, None, None)

