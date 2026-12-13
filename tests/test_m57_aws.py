import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.aws_engineering import INSPECT_INSTANCE, INSPECT_SUBNET, INSPECT_VPC, AwsReadAdapter, AwsRoleBinding

VPC = "vpc-0123456789abcdef0"
SUBNET = "subnet-0123456789abcdef0"
INSTANCE = "i-0123456789abcdef0"
ACCOUNT = "123456789012"


def test_aws_rejects_role_without_external_id_enforcement():
    adapter, _ = fixture_aws_adapter(allow_unscoped_trust=True)
    binding = AwsRoleBinding(account_id=ACCOUNT, role_arn=f"arn:aws:iam::{ACCOUNT}:role/ReadOnly",
                             region="us-east-1", external_id="fixture-connection-id-" + "1" * 32)
    with pytest.raises(PermissionError, match="missing or different external ID"):
        adapter.verify_identity(binding)


def test_provider_webhook_requires_config_and_remembers_delivery(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'webhooks.sqlite3'}"
    monkeypatch.delenv("MERCURIVOPS_GITLAB_WEBHOOK_SECRET", raising=False)
    headers = {"X-Gitlab-Token": "fixture-gitlab-secret", "X-Gitlab-Event-UUID": "m57-fixture-delivery"}
    with TestClient(app_module.create_app(url)) as client:
        assert client.post("/webhooks/gitlab", headers=headers, json={}).status_code == 503
        monkeypatch.setenv("MERCURIVOPS_GITLAB_WEBHOOK_SECRET", headers["X-Gitlab-Token"])
        assert client.post("/webhooks/gitlab", headers=headers, json={"object_kind": "pipeline"}).status_code == 200
    with TestClient(app_module.create_app(url)) as client:
        assert client.post("/webhooks/gitlab", headers=headers, json={"object_kind": "pipeline"}).status_code == 409


def fixture_aws_adapter(*, allow_unscoped_trust=False, resource_owner=ACCOUNT):
    calls = []
    credentials = {"AccessKeyId": "fixture-id", "SecretAccessKey": "fixture-secret",
                   "SessionToken": "fixture-token", "Expiration": datetime.now(UTC) + timedelta(minutes=15)}

    class AccessDenied(Exception):
        def __init__(self):
            super().__init__("Fixture denied the trust probe.")
            self.response = {"Error": {"Code": "AccessDenied"}}

    class FixtureSts:
        def assume_role(self, **params):
            if params["RoleSessionName"] == "mercurivops-trust-check" and not allow_unscoped_trust:
                raise AccessDenied
            self.arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/ReadOnly/{params['RoleSessionName']}"
            calls.append(params)
            return {"AssumedRoleUser": {"Arn": self.arn}, "Credentials": credentials}

        def get_caller_identity(self):
            return {"Arn": self.arn, "Account": ACCOUNT}

        def describe_vpcs(self, *, VpcIds):
            assert VpcIds == [VPC]
            return {"Vpcs": [{"VpcId": VPC, "OwnerId": ACCOUNT, "State": "available", "CidrBlock": "10.32.0.0/16"}]}

        def describe_subnets(self, *, SubnetIds):
            assert SubnetIds == [SUBNET]
            return {"Subnets": [{
                "SubnetId": SUBNET, "OwnerId": resource_owner, "VpcId": VPC, "State": "available",
                "CidrBlock": "10.32.1.0/24", "MapPublicIpOnLaunch": True,
            }]}

        def describe_instances(self, *, InstanceIds):
            assert InstanceIds == [INSTANCE]
            return {"Reservations": [{"OwnerId": resource_owner, "Instances": [{
                "InstanceId": INSTANCE, "VpcId": VPC, "SubnetId": SUBNET, "InstanceType": "t3.micro",
                "State": {"Name": "stopped"}, "PublicIpAddress": "192.0.2.1", "Tags": [{"Value": "fixture-private-tag"}],
            }]}]}

    sts = FixtureSts()

    def client_factory(service, region, supplied):
        assert service in {"sts", "ec2"} and region == "us-east-1" and supplied == credentials
        return sts

    return AwsReadAdapter(sts, client_factory), calls


@pytest.mark.parametrize(("method", "resource_id"), [("inspect_subnet", SUBNET), ("inspect_instance", INSTANCE)])
def test_aws_denies_same_id_from_wrong_provider_account(method, resource_id):
    adapter, _ = fixture_aws_adapter(resource_owner="999999999999")
    binding = AwsRoleBinding(account_id=ACCOUNT, role_arn=f"arn:aws:iam::{ACCOUNT}:role/ReadOnly",
                             region="us-east-1", external_id="fixture-connection-id-" + "1" * 32)
    with pytest.raises(PermissionError, match="outside the authorized account"):
        getattr(adapter, method)(binding, resource_id)


def test_aws_scoped_identity_vpc_read_and_revocation(tmp_path, monkeypatch):
    adapter, calls = fixture_aws_adapter()
    app = app_module.create_app(f"sqlite:///{tmp_path / 'aws.sqlite3'}", aws_read_adapter=adapter)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "aws-m57@example.test", "password": "fixture-aws-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "AWS fixture"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            for pid in ("allowed", "other"):
                db.add(Project(id=pid, workspace_id=workspace, name=pid, created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/allowed/aws/connections"
        setup = {"display_name": "Scoped role", "account_id": ACCOUNT,
                 "role_arn": f"arn:aws:iam::{ACCOUNT}:role/ReadOnly", "region": "us-east-1"}
        assert client.post(base, json={**setup, "account_id": "999999999999"}).status_code == 422
        created = client.post(base, json=setup)
        assert created.status_code == 201
        connection = created.json()
        reference = f"{base}/{connection['connection_id']}"
        assert connection["status"] == "VERIFICATION_PENDING"
        assert calls == []
        assert client.post(reference.replace("/allowed/", "/other/") + "/verify").status_code == 404
        verified = client.post(reference + "/verify")
        assert verified.status_code == 200, verified.text
        assert verified.json()["status"] == "CONNECTED"
        assert calls[0]["ExternalId"] == connection["aws_role"]["external_id"]
        assert calls[0]["DurationSeconds"] == 900
        assert len(json.loads(calls[0]["Policy"])["Statement"]) == 1
        body = {"vpc_id": VPC}
        assert client.post(reference + "/vpc-inspection", json=body).status_code == 403
        assert len(calls) == 1
        assert client.post(reference + "/vpc-grants", json=body).status_code == 200
        read = client.post(reference + "/vpc-inspection", json=body)
        assert read.status_code == 200, read.text
        assert read.json()["evidence"] == {
            "account_id": ACCOUNT, "region": "us-east-1", "vpc_id": VPC, "state": "available",
            "ipv4_cidr": "10.32.0.0/16", "management_ownership": "UNKNOWN",
        }
        assert "fixture-secret" not in read.text and "fixture-token" not in verified.text
        assert json.loads(calls[-1]["Policy"])["Statement"][1]["Condition"] == {
            "StringEquals": {"aws:RequestedRegion": "us-east-1"},
        }
        model = ScriptedToolChatModel(script=[
            AIMessage(content="", tool_calls=[{
                "name": "discover_connector_reads", "id": "aws-discover", "args": {"connector_id": "aws"},
            }]),
            AIMessage(content="", tool_calls=[{
                "name": "invoke_connector_read", "id": "aws-inspect",
                "args": {"capability_id": INSPECT_VPC, "instance_id": connection["connection_id"],
                         "arguments": body},
            }]),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: model)
        run = client.post(f"/workspaces/{workspace}/agent/run", json={
            "question": "Inspect the authorized VPC", "project_id": "allowed",
        })
        assert run.status_code == 200, run.text
        assert any(entry["tool_name"] == INSPECT_VPC and entry["allowed"] for entry in run.json()["tool_calls"])
        assert client.post(reference + "/vpc-grants/revoke", json=body).status_code == 200
        assert client.post(reference + "/vpc-inspection", json=body).status_code == 403
        assert len(calls) == 3

        for kind, resource_id, capability, action, expected in (
            ("subnet", SUBNET, INSPECT_SUBNET, "DescribeSubnets", {
                "subnet_id": SUBNET, "vpc_id": VPC, "state": "available", "ipv4_cidr": "10.32.1.0/24",
                "auto_assign_public_ipv4": True,
            }),
            ("instance", INSTANCE, INSPECT_INSTANCE, "DescribeInstances", {
                "instance_id": INSTANCE, "vpc_id": VPC, "subnet_id": SUBNET, "state": "stopped",
                "instance_type": "t3.micro", "public_ipv4_assigned": True,
            }),
        ):
            target = reference + "/resources/" + kind
            body = {"resource_id": resource_id}
            assert client.post(target + "/grant", json={"resource_id": VPC}).status_code == 422
            assert client.post(target + "/inspect", json=body).status_code == 403
            granted = client.post(target + "/grant", json=body)
            assert granted.status_code == 200, granted.text
            arn = f"arn:aws:ec2:us-east-1:{ACCOUNT}:{kind}/{resource_id}"
            assert granted.json()["resource_id"] == arn
            assert granted.json()["permitted_operations"] == [capability]
            assert client.post(target.replace("/allowed/", "/other/") + "/inspect", json=body).status_code == 404
            result = client.post(target + "/inspect", json=body)
            assert result.status_code == 200, result.text
            assert result.json()["evidence"] == {
                "account_id": ACCOUNT, "region": "us-east-1", "management_ownership": "UNKNOWN", **expected,
            }
            assert "192.0.2.1" not in result.text and "fixture-private-tag" not in result.text
            assert json.loads(calls[-1]["Policy"])["Statement"][1] == {
                "Effect": "Allow", "Action": "ec2:" + action, "Resource": "*",
                "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}},
            }
            model = ScriptedToolChatModel(script=[
                AIMessage(content="", tool_calls=[{
                    "name": "discover_connector_reads", "id": f"discover-{kind}", "args": {"connector_id": "aws"},
                }]),
                AIMessage(content="", tool_calls=[{
                    "name": "invoke_connector_read", "id": f"inspect-{kind}",
                    "args": {"capability_id": capability, "instance_id": connection["connection_id"], "arguments": body},
                }]),
            ])
            agent = client.post(f"/workspaces/{workspace}/agent/run", json={
                "question": f"Inspect the authorized {kind}", "project_id": "allowed",
            })
            assert agent.status_code == 200, agent.text
            assert any(entry["tool_name"] == capability and entry["allowed"] for entry in agent.json()["tool_calls"])
            assert client.post(target + "/revoke", json=body).status_code == 200
            assert client.post(target + "/inspect", json=body).status_code == 403
        assert len(calls) == 7

        other = client.post(base, json={**setup, "display_name": "Second scoped role"}).json()
        other_id = other["connection_id"]
        other_ref = f"{base}/{other_id}"
        assert client.post(other_ref + "/verify").status_code == 200
        assert client.post(other_ref + "/vpc-grants", json={"vpc_id": VPC}).status_code == 200

        def selected_model():
            return ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
                "name": "invoke_connector_read", "id": "selected-vpc",
                "args": {"capability_id": INSPECT_VPC, "instance_id": other_id, "arguments": {"vpc_id": VPC}},
            }])])

        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: selected_model())
        route = f"/workspaces/{workspace}/agent/run"
        request = {"question": "Inspect the selected VPC", "project_id": "allowed"}
        ambiguous = client.post(route, json=request)
        assert ambiguous.status_code == 200
        assert not any(call.get("allowed") and call["tool_name"] == INSPECT_VPC
                       for call in ambiguous.json()["tool_calls"])
        selected = client.post(route, json={**request, "aws_connection_id": other_id})
        assert selected.status_code == 200
        assert any(call.get("allowed") and call["tool_name"] == INSPECT_VPC for call in selected.json()["tool_calls"])
        assert client.post(route, json={**request, "project_id": "other", "aws_connection_id": other_id}).status_code == 404
        assert client.post(f"/workspaces/{workspace}/connections/v31/{other_id}/revoke").status_code == 200
        assert client.post(route, json={**request, "aws_connection_id": other_id}).status_code == 404
