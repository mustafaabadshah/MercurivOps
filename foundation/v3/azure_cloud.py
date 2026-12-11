"""Exact-scope Azure Resource Manager contracts for Azure public cloud."""

import ipaddress
import json
import re
from collections.abc import Callable
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

import httpx
from pydantic import Field, field_validator

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

ARM = "https://management.azure.com"
ENTRA = "https://login.microsoftonline.com"
PROVIDER = "azure_cloud"
COMPUTE = "2025-04-01"
NETWORK = "2026-03-01"
SUBSCRIPTIONS = "2022-12-01"
GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NAME = r"[a-z0-9_][a-z0-9_.()-]{0,89}"
READ_CAPABILITIES = {kind: f"azure.arm.{kind}.inspect" for kind in ("vnet", "subnet", "vm")}
RESOURCE_TYPES = {
    "vnet": rf"microsoft\.network/virtualnetworks/{NAME}",
    "subnet": rf"microsoft\.network/virtualnetworks/{NAME}/subnets/{NAME}",
    "vm": rf"microsoft\.compute/virtualmachines/{NAME}",
}


class AzureIdentity(Contract):
    tenant_id: str = Field(pattern=f"^{GUID}$")
    client_id: str = Field(pattern=f"^{GUID}$")
    subscription_id: str = Field(pattern=f"^{GUID}$")
    cloud: Literal["AzurePublic"] = "AzurePublic"

    @field_validator("tenant_id", "client_id", "subscription_id", mode="before")
    @classmethod
    def canonical_guid(cls, value):
        return value.lower() if isinstance(value, str) and value.isascii() else value


def resource_kind(resource_id: str, subscription_id: str = GUID) -> str:
    for kind, suffix in RESOURCE_TYPES.items():
        if re.fullmatch(rf"/subscriptions/{subscription_id}/resourcegroups/{NAME}/providers/{suffix}", resource_id):
            return kind
    raise ValueError("Use the exact ARM resource ID for an authorized VM, VNet or subnet.")


class AzureResourceRequest(Contract):
    resource_id: str = Field(max_length=512)

    @field_validator("resource_id")
    @classmethod
    def canonicalize(cls, value):
        if not value.isascii():
            raise ValueError("ARM resource ID must use the reviewed ASCII path.")
        resource_kind(value.lower())
        return value.lower()


class AzureResourceEvidence(Contract):
    resource_id: str
    kind: Literal["vnet", "subnet", "vm"]
    location: str | None = Field(default=None, pattern=r"^[a-z0-9]{1,40}$")
    provisioning_state: str | None = Field(default=None, pattern=r"^[A-Za-z]{1,32}$")
    address_prefixes: tuple[str, ...] = ()
    vm_size: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_]{1,64}$")
    power_state: str | None = Field(default=None, pattern=r"^[a-z]{1,24}$")


class AzurePollReference(Contract):
    url: str = Field(max_length=4096)
    mode: Literal["status", "location"]


class AzureAsyncObservation(Contract):
    status: Literal["Accepted", "InProgress", "Succeeded", "Failed", "Canceled", "Unknown"]
    poll: AzurePollReference | None = None
    request_id: str | None = Field(default=None, pattern=f"^{GUID}$")
    retry_after: int = Field(default=5, ge=1, le=86400)
    http_status: int | None = Field(default=None, ge=100, le=599)


class AzureDeallocationCheckpoint(Contract):
    """Serializable ARM observations. A worker must persist and authorize each advancement."""

    connection_id: str
    identity: AzureIdentity
    resource: AzureResourceRequest
    operation_deadline: int
    next_probe_at: int
    accepted: AzureAsyncObservation
    last_arm_status: str | None = None
    last_poll_http_status: int | None = Field(default=None, ge=100, le=599)
    observed_power_state: str | None = None
    outcome: Literal["awaiting_evidence", "deallocated_observed", "reconciliation_required"] = "awaiting_evidence"


def validate_poll_url(identity: AzureIdentity, url: str) -> str:
    if len(url) > 4096 or any(ord(character) <= 32 or ord(character) >= 127 for character in url):
        raise ValueError("Invalid ARM polling reference.")
    parts = urlsplit(url)
    path = (
        rf"/subscriptions/{identity.subscription_id}/(?:resourcegroups/{NAME}/)?providers/"
        rf"microsoft\.compute/locations/[a-z0-9]{{1,40}}/(?:operations|operationresults)/{GUID}"
    )
    if (parts.scheme != "https" or parts.netloc != "management.azure.com" or parts.fragment
            or not re.fullmatch(path, parts.path.lower())):
        raise ValueError("ARM polling reference is outside the reviewed Compute scope.")
    try:
        query = parse_qsl(parts.query, strict_parsing=True, max_num_fields=1)
    except ValueError:
        raise ValueError("ARM polling reference has an unsupported query.") from None
    if len(query) != 1 or query[0][0] != "api-version" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", query[0][1]):
        raise ValueError("ARM polling reference has an unsupported query.")
    return url


class AzureArmAdapter:
    """Uses an explicitly provisioned workload assertion, with no ambient credential lookup."""

    def __init__(
        self, assertion: Callable[[str, AzureIdentity], str],
        *, transport: httpx.BaseTransport | None = None,
    ):
        self.assertion = assertion
        self.transport = transport

    def _send(self, method, url, *, read_body=True, **kwargs):
        with httpx.Client(transport=self.transport, timeout=8.0, trust_env=False, follow_redirects=False) as client:
            with client.stream(method, url, **kwargs) as response:
                body = bytearray()
                if read_body and response.status_code in {200, 202}:
                    for part in response.iter_bytes(chunk_size=8192):
                        body.extend(part)
                        if len(body) > 262144:
                            raise ValueError("Azure response exceeds the reviewed size limit.")
                parsed = json.loads(body) if body else {}
                if not isinstance(parsed, dict):
                    raise ValueError("Azure returned an unsupported response shape.")
                return response.status_code, response.headers, parsed

    def _session(self, connection_id, identity):
        assertion = self.assertion(connection_id, identity)
        if not isinstance(assertion, str) or not 1 <= len(assertion) <= 16384:
            raise PermissionError("No workload identity is configured for this connection.")
        status, _, data = self._send("POST", f"{ENTRA}/{identity.tenant_id}/oauth2/v2.0/token", data={
            "client_id": identity.client_id, "grant_type": "client_credentials", "scope": ARM + "/.default",
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer", "client_assertion": assertion,
        })
        token = data.get("access_token")
        if (status != 200 or str(data.get("token_type", "")).lower() != "bearer"
                or not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,16000}=*", token)):
            raise PermissionError("Entra workload token exchange failed.")
        return {"Authorization": "Bearer " + token}

    def _read(self, path, version, headers):
        status, _, body = self._send("GET", ARM + path, params={"api-version": version}, headers=headers)
        if status != 200 or not isinstance(body, dict):
            raise PermissionError("Azure ARM read did not succeed.")
        return body

    def verify_identity(self, connection_id, identity):
        headers = self._session(connection_id, identity)
        result = self._read("/subscriptions/" + identity.subscription_id, SUBSCRIPTIONS, headers)
        if (result.get("subscriptionId", "").lower() != identity.subscription_id
                or result.get("tenantId", "").lower() != identity.tenant_id or result.get("state") != "Enabled"):
            raise PermissionError("ARM did not verify the authorized tenant and subscription.")
        return headers

    def inspect(self, connection_id, identity, request):
        path = request.resource_id
        kind = resource_kind(path, identity.subscription_id)
        headers = self.verify_identity(connection_id, identity)
        result = self._read(path, COMPUTE if kind == "vm" else NETWORK, headers)
        if result.get("id", "").lower() != path:
            raise PermissionError("ARM returned a different resource.")
        props = result.get("properties", {})
        if kind == "vm":
            instance = self._read(path + "/instanceView", COMPUTE, headers)
            power = [status["code"].split("/", 1)[1] for status in instance.get("statuses", [])
                     if isinstance(status.get("code"), str) and status["code"].startswith("PowerState/")]
            if len(power) > 1:
                raise ValueError("ARM returned ambiguous VM power state.")
            return AzureResourceEvidence(
                kind=kind, resource_id=path, location=result.get("location"),
                provisioning_state=props.get("provisioningState"),
                vm_size=props.get("hardwareProfile", {}).get("vmSize"), power_state=power[0] if power else None,
            )
        prefixes = (props.get("addressSpace", {}).get("addressPrefixes", []) if kind == "vnet"
                    else props.get("addressPrefixes") or ([props["addressPrefix"]] if props.get("addressPrefix") else []))
        if not isinstance(prefixes, list) or len(prefixes) > 32:
            raise ValueError("ARM returned unsupported address prefixes.")
        return AzureResourceEvidence(
            kind=kind, resource_id=path, location=result.get("location"),
            provisioning_state=props.get("provisioningState"),
            address_prefixes=tuple(str(ipaddress.ip_network(prefix)) for prefix in prefixes),
        )

    def begin_deallocate(self, connection_id, identity, request):
        path = request.resource_id
        if resource_kind(path, identity.subscription_id) != "vm":
            raise ValueError("Only an exact VM can be deallocated.")
        headers = self.verify_identity(connection_id, identity)
        code, response_headers, _ = self._send(
            "POST", ARM + path + "/deallocate", params={"api-version": COMPUTE}, headers=headers, read_body=False,
        )
        if code not in {200, 202}:
            return AzureAsyncObservation(status="Unknown", http_status=code)
        reference = response_headers.get("Azure-AsyncOperation") or response_headers.get("Location")
        mode = "status" if response_headers.get("Azure-AsyncOperation") else "location"
        poll = None
        if reference:
            try:
                poll = AzurePollReference(url=validate_poll_url(identity, reference), mode=mode)
            except ValueError:
                pass
        request_id = response_headers.get("x-ms-request-id", "").lower()
        return AzureAsyncObservation(
            status="Accepted", poll=poll, retry_after=_retry_after(response_headers), http_status=code,
            request_id=request_id if re.fullmatch(GUID, request_id) else None,
        )

    def poll_deallocation(self, connection_id, identity, reference):
        url = validate_poll_url(identity, reference.url)
        headers = self.verify_identity(connection_id, identity)
        code, response_headers, body = self._send("GET", url, headers=headers)
        if code in {202, 429}:
            status = "InProgress"
        elif reference.mode == "location" and code in {200, 204} and not body.get("status"):
            status = "Succeeded"
        elif code == 200 and body.get("status") in {"InProgress", "Succeeded", "Failed", "Canceled"}:
            status = body["status"]
        else:
            status = "Unknown"
        return AzureAsyncObservation(status=status, poll=reference, retry_after=_retry_after(response_headers), http_status=code)

    def advance_deallocation(self, checkpoint: AzureDeallocationCheckpoint, *, now: int) -> AzureDeallocationCheckpoint:
        """Advance an accepted checkpoint only by provider reads."""
        if checkpoint.outcome != "awaiting_evidence":
            return checkpoint
        if now >= checkpoint.operation_deadline:
            return checkpoint.model_copy(update={"outcome": "reconciliation_required"})
        if now < checkpoint.next_probe_at:
            return checkpoint
        identity, connection_id = checkpoint.identity, checkpoint.connection_id
        if resource_kind(checkpoint.resource.resource_id, identity.subscription_id) != "vm":
            raise ValueError("The checkpoint does not identify a VM.")
        status = checkpoint.last_arm_status
        http_status = checkpoint.last_poll_http_status
        retry = 5
        if checkpoint.accepted.poll and status not in {"Succeeded", "Failed", "Canceled"}:
            polled = self.poll_deallocation(connection_id, identity, checkpoint.accepted.poll)
            status, retry = polled.status, polled.retry_after
            http_status = polled.http_status
        observed = self.inspect(connection_id, identity, checkpoint.resource).power_state
        outcome = "awaiting_evidence"
        if observed == "deallocated":
            outcome = "deallocated_observed"
        elif status in {"Failed", "Canceled"}:
            outcome = "reconciliation_required"
        return checkpoint.model_copy(update={
            "last_arm_status": status, "last_poll_http_status": http_status, "observed_power_state": observed,
            "next_probe_at": min(now + retry, checkpoint.operation_deadline), "outcome": outcome,
        })


def _retry_after(headers):
    value = headers.get("Retry-After", "")
    return max(1, min(int(value), 86400)) if re.fullmatch(r"[0-9]{1,9}", value) else 5


def register_azure_reads(registry, extra_operations=()):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Azure resource inspection", technology="azure",
        provider=PROVIDER, category="cloud_inventory", mechanism="native_api",
        description="Inspect an exact project-authorized Azure VM, VNet or subnet.", environments=("provider",),
        authentication_methods=("azure_workload_federation",), minimum_compatibility="Azure public ARM",
        maturity="T3", trust="first_party",
    )

    def handler(kind):
        def invoke(arguments, context):
            adapter, connection_id, identity = context
            if resource_kind(arguments.resource_id, identity.subscription_id) != kind:
                raise PermissionError("The grant does not cover this Azure resource type.")
            return adapter.inspect(connection_id, identity, arguments)
        return invoke

    operations = tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=f"Inspect an Azure {kind}", environment="provider",
            required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=4096, verification="ARM tenant, subscription and exact resource ID", maturity="T3",
        ), AzureResourceRequest, AzureResourceEvidence, handler(kind),
    ) for kind, capability in READ_CAPABILITIES.items())
    registry.register(definition, (*operations, *extra_operations))
