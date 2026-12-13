import json
import time
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import ConnectorOperation, Project

SAMPLE_APP = str(Path("lab/sample-app").resolve())


def _run_turn(client, workspace, project_id, name, capability, args):
    model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
        "id": "m61-" + name, "name": "invoke_connector_read",
        "args": {"capability_id": capability, "instance_id": workspace, "arguments": args},
    }])])
    return model


def test_operational_same_thread_conversation(tmp_path, monkeypatch, local_reference_port):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm61-conv.sqlite3'}")
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "m61-conv@example.test", "password": "fixture-m61-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "M61 Conv"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        project = f"/workspaces/{workspace}/projects/lab"

        # Turn 1: compose (agent read)
        compose_model = _run_turn(client, workspace, "lab", "compose", "operational.compose",
                                  {"constraints": {}, "port": local_reference_port})
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: compose_model)
        t1 = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "lab", "question": "Analyze and recommend a deployment"})
        assert t1.status_code == 200, t1.text
        compose_call = next((c for c in t1.json()["tool_calls"] if c["tool_name"] == "operational.compose"), None)
        assert compose_call is not None and compose_call["allowed"] is True

        # Prepare + approve via HTTP (the compose route prepares the deployment)
        composed = client.post(project + "/operational/compose", json={"constraints": {}, "port": local_reference_port})
        assert composed.status_code == 200, composed.text
        deployment = composed.json()["deployment"]
        assert client.post(project + "/local/deployments/" + deployment["operation_id"] + "/approve",
                           json={"operation_digest": deployment["digest"]}).json()["status"] == "QUEUED"

        # In-process worker: dispatch + reconcile
        assert app.state.run_local_launch(deployment["operation_id"], "local-worker")["status"] == "OBSERVING"
        def make_probe_due():
            with app.state.database.begin() as db:
                row = db.get(ConnectorOperation, deployment["operation_id"])
                receipt = json.loads(row.result_json)
                receipt["lease_expires_at"] = app_module.now() - 1
                receipt["next_probe_at"] = app_module.now() - 1
                row.result_json = json.dumps(receipt)

        make_probe_due()
        with monkeypatch.context() as first_probe:
            first_probe.setattr("foundation.v3.local_deployment.LocalDeploymentAdapter.health",
                                lambda self, identity: {"status": None, "marker": False, "body": ""})
            pending = app.state.run_local_launch(deployment["operation_id"], "local-worker", reconcile=True)
            assert pending["status"] == "OBSERVING"
            assert pending["receipt"]["checkpoint"]["pid"] == pending["receipt"]["pid"]
        deadline = time.monotonic() + 20
        while True:
            make_probe_due()
            verified = app.state.run_local_launch(deployment["operation_id"], "local-worker", reconcile=True)
            if verified["status"] == "VERIFIED":
                break
            assert verified["status"] == "OBSERVING" and time.monotonic() < deadline
            time.sleep(0.25)

        # Turn 2: retrieve receipt (agent read)
        receipt_model = _run_turn(client, workspace, "lab", "receipt", "local.deployment.receipt",
                                  {"operation_id": deployment["operation_id"]})
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: receipt_model)
        t2 = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "lab", "question": "Is the application healthy?"})
        assert t2.status_code == 200, t2.text
        receipt_call = next((c for c in t2.json()["tool_calls"] if c["tool_name"] == "local.deployment.receipt"), None)
        assert receipt_call is not None and receipt_call["allowed"] is True

        # Cleanup the owned process
        with app.state.database() as db:
            row = db.get(ConnectorOperation, deployment["operation_id"])
            receipt = json.loads(row.result_json)
            pid = receipt["pid"]
        from foundation.v3.local_deployment import LocalDeploymentAdapter
        assert LocalDeploymentAdapter().terminate(int(pid), expected_creation=receipt.get("creation"))["terminated"] is True
