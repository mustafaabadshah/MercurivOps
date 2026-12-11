"""Azure-specific inputs to the shared cloud governance and operation queue."""

from decimal import Decimal
from hashlib import sha256
from typing import Literal

from pydantic import Field

from foundation.v3.azure_cloud import PROVIDER, AzureIdentity, AzureResourceRequest, resource_kind
from foundation.v3.cloud_governance import (
    CloudCostAuthorization,
    CloudOwnership,
    CloudResource,
    ProductionCloudAuthority,
)
from foundation.v3.connector_contract import Contract, OperationContract, RegisteredOperation

DEALLOCATE = "azure.arm.vm.deallocate"
REGISTER = "azure.arm.vm.management.register"
PREPARE = DEALLOCATE + ".prepare"
RECEIPT = DEALLOCATE + ".receipt"
EFFECTS = (
    "Deallocation interrupts workloads and releases the VM's compute allocation.",
    "Storage, networking, and other associated charges can continue.",
)


class AzureMutationAuthority(ProductionCloudAuthority):
    """Operator-supplied reviewed ownership, price and IaC evidence for Azure."""


class AzureDeallocationRequest(AzureResourceRequest):
    maximum_incremental_usd: Decimal = Field(strict=False, ge=0, decimal_places=2, max_digits=12)
    horizon_hours: int = Field(ge=1, le=24)


class AzureDeallocationIntent(Contract):
    resource: CloudResource
    identity: AzureIdentity
    actor_id: str
    connection_revision: int
    grant_id: str
    grant_revision: int
    ownership: CloudOwnership
    cost: CloudCostAuthorization
    policy_revision: str
    deadline: int
    operation: Literal["azure.arm.vm.deallocate"] = DEALLOCATE
    precondition: Literal["running"] = "running"
    postcondition: Literal["deallocated"] = "deallocated"
    effects: tuple[str, ...] = EFFECTS

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class AzureReceiptRequest(Contract):
    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class AzureMutationSummary(Contract):
    operation_id: str
    status: str
    observed_state: str | None = None
    attribution: str | None = None


def azure_vm_key(identity: AzureIdentity, resource_id: str) -> str:
    if resource_kind(resource_id, identity.subscription_id) != "vm":
        raise ValueError("Management authority requires an exact VM.")
    return f"azurepublic:{identity.tenant_id}:{resource_id}"


def is_azure_vm_key(value: str) -> bool:
    try:
        cloud, tenant, resource = value.split(":", 2)
        identity = AzureIdentity(tenant_id=tenant, client_id=tenant, subscription_id=resource.split("/")[2])
        return cloud == "azurepublic" and azure_vm_key(identity, resource) == value
    except (ValueError, IndexError):
        return False


def azure_mutation_tools():
    def deny(_request, _context):
        raise PermissionError("Azure mutation tools require a scoped conversation.")

    return tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=name, environment="provider",
            required_permissions=("project:read",), risk="R2" if mutation else "R0",
            max_autonomy="L2" if mutation else "L0", mutates_state=mutation,
            supports_dry_run=False, approval="step" if mutation else "none",
            idempotency="operation_record" if mutation else "read_only",
            timeout_seconds=40, max_response_bytes=2048, verification="Scoped durable operation", maturity="T3",
        ), arguments, AzureMutationSummary, deny,
    ) for capability, name, mutation, arguments in (
        (PREPARE, "Prepare Azure VM deallocation for owner approval", True, AzureDeallocationRequest),
        (RECEIPT, "Read the Azure VM deallocation receipt", False, AzureReceiptRequest),
    ))
