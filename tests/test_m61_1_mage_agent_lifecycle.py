"""M61.1 Task 3: same-thread governed Mage lifecycle via actual Deep Agents tools."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import (
    ArtifactBundleRecord,
    MageProposalRecord,
    Project,
    ProjectSourceRecord,
    RequirementsProfileRecord,
)
from foundation.v3.mage_controlled import DEFAULT_STATE, _write

PASSWORD = "fixture-mage-agent-life-password"
EMAIL = "mage-agent-life@example.test"


def test_same_thread_governed_mage_lifecycle(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    state = tmp_path / "mage_state.json"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(state))
    _write(state, dict(DEFAULT_STATE))
    app = app_module.create_app(f"sqlite:///{tmp_path / 'agentlife.sqlite3'}")
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    try:
        assert client.post("/auth/register", json={"email": EMAIL, "password": PASSWORD}).status_code == 201
        ws = client.post("/workspaces", json={"name": "AgentLife"}).json()["id"]
        assert client.put(f"/workspaces/{ws}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=ws, name="Lab", created_at=1, updated_at=1, active_source_id="src1"))
            db.add(ProjectSourceRecord(id="src1", project_id="lab", workspace_id=ws, source_type="upload", label="seed", commit_sha="rev1", created_at=1, updated_at=1, snapshot_json=json.dumps([{"path": "README.md", "blob": "b", "text": "# DataOps pipeline project\n"}])))
        base = f"/workspaces/{ws}/projects/lab/mage/connections"
        conn = client.post(base, json={"api_server": "https://mage.example.test", "display_name": "Life", "api_key": "life"}).json()["connection_id"]
        assert client.post(base + "/" + conn + "/verify").status_code == 200
        # Read grant (inspect/runs) + execution grant.
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/grants",
                           json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect", "mage.pipeline.runs.list"]}).status_code == 201
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants",
                           json={"pipeline_uuid": "p1"}).status_code == 201

        script = [
            AIMessage(content="", tool_calls=[{"id": "d", "name": "discover_connector_reads", "args": {"connector_id": "mage"}}]),
            AIMessage(content="", tool_calls=[{"id": "i", "name": "invoke_connector_read", "args": {
                "capability_id": "mage.pipeline.inspect", "arguments": {"pipeline_uuid": "p1"},
                "instance_id": conn, "schema_version": 1}}]),
            AIMessage(content="", tool_calls=[{"id": "r", "name": "invoke_connector_read", "args": {
                "capability_id": "mage.pipeline.runs.list", "arguments": {"pipeline_uuid": "p1"},
                "instance_id": conn, "schema_version": 1}}]),
            AIMessage(content="", tool_calls=[{"id": "e", "name": "run_engineering_recommendation", "args": {"user_message": "Recommend a DataOps pipeline"}}]),
            AIMessage(content="", tool_calls=[{"id": "a", "name": "get_artifact_evidence", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "p", "name": "prepare_mage_pipeline_run", "args": {
                "pipeline_uuid": "p1", "schedule_id": "7", "variables_json": "{\"w\": \"daily\"}", "connection_id": conn}}]),
        ]
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: ScriptedToolChatModel(script=script))
        first = client.post(f"/workspaces/{ws}/agent/run", json={"question": "Inspect the pipeline and prepare a reviewed Mage run", "project_id": "lab", "thread_id": "t-life"})
        assert first.status_code == 200, first.text
        # Agent prepared a real proposal via the actual tool (not direct HTTP), and no provider effect yet.
        with app.state.database.begin() as db:
            prop = db.scalar(select(MageProposalRecord).where(MageProposalRecord.workspace_id == ws, MageProposalRecord.project_id == "lab"))
            prop_id = prop.id if prop is not None else None
            prop_status = prop.status if prop is not None else None
        assert prop_id is not None and prop_status == "PROPOSED", first.json()
        assert json.loads(state.read_text())["trigger_count"] == 0
        listed = client.get(f"/workspaces/{ws}/projects/lab/mage/proposals").json()["proposals"]
        assert any(item["proposal_id"] == prop_id for item in listed)
        with app.state.database.begin() as db:
            has_req = db.scalar(select(RequirementsProfileRecord).where(
                RequirementsProfileRecord.workspace_id == ws, RequirementsProfileRecord.project_id == "lab")) is not None
            bundle = db.scalar(select(ArtifactBundleRecord).where(
                ArtifactBundleRecord.workspace_id == ws, ArtifactBundleRecord.project_id == "lab"))
            has_bundle = bundle is not None and bundle.bundle_json != "{}"
        assert has_req, "agent engineering must persist requirements"
        assert has_bundle, "agent engineering must persist an artifact bundle"

        # Owner approves + enqueues via HTTP, worker executes (outside agent authority).
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop_id}/approve").status_code == 200
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop_id}/enqueue",
                           json={"operation_id": "oplife", "trigger_token": "trigger-secret-sentinel-7f3c9a"}).status_code == 201
        assert app.state.run_mage_pipeline_run("oplife", "w")["status"] == "EXECUTED"

        # Same thread retrieves the durable receipt via an actual tool.
        script2 = [
            AIMessage(content="", tool_calls=[{"id": "g", "name": "get_mage_operation_receipt", "args": {"operation_id": "oplife"}}]),
        ]
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: ScriptedToolChatModel(script=script2))
        second = client.post(f"/workspaces/{ws}/agent/run", json={"question": "Show the execution receipt", "project_id": "lab", "thread_id": "t-life"})
        assert second.status_code == 200, second.text
        assert second.json()["thread_id"] == "t-life"
        assert "EXECUTED" in second.json()["answer"]
        assert "trigger-secret-sentinel-7f3c9a" not in second.json()["answer"]
    finally:
        client.__exit__(None, None, None)

