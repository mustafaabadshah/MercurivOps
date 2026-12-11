"""Evidence and exact authorization for EC2 stop."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Literal

from pydantic import Field

from foundation import policy
from foundation.v3.aws_engineering import AwsInstanceRequest
from foundation.v3.connector_contract import Contract, OperationContract, RegisteredOperation
from foundation.v3.pricing_intelligence import PricingObservation, calculate_tiered_cost

STOP_INSTANCE = "aws.ec2.instance.stop"
REGISTER_MANAGEMENT = "aws.ec2.instance.management.register"
PREPARE_STOP = STOP_INSTANCE + ".prepare"
STOP_RECEIPT = STOP_INSTANCE + ".receipt"
EFFECTS = (
    "Graceful EC2 stop interrupts workloads and discards instance memory.",
    "Existing storage, address, and other associated charges can continue.",
)


class CloudResource(Contract):
    workspace_id: str
    project_id: str
    connection_id: str
    account_id: str
    region: str
    resource_id: str
    canonical_id: str


class CloudOwnership(Contract):
    resource: CloudResource
    classification: Literal["IAC_MANAGED", "MERCURIVOPS_NATIVE_MANAGED", "EXTERNALLY_MANAGED", "UNKNOWN"]
    source_id: str = Field(min_length=1)
    source_revision: str = Field(min_length=1)
    decision_actor_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    observed_at: int
    valid_until: int
    conflicting_evidence: bool = False
    designated_non_production: bool = False
    numeric_id: str | None = Field(default=None, pattern=r"^[0-9a-zA-Z-]{1,64}$")


class CloudCostAuthorization(Contract):
    evidence_revision: str
    source_url: str
    source_observed_at: int
    currency: Literal["USD"] = "USD"
    instance_type: str
    horizon_hours: int = Field(ge=1, le=24)
    incremental_compute: Decimal
    estimated_baseline_compute: Decimal
    approved_maximum: Decimal = Field(ge=0, decimal_places=2, max_digits=12)
    expires_at: int


class ReviewedStopPrice(Contract):
    """Operator-reviewed upper bound for one resource, including material incremental uncertainty."""

    resource: CloudResource
    incremental_upper_bound: Decimal = Field(ge=0, decimal_places=2, max_digits=12)
    horizon_hours: int = Field(ge=1, le=24)
    assumptions: str = Field(min_length=1, max_length=500)
    observation: PricingObservation


class CloudStopIntent(Contract):
    resource: CloudResource
    actor_id: str
    connection_revision: int
    grant_id: str
    grant_revision: int
    ownership: CloudOwnership
    cost: CloudCostAuthorization
    policy_revision: str
    operation: Literal["aws.ec2.instance.stop"] = STOP_INSTANCE
    precondition: Literal["running"] = "running"
    postcondition: Literal["stopped"] = "stopped"
    effects: tuple[str, ...] = EFFECTS
    deadline: int

    def digest(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class CloudStopRequest(AwsInstanceRequest):
    maximum_incremental_usd: Decimal = Field(strict=False, ge=0, decimal_places=2, max_digits=12)
    horizon_hours: int = Field(ge=1, le=24)


class CloudStopReceiptRequest(Contract):
    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class CloudStopToolResult(Contract):
    operation_id: str
    status: str
    resource_id: str
    expected_state: Literal["stopped"] = "stopped"
    observed_state: str | None = None
    attribution: str | None = None
    effects: tuple[str, ...] = EFFECTS


def conversation_cloud_operations() -> tuple[RegisteredOperation, ...]:
    def reject_unscoped(_arguments, _context):
        raise PermissionError("EC2 stop tools require a scoped conversation.")

    return tuple(
        RegisteredOperation(
            OperationContract(
                capability_id=capability, connector_id="aws", name=label, environment="provider",
                required_permissions=("project:read",), risk="R2" if preparing else "R0",
                max_autonomy="L2" if preparing else "L0", mutates_state=preparing,
                supports_dry_run=False, approval="step" if preparing else "none",
                idempotency="operation_record" if preparing else "read_only",
                timeout_seconds=30, max_response_bytes=2048, verification="Scoped durable operation", maturity="T3",
            ),
            inputs, CloudStopToolResult, reject_unscoped,
        )
        for capability, label, inputs, preparing in (
            (PREPARE_STOP, "Prepare an exact graceful EC2 stop for owner approval", CloudStopRequest, True),
            (STOP_RECEIPT, "Read the current EC2 stop receipt for this conversation", CloudStopReceiptRequest, False),
        )
    )


def require_native_ownership(resource: CloudResource, evidence: CloudOwnership | None, now: int) -> CloudOwnership:
    if (evidence is None or evidence.resource != resource or evidence.conflicting_evidence
            or evidence.classification != "MERCURIVOPS_NATIVE_MANAGED" or not evidence.designated_non_production
            or not evidence.observed_at <= now < evidence.valid_until):
        raise PermissionError("Current non-production native ownership evidence is required.")
    return evidence


def price_controlled_stop(
    resource: CloudResource, price: PricingObservation | None, *, instance_type: str,
    maximum: Decimal, horizon_hours: int, now: int, expires_at: int,
) -> CloudCostAuthorization:
    if (price is None or price.provider != "aws" or price.product != "ec2.compute"
            or price.sku != instance_type or price.region != resource.region or price.currency != "USD"
            or price.billing_unit != "hour" or not price.source_hash or price.freshness_state != "FIXTURE"
            or price.rate < 0 or price.tiers or price.allowance is not None or price.minimum_charge is not None):
        raise PermissionError("A matching controlled EC2 compute price is required.")
    observed = datetime.fromisoformat(price.retrieved_at)
    if observed.utcoffset() is None:
        raise PermissionError("Pricing evidence must include an observation timezone.")
    observed_at = int(observed.astimezone(UTC).timestamp())
    if (not observed_at <= now < expires_at <= observed_at + 3600
            or not maximum.is_finite() or maximum < 0):
        raise PermissionError("Pricing evidence or the approved cost limit is invalid or expired.")
    baseline, _, _ = calculate_tiered_cost(Decimal(horizon_hours), unit_rate=price.rate)
    incremental, _, _ = calculate_tiered_cost(Decimal(0), unit_rate=price.rate)
    if incremental > maximum:
        raise PermissionError("The incremental estimate exceeds the approval limit.")
    return CloudCostAuthorization(
        evidence_revision=sha256(price.model_dump_json().encode()).hexdigest(), source_url=price.source_url,
        source_observed_at=observed_at, instance_type=instance_type, horizon_hours=horizon_hours,
        incremental_compute=incremental, estimated_baseline_compute=baseline,
        approved_maximum=maximum, expires_at=expires_at,
    )


def price_reviewed_stop(
    resource: CloudResource, reviewed: ReviewedStopPrice | None, *, instance_type: str,
    maximum: Decimal, horizon_hours: int, now: int, expires_at: int,
    provider: str = "aws", product: str = "ec2.compute",
) -> CloudCostAuthorization:
    if reviewed is None or reviewed.resource != resource or reviewed.horizon_hours != horizon_hours:
        raise PermissionError("A reviewed incremental cost bound for this exact stop is required.")
    price = reviewed.observation
    if (price.freshness_state != "FRESH"
            or price.evidence_classification not in {"public_list_price", "contracted_account_price", "existing_invoice"}
            or price.provider != provider or price.product != product or price.sku != instance_type
            or price.region != resource.region or price.currency != "USD" or price.billing_unit != "hour"
            or not price.source_hash or price.rate < 0 or price.tiers or price.allowance or price.minimum_charge):
        raise PermissionError("Current reviewed compute pricing is required.")
    observed = datetime.fromisoformat(price.retrieved_at)
    observed_at = int(observed.timestamp())
    if (observed.utcoffset() is None or not observed_at <= now < expires_at <= observed_at + 3600
            or not maximum.is_finite() or reviewed.incremental_upper_bound > maximum):
        raise PermissionError("The cost decision is stale or exceeds the approved limit.")
    baseline, _, _ = calculate_tiered_cost(Decimal(horizon_hours), unit_rate=price.rate)
    return CloudCostAuthorization(
        evidence_revision=sha256(reviewed.model_dump_json().encode()).hexdigest(), source_url=price.source_url,
        source_observed_at=observed_at, instance_type=instance_type, horizon_hours=horizon_hours,
        incremental_compute=reviewed.incremental_upper_bound, estimated_baseline_compute=baseline,
        approved_maximum=maximum, expires_at=expires_at,
    )


def authorize_stop(intent: CloudStopIntent, approved_digest: str, *, actor_role: str, now: int, control: dict) -> None:
    decision = policy.evaluate(
        action=intent.operation, actor_role=actor_role, plan_approved=bool(approved_digest),
        digest_matches=approved_digest == intent.digest(),
        approval_expired=now >= min(intent.deadline, intent.cost.expires_at, intent.ownership.valid_until),
        kill_switch_state=control["kill_switch_state"], max_autonomy=control["max_autonomy"],
    )
    if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
        raise PermissionError("An authorized owner and current exact approval are required.")


class ControlledCloudAuthority:
    """Explicit test boundary. Provider reads, authority and effects are injected independently."""

    def __init__(
        self, *, worker_id: str, ownership: Callable[[CloudResource], CloudOwnership | None],
        pricing: Callable[[CloudResource], PricingObservation | None],
        stop: Callable[[CloudResource], None],
    ):
        self.worker_id = worker_id
        self.ownership = ownership
        self.pricing = pricing
        self.stop = stop


class ProductionCloudAuthority:
    """Dependencies injected by the operator, never selected by a request or the model."""

    def __init__(
        self, *, worker_id: str, reviewed_ownership: Callable[[CloudResource], CloudOwnership | None],
        pricing: Callable[[CloudResource], ReviewedStopPrice | None],
        iac_targets: Callable[[str, str, str, int], tuple[str, ...] | None],
    ):
        self.worker_id = worker_id
        self.reviewed_ownership = reviewed_ownership
        self.pricing = pricing
        self.iac_targets = iac_targets
