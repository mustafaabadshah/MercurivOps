from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.azure_cloud import (
    ARM,
    AzureArmAdapter,
    AzureDeallocationCheckpoint,
    AzureIdentity,
    AzurePollReference,
    AzureResourceRequest,
    validate_poll_url,
)

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"
SUBSCRIPTION = "33333333-3333-3333-3333-333333333333"
OTHER = "44444444-4444-4444-4444-444444444444"
SCOPE = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/lab/providers/"
VM = SCOPE + "Microsoft.Compute/virtualMachines/sample"
VNET = SCOPE + "Microsoft.Network/virtualNetworks/lab-net"
SUBNET = VNET + "/subnets/sample"
POLL = ARM + f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Compute/locations/eastus/operations/{OTHER}?api-version=2025-04-01"


def arm_fixture():
    requests = []
    state = {"tenant": TENANT, "power": "running", "poll_location": POLL}

    def responder(request):
        requests.append((request.method, str(request.url)))
        if request.url.host == "login.microsoftonline.com":
            assert request.url.path == f"/{TENANT}/oauth2/v2.0/token"
            assert parse_qs(request.content.decode()) == {
                "client_id": [CLIENT], "grant_type": ["client_credentials"], "scope": [ARM + "/.default"],
                "client_assertion_type": ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"],
                "client_assertion": ["fixture.test.assertion"],
            }
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": "fixture.arm.bearer"})
        assert request.url.host == "management.azure.com"
        assert request.headers["Authorization"] == "Bearer fixture.arm.bearer"
        path = request.url.path.lower()
        if path == f"/subscriptions/{SUBSCRIPTION}":
            return httpx.Response(200, json={"tenantId": state["tenant"], "subscriptionId": SUBSCRIPTION, "state": "Enabled"})
        if path == VM.lower() + "/instanceview":
            return httpx.Response(200, json={"statuses": [{"code": f"PowerState/{state['power']}"}]})
        if path == VM.lower() + "/deallocate":
            assert request.method == "POST" and list(request.url.params.items()) == [("api-version", "2025-04-01")]
            return httpx.Response(202, headers={"Azure-AsyncOperation": state["poll_location"], "Retry-After": "8"})
        if path == VNET.lower():
            props = {"addressSpace": {"addressPrefixes": ["10.1.0.0/16"]}}
        elif path == SUBNET.lower():
            props = {"addressPrefix": "10.1.1.0/24"}
        elif path == VM.lower():
            props = {"hardwareProfile": {"vmSize": "Standard_B1s"}}
        else:
            assert str(request.url) == POLL and request.method == "GET"
            return httpx.Response(200, json={"status": "Succeeded"})
        return httpx.Response(200, json={"id": path, "location": "eastus", "properties": props})

    return AzureArmAdapter(lambda _id, _identity: "fixture.test.assertion", transport=httpx.MockTransport(responder)), requests, state


@pytest.mark.parametrize("unsafe", [
    POLL.replace("management.azure.com", "management.azure.com.example.test"),
    POLL.replace(SUBSCRIPTION, CLIENT),
    POLL.replace("/operations/", "/operations/%2e%2e/"),
    POLL + "&other=yes",
    POLL.replace("https://", "https://something@"),
])
def test_rejects_unreviewed_polling_reference(unsafe):
    with pytest.raises(ValueError, match="ARM polling reference"):
        validate_poll_url(AzureIdentity(tenant_id=TENANT, client_id=CLIENT, subscription_id=SUBSCRIPTION), unsafe)


def test_arm_acceptance_and_poll_success_are_distinct_from_vm_effect():
    adapter, calls, state = arm_fixture()
    identity = AzureIdentity(tenant_id=TENANT, client_id=CLIENT, subscription_id=SUBSCRIPTION)
    resource = AzureResourceRequest(resource_id=VM)
    accepted = adapter.begin_deallocate("fixture", identity, resource)
    assert accepted.status == "Accepted" and accepted.retry_after == 8
    assert accepted.poll == AzurePollReference(url=POLL, mode="status")
    checkpoint = AzureDeallocationCheckpoint(
        connection_id="fixture", identity=identity, resource=resource, operation_deadline=90, next_probe_at=8,
        accepted=accepted,
    )
    assert adapter.advance_deallocation(checkpoint, now=7) == checkpoint
    waiting = adapter.advance_deallocation(checkpoint, now=8)
    assert (waiting.last_arm_status, waiting.observed_power_state, waiting.outcome) == ("Succeeded", "running", "awaiting_evidence")
    assert adapter.advance_deallocation(waiting, now=90).outcome == "reconciliation_required"
    restored = AzureDeallocationCheckpoint.model_validate_json(waiting.model_dump_json())
    state["power"] = "deallocated"
    final = adapter.advance_deallocation(restored, now=13)
    assert final.outcome == "deallocated_observed" and final.observed_power_state == "deallocated"
    assert sum(method == "POST" and "/deallocate?" in url for method, url in calls) == 1
    state["poll_location"] = POLL.replace("management.azure.com", "elsewhere.example.test")
    assert adapter.begin_deallocate("fixture", identity, resource).poll is None


def test_project_scoped_azure_reads_and_agent_discovery(tmp_path, monkeypatch):
    adapter, calls, state = arm_fixture()
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm58.sqlite3'}", azure_arm=adapter)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "azure@example.test", "password": "fixture-m58-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Azure cloud fixture"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            for project in ("available", "other"):
                db.add(Project(id=project, workspace_id=workspace, name=project, created_at=1, updated_at=1))
        scope = f"/workspaces/{workspace}/projects/available/azure-cloud/connections"
        created = client.post(scope, json={"display_name": "Entra fixture", "tenant_id": TENANT,
                                           "client_id": CLIENT, "subscription_id": SUBSCRIPTION})
        assert created.status_code == 201, created.text
        connection = created.json()["connection_id"]
        base = scope + "/" + connection
        assert created.json()["status"] == "VERIFICATION_PENDING" and calls == []
        state["tenant"] = OTHER
        assert client.post(base + "/verify").status_code == 502
        state["tenant"] = TENANT
        assert client.post(base + "/verify").json()["status"] == "CONNECTED"
        assert client.post(base + "/deallocate", json={
            "resource_id": VM, "maximum_incremental_usd": "0.00", "horizon_hours": 1,
        }).status_code == 503
        assert client.post(base + "/resources/grant", json={"resource_id": VM.replace(SUBSCRIPTION, OTHER)}).status_code == 403
        for resource, evidence_key, expected in (
            (VNET, "address_prefixes", ["10.1.0.0/16"]), (SUBNET, "address_prefixes", ["10.1.1.0/24"]),
            (VM, "power_state", "running"),
        ):
            payload = {"resource_id": resource}
            assert client.post(base + "/resources/inspect", json=payload).status_code == 403
            assert client.post(base + "/resources/grant", json=payload).status_code == 200
            response = client.post(base + "/resources/inspect", json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["evidence"][evidence_key] == expected
            assert "fixture.arm.bearer" not in response.text
        response = client.post(base.replace("/available/", "/other/") + "/resources/inspect", json={"resource_id": VM})
        assert response.status_code == 404
        model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
            "id": "m58-inspect", "name": "invoke_connector_read",
            "args": {"capability_id": "azure.arm.vm.inspect", "instance_id": connection, "arguments": {"resource_id": VM}},
        }])])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        turn = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "available", "question": "Inspect the Azure lab VM"})
        assert turn.status_code == 200, turn.text
        assert any(call["allowed"] and call["tool_name"] == "azure.arm.vm.inspect" for call in turn.json()["tool_calls"])
        assert client.post(base + "/resources/revoke", json={"resource_id": VM}).status_code == 200
        assert client.post(base + "/resources/inspect", json={"resource_id": VM}).status_code == 403
        assert client.post(f"/workspaces/{workspace}/connections/v31/{connection}/revoke").status_code == 200
        assert client.post(base + "/resources/inspect", json={"resource_id": VNET}).status_code == 404
