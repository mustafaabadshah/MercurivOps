"""Exact-scope Google Cloud Compute Engine, identity and federated-credential contracts for M59."""

import json
import re
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

STS = "https://sts.googleapis.com/v1/token"
IAM_CREDENTIALS = "https://iamcredentials.googleapis.com/v1"
COMPUTE = "https://compute.googleapis.com/compute/v1"
CRM = "https://cloudresourcemanager.googleapis.com/v1"
PROVIDER = "gcp"
SCOPES = ["https://www.googleapis.com/auth/compute", "https://www.googleapis.com/auth/cloud-platform"]

PROJECT = r"[a-z][a-z0-9-]{4,28}[a-z0-9]"
REGION = r"[a-z][a-z0-9-]{0,40}[0-9]"
ZONE = rf"{REGION}-[a-z]"
NAME = r"[a-z][a-z0-9-]{0,61}[a-z0-9]"
SERVICE_ACCOUNT = rf"{NAME}@{NAME}\.iam\.gserviceaccount\.com"
AUDIENCE = rf"^//iam\.googleapis\.com/projects/{PROJECT}/locations/global/workloadIdentityPools/[a-z0-9-]{{1,50}}/providers/[a-z0-9-]{{1,50}}$"
READ_CAPABILITIES = {kind: f"gcp.compute.{kind}.inspect" for kind in ("network", "subnetwork", "instance")}
RESOURCE_PATHS = {
    "network": rf"projects/{PROJECT}/global/networks/{NAME}",
    "subnetwork": rf"projects/{PROJECT}/regions/{REGION}/subnetworks/{NAME}",
    "instance": rf"projects/{PROJECT}/zones/{ZONE}/instances/{NAME}",
}


class GcpIdentity(Contract):
    project_id: str = Field(pattern=f"^{PROJECT}$")
    service_account: str = Field(pattern=f"^{SERVICE_ACCOUNT}$", max_length=128)
    audience: str = Field(pattern=AUDIENCE)
    subject_token_type: Literal["urn:ietf:params:oauth:token-type:jwt", "urn:ietf:params:oauth:token-type:saml2"] = (
        "urn:ietf:params:oauth:token-type:jwt"
    )


def resource_kind(path: str) -> str:
    for kind, suffix in RESOURCE_PATHS.items():
        if re.fullmatch(rf"^{suffix}$", path):
            return kind
    raise ValueError("Use the exact canonical GCP resource path for a network, subnetwork or instance.")


def resource_parts(path: str) -> dict[str, str]:
    kind = resource_kind(path)
    pieces = path.split("/")
    if kind == "network":
        return {"kind": kind, "project": pieces[1], "name": pieces[4]}
    if kind == "subnetwork":
        return {"kind": kind, "project": pieces[1], "region": pieces[3], "name": pieces[5]}
    return {"kind": kind, "project": pieces[1], "zone": pieces[3], "name": pieces[5]}


def zone_region(zone: str) -> str:
    if not re.fullmatch(f"^{ZONE}$", zone):
        raise ValueError("A valid GCP zone is required.")
    return zone.rsplit("-", 1)[0]


class GcpResourceRequest(Contract):
    resource_path: str = Field(max_length=512)

    @classmethod
    def validate_path(cls, value: str) -> str:
        if not value.isascii():
            raise ValueError("GCP resource path must use the reviewed ASCII form.")
        resource_kind(value.lower())
        return value.lower()


class GcpResourceEvidence(Contract):
    resource_path: str
    kind: Literal["network", "subnetwork", "instance"]
    region: str | None = Field(default=None, pattern=rf"^({REGION})$")
    zone: str | None = Field(default=None, pattern=rf"^({ZONE})$")
    status: str | None = Field(default=None, pattern=r"^[A-Z]{1,32}$")
    machine_type: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,64}$")
    numeric_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    has_local_ssd: bool = False
    subnet_cidr: str | None = None


class GcpAsyncObservation(Contract):
    status: Literal["PENDING", "RUNNING", "DONE", "Unknown"]
    operation_name: str | None = Field(default=None, pattern=r"^operation-[0-9a-z-]{1,64}$")
    zone: str | None = Field(default=None, pattern=rf"^({ZONE})$")
    request_id: str | None = Field(default=None, pattern=r"^[0-9a-z-]{1,64}$")
    http_status: int | None = Field(default=None, ge=100, le=599)
    error_code: str | None = None


class GcpStopCheckpoint(Contract):
    """Serializable GCP stop observations. A worker must persist and authorize each advancement."""

    connection_id: str
    identity: GcpIdentity
    resource: GcpResourceRequest
    operation_deadline: int
    next_probe_at: int
    accepted: GcpAsyncObservation
    last_operation_status: str | None = None
    observed_instance_status: str | None = None
    outcome: Literal["awaiting_evidence", "stopped_observed", "reconciliation_required"] = "awaiting_evidence"


class GcpComputeAdapter:
    """Workload Identity Federation with service-account impersonation; no ambient credential lookup."""

    def __init__(self, assertion: Callable[[str, GcpIdentity], str], *, transport: httpx.BaseTransport | None = None):
        self.assertion = assertion
        self.transport = transport

    def _send(self, method, url, *, json_body=None, headers=None, params=None, read_body=True):
        with httpx.Client(transport=self.transport, timeout=8.0, trust_env=False, follow_redirects=False) as client:
            with client.stream(method, url, json=json_body, headers=headers, params=params) as response:
                body = bytearray()
                if read_body and response.status_code in {200, 202}:
                    for part in response.iter_bytes(chunk_size=8192):
                        body.extend(part)
                        if len(body) > 262144:
                            raise ValueError("GCP response exceeds the reviewed size limit.")
                parsed = json.loads(body) if body else {}
                if not isinstance(parsed, dict):
                    raise ValueError("GCP returned an unsupported response shape.")
                return response.status_code, response.headers, parsed

    def _subject_token(self, connection_id, identity):
        token = self.assertion(connection_id, identity)
        if not isinstance(token, str) or not 1 <= len(token) <= 16384:
            raise PermissionError("No external workload subject token is configured for this connection.")
        return token

    def _access_token(self, connection_id, identity):
        subject = self._subject_token(connection_id, identity)
        status, _, data = self._send("POST", STS, json_body={
            "audience": identity.audience,
            "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
            "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
            "subjectTokenType": identity.subject_token_type,
            "subjectToken": subject,
        })
        federated = data.get("access_token")
        if status != 200 or not isinstance(federated, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,16000}=*", federated):
            raise PermissionError("GCP workload token exchange failed.")
        status, _, data = self._send(
            "POST", f"{IAM_CREDENTIALS}/projects/-/serviceAccounts/{identity.service_account}:generateAccessToken",
            json_body={"scope": SCOPES, "lifetime": "900s"}, headers={"Authorization": "Bearer " + federated},
        )
        token = data.get("accessToken")
        if status != 200 or not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,16000}=*", token):
            raise PermissionError("GCP service-account impersonation failed.")
        return token

    def _headers(self, connection_id, identity):
        return {"Authorization": "Bearer " + self._access_token(connection_id, identity)}

    def verify_identity(self, connection_id, identity):
        headers = self._headers(connection_id, identity)
        status, _, body = self._send("GET", f"{CRM}/projects/{identity.project_id}", headers=headers)
        if status != 200 or body.get("projectId") != identity.project_id or body.get("lifecycleState") != "ACTIVE":
            raise PermissionError("GCP did not verify the authorized project identity.")
        return headers

    def inspect(self, connection_id, identity, request):
        kind = resource_kind(request.resource_path)
        parts = resource_parts(request.resource_path)
        headers = self.verify_identity(connection_id, identity)
        if kind == "network":
            url = f"{COMPUTE}/projects/{parts['project']}/global/networks/{parts['name']}"
            status, _, body = self._send("GET", url, headers=headers)
            if status != 200 or body.get("name") != parts["name"]:
                raise PermissionError("GCP did not confirm the exact network.")
            return GcpResourceEvidence(resource_path=request.resource_path, kind=kind)
        if kind == "subnetwork":
            url = f"{COMPUTE}/projects/{parts['project']}/regions/{parts['region']}/subnetworks/{parts['name']}"
            status, _, body = self._send("GET", url, headers=headers)
            if status != 200 or body.get("name") != parts["name"]:
                raise PermissionError("GCP did not confirm the exact subnetwork.")
            return GcpResourceEvidence(
                resource_path=request.resource_path, kind=kind, region=parts["region"], subnet_cidr=body.get("ipCidrRange"),
            )
        url = f"{COMPUTE}/projects/{parts['project']}/zones/{parts['zone']}/instances/{parts['name']}"
        status, _, body = self._send("GET", url, headers=headers)
        if status != 200 or body.get("name") != parts["name"]:
            raise PermissionError("GCP did not confirm the exact instance.")
        machine_type = body.get("machineType", "").rsplit("/", 1)[-1]
        disks = [disk for disk in body.get("disks", []) if isinstance(disk, dict)]
        has_local_ssd = any(disk.get("type") == "SCRATCH" for disk in disks)
        return GcpResourceEvidence(
            resource_path=request.resource_path, kind=kind, zone=parts["zone"], status=body.get("status"),
            machine_type=machine_type, numeric_id=str(body.get("id", "")) or None, has_local_ssd=has_local_ssd,
        )

    def begin_stop(self, connection_id, identity, request, *, request_id):
        parts = resource_parts(request.resource_path)
        if parts["kind"] != "instance":
            raise ValueError("Only an exact Compute Engine instance can be stopped.")
        headers = self.verify_identity(connection_id, identity)
        url = f"{COMPUTE}/projects/{parts['project']}/zones/{parts['zone']}/instances/{parts['name']}/stop"
        params = {"requestId": request_id} if request_id else {}
        status, _, body = self._send("POST", url, params=params, headers=headers)
        if status != 200 or not isinstance(body.get("name"), str):
            return GcpAsyncObservation(status="Unknown", http_status=status)
        return GcpAsyncObservation(
            status=body.get("status", "PENDING"), operation_name=body.get("name"), zone=parts["zone"],
            request_id=request_id, http_status=status,
            error_code=body.get("error", {}).get("errors", [{}])[0].get("code") if body.get("error") else None,
        )

    def poll_operation(self, connection_id, identity, zone, operation_name):
        if not re.fullmatch(f"^{ZONE}$", zone) or not re.fullmatch(r"^operation-[0-9a-z-]{1,64}$", operation_name):
            raise ValueError("Invalid GCP operation reference.")
        headers = self.verify_identity(connection_id, identity)
        url = f"{COMPUTE}/projects/{identity.project_id}/zones/{zone}/operations/{operation_name}"
        status, _, body = self._send("GET", url, headers=headers)
        if status != 200:
            return GcpAsyncObservation(status="Unknown", operation_name=operation_name, zone=zone, http_status=status)
        return GcpAsyncObservation(
            status=body.get("status", "Unknown"), operation_name=operation_name, zone=zone, http_status=status,
            error_code=body.get("error", {}).get("errors", [{}])[0].get("code") if body.get("error") else None,
        )

    def advance_stop(self, checkpoint: GcpStopCheckpoint, *, now: int) -> GcpStopCheckpoint:
        """Advance an accepted checkpoint only by provider reads."""
        if checkpoint.outcome != "awaiting_evidence":
            return checkpoint
        if now >= checkpoint.operation_deadline:
            return checkpoint.model_copy(update={"outcome": "reconciliation_required"})
        if now < checkpoint.next_probe_at:
            return checkpoint
        identity, connection_id = checkpoint.identity, checkpoint.connection_id
        if resource_kind(checkpoint.resource.resource_path) != "instance":
            raise ValueError("The checkpoint does not identify an instance.")
        op_status = checkpoint.last_operation_status
        if checkpoint.accepted.operation_name and checkpoint.accepted.zone and op_status not in {"DONE"}:
            polled = self.poll_operation(connection_id, identity, checkpoint.accepted.zone, checkpoint.accepted.operation_name)
            op_status = polled.status
        observed = self.inspect(connection_id, identity, checkpoint.resource)
        outcome = "awaiting_evidence"
        if observed.status == "TERMINATED":
            outcome = "stopped_observed"
        elif op_status == "DONE":
            outcome = "reconciliation_required"
        return checkpoint.model_copy(update={
            "last_operation_status": op_status, "observed_instance_status": observed.status,
            "next_probe_at": min(now + 5, checkpoint.operation_deadline), "outcome": outcome,
        })


def register_gcp_reads(registry, extra_operations=()):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Google Cloud resource inspection", technology="gcp",
        provider=PROVIDER, category="cloud_inventory", mechanism="native_api",
        description="Inspect an exact project-authorized GCP network, subnetwork or Compute Engine instance.",
        environments=("provider",), authentication_methods=("gcp_workload_federation",),
        minimum_compatibility="GCP Compute Engine REST", maturity="T3", trust="first_party",
    )

    def handler(kind):
        def invoke(arguments, context):
            adapter, connection_id, identity = context
            if resource_kind(arguments.resource_path) != kind:
                raise PermissionError("The grant does not cover this GCP resource type.")
            return adapter.inspect(connection_id, identity, arguments)
        return invoke

    operations = tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=f"Inspect a Google Cloud {kind}", environment="provider",
            required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=4096, verification="GCP project, region/zone and exact resource path", maturity="T3",
        ), GcpResourceRequest, GcpResourceEvidence, handler(kind),
    ) for kind, capability in READ_CAPABILITIES.items())
    registry.register(definition, (*operations, *extra_operations))
