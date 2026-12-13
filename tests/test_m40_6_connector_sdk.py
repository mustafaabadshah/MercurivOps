import hashlib
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError
from sqlalchemy import update
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import Project, ProjectSourceRecord, WorkspaceConnectorSetting
from foundation.v3.connector_contract import ConnectorDefinition, ConnectorRegistry
from foundation.v3.project_manifest_connector import CAPABILITY_ID, CONNECTOR_ID, register_project_manifest
from foundation.v3.tech_knowledge import ResearchEvidenceRecord, TechnologyKnowledgeStore
from services.local_agent.agent import LocalAgentClient


def test_manifest_registration_fails_closed():
    registry = ConnectorRegistry()
    register_project_manifest(registry)
    adapter = registry.project_adapter(CONNECTOR_ID)
    definition = adapter.definition.model_dump()
    with pytest.raises(ValidationError):
        ConnectorDefinition.model_validate({**definition, "manifest_version": 2})
    with pytest.raises(ValueError):
        registry.register_project_read(adapter)
    operation = adapter.operations[0]
    with pytest.raises(ValueError):
        ConnectorRegistry().register(adapter.definition, (operation, operation))
    with pytest.raises(ValueError):
        ConnectorRegistry().register(adapter.definition.model_copy(update={"trust": "unreviewed"}), (operation,))


def test_registered_project_read_through_deep_agents_and_revocation(tmp_path, monkeypatch):
    manifest = tmp_path / "pyproject.toml"
    manifest.write_bytes(b'[project]\nname = "fixture-app"\nrequires-python = ">=3.11,<3.14"\n')
    snapshot = manifest.read_bytes()
    db_url = f"sqlite:///{tmp_path / 'sdk.sqlite3'}"
    app = app_module.create_app(db_url)
    origin = {"Origin": app_module.ORIGIN}
    tracked = {}
    with TestClient(app, headers=origin) as client:
        assert client.post("/auth/register", json={
            "email": "connector-sdk@example.test", "password": "disposable-sdk-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "SDK fixture"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        foreign = client.post("/workspaces", json={"name": "Foreign fixture"}).json()["id"]
        assert client.put(f"/workspaces/{foreign}/model", json={"provider": "local"}).status_code == 200
        base = f"/workspaces/{workspace}"
        current = int(time.time())
        with app.state.database.begin() as db:
            db.add(Project(id="fixture-project", workspace_id=workspace, name="fixture/app",
                           active_source_id="fixture-source", created_at=current, updated_at=current))
            db.flush()
            db.add(ProjectSourceRecord(
                id="fixture-source", project_id="fixture-project", workspace_id=workspace, source_type="git_repository",
                label="fixture/app", provider="github", commit_sha="a" * 40, created_at=current, updated_at=current,
                snapshot_json=json.dumps([{"path": "pyproject.toml", "text": snapshot.decode()}]),
            ))
        TechnologyKnowledgeStore(session_factory=app.state.database).add_evidence(ResearchEvidenceRecord(
            evidence_id="sdk-python-evidence", technology="python", workspace_id=workspace,
            source_url="https://docs.python.org/3/", source_type="official_documentation", retrieved_at=current,
            last_verified_at=current, content_hash="sdk-fixture", excerpt="Python runtime evidence from fixture storage.",
        ))
        endpoint = f"{base}/connectors/instances/{CONNECTOR_ID}/fixture-project"
        assert client.post(endpoint + "/connect", json={"credential_ref": "foreign"}).status_code == 422
        assert client.post(endpoint.replace(workspace, foreign) + "/connect").status_code == 404
        response = client.post(endpoint + "/connect")
        assert response.status_code == 200, response.text
        connection = response.json()
        assert connection["capabilities"] == [CAPABILITY_ID] and connection["permissions"] == ["project:read"]
        assert client.post(endpoint + "/connect").json()["id"] == connection["id"]
        invoke = f"{base}/connectors/invoke"
        body = {"connector_id": CONNECTOR_ID, "instance_id": connection["id"], "project_id": "fixture-project",
                "capability_id": CAPABILITY_ID, "arguments": {}}
        assert client.post(invoke, json={**body, "arguments": {"path": "../unrelated"}}).status_code == 422
        assert client.post(invoke, json={**body, "capability_id": "unknown.execute"}).status_code == 404
        receipt = client.post(invoke, json=body).json()
        assert receipt["result"]["requires_python"] == ">=3.11,<3.14"
        assert receipt["result"]["content_sha256"] == hashlib.sha256(snapshot).hexdigest()
        assert receipt["verification"] == "verified" and receipt["evidence"] == ["fixture-source"]

        def call(name, identity, arguments):
            return AIMessage(content="", tool_calls=[{"name": name, "id": identity, "args": arguments}])

        class DiscoveryScript(ScriptedToolChatModel):
            def _generate(self, messages, **kwargs):
                outputs = [item for item in messages if isinstance(item, ToolMessage)]
                for entry in outputs:
                    tracked[entry.tool_call_id] = json.loads(entry.content)
                if len(outputs) == 1:
                    selected = next(item for item in tracked["discover"]["capabilities"]
                                    if item["capability_id"] == CAPABILITY_ID)
                    self.script[1] = call("inspect_connector_read", "inspect", {
                        "capability_id": selected["capability_id"], "instance_id": selected["instance_id"],
                    })
                if len(outputs) == 2:
                    schema = tracked["inspect"]["operation"]
                    selected = next(item for item in tracked["discover"]["capabilities"] if item["capability_id"] == CAPABILITY_ID)
                    self.script[2] = call("invoke_connector_read", "manifest", {
                        "capability_id": schema["capability_id"], "instance_id": selected["instance_id"],
                        "schema_version": schema["schema_version"], "arguments": {},
                    })
                if len(outputs) == 4:
                    observed = tracked["manifest"]["result"]
                    knowledge = tracked["knowledge"]["result"]["matches"][0]["excerpt"]
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(
                        content=f"Python {observed['requires_python']} from {observed['path']}. {knowledge}",
                    ))])
                return super()._generate(messages, **kwargs)

        placeholder = AIMessage(content="")
        scripted = DiscoveryScript(script=[
            call("discover_connector_reads", "discover", {"objective": "Inspect Python requirement"}),
            placeholder, placeholder,
            call("invoke_connector_read", "knowledge", {
                "capability_id": "knowledge.evidence.search", "arguments": {"query": "Python"},
            }),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
        reply = client.post(base + "/agent/run", json={"question": "Inspect Python requirements and available knowledge",
                                                       "project_id": "fixture-project"})
        assert reply.status_code == 200, reply.text
        assert tracked["manifest"]["result"] == receipt["result"]
        assert "Python >=3.11,<3.14 from pyproject.toml." in reply.json()["answer"]
        assert "Python runtime evidence from fixture storage." in reply.json()["answer"]
        assert {item["tool_name"] for item in reply.json()["tool_calls"] if item["allowed"]} >= {
            CAPABILITY_ID, "knowledge.evidence.search",
        }
        audit = client.get(base + "/audit").json()
        assert any(item["action"] == CAPABILITY_ID and item["target"] == receipt["operation_id"] for item in audit)
        token = client.post(base + "/devices/enroll/start", json={"device_name": "Scoped fixture"}).json()["enrollment_token"]
        worker = LocalAgentClient(api_url="http://testserver", state_file=tmp_path / "agent.json",
                                  http_client=client, allowed_roots=(tmp_path,))
        device = worker.enroll(workspace_id=workspace, enrollment_token=token)["device_id"]
        device_path = f"{base}/devices/{device}"
        grant = client.post(device_path + "/grants", json={
            "canonical_root": str(tmp_path), "project_id": "fixture-project", "capabilities": ["READ_PROJECT"],
        }).json()["grant_id"]
        device_script = ScriptedToolChatModel(script=[
            call("discover_connector_reads", "device-discover", {"connector_id": "local-agent"}),
            call("invoke_connector_read", "device-inventory", {
                "capability_id": "local-agent.device.inventory", "instance_id": device,
                "arguments": {"include_capabilities": False},
            }),
        ])
        with monkeypatch.context() as model:
            model.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: device_script)
            device_args = {"question": "Check the connected device", "project_id": "fixture-project"}
            device_run = client.post(base + "/agent/run", json=device_args)
            assert device_run.status_code == 200, device_run.text
            assert '"capabilities": []' in device_run.json()["answer"]
            assert any(item["tool_name"] == "local-agent.device.inventory" and item["allowed"]
                       for item in device_run.json()["tool_calls"])
            assert client.post(f"{device_path}/grants/{grant}/revoke").status_code == 200
            after = client.post(base + "/agent/run", json=device_args)
            assert after.status_code == 200 and '"status": "blocked"' in after.json()["answer"]

        original = ConnectorRegistry.invoke_read

        def revoke_after_result(registry, *args, **kwargs):
            output = original(registry, *args, **kwargs)
            with app.state.database.begin() as db:
                db.execute(update(WorkspaceConnectorSetting).where(
                    WorkspaceConnectorSetting.workspace_id == workspace,
                    WorkspaceConnectorSetting.connector_id == CONNECTOR_ID,
                ).values(enabled=False, revision=WorkspaceConnectorSetting.revision + 1))
            return output

        with monkeypatch.context() as revoked:
            revoked.setattr(ConnectorRegistry, "invoke_read", revoke_after_result)
            denied = client.post(invoke, json=body)
            assert denied.status_code == 404 and "requires_python" not in denied.text
        assert client.get(endpoint).json()["status"] == "revoked"
        cookies = dict(client.cookies)

    with TestClient(app_module.create_app(db_url), headers=origin, cookies=cookies) as restarted:
        assert restarted.get(endpoint).json()["status"] == "revoked"
        assert restarted.post(invoke, json=body).status_code == 404
        reconnected = restarted.post(endpoint + "/connect").json()
        assert reconnected["id"] != body["instance_id"]
        assert restarted.post(invoke, json=body).status_code == 404
        assert restarted.post(invoke, json={**body, "instance_id": reconnected["id"]}).status_code == 200
    capture = os.environ.get("MERCURIVOPS_M40_6_CAPTURE")
    if capture:
        Path(capture).write_text(json.dumps({
            "manifest_result": tracked["manifest"], "discovery": tracked["discover"],
            "discovery_bytes": len(json.dumps(tracked["discover"]).encode("utf-8")),
            "scoped_knowledge_matches": len(tracked["knowledge"]["result"]["matches"]),
            "local_agent_project_inventory": "Verified through real Deep Agents and denied after project grant revocation",
            "reconnected_with_new_instance_revision": True, "in_flight_revocation_status": 404,
        }, indent=2), encoding="utf-8")
