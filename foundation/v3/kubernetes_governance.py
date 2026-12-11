"""Kubernetes inputs to the shared cloud governance and durable operation queue."""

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
from foundation.v3.kubernetes import PROVIDER, KubeIdentity, KubeResourceRequest, resource_kind

RESTART = "kubernetes.workload.deployment.restart"
REGISTER = "kubernetes.workload.deployment.management.register"
PREPARE = RESTART + ".prepare"
RECEIPT = RESTART + ".receipt"
EFFECTS = (
    "A rolling restart creates replacement Pods and briefly reduces available replicas.",
    "Workloads with a single replica or strict availability requirements may experience interruption.",
)


class KubeMutationAuthority(ProductionCloudAuthority):
    """Operator-supplied reviewed ownership, price and IaC evidence for Kubernetes."""


class KubeRestartRequest(KubeResourceRequest):
    maximum_incremental_usd: Decimal = Field(strict=False, ge=0, decimal_places=2, max_digits=12)
    horizon_hours: int = Field(ge=1, le=24)


class KubeRestartIntent(Contract):
    resource: CloudResource
    identity: KubeIdentity
    actor_id: str
    connection_revision: int
    grant_id: str
    grant_revision: int
    ownership: CloudOwnership
    cost: CloudCostAuthorization
    policy_revision: str
    deadline: int
    uid: str = Field(pattern=r"^[0-9a-f-]{36}$")
    resource_version: str = Field(pattern=r"^[0-9]{1,20}$")
    marker: str = Field(pattern=r"^[0-9a-f]{32}$")
    operation: Literal["kubernetes.workload.deployment.restart"] = RESTART
    effects: tuple[str, ...] = EFFECTS

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class KubeReceiptRequest(Contract):
    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class KubeMutationSummary(Contract):
    operation_id: str
    status: str
    observed_marker: bool | None = None
    observed_generation: int | None = None
    attribution: str | None = None


def kube_deployment_key(identity: KubeIdentity, resource_path: str) -> str:
    if resource_kind(resource_path) != "deployment":
        raise ValueError("Management authority requires an exact Deployment.")
    return f"kube:{identity.cluster_id}:{resource_path}"


def kube_mutation_tools():
    def deny(_request, _context):
        raise PermissionError("Kubernetes restart tools require a scoped conversation.")

    return tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=name, environment="provider",
            required_permissions=("cluster:read",), risk="R2" if mutation else "R0",
            max_autonomy="L2" if mutation else "L0", mutates_state=mutation,
            supports_dry_run=False, approval="step" if mutation else "none",
            idempotency="operation_record" if mutation else "read_only",
            timeout_seconds=40, max_response_bytes=2048, verification="Scoped durable operation", maturity="T3",
        ), arguments, KubeMutationSummary, deny,
    ) for capability, name, mutation, arguments in (
        (PREPARE, "Prepare a governed Kubernetes Deployment rolling restart for owner approval", True, KubeRestartRequest),
        (RECEIPT, "Read the current Kubernetes restart receipt", False, KubeReceiptRequest),
    ))
