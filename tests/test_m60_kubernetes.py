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

from foundation import app as app_module
from foundation.store import ConnectorOperation, Project
from foundation.v3.cloud_governance import CloudOwnership, CloudResource, ReviewedStopPrice
from foundation.v3.kubernetes import KubeAdapter, KubeIdentity, KubeResourceRequest
from foundation.v3.kubernetes_governance import KubeMutationAuthority
from foundation.v3.pricing_intelligence import PricingObservation

CLUSTER = "reviewed-cluster"
NAMESPACE = "staging"
API = "https://cluster.example.test"
DEPLOYMENT = "web"
UID = "11111111-2222-3333-4444-555555555555"
DEPLOYMENT_PATH = f"namespaces/{NAMESPACE}/deployments/{DEPLOYMENT}"
POD_PATH = f"namespaces/{NAMESPACE}/pods/web-abc"
SERVICE_PATH = f"namespaces/{NAMESPACE}/services/web"
KEY = f"kube:{CLUSTER}:{DEPLOYMENT_PATH}"
IDENTITY = KubeIdentity(cluster_id=CLUSTER, api_server=API, namespace=NAMESPACE,
                        credential_ref="kube-token-ref")


def kube_fixture():
    state = {
        "uid": UID, "resource_version": "12345", "generation": 1, "observed_generation": 1,
        "replicas": 2, "ready_replicas": 2, "available_replicas": 2, "restart_marker": None,
    }

    def responder(request):
        assert request.url.host == "cluster.example.test"
        assert request.headers["Authorization"] == "Bearer fixture-kube-token"
        path = request.url.path
        if request.method == "GET" and path == f"/api/v1/namespaces/{NAMESPACE}":
            return httpx.Response(200, json={"metadata": {"name": NAMESPACE}})
        if path.endswith(f"/deployments/{DEPLOYMENT}") and request.method == "GET":
            return httpx.Response(200, json={
                "metadata": {"name": DEPLOYMENT, "uid": state["uid"], "resourceVersion": state["resource_version"],
                             "generation": state["generation"]},
                "status": {"observedGeneration": state["observed_generation"], "replicas": state["replicas"],
                           "readyReplicas": state["ready_replicas"], "availableReplicas": state["available_replicas"],
                           "conditions": [{"type": "Available", "status": "True"}]},
                "spec": {"template": {"metadata": {"annotations": {"mercurivops.dev/restartedAt": state["restart_marker"]}}}},
            })
        if path.endswith(f"/deployments/{DEPLOYMENT}") and request.method == "PATCH":
            assert request.headers["Content-Type"] == "application/json-patch+json"
            patch = json.loads(request.content)
            assert patch[0] == {"op": "test", "path": "/metadata/uid", "value": state["uid"]}
            assert patch[1] == {"op": "test", "path": "/metadata/resourceVersion", "value": state["resource_version"]}
            assert patch[2]["op"] == "add"
            state["restart_marker"] = patch[2]["value"]
            state["generation"] += 1
            state["observed_generation"] = state["generation"]
            return httpx.Response(200, json={"metadata": {"uid": state["uid"], "generation": state["generation"]}})
        if path.endswith(f"/pods/{POD_PATH.rsplit('/', 1)[-1]}") and request.method == "GET":
            return httpx.Response(200, json={"metadata": {"name": "web-abc", "uid": UID}, "status": {"phase": "Running"}})
        if path.endswith(f"/services/{SERVICE_PATH.rsplit('/', 1)[-1]}") and request.method == "GET":
            return httpx.Response(200, json={"metadata": {"name": "web", "uid": UID}, "spec": {"clusterIP": "10.0.0.1"}})
        raise AssertionError(f"Unexpected Kubernetes request: {request.method} {request.url}")

    adapter = KubeAdapter(lambda _id, _identity: "fixture-kube-token", transport=httpx.MockTransport(responder))
    return adapter, state


def authority_fixture(at):
    def ownership(resource):
        return CloudOwnership(
            resource=resource, classification="MERCURIVOPS_NATIVE_MANAGED", source_id="fixture-reviewed-kube",
            source_revision="1", decision_actor_id="fixture-reviewer", revision=1, observed_at=at,
            valid_until=at + 1800, designated_non_production=True, numeric_id=UID,
        )

    def price(resource):
        return ReviewedStopPrice(
            resource=resource, incremental_upper_bound=Decimal("0.05"), horizon_hours=1,
            assumptions="Synthetic reviewer estimate for controlled restart coverage.",
            observation=PricingObservation(
                observation_id="controlled-m60", provider="kubernetes", product="workload.restart", sku="deployment",
                region=NAMESPACE, rate="0.01", billing_unit="hour", freshness_state="FRESH",
                retrieved_at=datetime.fromtimestamp(at, UTC).isoformat(),
                source_url="https://example.test/m60-synthetic", source_hash="synthetic-m60-review",
            ),
        )

    return KubeMutationAuthority(worker_id="m60-worker", reviewed_ownership=ownership, pricing=price,
                                 iac_targets=lambda *_: (KEY,))


def test_kube_adapter_contracts():
    adapter, state = kube_fixture()
    adapter.verify_cluster("fixture", IDENTITY)
    deployment = adapter.inspect("fixture", IDENTITY, KubeResourceRequest(resource_path=DEPLOYMENT_PATH))
    assert deployment.kind == "deployment" and deployment.uid == UID and deployment.available_replicas == 2
    pod = adapter.inspect("fixture", IDENTITY, KubeResourceRequest(resource_path=POD_PATH))
    assert pod.kind == "pod" and pod.phase == "Running"
    service = adapter.inspect("fixture", IDENTITY, KubeResourceRequest(resource_path=SERVICE_PATH))
    assert service.kind == "service"
    accepted = adapter.restart("fixture", IDENTITY, KubeResourceRequest(resource_path=DEPLOYMENT_PATH),
                               resource_version="12345", uid=UID, marker="m" * 32)
    assert accepted["generation"] == 2 and state["restart_marker"] == "m" * 32


def test_kube_diagnosis_evidence_backed():
    def responder(request):
        assert request.headers["Authorization"] == "Bearer fixture-kube-token"
        path = request.url.path
        if request.method == "GET" and path == f"/api/v1/namespaces/{NAMESPACE}":
            return httpx.Response(200, json={"metadata": {"name": NAMESPACE}})
        if path.endswith(f"/deployments/{DEPLOYMENT}") and request.method == "GET":
            return httpx.Response(200, json={
                "metadata": {"name": DEPLOYMENT, "uid": UID, "resourceVersion": "1", "generation": 1},
                "status": {"observedGeneration": 1, "replicas": 2, "readyReplicas": 1, "availableReplicas": 1,
                           "conditions": []},
                "spec": {"template": {"metadata": {"annotations": {}}}},
            })
        if path.endswith("/events") and request.method == "GET":
            return httpx.Response(200, json={"items": [{
                "type": "Warning", "reason": "BackOff",
                "involvedObject": {"name": DEPLOYMENT, "uid": UID},
                "message": "Back-off restarting failed container",
            }]})
        raise AssertionError(f"unexpected: {request.method} {request.url}")

    adapter = KubeAdapter(lambda _id, _identity: "fixture-kube-token", transport=httpx.MockTransport(responder))
    diagnosis = adapter.diagnose("fixture", IDENTITY, KubeResourceRequest(resource_path=DEPLOYMENT_PATH))
    assert "CrashLoopBackOff" in diagnosis.probable_cause
    assert diagnosis.confidence == "high"
    assert "Inspect container logs" in diagnosis.recommended_checks


def test_kube_restart_vertical_slice(tmp_path):
    adapter, state = kube_fixture()
    at = app_module.now()
    authority = authority_fixture(at)
    db_url = f"sqlite:///{tmp_path / 'm60.sqlite3'}"
    app = app_module.create_app(db_url, kube_adapter=adapter, kube_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "m60@example.test", "password": "fixture-m60-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Kube lab"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/kube/connections"
        saved = client.post(connections, json={"display_name": "Kube staging", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": DEPLOYMENT_PATH}
        assert client.post(endpoint + "/resources/grant", json=target).status_code == 200
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=CLUSTER,
            region=NAMESPACE, resource_id=DEPLOYMENT_PATH, canonical_id=KEY,
        )
        app.state.provision_kube_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        prepared = client.post(endpoint + "/restart", json={
            **target, "maximum_incremental_usd": "0.05", "horizon_hours": 1,
        })
        assert prepared.status_code == 200, prepared.text
        proposal = prepared.json()
        operation_id = proposal["operation_id"]
        assert app.state.run_kube_restart(operation_id, "m60-worker")["status"] == "PENDING"
        assert client.post(project + "/kube/restart/" + operation_id + "/approve",
                           json={"operation_digest": proposal["digest"]}).json()["status"] == "QUEUED"
        assert app.state.run_kube_restart(operation_id, "m60-worker")["status"] == "OBSERVING"
        assert state["restart_marker"] == proposal["intent"]["marker"]
        with app.state.database.begin() as db:
            row = db.get(ConnectorOperation, operation_id)
            receipt = json.loads(row.result_json)
            receipt["lease_expires_at"] = app_module.now() - 1
            receipt["next_probe_at"] = app_module.now() - 1
            row.result_json = json.dumps(receipt)
        assert app.state.run_kube_restart(operation_id, "m60-worker", reconcile=True)["status"] == "VERIFIED"
        with app.state.database() as db:
            row = db.get(ConnectorOperation, operation_id)
            receipt = json.loads(row.result_json)
            assert receipt["observed_marker"] is True and receipt["observed_generation"] == 2


WORKER_MODULE = '''
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from foundation.v3.cloud_governance import CloudOwnership, ReviewedStopPrice
from foundation.v3.kubernetes import KubeAdapter
from foundation.v3.kubernetes_governance import KubeMutationAuthority
from foundation.v3.pricing_intelligence import PricingObservation

CLUSTER = "__CLUSTER__"
NAMESPACE = "__NAMESPACE__"
API = "__API__"
DEPLOYMENT = "__DEPLOYMENT__"
UID = "__UID__"
KEY = "__KEY__"
STATE_FILE = Path("__STATE_FILE__")
AT = __AT__


def _read():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def _write(state):
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def _responder(request):
    path = request.url.path
    if request.method == "GET" and path == f"/api/v1/namespaces/{NAMESPACE}":
        return httpx.Response(200, json={"metadata": {"name": NAMESPACE}})
    if path.endswith(f"/deployments/{DEPLOYMENT}") and request.method == "GET":
        state = _read()
        return httpx.Response(200, json={
            "metadata": {"name": DEPLOYMENT, "uid": state["uid"], "resourceVersion": state["resource_version"],
                         "generation": state["generation"]},
            "status": {"observedGeneration": state["observed_generation"], "replicas": state["replicas"],
                       "readyReplicas": state["ready_replicas"], "availableReplicas": state["available_replicas"],
                       "conditions": [{"type": "Available", "status": "True"}]},
            "spec": {"template": {"metadata": {"annotations": {"mercurivops.dev/restartedAt": state["restart_marker"]}}}},
        })
    if path.endswith(f"/deployments/{DEPLOYMENT}") and request.method == "PATCH":
        state = _read()
        patch = json.loads(request.content)
        assert patch[0] == {"op": "test", "path": "/metadata/uid", "value": state["uid"]}
        assert patch[1] == {"op": "test", "path": "/metadata/resourceVersion", "value": state["resource_version"]}
        state["restart_marker"] = patch[2]["value"]
        state["generation"] += 1
        state["observed_generation"] = state["generation"]
        _write(state)
        return httpx.Response(200, json={"metadata": {"uid": state["uid"], "generation": state["generation"]}})
    raise AssertionError(f"unexpected: {request.method} {request.url}")


def build_kube_authority():
    adapter = KubeAdapter(lambda _c, _i: "fixture-kube-token", transport=httpx.MockTransport(_responder))

    def ownership(resource):
        return CloudOwnership(resource=resource, classification="MERCURIVOPS_NATIVE_MANAGED", source_id="w",
                              source_revision="1", decision_actor_id="w", revision=1, observed_at=AT,
                              valid_until=AT + 1800, designated_non_production=True, numeric_id=UID)

    def price(resource):
        return ReviewedStopPrice(resource=resource, incremental_upper_bound=Decimal("0.05"), horizon_hours=1,
                                 assumptions="worker fixture", observation=PricingObservation(
                                     observation_id="w", provider="kubernetes", product="workload.restart",
                                     sku="deployment", region=NAMESPACE, rate="0.01", billing_unit="hour",
                                     freshness_state="FRESH", retrieved_at=datetime.fromtimestamp(AT, UTC).isoformat(),
                                     source_url="https://example.test/w", source_hash="w"))

    return adapter, KubeMutationAuthority(worker_id="m60-worker", reviewed_ownership=ownership, pricing=price,
                                          iac_targets=lambda *_: (KEY,))
'''


@pytest.mark.multiprocess
def test_kube_worker_lifecycle_launches_consumes_and_exits(tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "uid": UID, "resource_version": "12345", "generation": 1, "observed_generation": 1,
        "replicas": 2, "ready_replicas": 2, "available_replicas": 2, "restart_marker": None,
    }), encoding="utf-8")
    at = app_module.now()
    content = (WORKER_MODULE
               .replace("__CLUSTER__", CLUSTER).replace("__NAMESPACE__", NAMESPACE).replace("__API__", API)
               .replace("__DEPLOYMENT__", DEPLOYMENT).replace("__UID__", UID).replace("__KEY__", KEY)
               .replace("__STATE_FILE__", str(state_file).replace("\\", "\\\\")).replace("__AT__", str(at)))
    (tmp_path / "m60_authority_mod.py").write_text(content, encoding="utf-8")

    sys.path.insert(0, str(tmp_path))
    try:
        authority_mod = __import__("m60_authority_mod")
        adapter, authority = authority_mod.build_kube_authority()
    finally:
        sys.path.pop(0)

    db_url = f"sqlite:///{tmp_path / 'worker.sqlite3'}"
    app = app_module.create_app(db_url, kube_adapter=adapter, kube_authority=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "worker-kube@example.test", "password": "fixture-m60-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Worker Kube"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}"
        project = base + "/projects/lab"
        connections = project + "/kube/connections"
        saved = client.post(connections, json={"display_name": "Kube worker", **IDENTITY.model_dump()}).json()
        connection = saved["connection_id"]
        endpoint = connections + "/" + connection
        assert client.post(endpoint + "/verify").status_code == 200
        target = {"resource_path": DEPLOYMENT_PATH}
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection, account_id=CLUSTER,
            region=NAMESPACE, resource_id=DEPLOYMENT_PATH, canonical_id=KEY,
        )
        app.state.provision_kube_management_grants(resource, saved["owner_id"])
        assert client.post(endpoint + "/management-registration", json=target).status_code == 200
        prepared = client.post(endpoint + "/restart", json={
            **target, "maximum_incremental_usd": "0.05", "horizon_hours": 1,
        })
        assert prepared.status_code == 200, prepared.text
        proposal = prepared.json()
        operation_id = proposal["operation_id"]
        assert client.post(project + "/kube/restart/" + operation_id + "/approve",
                           json={"operation_digest": proposal["digest"]}).json()["status"] == "QUEUED"

    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
    repo_root = Path(__file__).resolve().parent.parent

    def run_worker(max_polls):
        proc = subprocess.run(
            [sys.executable, "-m", "services.cloud_worker", "--provider", "kubernetes",
             "--database-url", db_url, "--authority-module", "m60_authority_mod",
             "--max-polls", str(max_polls), "--interval", "0.2"],
            cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr

    run_worker(2)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["restart_marker"] is not None and state["generation"] == 2

    verify_app = app_module.create_app(db_url)
    with verify_app.state.database.begin() as db:
        row = db.get(ConnectorOperation, operation_id)
        assert row.status == "OBSERVING"
        receipt = json.loads(row.result_json)
        receipt["lease_expires_at"] = app_module.now() - 1
        receipt["next_probe_at"] = app_module.now() - 1
        row.result_json = json.dumps(receipt)

    run_worker(2)
    with verify_app.state.database.begin() as db:
        row = db.get(ConnectorOperation, operation_id)
        receipt = json.loads(row.result_json)
        assert row.status == "VERIFIED"
        assert receipt["observed_marker"] is True

