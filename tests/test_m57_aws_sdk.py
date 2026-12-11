from datetime import UTC, datetime, timedelta

import pytest

from foundation.v3.aws_engineering import AwsReadAdapter, AwsRoleBinding, explicit_aws_client


def test_installed_botocore_regional_instance_read_contract():
    pytest.importorskip("boto3", reason="The optional AWS SDK is not installed.")
    from botocore.stub import ANY, Stubber

    account = "123456789012"
    region = "us-east-1"
    instance = "i-0123456789abcdef0"
    role = f"arn:aws:iam::{account}:role/ReviewedRead"
    external_id = "stubbed-role-external-id-0123456789"
    session_name = "mercurivops-" + external_id[-16:]
    role_session = f"arn:aws:sts::{account}:assumed-role/ReviewedRead/{session_name}"
    assumed = {
        "AccessKeyId": "ASIA" + "A" * 16, "SecretAccessKey": "B" * 40, "SessionToken": "synthetic-sdk-session",
        "Expiration": datetime.now(UTC) + timedelta(minutes=15),
    }
    platform = explicit_aws_client("sts", region, {**assumed, "AccessKeyId": "ASIA" + "C" * 16})
    identity = explicit_aws_client("sts", region, assumed)
    ec2 = explicit_aws_client("ec2", region, assumed)
    assert ec2.meta.endpoint_url == "https://ec2.us-east-1.amazonaws.com"
    assert ec2.meta.config.retries["total_max_attempts"] == 1
    assert (ec2.meta.config.connect_timeout, ec2.meta.config.read_timeout) == (3, 5)
    binding = AwsRoleBinding(account_id=account, role_arn=role, region=region, external_id=external_id)
    with Stubber(platform) as bootstrap, Stubber(identity) as identity_calls, Stubber(ec2) as reads:
        bootstrap.add_response("assume_role", {
            "AssumedRoleUser": {"Arn": role_session, "AssumedRoleId": "AROATESTSESSION:fixture"},
            "Credentials": assumed,
        }, {"RoleArn": role, "ExternalId": external_id, "RoleSessionName": session_name,
            "DurationSeconds": 900, "Policy": ANY})
        identity_calls.add_response("get_caller_identity", {"Arn": role_session, "Account": account}, {})
        reads.add_response("describe_instances", {"Reservations": [{"OwnerId": account, "Instances": [{
            "InstanceId": instance, "InstanceType": "t3.micro", "State": {"Name": "running"},
        }]}]}, {"InstanceIds": [instance]})
        bootstrap.add_response("assume_role", {
            "AssumedRoleUser": {"Arn": role_session, "AssumedRoleId": "AROATESTSESSION:fixture"},
            "Credentials": assumed,
        }, {"RoleArn": role, "ExternalId": external_id, "RoleSessionName": session_name,
            "DurationSeconds": 900, "Policy": ANY})
        identity_calls.add_response("get_caller_identity", {"Arn": role_session, "Account": account}, {})
        reads.add_response("stop_instances", {"StoppingInstances": [
            {"InstanceId": instance, "CurrentState": {"Name": "stopping"}},
        ]}, {"InstanceIds": [instance], "Force": False, "Hibernate": False})

        def customer_client(service, requested_region, credentials):
            assert requested_region == region and credentials == assumed
            return {"sts": identity, "ec2": ec2}[service]

        adapter = AwsReadAdapter(platform, customer_client)
        evidence = adapter.inspect_instance(binding, instance)
        assert evidence.instance_id == instance and evidence.state == "running"
        adapter.stop_instance(binding, instance, deadline=int(datetime.now(UTC).timestamp()) + 60)
        for calls in (bootstrap, identity_calls, reads):
            calls.assert_no_pending_responses()
