import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel
from test_m58_azure_cloud import CLIENT, SUBSCRIPTION, TENANT, VM, arm_fixture

from foundation import app as app_module
from foundation.store import CloudResourceReservation, ConnectorOperation, Project
from foundation.v3.azure_cloud import AzureIdentity
from foundation.v3.azure_governance import PREPARE, RECEIPT, AzureMutationAuthority, azure_vm_key
from foundation.v3.cloud_governance import CloudOwnership, CloudResource, ReviewedStopPrice
from foundation.v3.iac_engineering import StatefulIacHarness
from foundation.v3.pricing_intelligence import PricingObservation

IDENTITY = AzureIdentity(tenant_id=TENANT, client_id=CLIENT, subscription_id=SUBSCRIPTION)
RESOURCE = VM.lower()
KEY = azure_vm_key(IDENTITY, RESOURCE)


def execution_fixture(state_file: Path):
    adapter, _, state = arm_fixture()
    base_transport = adapter.transport

    def persisted():
        return json.loads(state_file.read_text(encoding="utf-8"))

    def responder(request):
        data = persisted()
        if request.url.path.lower().endswith("/deallocate"):
            data["effects"] += 1
            state_file.write_text(json.dumps(data), encoding="utf-8")
            if data.get("lose"):
                raise httpx.ReadTimeout("Controlled loss after accepting the request.")
        state["power"] = data["power"]
        response = base_transport.handle_request(request)
        if request.url.path.lower().endswith("/deallocate"):
            response.headers["Retry-After"] = "1"
        return response

    adapter.transport = httpx.MockTransport(responder)

    def ownership(resource):
        data = persisted()
        return CloudOwnership(
            resource=resource, classification=data.get("classification", "MERCURIVOPS_NATIVE_MANAGED"),
            source_id="fixture-reviewed-vm", source_revision=str(data.get("revision", 1)), decision_actor_id="fixture-reviewer",
            revision=data.get("revision", 1), observed_at=data["at"], valid_until=data["at"] + 1800,
            designated_non_production=True,
        )

    def price(resource):
        return ReviewedStopPrice(
            resource=resource, incremental_upper_bound=Decimal("0.15"), horizon_hours=2,
            assumptions="Synthetic reviewer estimate for controlled approval coverage; existing charges continue.",
            observation=PricingObservation(
                observation_id="controlled-m58", provider="azure", product="vm.compute", sku="Standard_B1s",
                region="eastus", rate="0.20", billing_unit="hour", freshness_state="FRESH",
                retrieved_at=datetime.fromtimestamp(persisted()["at"], UTC).isoformat(),
                source_url="https://example.test/m58-synthetic-pricing", source_hash="synthetic-test-review",
            ),
        )

    return adapter, AzureMutationAuthority(worker_id="m58-worker", reviewed_ownership=ownership, pricing=price,
                                           iac_targets=lambda *_: (KEY,))


@pytest.mark.multiprocess
@pytest.mark.parametrize("lose", [False, True])
def test_azure_governed_operation_restart_and_no_replay(tmp_path, monkeypatch, lose):
    state_file = tmp_path / "provider.json"
    state = {"power": "running", "effects": 0, "at": app_module.now(), "lose": lose}

    def set_state(**values):
        state.update(values)
        state_file.write_text(json.dumps(state), encoding="utf-8")

    set_state()
    adapter, authority = execution_fixture(state_file)
    db_url = f"sqlite:///{tmp_path / 'm58-mutation.sqlite3'}"
    app = app_module.create_app(db_url, azure_arm=adapter, azure_authority=authority)
    app.state.iac_harness = StatefulIacHarness(engine="opentofu")
    factory_module = tmp_path / "m58_worker_fixture.py"
    factory_module.write_text(
        "from pathlib import Path\nfrom test_m58_azure_mutations import execution_fixture\n"
        f"def build_azure_authority():\n    return execution_fixture(Path({str(state_file)!r}))\n",
        encoding="utf-8",
    )

    def worker():
        environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(tmp_path), str(Path("tests").resolve()), str(Path.cwd())))}
        result = subprocess.run([
            sys.executable, "-m", "services.cloud_worker", "--provider", "azure", "--database-url", db_url,
            "--authority-module", "m58_worker_fixture", "--max-polls", "1",
        ], env=environment, capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stderr

    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "m58-governed@example.test", "password": "fixture-m58-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Azure governance"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/azure-cloud/connections"
        identity = IDENTITY.model_dump()
        saved = client.post(connections, json={**identity, "display_name": "Azure authority"}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_id": VM}
        assert client.post(endpoint + "/resources/grant", json=target).status_code == 200
        assert client.post(endpoint + "/management-registration", json=target).status_code == 403
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=SUBSCRIPTION,
            region="eastus", resource_id=RESOURCE, canonical_id=KEY,
        )
        app.state.provision_azure_management_grants(resource, saved["owner_id"])
        plan = client.post(project + "/iac/plan", json={"engine": "opentofu", "create_count": 1}).json()
        plan_url = project + "/iac/proposals/" + plan["proposal_id"]
        assert client.post(plan_url + "/approve").status_code == 200
        with app.state.database.begin() as db:
            db.add(CloudResourceReservation(
                canonical_id=KEY, workspace_id=workspace, project_id="lab", operation_id="uncertain-native",
                worker_id="m58-worker", authority="native", lease_expires_at=state["at"] - 1,
            ))
        conflict = client.post(plan_url + "/execute", json={"operation_id": "azure_conflict"})
        assert conflict.status_code == 409 and "reserved" in conflict.text
        with app.state.database.begin() as db:
            db.delete(db.get(CloudResourceReservation, KEY))
        set_state(classification="IAC_MANAGED")
        assert client.post(endpoint + "/management-registration", json=target).status_code == 403
        set_state(classification="MERCURIVOPS_NATIVE_MANAGED")
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        assert client.post(endpoint + "/deallocate", json={
            **target, "maximum_incremental_usd": "0.14", "horizon_hours": 2,
        }).status_code == 403
        alternate = client.post(connections, json={**identity, "display_name": "Unselected account"}).json()["connection_id"]
        assert client.post(connections + "/" + alternate + "/verify").status_code == 200

        def turn(name, capability, args, *, conversation=None, mode="ask", selected=connection):
            model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
                "name": name, "id": "controlled-" + capability,
                "args": {"capability_id": capability, "instance_id": connection, "arguments": args},
            }])])
            monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
            response = client.post(base + "/chat", json={
                "question": "Review the Azure operation", "mode": mode, "use_agent_runtime": True,
                "azure_connection_id": selected,
                **({"conversation_id": conversation} if conversation else {"project_id": "lab", "new_conversation": True}),
            })
            assert response.status_code == 200, response.text
            return response.text

        blocked = turn("invoke_connector_read", "azure.arm.vm.inspect", target, selected=None)
        assert '"allowed": true' not in blocked
        read = turn("invoke_connector_read", "azure.arm.vm.inspect", target)
        assert "azure.arm.vm.inspect" in read and '"allowed": true' in read
        done = next(part for part in read.split("\n\n") if part.startswith("event: done"))
        conversation = json.loads(done.split("data: ", 1)[1])["conversation_id"]
        proposal = turn("propose_connector_mutation", PREPARE, {
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        }, conversation=conversation, mode="execute")
        assert PREPARE in proposal and '"allowed": true' in proposal, proposal
        listing = base + "/conversations/" + conversation + "/azure-deallocations"
        pending, = client.get(listing).json()
        operation_id = pending["operation_id"]
        approval = project + "/azure-cloud/deallocate/" + operation_id + "/approve"
        assert pending["status"] == "PENDING"
        with pytest.raises(PermissionError):
            app.state.run_azure_deallocation(operation_id, "wrong-worker")
        assert app.state.run_azure_deallocation(operation_id, "m58-worker")["status"] == "PENDING"
        assert json.loads(state_file.read_text(encoding="utf-8"))["effects"] == 0
        assert client.post(approval, json={"operation_digest": "0" * 64}).status_code == 403
        assert client.post(approval, json={"operation_digest": pending["digest"]}).json()["status"] == "QUEUED"
        with app.state.database.begin() as db:
            db.add(CloudResourceReservation(
                canonical_id=KEY, workspace_id=workspace, project_id="lab", operation_id="uncertain-iac",
                worker_id="iac-apply", authority="iac", lease_expires_at=state["at"] - 1,
            ))
        with pytest.raises(app_module.HTTPException, match="reserved"):
            app.state.run_azure_deallocation(operation_id, "m58-worker")
        with app.state.database.begin() as db:
            db.delete(db.get(CloudResourceReservation, KEY))
        worker()
        with app.state.database() as db:
            operation = db.get(ConnectorOperation, operation_id)
            assert operation.status == "OBSERVING"
            durable = json.loads(operation.result_json)["checkpoint"]
            assert (durable["accepted"]["poll"] is None) == lose
            assert db.get(CloudResourceReservation, KEY) is not None
        assert json.loads(state_file.read_text(encoding="utf-8"))["effects"] == 1
        # Expired leases cannot free the reservation or justify replay.
        worker()
        assert client.get(listing).json()[0]["status"] == "OBSERVING"
        state = json.loads(state_file.read_text(encoding="utf-8"))
        set_state(power="deallocated")
        with app.state.database.begin() as db:
            row = db.get(ConnectorOperation, operation_id)
            receipt = json.loads(row.result_json)
            if lose:
                # Crash boundary with dispatch intent durable, but no provider response or checkpoint persisted.
                row.status = "DISPATCH_INTENT"
                receipt = {"worker_id": "m58-worker", "lease_expires_at": app_module.now() - 1}
            else:
                receipt["next_probe_at"] = receipt["checkpoint"]["next_probe_at"] = app_module.now() - 1
            row.result_json = json.dumps(receipt)
        worker()
        result, = client.get(listing).json()
        assert result["status"] == "VERIFIED"
        assert result["receipt"]["observed_state"] == "deallocated"
        assert result["receipt"]["attribution"] == "STATE_OBSERVED_ATTRIBUTION_UNKNOWN"
        assert json.loads(state_file.read_text(encoding="utf-8"))["effects"] == 1
        receipt_turn = turn("invoke_connector_read", RECEIPT, {"operation_id": operation_id}, conversation=conversation)
        assert RECEIPT in receipt_turn and '"allowed": true' in receipt_turn
        assert client.post(base + "/connections/v31/" + connection + "/revoke").status_code == 200
        assert client.get(listing).json() == []
