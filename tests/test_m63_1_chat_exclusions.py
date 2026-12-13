"""M63.1 Chat Tools: stable identity exclusions across every connector path."""

from __future__ import annotations

import json
import time

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation import github
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.store import (
    EnrolledDevice,
    LocalDirectoryGrant,
    Project,
    ProjectSourceRecord,
    Repository,
    Session,
    User,
)
from foundation.v3 import mcp_manifest_connector as mcp_connector
from foundation.v3.project_manifest_connector import CAPABILITY_ID as MANIFEST_CAP
from foundation.v3.project_manifest_connector import CONNECTOR_ID as MANIFEST_CONNECTOR
from foundation.v3.tech_knowledge import ResearchEvidenceRecord, TechnologyKnowledgeStore

PASSWORD = "fixture-chat-exclusions-password"
KNOWLEDGE = "knowledge.evidence.search"


def _capture(script, captured, extras=None):
    class CaptureScript(ScriptedToolChatModel):
        def _generate(self, messages, **kwargs):
            for item in messages:
                if isinstance(item, ToolMessage):
                    try:
                        captured[item.tool_call_id] = json.loads(item.content)
                    except ValueError:
                        captured[item.tool_call_id] = item.content
            if extras and extras(messages, captured):
                return extras(messages, captured)
            return super()._generate(messages, **kwargs)

    return CaptureScript(script=list(script))


def _setup(tmp_path, monkeypatch, name):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    app = app_module.create_app(f"sqlite:///{tmp_path / (name + '.sqlite3')}")
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    assert client.post("/auth/register", json={
        "email": f"{name}@example.test", "password": PASSWORD,
    }).status_code == 201
    workspace = client.post("/workspaces", json={"name": name}).json()["id"]
    assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    with app.state.database() as db:
        user_id = db.scalar(select(User.id))
    return app, client, workspace, user_id


def _project(app, workspace, project_id="lab", snapshot=None):
    now = int(time.time())
    payload = snapshot or [{"path": "pyproject.toml", "text": '[project]\nrequires-python = ">=3.11,<3.14"\n'}]
    with app.state.database.begin() as db:
        db.add(Project(id=project_id, workspace_id=workspace, name=project_id,
                       active_source_id=f"{project_id}-source", created_at=now, updated_at=now))
        db.flush()
        db.add(ProjectSourceRecord(
            id=f"{project_id}-source", project_id=project_id, workspace_id=workspace,
            source_type="git_repository", label=project_id, provider="github", commit_sha="a" * 40,
            created_at=now, updated_at=now, snapshot_json=json.dumps(payload),
        ))


def _connect(client, workspace, connector_id, project_id="lab"):
    response = client.post(f"/workspaces/{workspace}/connectors/instances/{connector_id}/{project_id}/connect")
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _run_agent(client, workspace, monkeypatch, model, **body):
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
    response = client.post(f"/workspaces/{workspace}/agent/run",
                           json={"question": "Inspect the connected tools", **body})
    assert response.status_code == 200, response.text
    return response.json()


def _capability_ids(captured, call_id):
    return {item["capability_id"] for item in captured[call_id].get("capabilities", [])}


def test_project_connector_exclusion_hides_discovery_and_invocation(tmp_path, monkeypatch):
    app, client, workspace, _user = _setup(tmp_path, monkeypatch, "manifest-exclusion")
    try:
        _project(app, workspace)
        instance = _connect(client, workspace, MANIFEST_CONNECTOR)
        base = f"/workspaces/{workspace}"
        invoke_body = {"connector_id": MANIFEST_CONNECTOR, "instance_id": instance, "project_id": "lab",
                       "capability_id": MANIFEST_CAP, "arguments": {}}
        assert client.post(base + "/connectors/invoke", json=invoke_body).status_code == 200

        captured = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads",
                                               "args": {"connector_id": MANIFEST_CONNECTOR}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": MANIFEST_CAP, "instance_id": instance, "schema_version": 1, "arguments": {}}}]),
        ], captured)
        body = _run_agent(client, workspace, monkeypatch, model, project_id="lab",
                          exclude_connection_ids=[MANIFEST_CONNECTOR])
        assert MANIFEST_CAP not in _capability_ids(captured, "discover")
        assert any(call["tool_name"] == "connector.invoke_read" and not call["allowed"]
                   for call in body["tool_calls"]), body
        assert captured["invoke"]["status"] == "blocked"
        # The direct API still authorizes from explicit grants; exclusion is a chat preference only.
        assert client.post(base + "/connectors/invoke", json=invoke_body).status_code == 200
    finally:
        client.__exit__(None, None, None)


def test_mcp_project_exclusion_blocks_all_discovery_and_invocation(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    app, client, workspace, _user = _setup(tmp_path, monkeypatch, "mcp-exclusion")
    try:
        _project(app, workspace)
        instance = _connect(client, workspace, mcp_connector.CONNECTOR_ID)
        base = f"/workspaces/{workspace}"
        direct = {"connector_id": mcp_connector.CONNECTOR_ID, "instance_id": instance, "project_id": "lab",
                  "capability_id": mcp_connector.CAPABILITY_ID, "arguments": {}}
        assert client.post(base + "/connectors/invoke", json=direct).status_code == 200

        captured = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "mcp-tool", "name": "discover_mcp_capabilities", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads",
                                               "args": {"connector_id": mcp_connector.CONNECTOR_ID}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": mcp_connector.CAPABILITY_ID, "instance_id": instance,
                "schema_version": 1, "arguments": {}}}]),
        ], captured)
        body = _run_agent(client, workspace, monkeypatch, model, project_id="lab",
                          exclude_connection_ids=[mcp_connector.CONNECTOR_ID])
        assert captured["mcp-tool"]["operations"] == []
        assert mcp_connector.CAPABILITY_ID not in _capability_ids(captured, "discover")
        assert any(call["tool_name"] == "connector.invoke_read" and not call["allowed"]
                   for call in body["tool_calls"]), body
        assert captured["invoke"]["status"] == "blocked"
        assert client.post(base + "/connectors/invoke", json=direct).status_code == 200
    finally:
        client.__exit__(None, None, None)


def test_knowledge_exclusion_removes_offer_and_alternate_discovery(tmp_path, monkeypatch):
    app, client, workspace, _user = _setup(tmp_path, monkeypatch, "knowledge-exclusion")
    try:
        _project(app, workspace)
        current = int(time.time())
        TechnologyKnowledgeStore(session_factory=app.state.database).add_evidence(ResearchEvidenceRecord(
            evidence_id="knowledge-fixture", technology="python", workspace_id=workspace,
            source_url="https://docs.python.org/3/", source_type="official_documentation",
            retrieved_at=current, last_verified_at=current, content_hash="fixture",
            excerpt="Python runtime evidence from fixture storage.",
        ))
        captured = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "caps", "name": "discover_capabilities", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "search", "name": "search_persisted_knowledge",
                                               "args": {"query": "Python"}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": KNOWLEDGE, "schema_version": 1, "arguments": {"query": "Python"}}}]),
        ], captured)
        body = _run_agent(client, workspace, monkeypatch, model, project_id="lab",
                          exclude_connection_ids=["knowledge"])
        assert KNOWLEDGE not in _capability_ids(captured, "discover")
        assert KNOWLEDGE not in {item["capability_id"] for item in captured["caps"]["capabilities"]}
        assert captured["search"]["status"] == "blocked"
        assert captured["invoke"]["status"] == "blocked"
        assert any(call["tool_name"] == "connector.invoke_read" and not call["allowed"]
                   for call in body["tool_calls"]), body
    finally:
        client.__exit__(None, None, None)


def test_github_inventory_exclusion_removes_offer(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    app, client, workspace, user_id = _setup(tmp_path, monkeypatch, "github-exclusion")
    try:
        with app.state.database.begin() as db:
            db.add(Repository(
                id="repo", workspace_id=workspace, connected_by=user_id, github_id=42, installation_id=7,
                name="example/project", revoked=False, commit="a" * 40, head_epoch=1, needs_index=False,
                partial_index=False,
            ))
            session_row = db.scalar(select(Session))
            session_row.github_token = app_module.seal("fixture-github-token")
        monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 42}]))

        baseline = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads", "args": {}}]),
        ], baseline)
        _run_agent(client, workspace, monkeypatch, model, repository_id="repo")
        assert "github.snapshot.inventory" in _capability_ids(baseline, "discover")
        github_offer = next(item for item in baseline["discover"]["capabilities"]
                            if item["capability_id"] == "github.snapshot.inventory")
        assert github_offer["tool_key"] == "github:repo"

        captured = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": "github.snapshot.inventory", "schema_version": 1, "arguments": {}}}]),
        ], captured)
        body = _run_agent(client, workspace, monkeypatch, model, repository_id="repo",
                          exclude_connection_ids=["github:repo"])
        assert "github.snapshot.inventory" not in _capability_ids(captured, "discover")
        assert any(call["tool_name"] == "connector.invoke_read" and not call["allowed"]
                   for call in body["tool_calls"]), body
    finally:
        client.__exit__(None, None, None)


def test_local_agent_inventory_exclusion_and_environment_discovery(tmp_path, monkeypatch):
    app, client, workspace, user_id = _setup(tmp_path, monkeypatch, "local-agent-exclusion")
    try:
        _project(app, workspace)
        now = int(time.time())
        with app.state.database.begin() as db:
            db.add(EnrolledDevice(
                id="device-fixture", workspace_id=workspace, enrolled_by=user_id,
                display_name="Fixture workstation", os_family="Windows", arch="x64", agent_version="1.0",
                session_hash="fixture", session_expires_at=now + 3600, capabilities_json="[]",
                environment_json="{}", status="online", last_seen_at=now, created_at=now,
            ))
            db.add(LocalDirectoryGrant(
                id="grant-fixture", device_id="device-fixture", workspace_id=workspace, project_id="lab",
                canonical_root=str(tmp_path), allowed_ops_json='["READ_PROJECT"]', grant_revision=1,
                expires_at=now + 3600, revoked=False, created_at=now,
            ))

        baseline = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads",
                                               "args": {"connector_id": "local-agent"}}]),
        ], baseline)
        _run_agent(client, workspace, monkeypatch, model, project_id="lab")
        assert "local-agent.device.inventory" in _capability_ids(baseline, "discover")
        local_offer = next(item for item in baseline["discover"]["capabilities"]
                           if item["capability_id"] == "local-agent.device.inventory")
        assert local_offer["tool_key"] == "device:device-fixture"

        captured = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads",
                                               "args": {"connector_id": "local-agent"}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": "local-agent.device.inventory", "instance_id": "device-fixture",
                "schema_version": 1, "arguments": {"include_capabilities": False}}}]),
        ], captured)
        body = _run_agent(client, workspace, monkeypatch, model, project_id="lab",
                          exclude_connection_ids=["device:device-fixture"])
        assert "local-agent.device.inventory" not in _capability_ids(captured, "discover")
        assert any(call["tool_name"] == "connector.invoke_read" and not call["allowed"]
                   for call in body["tool_calls"]), body
        assert captured["invoke"]["status"] == "blocked"

        ctx = ToolRuntimeContext(
            workspace_id=workspace, local_devices=[{"id": "device-fixture", "display_name": "Fixture workstation"}],
            excluded_tool_keys={"device:device-fixture"},
        )
        discovered = json.loads(build_governed_tools(ctx)["discover_local_environment"].invoke({}))
        assert discovered["devices"] == []
    finally:
        client.__exit__(None, None, None)


def _sse_event(text, name):
    for block in text.split("\n\n"):
        lines = block.strip().splitlines()
        if lines and lines[0] == f"event: {name}":
            data = next((line[6:] for line in lines if line.startswith("data: ")), "{}")
            return json.loads(data)
    return {}


def test_chat_conversation_applies_request_exclusions(tmp_path, monkeypatch):
    app, client, workspace, _user = _setup(tmp_path, monkeypatch, "chat-exclusion")
    try:
        _project(app, workspace)
        instance = _connect(client, workspace, MANIFEST_CONNECTOR)

        first = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads", "args": {}}]),
        ], first)
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        created = client.post(f"/workspaces/{workspace}/chat", json={
            "question": "List connector tools", "project_id": "lab", "use_agent_runtime": True,
            "new_conversation": True,
        })
        assert created.status_code == 200, created.text
        conversation_id = _sse_event(created.text, "done")["conversation_id"]
        assert MANIFEST_CAP in _capability_ids(first, "discover")

        second = {}
        model = _capture([
            AIMessage(content="", tool_calls=[{"id": "discover", "name": "discover_connector_reads", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "invoke", "name": "invoke_connector_read", "args": {
                "capability_id": MANIFEST_CAP, "instance_id": instance, "schema_version": 1, "arguments": {}}}]),
        ], second)
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        followup = client.post(f"/workspaces/{workspace}/chat", json={
            "question": "List connector tools again", "conversation_id": conversation_id,
            "use_agent_runtime": True, "exclude_connection_ids": [MANIFEST_CONNECTOR],
        })
        assert followup.status_code == 200, followup.text
        assert MANIFEST_CAP not in _capability_ids(second, "discover")
        assert '"name": "connector.invoke_read"' in followup.text
        assert '"allowed": false' in followup.text
    finally:
        client.__exit__(None, None, None)


def test_agent_resume_honors_project_context_and_exclusions(tmp_path, monkeypatch):
    app, client, workspace, _user = _setup(tmp_path, monkeypatch, "resume-exclusion")
    try:
        _project(app, workspace)
        _connect(client, workspace, MANIFEST_CONNECTOR)
        interrupt_model = ScriptedToolChatModel(script=[
            AIMessage(content="", tool_calls=[{"id": "draft", "name": "draft_governed_plan",
                                               "args": {"objective": "Review connectors",
                                                        "steps_summary": "1. Inspect connectors",
                                                        "risk_level": "R1"}}]),
            AIMessage(content="", tool_calls=[{"id": "exec", "name": "execute_governed_plan_step",
                                               "args": {"plan_digest": "pending", "step_summary": "Apply",
                                                        "dry_run": False}}]),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: interrupt_model)
        paused = client.post(f"/workspaces/{workspace}/agent/run",
                            json={"question": "Plan the connector review", "project_id": "lab"})
        assert paused.status_code == 200, paused.text
        assert paused.json()["interrupted"] is True
        thread_id = paused.json()["thread_id"]

        captured = {}
        resume_model = _capture([], captured, extras=lambda messages, seen: (
            ChatResult(generations=[ChatGeneration(message=AIMessage(content="Resume verified."))])
            if any(isinstance(item, ToolMessage) and item.tool_call_id == "resume-discover" for item in messages)
            else ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                "id": "resume-discover", "name": "discover_connector_reads", "args": {},
            }]))])
        ))
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: resume_model)
        resumed = client.post(f"/workspaces/{workspace}/agent/resume", json={
            "thread_id": thread_id, "decision": "reject", "project_id": "lab",
            "exclude_connection_ids": ["knowledge"],
        })
        assert resumed.status_code == 200, resumed.text
        offered = _capability_ids(captured, "resume-discover")
        assert MANIFEST_CAP in offered
        assert KNOWLEDGE not in offered
    finally:
        client.__exit__(None, None, None)
