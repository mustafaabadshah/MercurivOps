import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel
from test_m57_aws import ACCOUNT, INSTANCE, fixture_aws_adapter

from foundation import app as app_module
from foundation.store import CloudResourceReservation, Project
from foundation.v3.aws_engineering import AwsRoleBinding
from foundation.v3.cloud_governance import (
    PREPARE_STOP,
    STOP_RECEIPT,
    CloudOwnership,
    CloudResource,
    ProductionCloudAuthority,
    ReviewedStopPrice,
)
from foundation.v3.iac_engineering import StatefulIacHarness
from foundation.v3.pricing_intelligence import PricingObservation
from services.cloud_worker import drain_cloud_stops

ARN = f"arn:aws:ec2:us-east-1:{ACCOUNT}:instance/{INSTANCE}"


def test_stop_adapter_sends_only_one_non_forced_request():
    adapter, assumptions = fixture_aws_adapter()
    factory = adapter.client_factory
    requests = []
    current_id = INSTANCE

    def client(service, region, credential):
        scoped = factory(service, region, credential)
        if service == "ec2":
            def stop(**arguments):
                requests.append(arguments)
                return {"StoppingInstances": [{"InstanceId": current_id, "CurrentState": {"Name": "stopping"}}]}

            scoped.stop_instances = stop
        return scoped

    adapter.client_factory = client
    role = AwsRoleBinding(account_id=ACCOUNT, role_arn=f"arn:aws:iam::{ACCOUNT}:role/ReadOnly",
                          region="us-east-1", external_id="m57-fixture-external-id-123456789")
    adapter.stop_instance(role, INSTANCE, deadline=app_module.now() + 60)
    assert requests == [{"InstanceIds": [INSTANCE], "Force": False, "Hibernate": False}]
    assert json.loads(assumptions[0]["Policy"])["Statement"][-1] == {
        "Effect": "Allow", "Action": "ec2:StopInstances", "Resource": ARN,
        "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}},
    }
    with pytest.raises(TimeoutError):
        adapter.stop_instance(role, INSTANCE, deadline=app_module.now())
    with pytest.raises(ValueError):
        adapter.stop_instance(role, "i-*", deadline=app_module.now() + 60)
    assert len(requests) == 1
    current_id = "i-99999999999999999"
    with pytest.raises(ValueError, match="exact instance"):
        adapter.stop_instance(role, INSTANCE, deadline=app_module.now() + 60)
    assert len(requests) == 2


def test_production_registration_cost_reservation_and_same_conversation(tmp_path, monkeypatch):
    now = app_module.now()
    adapter, _ = fixture_aws_adapter()
    original_read = adapter.inspect_instance
    state = {"classification": "UNKNOWN", "instance": "running", "stop_requests": 0}

    def inspect_instance(binding, instance_id):
        return original_read(binding, instance_id).model_copy(update={"state": state["instance"]})

    def stop_instance(binding, instance_id, *, deadline):
        assert (binding.account_id, binding.region, instance_id) == (ACCOUNT, "us-east-1", INSTANCE)
        assert deadline > app_module.now()
        state["stop_requests"] += 1
        state["instance"] = "stopped"

    def ownership(resource):
        return CloudOwnership(
            resource=resource, classification=state["classification"], source_id="reviewed-test-inventory",
            source_revision="management-evidence-1", decision_actor_id="fixture-reviewer", revision=1,
            observed_at=now, valid_until=now + 1800, designated_non_production=True,
        )

    def price(resource):
        return ReviewedStopPrice(
            resource=resource, incremental_upper_bound=Decimal("0.10"), horizon_hours=2,
            assumptions="Synthetic independent reviewer bound for dispatch-related costs.",
            observation=PricingObservation(
                observation_id="reviewed-fixture-only", provider="aws", product="ec2.compute", sku="t3.micro",
                region="us-east-1", rate="0.50", billing_unit="hour", freshness_state="FRESH",
                retrieved_at=datetime.fromtimestamp(now, UTC).isoformat(),
                source_url="https://example.test/approved-fixture-price", source_hash="reviewed-price-test-digest",
            ),
        )

    adapter.inspect_instance = inspect_instance
    adapter.stop_instance = stop_instance
    authority = ProductionCloudAuthority(
        worker_id="provider-worker", reviewed_ownership=ownership, pricing=price, iac_targets=lambda *_: (ARN,),
    )
    app = app_module.create_app(f"sqlite:///{tmp_path / 'aws-governed.sqlite3'}", aws_read_adapter=adapter,
                                production_cloud=authority)
    app.state.iac_harness = StatefulIacHarness(engine="opentofu")
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "m57-governed@example.test", "password": "fixture-password-m57",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Review lab"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab resources", created_at=1, updated_at=1))
        root = f"/workspaces/{workspace}"
        project = root + "/projects/lab"
        connection = client.post(project + "/aws/connections", json={
            "display_name": "Review lab", "account_id": ACCOUNT,
            "role_arn": f"arn:aws:iam::{ACCOUNT}:role/ReadOnly", "region": "us-east-1",
        }).json()
        instance_id = connection["connection_id"]
        connection_url = project + "/aws/connections/" + instance_id
        assert client.post(connection_url + "/verify").status_code == 200
        assert client.post(connection_url + "/resources/instance/grant", json={"resource_id": INSTANCE}).status_code == 200
        registration = connection_url + "/management-registration"
        target = {"resource_id": INSTANCE}
        assert client.post(registration, json=target).status_code == 403
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=instance_id, account_id=ACCOUNT,
            region="us-east-1", resource_id=INSTANCE, canonical_id=ARN,
        )
        with pytest.raises(PermissionError):
            app.state.provision_reviewed_cloud_grants(resource, connection["owner_id"])
        state["classification"] = "MERCURIVOPS_NATIVE_MANAGED"
        assert len(app.state.provision_reviewed_cloud_grants(resource, connection["owner_id"])) == 2
        state["classification"] = "UNKNOWN"
        assert client.post(registration, json={**target, "classification": "MERCURIVOPS_NATIVE_MANAGED"}).status_code == 422
        assert client.post(registration, json=target).status_code == 403
        plan = client.post(project + "/iac/plan", json={"engine": "opentofu", "create_count": 1}).json()
        plan_url = project + "/iac/proposals/" + plan["proposal_id"]
        assert client.post(plan_url + "/approve").status_code == 200
        with app.state.database.begin() as db:
            db.add(CloudResourceReservation(
                canonical_id=ARN, workspace_id=workspace, project_id="lab", operation_id="prior-native",
                worker_id="provider-worker", authority="native", lease_expires_at=now - 1,
            ))
        conflict = client.post(plan_url + "/execute", json={"operation_id": "iac_conflict"})
        assert conflict.status_code == 409 and "reserved" in conflict.text
        with app.state.database.begin() as db:
            db.delete(db.get(CloudResourceReservation, ARN))
        assert client.post(plan_url + "/execute", json={"operation_id": "iac_after_reservation"}).status_code == 200
        state["classification"] = "MERCURIVOPS_NATIVE_MANAGED"
        assert client.post(registration, json=target).status_code == 200
        assert client.post(registration, json=target).status_code == 409
        assert client.post(connection_url + "/stop", json={
            **target, "maximum_incremental_usd": "0.00", "horizon_hours": 2,
        }).status_code == 403

        def chat_call(name, capability, arguments, *, conversation=None, mode="execute"):
            script = [AIMessage(content="", tool_calls=[{
                "name": name, "id": mode + "-" + capability,
                "args": {"capability_id": capability, "instance_id": instance_id, "arguments": arguments},
            }])]
            monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model",
                                lambda **_: ScriptedToolChatModel(script=script))
            return client.post(root + "/chat", json={
                "question": "Review my scoped EC2 operation", "mode": mode, "aws_connection_id": instance_id,
                "use_agent_runtime": True,
                **({"conversation_id": conversation} if conversation else {"project_id": "lab", "new_conversation": True}),
            })

        read = chat_call("invoke_connector_read", "aws.ec2.instance.inspect", target, mode="ask")
        assert read.status_code == 200 and "aws.ec2.instance.inspect" in read.text, read.text
        done = next(block for block in read.text.split("\n\n") if block.startswith("event: done"))
        conversation_id = json.loads(done.split("data: ", 1)[1])["conversation_id"]
        draft = chat_call("propose_connector_mutation", PREPARE_STOP, {
            **target, "maximum_incremental_usd": "0.10", "horizon_hours": 2,
        }, conversation=conversation_id)
        assert draft.status_code == 200 and PREPARE_STOP in draft.text, draft.text
        cards = root + "/conversations/" + conversation_id + "/cloud-stops"
        operation, = client.get(cards).json()
        assert operation["status"] == "PENDING" and state["stop_requests"] == 0
        operation_id = operation["operation_id"]
        approval = project + "/aws/stop/" + operation_id + "/approve"
        assert client.post(approval, json={"operation_digest": operation["digest"]}).json()["status"] == "QUEUED"
        with app.state.database.begin() as db:
            db.add(CloudResourceReservation(
                canonical_id=ARN, workspace_id=workspace, project_id="lab", operation_id="uncertain-iac",
                worker_id="iac-apply", authority="iac", lease_expires_at=now - 1,
            ))
        assert drain_cloud_stops(app, "provider-worker")[operation_id] == "NOT_DISPATCHED"
        assert state["stop_requests"] == 0
        with app.state.database.begin() as db:
            db.delete(db.get(CloudResourceReservation, ARN))
        assert drain_cloud_stops(app, "provider-worker")[operation_id] == "VERIFIED"
        assert state["stop_requests"] == 1
        assert client.get(cards).json()[0]["receipt"]["observed_state"] == "stopped"
        receipt = chat_call("invoke_connector_read", STOP_RECEIPT, {"operation_id": operation_id},
                            conversation=conversation_id, mode="ask")
        assert receipt.status_code == 200 and STOP_RECEIPT in receipt.text, receipt.text
        assert drain_cloud_stops(app, "provider-worker") == {}
        assert state["stop_requests"] == 1
        assert client.post(root + "/connections/v31/" + instance_id + "/revoke").status_code == 200
        assert client.get(cards).json() == []
