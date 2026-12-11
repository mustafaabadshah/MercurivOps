"""Google Cloud inputs to the shared cloud governance and operation queue."""

from decimal import Decimal
from hashlib import sha256
from typing import Literal

from pydantic import Field

from foundation.v3.cloud_governance import (
    CloudCostAuthorization,
    CloudOwnership,
    CloudResource,
    ProductionCloudAuthority,
)
from foundation.v3.connector_contract import Contract, OperationContract, RegisteredOperation
from foundation.v3.google_cloud import PROVIDER, GcpIdentity, GcpResourceRequest, resource_kind, resource_parts

STOP = "gcp.compute.instance.stop"
REGISTER = "gcp.compute.instance.management.register"
PREPARE = STOP + ".prepare"
RECEIPT = STOP + ".receipt"
EFFECTS = (
    "Stopping a Compute Engine instance interrupts workloads.",
    "Persistent disks and other attached billable resources can continue to accrue charges.",
)


class GcpMutationAuthority(ProductionCloudAuthority):
    """Operator-supplied reviewed ownership, price and IaC evidence for Google Cloud."""


class GcpStopRequest(GcpResourceRequest):
    maximum_incremental_usd: Decimal = Field(strict=False, ge=0, decimal_places=2, max_digits=12)
    horizon_hours: int = Field(ge=1, le=24)


class GcpStopIntent(Contract):
    resource: CloudResource
    identity: GcpIdentity
    actor_id: str
    connection_revision: int
    grant_id: str
    grant_revision: int
    ownership: CloudOwnership
    cost: CloudCostAuthorization
    policy_revision: str
    deadline: int
    operation: Literal["gcp.compute.instance.stop"] = STOP
    precondition: Literal["RUNNING"] = "RUNNING"
    postcondition: Literal["TERMINATED"] = "TERMINATED"
    effects: tuple[str, ...] = EFFECTS
    numeric_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class GcpReceiptRequest(Contract):
    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class GcpMutationSummary(Contract):
    operation_id: str
    status: str
    observed_state: str | None = None
    attribution: str | None = None


def gcp_instance_key(identity: GcpIdentity, resource_path: str) -> str:
    if resource_kind(resource_path) != "instance":
        raise ValueError("Management authority requires an exact instance.")
    if resource_parts(resource_path)["project"] != identity.project_id:
        raise ValueError("The resource project must match the connection project.")
    return f"gcp:{identity.project_id}:{resource_path}"


def is_gcp_instance_key(value: str) -> bool:
    try:
        cloud, project, resource = value.split(":", 2)
        identity = GcpIdentity(project_id=project, service_account="svc@project.iam.gserviceaccount.com",
                               audience="//iam.googleapis.com/projects/" + project + "/locations/global/workloadIdentityPools/pool/providers/provider")
        return cloud == "gcp" and gcp_instance_key(identity, resource) == value
    except (ValueError, IndexError):
        return False


def gcp_mutation_tools():
    def deny(_request, _context):
        raise PermissionError("GCP stop tools require a scoped conversation.")

    return tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=name, environment="provider",
            required_permissions=("project:read",), risk="R2" if mutation else "R0",
            max_autonomy="L2" if mutation else "L0", mutates_state=mutation,
            supports_dry_run=False, approval="step" if mutation else "none",
            idempotency="operation_record" if mutation else "read_only",
            timeout_seconds=40, max_response_bytes=2048, verification="Scoped durable operation", maturity="T3",
        ), arguments, GcpMutationSummary, deny,
    ) for capability, name, mutation, arguments in (
        (PREPARE, "Prepare a graceful Google Cloud instance stop for owner approval", True, GcpStopRequest),
        (RECEIPT, "Read the current Google Cloud instance stop receipt", False, GcpReceiptRequest),
    ))
