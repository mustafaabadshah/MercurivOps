import json
import multiprocessing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_m57_aws import ACCOUNT, INSTANCE, fixture_aws_adapter

from foundation import app as app_module
from foundation.store import Project, ResourceGrantRecord
from foundation.v3.cloud_governance import STOP_INSTANCE, CloudOwnership, ControlledCloudAuthority
from foundation.v3.connection_broker import ResourceGrantView
from foundation.v3.pricing_intelligence import PricingObservation
from services.cloud_worker import drain_cloud_stops


def controlled_fixture(state_path, observed_at):
    def state():
        return json.loads(state_path.read_text(encoding="utf-8"))

    provider, _ = fixture_aws_adapter()
    original = provider.inspect_instance

    def read_instance(binding, resource_id):
        assert resource_id == INSTANCE
        current = state()
        return original(binding, resource_id).model_copy(update={
            "state": current["state"], "instance_type": current.get("instance_type", "t3.micro"),
        })

    def ownership(resource):
        cloud = state()
        return CloudOwnership(
            resource=resource, classification=cloud["classification"], source_id="isolated-test-inventory",
            source_revision="fixture-inventory-001", decision_actor_id="fixture-custodian", revision=cloud["revision"],
            observed_at=observed_at, valid_until=observed_at + 1800, designated_non_production=True,
        )

    def price(_resource):
        if state()["pricing"]:
            return PricingObservation(
                observation_id="controlled-rate", provider="aws", product="ec2.compute", sku="t3.micro",
                region="us-east-1", rate="0.50", billing_unit="hour", freshness_state="FIXTURE",
                retrieved_at=datetime.fromtimestamp(observed_at + state().get("pricing_offset", 0), UTC).isoformat(),
                source_url="https://example.test/controlled-rate", source_hash="controlled-rate-revision",
            )
        return None

    def stop(resource):
        assert resource.resource_id == INSTANCE and resource.account_id == ACCOUNT and resource.region == "us-east-1"
        cloud = state()
        cloud["writes"] += 1
        cloud["state"] = "stopping"
        state_path.write_text(json.dumps(cloud), encoding="utf-8")
        raise TimeoutError("Fixture lost the provider response after accepting the request.")

    provider.inspect_instance = read_instance
    authority = ControlledCloudAuthority(worker_id="fixture-worker", ownership=ownership, pricing=price, stop=stop)
    return provider, authority


def dispatch_in_worker(database_url, state_file, observed_at, operation_id, receipt_file):
    provider, authority = controlled_fixture(Path(state_file), observed_at)
    application = app_module.create_app(database_url, aws_read_adapter=provider, controlled_cloud=authority)
    assert drain_cloud_stops(application, "fixture-worker")[operation_id] == "RECONCILIATION_REQUIRED"
    receipt = application.state.run_controlled_cloud_stop(operation_id, "fixture-worker")
    Path(receipt_file).write_text(json.dumps(receipt), encoding="utf-8")


@pytest.mark.multiprocess
def test_controlled_stop_requires_current_authority_and_never_replays_lost_response(tmp_path):
    state_path = tmp_path / "fixture-state.json"
    cloud = {"state": "running", "classification": "UNKNOWN", "revision": 1, "writes": 0, "pricing": False}

    def update(**fields):
        cloud.update(fields)
        state_path.write_text(json.dumps(cloud), encoding="utf-8")

    update()
    observed_at = app_module.now()
    provider, authority = controlled_fixture(state_path, observed_at)
    url = f"sqlite:///{tmp_path / 'controlled-cloud.sqlite3'}"
    app = app_module.create_app(url, aws_read_adapter=provider, controlled_cloud=authority)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "controlled-stop@example.test", "password": "fixture-password-97",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Controlled AWS fixture"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        root = f"/workspaces/{workspace}/projects/lab/aws"
        connection = client.post(root + "/connections", json={
            "display_name": "Fixture lab", "account_id": ACCOUNT,
            "role_arn": f"arn:aws:iam::{ACCOUNT}:role/ReadOnly", "region": "us-east-1",
        }).json()
        connection_id = connection["connection_id"]
        connection_url = root + "/connections/" + connection_id
        assert client.post(connection_url + "/verify").status_code == 200
        assert client.post(connection_url + "/resources/instance/grant", json={"resource_id": INSTANCE}).status_code == 200
        request = {"resource_id": INSTANCE, "maximum_incremental_usd": "0.00", "horizon_hours": 2}
        prepare = connection_url + "/controlled-stop"
        assert client.post(prepare, json=request).status_code == 403
        resource = f"arn:aws:ec2:us-east-1:{ACCOUNT}:instance/{INSTANCE}"
        grant_id = app_module.digest(f"{connection_id}:{resource}:{STOP_INSTANCE}")[:32]
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace, project_id="lab",
            actor_id=connection["owner_id"], provider_id="aws", resource_id=resource, permitted_operations=[STOP_INSTANCE],
        )
        with app.state.database.begin() as db:
            db.add(ResourceGrantRecord(
                id=grant_id, connection_id=connection_id, workspace_id=workspace, project_id="lab",
                actor_id=connection["owner_id"], resource_id=resource, status="ACTIVE",
                grant_json=grant.model_dump_json(), updated_at=observed_at,
            ))
        assert client.post(prepare, json=request).status_code == 403
        update(classification="IAC_MANAGED")
        assert client.post(prepare, json=request).status_code == 403
        update(classification="MERCURIVOPS_NATIVE_MANAGED")
        assert client.post(prepare, json=request).status_code == 403
        update(pricing=True, pricing_offset=-7200)
        assert client.post(prepare, json=request).status_code == 403
        update(pricing_offset=0)
        proposed = client.post(prepare, json=request)
        assert proposed.status_code == 200, proposed.text
        proposal = proposed.json()
        operation_id = proposal["operation_id"]
        operation = root + "/controlled-stop/" + operation_id
        assert proposal["intent"]["cost"]["estimated_baseline_compute"] == "1.00"
        assert proposal["intent"]["cost"]["incremental_compute"] == "0.00"
        worker = app.state.run_controlled_cloud_stop
        with pytest.raises(PermissionError, match="worker"):
            worker(operation_id, "wrong-worker")
        assert worker(operation_id, "fixture-worker")["status"] == "PENDING"
        assert client.post(operation + "/approve", json={"operation_digest": "0" * 64}).status_code == 403
        approval = {"operation_digest": proposal["digest"]}
        update(revision=2)
        assert client.post(operation + "/approve", json=approval).status_code == 409
        update(revision=1)
        assert client.post(operation + "/approve", json=approval).json()["status"] == "QUEUED"
        update(revision=2)
        with pytest.raises(app_module.HTTPException, match="ownership or cost"):
            worker(operation_id, "fixture-worker")
        update(revision=1)
        update(instance_type="t3.small")
        with pytest.raises(PermissionError, match="state or type"):
            worker(operation_id, "fixture-worker")
        update(instance_type="t3.micro")
        assert cloud["writes"] == 0
        receipt_path = tmp_path / "worker-receipt.json"
        process = multiprocessing.get_context("spawn").Process(
            target=dispatch_in_worker, args=(url, str(state_path), observed_at, operation_id, str(receipt_path)),
        )
        process.start()
        try:
            process.join(30)
            assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.terminate()
                process.join(5)
            process.close()
        uncertain = json.loads(receipt_path.read_text(encoding="utf-8"))
        assert uncertain["status"] == "RECONCILIATION_REQUIRED"
        assert uncertain["receipt"]["observed_state"] == "stopping"
        assert uncertain["receipt"]["provider_accepted"] is False
        assert worker(operation_id, "fixture-worker")["status"] == "RECONCILIATION_REQUIRED"
        cloud = json.loads(state_path.read_text(encoding="utf-8"))
        assert cloud["writes"] == 1
        update(state="stopped")
        restarted = app_module.create_app(url, aws_read_adapter=provider, controlled_cloud=authority)
        assert drain_cloud_stops(restarted, "fixture-worker")[operation_id] == "VERIFIED"
        reconciled = restarted.state.run_controlled_cloud_stop(operation_id, "fixture-worker", reconcile=True)
        assert reconciled["status"] == "VERIFIED"
        assert reconciled["receipt"]["attribution"] == "STATE_OBSERVED_ATTRIBUTION_UNKNOWN"
        assert cloud["writes"] == 1
        assert client.get(operation).json()["receipt"] == reconciled["receipt"]
        with pytest.raises(PermissionError, match="worker"):
            app_module.create_app(url).state.run_controlled_cloud_stop(operation_id, "fixture-worker")
        assert client.post(f"/workspaces/{workspace}/connections/v31/{connection_id}/revoke").status_code == 200
        assert client.get(operation).status_code == 404
