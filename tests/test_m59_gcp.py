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

from foundation import app as app_module
from foundation.store import ConnectorOperation, Project
from foundation.v3.cloud_governance import CloudOwnership, CloudResource, ReviewedStopPrice
from foundation.v3.google_cloud import GcpComputeAdapter, GcpIdentity, GcpResourceRequest
from foundation.v3.google_governance import PREPARE, RECEIPT, GcpMutationAuthority
from foundation.v3.pricing_intelligence import PricingObservation

PROJECT = "mercurivops-lab"
SERVICE_ACCOUNT = "worker@mercurivops-lab.iam.gserviceaccount.com"
AUDIENCE = "//iam.googleapis.com/projects/mercurivops-lab/locations/global/workloadIdentityPools/mvo-pool/providers/mvo-provider"
ZONE = "us-central1-a"
REGION = "us-central1"
INSTANCE = "web-instance-1"
NETWORK = "main-network"
SUBNET = "main-subnet"
MACHINE = "e2-medium"
INSTANCE_PATH = f"projects/{PROJECT}/zones/{ZONE}/instances/{INSTANCE}"
NETWORK_PATH = f"projects/{PROJECT}/global/networks/{NETWORK}"
SUBNET_PATH = f"projects/{PROJECT}/regions/{REGION}/subnetworks/{SUBNET}"
KEY = f"gcp:{PROJECT}:{INSTANCE_PATH}"
IDENTITY = GcpIdentity(project_id=PROJECT, service_account=SERVICE_ACCOUNT, audience=AUDIENCE)


def gcp_fixture():
    requests = []
    state = {"status": "RUNNING", "stop_calls": 0, "project": PROJECT, "numeric_id": "987654321"}

    def responder(request):
        requests.append((request.method, str(request.url)))
        host = request.url.host
        if host == "sts.googleapis.com":
            assert request.url.path == "/v1/token" and request.method == "POST"
            body = json.loads(request.content)
            assert body["audience"] == AUDIENCE and body["subjectToken"] == "fixture.subject.token"
            return httpx.Response(200, json={"access_token": "fixture.federated.token"})
        if host == "iamcredentials.googleapis.com":
            assert request.headers["Authorization"] == "Bearer fixture.federated.token"
            assert SERVICE_ACCOUNT in request.url.path and request.url.path.endswith(":generateAccessToken")
            return httpx.Response(200, json={"accessToken": "fixture.access.token"})
        if host == "cloudresourcemanager.googleapis.com":
            assert request.headers["Authorization"] == "Bearer fixture.access.token"
            return httpx.Response(200, json={"projectId": state["project"], "lifecycleState": "ACTIVE"})
        assert host == "compute.googleapis.com"
        assert request.headers["Authorization"] == "Bearer fixture.access.token"
        path = request.url.path
        if path.endswith("/instances/" + INSTANCE + "/stop"):
            assert request.method == "POST"
            assert request.url.params["requestId"].startswith("mvo-")
            state["stop_calls"] += 1
            state["status"] = "TERMINATED"
            return httpx.Response(200, json={
                "name": "operation-mvo", "zone": f"projects/{PROJECT}/zones/{ZONE}", "status": "DONE",
            })
        if path.endswith("/operations/operation-mvo"):
            return httpx.Response(200, json={"name": "operation-mvo", "status": "DONE"})
        if path.endswith("/networks/" + NETWORK):
            return httpx.Response(200, json={"name": NETWORK})
        if path.endswith("/subnetworks/" + SUBNET):
            return httpx.Response(200, json={"name": SUBNET, "ipCidrRange": "10.2.0.0/16"})
        if path.endswith("/instances/" + INSTANCE):
            return httpx.Response(200, json={
                "name": INSTANCE, "id": int(state["numeric_id"]), "status": state["status"],
                "machineType": f"projects/{PROJECT}/zones/{ZONE}/machineTypes/{MACHINE}",
                "disks": [{"type": "PERSISTENT"}],
            })
        raise AssertionError(f"Unexpected GCP request: {request.method} {request.url}")

    adapter = GcpComputeAdapter(lambda _id, _identity: "fixture.subject.token", transport=httpx.MockTransport(responder))
    return adapter, requests, state


def authority_fixture(at, numeric_id="987654321"):
    def ownership(resource):
        return CloudOwnership(
            resource=resource, classification="MERCURIVOPS_NATIVE_MANAGED",
            source_id="fixture-reviewed-gcp", source_revision="1", decision_actor_id="fixture-reviewer",
            revision=1, observed_at=at, valid_until=at + 1800, designated_non_production=True,
            numeric_id=numeric_id,
        )

    def price(resource):
        return ReviewedStopPrice(
            resource=resource, incremental_upper_bound=Decimal("0.15"), horizon_hours=2,
            assumptions="Synthetic reviewer estimate for controlled GCP approval coverage.",
            observation=PricingObservation(
                observation_id="controlled-m59", provider="gcp", product="compute.instance", sku=MACHINE,
                region=REGION, rate="0.30", billing_unit="hour", freshness_state="FRESH",
                retrieved_at=datetime.fromtimestamp(at, UTC).isoformat(),
                source_url="https://example.test/m59-synthetic-pricing", source_hash="synthetic-m59-review",
            ),
        )

    return GcpMutationAuthority(worker_id="m59-worker", reviewed_ownership=ownership, pricing=price,
                                iac_targets=lambda *_: (KEY,))


def test_gcp_adapter_contracts():
    adapter, _requests, state = gcp_fixture()
    assert adapter.verify_identity("fixture", IDENTITY)["Authorization"] == "Bearer fixture.access.token"
    network = adapter.inspect("fixture", IDENTITY, GcpResourceRequest(resource_path=NETWORK_PATH))
    assert network.kind == "network"
    subnet = adapter.inspect("fixture", IDENTITY, GcpResourceRequest(resource_path=SUBNET_PATH))
    assert subnet.kind == "subnetwork" and subnet.region == REGION and subnet.subnet_cidr == "10.2.0.0/16"
    instance = adapter.inspect("fixture", IDENTITY, GcpResourceRequest(resource_path=INSTANCE_PATH))
    assert instance.kind == "instance" and instance.status == "RUNNING" and instance.machine_type == MACHINE
    assert not instance.has_local_ssd
    accepted = adapter.begin_stop("fixture", IDENTITY, GcpResourceRequest(resource_path=INSTANCE_PATH),
                                  request_id="mvo-testrequest")
    assert accepted.status == "DONE" and accepted.operation_name == "operation-mvo"
    assert state["stop_calls"] == 1
    state["status"] = "TERMINATED"
    from foundation.v3.google_cloud import GcpStopCheckpoint
    checkpoint = GcpStopCheckpoint(
        connection_id="fixture", identity=IDENTITY, resource=GcpResourceRequest(resource_path=INSTANCE_PATH),
        operation_deadline=90, next_probe_at=0, accepted=accepted,
    )
    assert adapter.advance_stop(checkpoint, now=1).outcome == "stopped_observed"


def test_gcp_reads_and_agent_discovery(tmp_path, monkeypatch):
    adapter, calls, state = gcp_fixture()
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm59.sqlite3'}", gcp_adapter=adapter)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "gcp@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "GCP fixture"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="available", workspace_id=workspace, name="available", created_at=1, updated_at=1))
        scope = f"/workspaces/{workspace}/projects/available/gcp/connections"
        created = client.post(scope, json={"display_name": "GCP fixture", **IDENTITY.model_dump()})
        assert created.status_code == 201, created.text
        connection = created.json()["connection_id"]
        base = scope + "/" + connection
        assert created.json()["status"] == "VERIFICATION_PENDING" and calls == []
        state["project"] = "other-project"
        assert client.post(base + "/verify").status_code == 502
        state["project"] = PROJECT
        assert client.post(base + "/verify").json()["status"] == "CONNECTED"
        assert client.post(base + "/resources/grant", json={"resource_path": INSTANCE_PATH.replace(PROJECT, "other-project")}).status_code == 403
        for path, evidence_key, expected in (
            (NETWORK_PATH, "kind", "network"),
            (SUBNET_PATH, "subnet_cidr", "10.2.0.0/16"),
            (INSTANCE_PATH, "status", "RUNNING"),
        ):
            payload = {"resource_path": path}
            assert client.post(base + "/resources/inspect", json=payload).status_code == 403
            assert client.post(base + "/resources/grant", json=payload).status_code == 200
            response = client.post(base + "/resources/inspect", json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["evidence"][evidence_key] == expected
            assert "fixture.access.token" not in response.text
        model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
            "id": "m59-inspect", "name": "invoke_connector_read",
            "args": {"capability_id": "gcp.compute.instance.inspect", "instance_id": connection,
                     "arguments": {"resource_path": INSTANCE_PATH}},
        }])])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        turn = client.post(f"/workspaces/{workspace}/agent/run", json={"project_id": "available", "question": "Inspect the GCP instance"})
        assert turn.status_code == 200, turn.text
        assert any(call["allowed"] and call["tool_name"] == "gcp.compute.instance.inspect" for call in turn.json()["tool_calls"])
        assert client.post(base + "/resources/revoke", json={"resource_path": INSTANCE_PATH}).status_code == 200
        assert client.post(base + "/resources/inspect", json={"resource_path": INSTANCE_PATH}).status_code == 403


@pytest.mark.multiprocess
def test_gcp_governed_stop_vertical_slice(tmp_path, monkeypatch):
    adapter, _, state = gcp_fixture()
    at = app_module.now()
    authority = authority_fixture(at)
    db_url = f"sqlite:///{tmp_path / 'm59-mutation.sqlite3'}"
    app = app_module.create_app(db_url, gcp_adapter=adapter, gcp_authority=authority)

    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "m59-governed@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "GCP governance"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/gcp/connections"
        saved = client.post(connections, json={"display_name": "GCP authority", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": INSTANCE_PATH}
        assert client.post(endpoint + "/resources/grant", json=target).status_code == 200
        assert client.post(endpoint + "/management-registration", json=target).status_code == 403
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=PROJECT,
            region=REGION, resource_id=INSTANCE_PATH, canonical_id=KEY,
        )
        app.state.provision_gcp_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        assert client.post(endpoint + "/stop", json={
            **target, "maximum_incremental_usd": "0.14", "horizon_hours": 2,
        }).status_code == 403
        alternate = client.post(connections, json={"display_name": "Unselected project", **IDENTITY.model_dump()}).json()["connection_id"]
        assert client.post(connections + "/" + alternate + "/verify").status_code == 200

        def turn(name, capability, args, *, conversation=None, mode="ask", selected=connection):
            model = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
                "name": name, "id": "controlled-" + capability,
                "args": {"capability_id": capability, "instance_id": connection, "arguments": args},
            }])])
            monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
            response = client.post(base + "/chat", json={
                "question": "Review the GCP operation", "mode": mode, "use_agent_runtime": True,
                "gcp_connection_id": selected,
                **({"conversation_id": conversation} if conversation else {"project_id": "lab", "new_conversation": True}),
            })
            assert response.status_code == 200, response.text
            return response.text

        blocked = turn("invoke_connector_read", "gcp.compute.instance.inspect", target, selected=None)
        assert '"allowed": true' not in blocked
        read = turn("invoke_connector_read", "gcp.compute.instance.inspect", target)
        assert "gcp.compute.instance.inspect" in read and '"allowed": true' in read
        done = next(part for part in read.split("\n\n") if part.startswith("event: done"))
        conversation = json.loads(done.split("data: ", 1)[1])["conversation_id"]
        proposal = turn("propose_connector_mutation", PREPARE, {
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        }, conversation=conversation, mode="execute")
        assert PREPARE in proposal and '"allowed": true' in proposal, proposal
        listing = base + "/conversations/" + conversation + "/gcp-stops"
        pending, = client.get(listing).json()
        operation_id = pending["operation_id"]
        approval = project + "/gcp/stop/" + operation_id + "/approve"
        assert pending["status"] == "PENDING"
        with pytest.raises(PermissionError):
            app.state.run_gcp_stop(operation_id, "wrong-worker")
        assert app.state.run_gcp_stop(operation_id, "m59-worker")["status"] == "PENDING"
        assert state["stop_calls"] == 0
        assert client.post(approval, json={"operation_digest": "0" * 64}).status_code == 403
        assert client.post(approval, json={"operation_digest": pending["digest"]}).json()["status"] == "QUEUED"
        assert app.state.run_gcp_stop(operation_id, "m59-worker")["status"] == "OBSERVING"
        with app.state.database() as db:
            operation = db.get(ConnectorOperation, operation_id)
            durable = json.loads(operation.result_json)
            assert durable["checkpoint"]["accepted"]["operation_name"] == "operation-mvo"
        assert state["stop_calls"] == 1
        assert client.get(listing).json()[0]["status"] == "OBSERVING"
        with app.state.database.begin() as db:
            row = db.get(ConnectorOperation, operation_id)
            receipt = json.loads(row.result_json)
            receipt["next_probe_at"] = receipt["checkpoint"]["next_probe_at"] = app_module.now() - 1
            row.result_json = json.dumps(receipt)
        assert app.state.run_gcp_stop(operation_id, "m59-worker", reconcile=True)["status"] == "VERIFIED"
        result, = client.get(listing).json()
        assert result["status"] == "VERIFIED"
        assert result["receipt"]["observed_state"] == "TERMINATED"
        assert result["receipt"]["attribution"] == "STATE_OBSERVED_ATTRIBUTION_UNKNOWN"
        assert state["stop_calls"] == 1
        receipt_turn = turn("invoke_connector_read", RECEIPT, {"operation_id": operation_id}, conversation=conversation)
        assert RECEIPT in receipt_turn and '"allowed": true' in receipt_turn
        assert client.post(base + "/connections/v31/" + connection + "/revoke").status_code == 200
        assert client.get(listing).json() == []


def test_local_ssd_instances_are_blocked(tmp_path):
    def responder(request):
        host = request.url.host
        if host == "sts.googleapis.com":
            return httpx.Response(200, json={"access_token": "fixture.federated.token"})
        if host == "iamcredentials.googleapis.com":
            return httpx.Response(200, json={"accessToken": "fixture.access.token"})
        if host == "cloudresourcemanager.googleapis.com":
            return httpx.Response(200, json={"projectId": PROJECT, "lifecycleState": "ACTIVE"})
        assert host == "compute.googleapis.com"
        if request.url.path.endswith("/instances/" + INSTANCE):
            return httpx.Response(200, json={
                "name": INSTANCE, "id": 987654321, "status": "RUNNING",
                "machineType": f"projects/{PROJECT}/zones/{ZONE}/machineTypes/{MACHINE}",
                "disks": [{"type": "SCRATCH"}],
            })
        raise AssertionError(f"Unexpected GCP request: {request.method} {request.url}")

    adapter = GcpComputeAdapter(lambda _id, _identity: "fixture.subject.token", transport=httpx.MockTransport(responder))
    at = app_module.now()
    authority = authority_fixture(at)
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm59-ssd.sqlite3'}", gcp_adapter=adapter, gcp_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "ssd@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "SSD lab"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/gcp/connections"
        saved = client.post(connections, json={"display_name": "GCP SSD", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": INSTANCE_PATH}
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=PROJECT,
            region=REGION, resource_id=INSTANCE_PATH, canonical_id=KEY,
        )
        app.state.provision_gcp_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        response = client.post(endpoint + "/stop", json={
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        })
        assert response.status_code == 409 and "Local SSD" in response.text


def test_recreated_instance_identity_is_blocked(tmp_path):
    adapter, _, state = gcp_fixture()
    at = app_module.now()
    authority = authority_fixture(at)
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm59-recreate.sqlite3'}", gcp_adapter=adapter, gcp_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "recreate@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Recreate lab"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/gcp/connections"
        saved = client.post(connections, json={"display_name": "GCP recreate", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": INSTANCE_PATH}
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=PROJECT,
            region=REGION, resource_id=INSTANCE_PATH, canonical_id=KEY,
        )
        app.state.provision_gcp_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        prepared = client.post(endpoint + "/stop", json={
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        })
        assert prepared.status_code == 200, prepared.text
        operation_id = prepared.json()["operation_id"]
        assert client.post(project + "/gcp/stop/" + operation_id + "/approve",
                           json={"operation_digest": prepared.json()["digest"]}).json()["status"] == "QUEUED"
        state["numeric_id"] = "555555555"
        with pytest.raises(PermissionError, match="identity changed"):
            app.state.run_gcp_stop(operation_id, "m59-worker")
        assert state["stop_calls"] == 0


def test_stale_ownership_does_not_authorize_recreated_instance(tmp_path):
    adapter, _, state = gcp_fixture()
    at = app_module.now()
    authority = authority_fixture(at, numeric_id="987654321")
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm59-stale.sqlite3'}", gcp_adapter=adapter, gcp_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "stale@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Stale lab"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/gcp/connections"
        saved = client.post(connections, json={"display_name": "GCP stale", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": INSTANCE_PATH}
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=PROJECT,
            region=REGION, resource_id=INSTANCE_PATH, canonical_id=KEY,
        )
        app.state.provision_gcp_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        state["numeric_id"] = "555555555"
        prepared = client.post(endpoint + "/stop", json={
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        })
        assert prepared.status_code == 409 and "identity changed" in prepared.text
        assert state["stop_calls"] == 0


WORKER_MODULE = '''
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from foundation.v3.cloud_governance import CloudOwnership, ReviewedStopPrice
from foundation.v3.google_cloud import GcpComputeAdapter
from foundation.v3.google_governance import GcpMutationAuthority
from foundation.v3.pricing_intelligence import PricingObservation

PROJECT = "__PROJECT__"
ZONE = "__ZONE__"
REGION = "__REGION__"
INSTANCE = "__INSTANCE__"
MACHINE = "__MACHINE__"
KEY = "__KEY__"
STATE_FILE = Path("__STATE_FILE__")
AT = __AT__


def _read():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def _write(state):
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def _responder(request):
    host = request.url.host
    if host == "sts.googleapis.com":
        return httpx.Response(200, json={"access_token": "federated"})
    if host == "iamcredentials.googleapis.com":
        return httpx.Response(200, json={"accessToken": "access"})
    if host == "cloudresourcemanager.googleapis.com":
        return httpx.Response(200, json={"projectId": PROJECT, "lifecycleState": "ACTIVE"})
    path = request.url.path
    if path.endswith("/instances/" + INSTANCE + "/stop"):
        state = _read()
        state["stop_calls"] += 1
        state["status"] = "TERMINATED"
        _write(state)
        return httpx.Response(200, json={"name": "operation-mvo", "zone": "projects/" + PROJECT + "/zones/" + ZONE,
                                         "status": "DONE"})
    if path.endswith("/operations/operation-mvo"):
        return httpx.Response(200, json={"name": "operation-mvo", "status": "DONE"})
    if path.endswith("/instances/" + INSTANCE):
        state = _read()
        return httpx.Response(200, json={"name": INSTANCE, "id": int(state["numeric_id"]), "status": state["status"],
                                         "machineType": "projects/" + PROJECT + "/zones/" + ZONE + "/machineTypes/" + MACHINE,
                                         "disks": [{"type": "PERSISTENT"}]})
    raise AssertionError("unexpected: " + str(request.url))


def build_gcp_authority():
    adapter = GcpComputeAdapter(lambda _c, _i: "fixture.subject.token", transport=httpx.MockTransport(_responder))

    def ownership(resource):
        return CloudOwnership(resource=resource, classification="MERCURIVOPS_NATIVE_MANAGED", source_id="w",
                              source_revision="1", decision_actor_id="w", revision=1, observed_at=AT,
                              valid_until=AT + 1800, designated_non_production=True)

    def price(resource):
        return ReviewedStopPrice(resource=resource, incremental_upper_bound=Decimal("0.15"), horizon_hours=2,
                                 assumptions="worker fixture", observation=PricingObservation(
                                     observation_id="w", provider="gcp", product="compute.instance", sku=MACHINE,
                                     region=REGION, rate="0.30", billing_unit="hour", freshness_state="FRESH",
                                     retrieved_at=datetime.fromtimestamp(AT, UTC).isoformat(),
                                     source_url="https://example.test/w", source_hash="w"))

    return adapter, GcpMutationAuthority(worker_id="m59-worker", reviewed_ownership=ownership, pricing=price,
                                         iac_targets=lambda *_: (KEY,))
'''


@pytest.mark.multiprocess
def test_gcp_worker_lifecycle_launches_consumes_and_exits(tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"status": "RUNNING", "stop_calls": 0, "numeric_id": "987654321"}), encoding="utf-8")
    at = app_module.now()
    content = (WORKER_MODULE
               .replace("__PROJECT__", PROJECT).replace("__ZONE__", ZONE).replace("__REGION__", REGION)
               .replace("__INSTANCE__", INSTANCE).replace("__MACHINE__", MACHINE).replace("__KEY__", KEY)
               .replace("__STATE_FILE__", str(state_file).replace("\\", "\\\\")).replace("__AT__", str(at)))
    (tmp_path / "m59_authority_mod.py").write_text(content, encoding="utf-8")

    sys.path.insert(0, str(tmp_path))
    try:
        authority_mod = __import__("m59_authority_mod")
        adapter, authority = authority_mod.build_gcp_authority()
    finally:
        sys.path.pop(0)

    db_url = f"sqlite:///{tmp_path / 'worker.sqlite3'}"
    app = app_module.create_app(db_url, gcp_adapter=adapter, gcp_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "worker-gcp@example.test", "password": "fixture-m59-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Worker GCP"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/gcp/connections"
        saved = client.post(connections, json={"display_name": "GCP worker", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": INSTANCE_PATH}
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=PROJECT,
            region=REGION, resource_id=INSTANCE_PATH, canonical_id=KEY,
        )
        app.state.provision_gcp_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        prepared = client.post(endpoint + "/stop", json={
            **target, "maximum_incremental_usd": "0.15", "horizon_hours": 2,
        })
        assert prepared.status_code == 200, prepared.text
        proposal = prepared.json()
        operation_id = proposal["operation_id"]
        assert client.post(project + "/gcp/stop/" + operation_id + "/approve",
                           json={"operation_digest": proposal["digest"]}).json()["status"] == "QUEUED"
        assert json.loads(state_file.read_text(encoding="utf-8"))["stop_calls"] == 0

    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
    repo_root = Path(__file__).resolve().parent.parent

    def run_worker(max_polls):
        proc = subprocess.run(
            [sys.executable, "-m", "services.cloud_worker", "--provider", "gcp",
             "--database-url", db_url, "--authority-module", "m59_authority_mod",
             "--max-polls", str(max_polls), "--interval", "0.2"],
            cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr

    run_worker(2)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["stop_calls"] == 1 and state["status"] == "TERMINATED"

    verify_app = app_module.create_app(db_url)
    with verify_app.state.database.begin() as db:
        row = db.get(ConnectorOperation, operation_id)
        assert row.status == "OBSERVING"
        receipt = json.loads(row.result_json)
        receipt["next_probe_at"] = receipt["checkpoint"]["next_probe_at"] = app_module.now() - 1
        row.result_json = json.dumps(receipt)

    run_worker(2)
    with verify_app.state.database.begin() as db:
        row = db.get(ConnectorOperation, operation_id)
        receipt = json.loads(row.result_json)
        assert row.status == "VERIFIED"
        assert receipt["observed_state"] == "TERMINATED"
        assert receipt["attribution"] == "STATE_OBSERVED_ATTRIBUTION_UNKNOWN"


