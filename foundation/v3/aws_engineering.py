"""Explicit, read-only AWS identity and resource inspection for M57."""

import ipaddress
import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    RegisteredOperation,
)

ACCOUNT = r"^[0-9]{12}$"
REGION = r"^(us-(east|west)|af-south|ap-(east|south|southeast|northeast)|ca-(central|west)|eu-(central|west|north|south)|il-central|me-(south|central)|mx-central|sa-east)-[1-9][0-9]*$"
VPC_ID = r"^vpc-(?:[0-9a-f]{8}|[0-9a-f]{17})$"
SUBNET_ID = r"^subnet-(?:[0-9a-f]{8}|[0-9a-f]{17})$"
INSTANCE_ID = r"^i-(?:[0-9a-f]{8}|[0-9a-f]{17})$"
INSPECT_VPC = "aws.ec2.vpc.inspect"
INSPECT_SUBNET = "aws.ec2.subnet.inspect"
INSPECT_INSTANCE = "aws.ec2.instance.inspect"
AWS_READ_CAPABILITIES = {"vpc": INSPECT_VPC, "subnet": INSPECT_SUBNET, "instance": INSPECT_INSTANCE}
AWS_DESCRIBE_ACTIONS = {"vpc": "ec2:DescribeVpcs", "subnet": "ec2:DescribeSubnets", "instance": "ec2:DescribeInstances"}


class AwsRoleConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: str = Field(pattern=ACCOUNT)
    role_arn: str = Field(pattern=r"^arn:aws:iam::[0-9]{12}:role/([A-Za-z0-9+=,.@_-]+/)*[A-Za-z0-9+=,.@_-]+$", max_length=512)
    region: str = Field(pattern=REGION)

    @model_validator(mode="after")
    def validate_account(self):
        if self.role_arn.split(":")[4] != self.account_id:
            raise ValueError("The role ARN must belong to the requested AWS account.")
        return self


class AwsRoleBinding(AwsRoleConfiguration):
    external_id: str = Field(min_length=32, max_length=80)


class AwsVpcRequest(Contract):
    vpc_id: str = Field(pattern=VPC_ID)


class AwsSubnetRequest(Contract):
    resource_id: str = Field(pattern=SUBNET_ID)


class AwsInstanceRequest(Contract):
    resource_id: str = Field(pattern=INSTANCE_ID)


class AwsResourceEvidence(Contract):
    account_id: str = Field(pattern=ACCOUNT)
    region: str = Field(pattern=REGION)
    management_ownership: Literal["UNKNOWN"] = "UNKNOWN"


class AwsVpcEvidence(AwsResourceEvidence):
    vpc_id: str = Field(pattern=VPC_ID)
    state: str = Field(pattern=r"^(pending|available)$")
    ipv4_cidr: str


class AwsSubnetEvidence(AwsResourceEvidence):
    subnet_id: str = Field(pattern=SUBNET_ID)
    vpc_id: str = Field(pattern=VPC_ID)
    state: Literal["pending", "available", "unavailable", "failed", "failed-insufficient-capacity"]
    ipv4_cidr: str | None = None
    auto_assign_public_ipv4: bool | None = None


class AwsInstanceEvidence(AwsResourceEvidence):
    instance_id: str = Field(pattern=INSTANCE_ID)
    state: Literal["pending", "running", "shutting-down", "terminated", "stopping", "stopped"]
    instance_type: str = Field(pattern=r"^[a-z0-9-]+\.[a-z0-9-]+$", max_length=48)
    vpc_id: str | None = Field(default=None, pattern=VPC_ID)
    subnet_id: str | None = Field(default=None, pattern=SUBNET_ID)
    public_ipv4_assigned: bool


def aws_resource_prefix(binding: AwsRoleBinding, kind: str) -> str:
    return f"arn:aws:ec2:{binding.region}:{binding.account_id}:{kind}/"


def is_canonical_instance_arn(value: str) -> bool:
    return re.fullmatch(
        rf"arn:aws:ec2:{REGION[1:-1]}:{ACCOUNT[1:-1]}:instance/{INSTANCE_ID[1:-1]}", value,
    ) is not None

def explicit_aws_client(service, region, credentials):
    """AWS SDK imports are lazy in API profiles that have no AWS dependency."""
    import boto3
    from botocore.config import Config

    return boto3.session.Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"],
        region_name=region,
    ).client(
        service, region_name=region, endpoint_url=f"https://{service}.{region}.amazonaws.com",
        config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1}, proxies={}),
    )


class AwsReadAdapter:
    """Uses an administrator-provided STS client and fresh, confined role sessions."""

    def __init__(self, platform_sts, client_factory=explicit_aws_client):
        self.platform_sts = platform_sts
        self.client_factory = client_factory

    def _assume(self, binding: AwsRoleBinding, *, inventory_kind: str | None = None, stop_arn: str | None = None):
        role_name = binding.role_arn.rsplit("/", 1)[1]
        session_name = "mercurivops-" + binding.external_id[-16:]
        assumed_arn = f"arn:aws:sts::{binding.account_id}:assumed-role/{role_name}/{session_name}"
        statements = [{"Effect": "Allow", "Action": "sts:GetCallerIdentity", "Resource": "*"}]
        if inventory_kind:
            statements.append({"Effect": "Allow", "Action": AWS_DESCRIBE_ACTIONS[inventory_kind], "Resource": "*",
                               "Condition": {"StringEquals": {"aws:RequestedRegion": binding.region}}})
        if stop_arn:
            statements.append({"Effect": "Allow", "Action": "ec2:StopInstances", "Resource": stop_arn,
                               "Condition": {"StringEquals": {"aws:RequestedRegion": binding.region}}})
        result = self.platform_sts.assume_role(
            RoleArn=binding.role_arn, ExternalId=binding.external_id, RoleSessionName=session_name, DurationSeconds=900,
            Policy=json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":")),
        )
        if result["AssumedRoleUser"]["Arn"] != assumed_arn:
            raise PermissionError("AWS returned an unexpected assumed role.")
        credentials = result["Credentials"]
        if not all(isinstance(credentials.get(key), str) and credentials[key] for key in (
            "AccessKeyId", "SecretAccessKey", "SessionToken",
        )):
            raise PermissionError("AWS did not return complete temporary credentials.")
        expiry = credentials["Expiration"]
        now = datetime.now(UTC)
        if not isinstance(expiry, datetime) or expiry.tzinfo is None or not now < expiry <= now + timedelta(minutes=16):
            raise PermissionError("AWS returned an unexpected session expiry.")
        result = self.client_factory("sts", binding.region, credentials).get_caller_identity()
        if result["Account"] != binding.account_id or result["Arn"] != assumed_arn:
            raise PermissionError("AWS caller identity does not match the verified account and role.")
        return credentials

    def verify_identity(self, binding: AwsRoleBinding) -> None:
        self._assume(binding)
        minimum_policy = '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"sts:GetCallerIdentity","Resource":"*"}]}'
        setup = {"RoleArn": binding.role_arn, "RoleSessionName": "mercurivops-trust-check",
                 "DurationSeconds": 900, "Policy": minimum_policy}
        for external_id in ({}, {"ExternalId": "m57-trust-probe-" + binding.external_id[::-1]}):
            try:
                self.platform_sts.assume_role(**setup, **external_id)
            except Exception as exc:
                if getattr(exc, "response", {}).get("Error", {}).get("Code") == "AccessDenied":
                    continue
                raise
            raise PermissionError("AWS role trust accepted a missing or different external ID.")

    def inspect_vpc(self, binding: AwsRoleBinding, vpc_id: str) -> AwsVpcEvidence:
        result = self._ec2(binding, "vpc").describe_vpcs(VpcIds=[vpc_id])
        records = result["Vpcs"]
        if result.get("NextToken") or len(records) != 1 or records[0]["VpcId"] != vpc_id or records[0]["OwnerId"] != binding.account_id:
            raise PermissionError("AWS returned a VPC outside the authorized account or resource.")
        vpc = records[0]
        return AwsVpcEvidence(account_id=binding.account_id, region=binding.region, vpc_id=vpc_id,
                              state=vpc["State"], ipv4_cidr=str(ipaddress.IPv4Network(vpc["CidrBlock"])))

    def _ec2(self, binding: AwsRoleBinding, kind: str):
        credentials = self._assume(binding, inventory_kind=kind)
        return self.client_factory("ec2", binding.region, credentials)

    def inspect_subnet(self, binding: AwsRoleBinding, subnet_id: str) -> AwsSubnetEvidence:
        result = self._ec2(binding, "subnet").describe_subnets(SubnetIds=[subnet_id])
        records = result["Subnets"]
        if (result.get("NextToken") or len(records) != 1 or records[0]["SubnetId"] != subnet_id
                or records[0]["OwnerId"] != binding.account_id):
            raise PermissionError("AWS returned a subnet outside the authorized account or resource.")
        subnet = records[0]
        cidr = subnet.get("CidrBlock")
        return AwsSubnetEvidence(
            account_id=binding.account_id, region=binding.region, subnet_id=subnet_id,
            vpc_id=subnet["VpcId"], state=subnet["State"],
            ipv4_cidr=str(ipaddress.IPv4Network(cidr)) if cidr else None,
            auto_assign_public_ipv4=subnet.get("MapPublicIpOnLaunch"),
        )

    def inspect_instance(self, binding: AwsRoleBinding, instance_id: str) -> AwsInstanceEvidence:
        result = self._ec2(binding, "instance").describe_instances(InstanceIds=[instance_id])
        records = result["Reservations"]
        if result.get("NextToken") or len(records) != 1 or records[0]["OwnerId"] != binding.account_id:
            raise PermissionError("AWS returned a reservation outside the authorized account or resource.")
        instances = records[0]["Instances"]
        if len(instances) != 1 or instances[0]["InstanceId"] != instance_id:
            raise PermissionError("AWS returned an instance outside the exact resource scope.")
        instance = instances[0]
        return AwsInstanceEvidence(
            account_id=binding.account_id, region=binding.region, instance_id=instance_id,
            state=instance["State"]["Name"], instance_type=instance["InstanceType"],
            vpc_id=instance.get("VpcId"), subnet_id=instance.get("SubnetId"),
            public_ipv4_assigned=bool(instance.get("PublicIpAddress")),
        )

    def stop_instance(self, binding: AwsRoleBinding, instance_id: str, *, deadline: int) -> None:
        """Send one graceful stop for an exact instance after the worker's policy checks."""
        if not re.fullmatch(INSTANCE_ID, instance_id):
            raise ValueError("An exact EC2 instance ID is required.")
        # The configured single-attempt EC2 client has a 3 s connect / 5 s read timeout.
        if deadline - time.time() < 8:
            raise TimeoutError("Insufficient time remains to dispatch EC2 stop.")
        arn = aws_resource_prefix(binding, "instance") + instance_id
        credentials = self._assume(binding, stop_arn=arn)
        client = self.client_factory("ec2", binding.region, credentials)
        if deadline - time.time() < 8:
            raise TimeoutError("Insufficient time remains after obtaining the scoped EC2 session.")
        response = client.stop_instances(InstanceIds=[instance_id], Force=False, Hibernate=False)
        changes = response.get("StoppingInstances", [])
        if (len(changes) != 1 or changes[0].get("InstanceId") != instance_id
                or changes[0].get("CurrentState", {}).get("Name") not in {"stopping", "stopped"}):
            raise ValueError("The provider response did not establish acceptance for the exact instance.")


def read_vpc(arguments, context):
    adapter, binding = context
    return adapter.inspect_vpc(binding, arguments.vpc_id)

def read_subnet(arguments, context):
    adapter, binding = context
    return adapter.inspect_subnet(binding, arguments.resource_id)


def read_instance(arguments, context):
    adapter, binding = context
    return adapter.inspect_instance(binding, arguments.resource_id)


def register_aws_read(registry: ConnectorRegistry, conversation_operations: tuple[RegisteredOperation, ...] = ()):
    definition = ConnectorDefinition(
        connector_id="aws", version="1.0.0", name="AWS resource inspection", technology="aws", provider="aws",
        category="cloud_inventory", mechanism="native_api", description="Inspect one authorized EC2 or network resource.",
        environments=("provider",), authentication_methods=("aws_sts_external_id",),
        minimum_compatibility="AWS regional STS and EC2", maturity="T3", trust="first_party",
    )
    operations = []
    for kind, name, request, response, handler in (
        ("vpc", "VPC", AwsVpcRequest, AwsVpcEvidence, read_vpc),
        ("subnet", "subnet", AwsSubnetRequest, AwsSubnetEvidence, read_subnet),
        ("instance", "EC2 instance", AwsInstanceRequest, AwsInstanceEvidence, read_instance),
    ):
        operation = OperationContract(
            capability_id=AWS_READ_CAPABILITIES[kind], connector_id="aws", name=f"Inspect one AWS {name}",
            environment="provider", required_permissions=("project:read",), risk="R0", max_autonomy="L0",
            mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=30,
            max_response_bytes=2048, verification="STS caller identity and exact resource account, region and ID", maturity="T3",
        )
        operations.append(RegisteredOperation(operation, request, response, handler))
    registry.register(definition, (*operations, *conversation_operations))
