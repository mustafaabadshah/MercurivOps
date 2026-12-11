"""M47 Universal Pricing & Cost Intelligence engine.

Extends foundation/v3/cost_engine.py with:
- Canonical Bill of Resources & shared-resource deduplication
- Extensible PricingAdapterRegistry across CI/CD, compute, storage, and AI tokens
- Governed pricing retrieval via SafeFetchGateway + freshness/provenance tracking
- Unit normalization (GB vs GiB, hourly 730h/month, per-minute, per-1M-tokens)
- Decimal-safe graduated/volume tier and shared free-allowance arithmetic
- Existing vs incremental vs one-time vs annual cost separation & unknown accounting
- Budget compatibility & M45 financial ranking integration
- Deterministic estimate revisioning, invalidation & M48 comparative handoff
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation.v3.architecture_engine import ArchitectureCandidate, ArchitectureGenerationResult
from foundation.v3.artifact_compiler import ArtifactBundle, M47CostIntelligenceHandoff
from foundation.v3.compatibility_engine import (
    CompatibilityEvaluationResult,
    rerank_evaluation,
)
from foundation.v3.cost_engine import CostLineItem, estimate_architecture_cost
from foundation.v3.pipeline_engine import PipelineCandidate, PipelineGenerationResult
from foundation.v3.requirements_engine import EngineeringRequirementsProfile

COST_POLICY_VERSION = "m47.cost.v1"
PRICING_CATALOGUE_VERSION = "m47.pricing.catalogue.v1"
HOURS_PER_MONTH = Decimal("730")
GIB_TO_GB = Decimal("1.073741824")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _d(val: Any) -> Decimal:
    if isinstance(val, bool):
        raise ValueError("Boolean is not a valid numeric cost/quantity value.")
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        raise ValueError(f"Non-finite float not allowed: {val}")
    try:
        dec = val if isinstance(val, Decimal) else Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid numeric value: {val!r}") from exc
    if dec.is_nan() or dec.is_infinite():
        raise ValueError(f"Non-finite Decimal not allowed: {val!r}")
    return dec


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Canonical Financial Contracts
# ---------------------------------------------------------------------------


class PricingSource(BaseModel):
    source_id: str
    provider: str
    product: str
    official_source_id: str
    source_url: str
    source_type: Literal[
        "official_api",
        "official_rate_card",
        "official_pricing_page",
        "official_billing_docs",
        "user_invoice",
    ]
    supported_dimensions: list[str] = Field(default_factory=list)
    region_coverage: list[str] = Field(default_factory=lambda: ["global"])
    currency: str = "USD"
    retrieval_policy: str = "safe_fetch_allowlisted"
    auth_required: bool = False
    freshness_ttl_hours: int = 168
    parsing_method: str = "structured_json"
    limitations: str = ""
    enabled: bool = True


class PricingTier(BaseModel):
    up_to: Decimal | None = None
    unit_rate: Decimal
    tier_mode: Literal["graduated", "volume"] = "graduated"


class FreeAllowance(BaseModel):
    included_quantity: Decimal
    period: Literal["month", "one_time"] = "month"
    plan_name: str = "free_tier"
    region: str = "global"
    eligible_service: str
    shared_key: str | None = None
    reset_frequency: str = "monthly"
    trial_expires_days: int | None = None
    eligibility_verified: bool = False
    overage_rate: Decimal = Decimal("0")


class PricingObservation(BaseModel):
    observation_id: str
    provider: str
    product: str
    sku: str
    region: str = "global"
    currency: str = "USD"
    rate: Decimal
    billing_unit: str
    tiers: list[PricingTier] = Field(default_factory=list)
    allowance: FreeAllowance | None = None
    minimum_charge: Decimal | None = None
    effective_date: str | None = None
    retrieved_at: str = Field(default_factory=_now_iso)
    source_url: str
    source_hash: str
    plan: str = "standard"
    tax_treatment: Literal["exclusive", "inclusive", "unknown"] = "exclusive"
    freshness_state: Literal["FRESH", "STALE", "FIXTURE"] = "FIXTURE"
    parser_version: str = "1.0.0"
    evidence_classification: Literal[
        "public_list_price",
        "promotional_price",
        "free_allowance",
        "contracted_account_price",
        "existing_invoice",
        "historical_observed",
        "estimated",
        "unknown",
    ] = "public_list_price"


class UsageScenario(BaseModel):
    scenario_id: str = Field(default_factory=lambda: f"scen_{uuid.uuid4().hex[:10]}")
    name: Literal["low", "expected", "high", "custom"] = "expected"
    revision: int = 1
    monthly_builds: int = 120
    build_duration_minutes: Decimal = Decimal("5")
    parallel_jobs: int = 1
    runner_os: Literal["ubuntu", "macos", "windows", "self_hosted"] = "ubuntu"
    ci_free_allowance_eligible: bool | None = None
    runtime_hours: Decimal = HOURS_PER_MONTH
    storage_gb: Decimal = Decimal("10")
    db_storage_gb: Decimal = Decimal("5")
    network_egress_gb: Decimal | None = None
    monthly_requests: int | None = None
    ai_input_tokens: int = 0
    ai_output_tokens: int = 0
    active_seats: int = 1
    existing_vps_monthly_usd: Decimal | None = None
    existing_vps_has_spare_capacity: bool | None = None
    existing_db_monthly_usd: Decimal | None = None
    one_time_migration_hours: Decimal = Decimal("0")
    engineering_hourly_rate_usd: Decimal | None = None
    maintenance_hours_monthly: Decimal = Decimal("0")


class BillOfResourcesItem(BaseModel):
    resource_id: str
    category: Literal[
        "compute",
        "database",
        "storage",
        "networking",
        "ci_execution",
        "artifact_registry",
        "monitoring",
        "security",
        "ai_usage",
        "software_licensing",
        "backup_recovery",
        "maintenance_labor",
    ]
    technology: str
    provider: str = "unknown"
    product_sku: str = "unknown"
    region: str = "unknown"
    status: Literal["existing", "proposed", "shared_allocated"]
    quantity: Decimal | None = None
    unit: str
    billing_relationship: Literal["fixed_monthly", "usage_based", "one_time", "maintenance_labor"]
    allocation_note: str = ""
    related_components: list[str] = Field(default_factory=list)
    related_stages: list[str] = Field(default_factory=list)
    related_artifacts: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    unknown_fields: list[str] = Field(default_factory=list)


class BillOfResources(BaseModel):
    bor_id: str
    architecture_candidate_id: str
    pipeline_candidate_id: str
    artifact_bundle_id: str | None = None
    items: list[BillOfResourcesItem] = Field(default_factory=list)
    deduplicated_keys: list[str] = Field(default_factory=list)
    artifact_discrepancies: list[str] = Field(default_factory=list)


class ResourceCostLineItem(BaseModel):
    resource_id: str
    category: str
    label: str
    expenditure_kind: Literal[
        "existing_recurring",
        "existing_committed",
        "new_recurring",
        "new_usage",
        "one_time_migration",
        "shared_allocated",
        "maintenance_labor",
        "unknown",
    ]
    currency: str = "USD"
    billing_unit: str
    normalized_quantity: Decimal | None = None
    unit_rate: Decimal | None = None
    known_monthly_usd: Decimal | None = None
    known_annual_usd: Decimal | None = None
    one_time_usd: Decimal | None = None
    allowance_applied: Decimal = Decimal("0")
    overage_quantity: Decimal = Decimal("0")
    overage_cost_usd: Decimal = Decimal("0")
    status: Literal["VERIFIED", "CONDITIONAL", "UNKNOWN", "UNSUPPORTED"]
    source_observation_id: str | None = None
    source_freshness: str = "UNKNOWN"
    tax_treatment: str = "unknown"
    explanation: str = ""


class CostUnknown(BaseModel):
    resource_id: str
    missing_field: str
    required_evidence: str
    financial_relevance: Literal["HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    blocks_budget_certainty: bool = True


class CostRange(BaseModel):
    known_minimum_usd: Decimal
    upper_bound_usd: Decimal | None = None
    upper_bound_known: bool = False


class BudgetAssessment(BaseModel):
    budget_amount_usd: Decimal | None = None
    currency: str = "USD"
    scope: Literal["incremental", "total"] = "incremental"
    hard_constraint: bool = False
    status: Literal["WITHIN_BUDGET", "EXCEEDS_BUDGET", "CONDITIONAL", "UNKNOWN", "NOT_APPLICABLE"]
    reason: str


class BreakEvenResult(BaseModel):
    comparable: bool
    candidate_a_id: str
    candidate_b_id: str
    break_even_quantity: Decimal | None = None
    unit: str = "minutes/month"
    explanation: str


class CostEstimationRequest(BaseModel):
    workspace_id: str
    project_id: str
    candidate_id: str
    scenario: UsageScenario = Field(default_factory=UsageScenario)
    currency: str = "USD"
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)
    fx_source: str | None = None
    include_stale_prices: bool = False


class CostEstimationResult(BaseModel):
    estimate_id: str
    estimate_fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    architecture_candidate_id: str
    architecture_fingerprint: str
    pipeline_candidate_id: str
    pipeline_fingerprint: str
    evaluation_id: str
    artifact_bundle_id: str | None = None
    artifact_bundle_fingerprint: str | None = None
    source_revision: str
    pricing_catalogue_revision: str = PRICING_CATALOGUE_VERSION
    usage_scenario: UsageScenario
    calculation_policy_version: str = COST_POLICY_VERSION
    currency: str = "USD"
    billing_period: Literal["month"] = "month"
    bill_of_resources: BillOfResources
    line_items: list[ResourceCostLineItem] = Field(default_factory=list)
    known_existing_monthly_usd: Decimal = Decimal("0.00")
    known_incremental_monthly_usd: Decimal = Decimal("0.00")
    known_monthly_subtotal_usd: Decimal = Decimal("0.00")
    known_annual_estimate_usd: Decimal = Decimal("0.00")
    annualization_note: str = "Constant-usage 12x extrapolation of known monthly subtotal; excludes unknowns and one-time costs."
    one_time_migration_usd: Decimal = Decimal("0.00")
    maintenance_hours: Decimal = Decimal("0.0")
    maintenance_labor_usd: Decimal | None = None
    cost_range: CostRange
    unknowns: list[CostUnknown] = Field(default_factory=list)
    budget_assessment: BudgetAssessment
    cost_sensitivity: list[dict[str, Any]] = Field(default_factory=list)
    break_even: BreakEvenResult | None = None
    stale: bool = False
    invalidation_reasons: list[str] = Field(default_factory=list)
    status: Literal["ESTIMATED", "ESTIMATED_WITH_UNKNOWNS", "BUDGET_EXCEEDED", "STALE", "BLOCKED"] = "ESTIMATED_WITH_UNKNOWNS"
    created_at: str = Field(default_factory=_now_iso)


class M48ComparativeExplorerHandoff(BaseModel):
    handoff_version: str = "m48.handoff.v1"
    estimate_id: str
    estimate_fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    architecture_candidate_id: str
    pipeline_candidate_id: str
    evaluation_id: str
    artifact_bundle_id: str | None = None
    known_existing_monthly_usd: str
    known_incremental_monthly_usd: str
    known_monthly_subtotal_usd: str
    known_annual_estimate_usd: str
    one_time_migration_usd: str
    unknowns_count: int
    unknowns: list[dict[str, Any]] = Field(default_factory=list)
    budget_status: str
    budget_reason: str
    line_items: list[dict[str, Any]] = Field(default_factory=list)
    price_freshness_summary: dict[str, int] = Field(default_factory=dict)
    ranking_implication: str
    created_at: str = Field(default_factory=_now_iso)


# ---------------------------------------------------------------------------
# Unit Normalization & Tiered/Allowance Arithmetic
# ---------------------------------------------------------------------------


_SUPPORTED_TIME_UNITS = {"second", "minute", "hour", "month"}
_SUPPORTED_DATA_UNITS = {"gb", "gib", "gb-month", "gib-month"}
_SUPPORTED_COUNT_UNITS = {"request", "1k_requests", "1m_requests", "token", "1m_tokens", "seat", "one_time", "build_minute"}


def normalize_usage_quantity(quantity: Decimal, source_unit: str, target_unit: str) -> Decimal:
    """Normalize supported billing quantities with explicit GB vs GiB and 730h/month conversions."""
    q = _d(quantity)
    if q < Decimal("0"):
        raise ValueError("Usage quantity must be non-negative.")
    su = source_unit.strip().lower()
    tu = target_unit.strip().lower()
    if su == tu:
        return q
    if su == "gib" and tu == "gb":
        return q * GIB_TO_GB
    if su == "gib-month" and tu == "gb-month":
        return q * GIB_TO_GB
    if su == "hour" and tu == "month":
        return q / HOURS_PER_MONTH
    if su == "month" and tu == "hour":
        return q * HOURS_PER_MONTH
    if su == "request" and tu == "1m_requests":
        return q / Decimal("1000000")
    if su == "request" and tu == "1k_requests":
        return q / Decimal("1000")
    if su == "token" and tu == "1m_tokens":
        return q / Decimal("1000000")
    raise ValueError(f"Unsupported or incompatible billing unit conversion: {source_unit} -> {target_unit}")


def calculate_tiered_cost(
    quantity: Decimal,
    *,
    unit_rate: Decimal | None = None,
    tiers: list[PricingTier] | None = None,
    allowance: FreeAllowance | None = None,
    minimum_charge: Decimal | None = None,
    shared_allowance_remaining: dict[str, Decimal] | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    """Compute (total_cost, allowance_applied, overage_qty) using exact Decimal arithmetic.

    Supports linear rates, graduated tiers, volume tiers, shared/dedicated allowances, and minimum charges.
    """
    q = _d(quantity)
    if q < Decimal("0"):
        raise ValueError("Quantity must be non-negative.")

    allowance_applied = Decimal("0")
    if allowance is not None:
        inc = _d(allowance.included_quantity)
        if inc < Decimal("0"):
            raise ValueError("Allowance cannot be negative.")
        if allowance.shared_key and shared_allowance_remaining is not None:
            avail = shared_allowance_remaining.get(allowance.shared_key, inc)
            allowance_applied = min(q, avail)
            shared_allowance_remaining[allowance.shared_key] = avail - allowance_applied
        else:
            allowance_applied = min(q, inc)

    billable = max(Decimal("0"), q - allowance_applied)
    if billable == Decimal("0"):
        cost = Decimal("0.00")
    elif tiers:
        mode = tiers[0].tier_mode
        if mode == "volume":
            matched_rate = tiers[-1].unit_rate
            for t in tiers:
                if t.up_to is None or billable <= t.up_to:
                    matched_rate = t.unit_rate
                    break
            cost = billable * _d(matched_rate)
        else:
            # Graduated tiers: each bracket priced at its own rate
            cost = Decimal("0")
            prev_cap = Decimal("0")
            rem = billable
            for t in tiers:
                if rem <= Decimal("0"):
                    break
                if t.up_to is None:
                    cost += rem * _d(t.unit_rate)
                    rem = Decimal("0")
                else:
                    cap = _d(t.up_to) - prev_cap
                    take = min(rem, max(Decimal("0"), cap))
                    cost += take * _d(t.unit_rate)
                    rem -= take
                    prev_cap = _d(t.up_to)
            if rem > Decimal("0"):
                cost += rem * _d(tiers[-1].unit_rate)
    else:
        if unit_rate is None:
            raise ValueError("Unit rate or tiers must be provided.")
        r = _d(unit_rate)
        if r < Decimal("0"):
            raise ValueError("Unit rate must be non-negative.")
        cost = billable * r

    if minimum_charge is not None and cost < _d(minimum_charge):
        cost = _d(minimum_charge)
    return _q2(cost), allowance_applied, billable


def convert_currency(
    amount: Decimal,
    from_currency: str,
    to_currency: str,
    fx_rates: dict[str, Decimal],
) -> Decimal:
    fc = from_currency.upper()
    tc = to_currency.upper()
    if fc == tc:
        return amount
    key = f"{fc}_{tc}"
    if key not in fx_rates:
        raise ValueError(f"Missing verified FX rate for {fc} -> {tc}.")
    rate = _d(fx_rates[key])
    if rate <= Decimal("0"):
        raise ValueError(f"Invalid FX rate for {key}: {rate}")
    return _q2(amount * rate)


# ---------------------------------------------------------------------------
# Pricing Source Registry & Reviewed Adapters
# ---------------------------------------------------------------------------


PricingParserFn = Callable[[dict[str, Any]], PricingObservation]


class PricingAdapterDefinition(BaseModel):
    adapter_id: str
    category: str
    provider: str
    source: PricingSource
    supported_units: list[str]
    parser_version: str = "1.0.0"


class PricingAdapterRegistry:
    """Extensible registry for reviewed official pricing source adapters."""

    def __init__(self, version: str = PRICING_CATALOGUE_VERSION) -> None:
        self.version = version
        self._defs: dict[str, PricingAdapterDefinition] = {}
        self._fns: dict[str, PricingParserFn] = {}

    def register(self, definition: PricingAdapterDefinition, parser_fn: PricingParserFn) -> None:
        self._defs[definition.adapter_id] = definition
        self._fns[definition.adapter_id] = parser_fn

    def list_adapters(self) -> list[PricingAdapterDefinition]:
        return list(self._defs.values())

    def get(self, adapter_id: str) -> tuple[PricingAdapterDefinition | None, PricingParserFn | None]:
        return self._defs.get(adapter_id), self._fns.get(adapter_id)


def _parse_gha_runner_fixture(payload: dict[str, Any]) -> PricingObservation:
    if "rate_per_minute_usd" not in payload or "os" not in payload:
        raise ValueError("Malformed GitHub Actions pricing payload: missing rate_per_minute_usd or os.")
    rate = _d(payload["rate_per_minute_usd"])
    if rate < Decimal("0"):
        raise ValueError("Negative rate not allowed.")
    os_name = str(payload["os"]).lower()
    raw_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
    return PricingObservation(
        observation_id=f"obs_gha_{os_name}",
        provider="github",
        product="github_actions",
        sku=f"runner_{os_name}",
        region="global",
        currency=str(payload.get("currency", "USD")).upper(),
        rate=rate,
        billing_unit="minute",
        allowance=FreeAllowance(
            included_quantity=_d(payload.get("included_minutes", 2000)),
            period="month",
            plan_name=str(payload.get("plan", "free")),
            eligible_service="github_actions_standard_runner",
            shared_key="github_actions_account_minutes",
            eligibility_verified=bool(payload.get("eligibility_verified", False)),
            overage_rate=rate,
        ),
        effective_date=payload.get("effective_date"),
        source_url=str(payload.get("source_url", "https://docs.github.com/en/billing/managing-billing-for-github-actions/about-billing-for-github-actions")),
        source_hash=hashlib.sha256(raw_bytes).hexdigest(),
        plan=str(payload.get("plan", "free")),
        freshness_state=str(payload.get("freshness_state", "FIXTURE")),  # type: ignore[arg-type]
        evidence_classification="public_list_price",
    )


def _parse_vps_compute_fixture(payload: dict[str, Any]) -> PricingObservation:
    if "monthly_rate_usd" not in payload or "sku" not in payload:
        raise ValueError("Malformed VPS compute pricing payload.")
    rate = _d(payload["monthly_rate_usd"])
    if rate < Decimal("0"):
        raise ValueError("Negative rate not allowed.")
    raw_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
    return PricingObservation(
        observation_id=f"obs_vps_{payload['sku']}",
        provider=str(payload.get("provider", "vps_provider")),
        product="cloud_vps",
        sku=str(payload["sku"]),
        region=str(payload.get("region", "eu-central")),
        currency=str(payload.get("currency", "USD")).upper(),
        rate=rate,
        billing_unit="month",
        effective_date=payload.get("effective_date"),
        source_url=str(payload.get("source_url", "https://www.hetzner.com/cloud")),
        source_hash=hashlib.sha256(raw_bytes).hexdigest(),
        freshness_state=str(payload.get("freshness_state", "FIXTURE")),  # type: ignore[arg-type]
        evidence_classification=str(payload.get("evidence_classification", "public_list_price")),  # type: ignore[arg-type]
    )


def _parse_storage_fixture(payload: dict[str, Any]) -> PricingObservation:
    if "rate_per_gb_month_usd" not in payload:
        raise ValueError("Malformed storage pricing payload.")
    rate = _d(payload["rate_per_gb_month_usd"])
    if rate < Decimal("0"):
        raise ValueError("Negative rate not allowed.")
    tiers = [
        PricingTier(up_to=_d(t["up_to"]) if t.get("up_to") is not None else None, unit_rate=_d(t["unit_rate"]), tier_mode=t.get("tier_mode", "graduated"))
        for t in payload.get("tiers", [])
    ]
    raw_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
    return PricingObservation(
        observation_id=f"obs_storage_{payload.get('sku', 's3_standard')}",
        provider=str(payload.get("provider", "aws")),
        product="object_storage",
        sku=str(payload.get("sku", "s3_standard")),
        region=str(payload.get("region", "us-east-1")),
        currency=str(payload.get("currency", "USD")).upper(),
        rate=rate,
        billing_unit="gb-month",
        tiers=tiers,
        effective_date=payload.get("effective_date"),
        source_url=str(payload.get("source_url", "https://aws.amazon.com/s3/pricing/")),
        source_hash=hashlib.sha256(raw_bytes).hexdigest(),
        freshness_state=str(payload.get("freshness_state", "FIXTURE")),  # type: ignore[arg-type]
        evidence_classification="public_list_price",
    )


def _parse_ai_tokens_fixture(payload: dict[str, Any]) -> PricingObservation:
    if "rate_per_1m_tokens_usd" not in payload:
        raise ValueError("Malformed AI token pricing payload.")
    rate = _d(payload["rate_per_1m_tokens_usd"])
    if rate < Decimal("0"):
        raise ValueError("Negative rate not allowed.")
    raw_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
    return PricingObservation(
        observation_id=f"obs_ai_{payload.get('sku', 'default_model')}",
        provider=str(payload.get("provider", "hosted_llm")),
        product="llm_inference",
        sku=str(payload.get("sku", "default_model")),
        region="global",
        currency=str(payload.get("currency", "USD")).upper(),
        rate=rate,
        billing_unit="1m_tokens",
        effective_date=payload.get("effective_date"),
        source_url=str(payload.get("source_url", "https://ai.google.dev/gemini-api/docs/pricing")),
        source_hash=hashlib.sha256(raw_bytes).hexdigest(),
        freshness_state=str(payload.get("freshness_state", "FIXTURE")),  # type: ignore[arg-type]
        evidence_classification="public_list_price",
    )


def build_default_pricing_registry() -> PricingAdapterRegistry:
    reg = PricingAdapterRegistry()
    reg.register(
        PricingAdapterDefinition(
            adapter_id="adapter_github_actions_runner",
            category="ci_execution",
            provider="github",
            source=PricingSource(
                source_id="src_gha_billing_docs",
                provider="github",
                product="GitHub Actions",
                official_source_id="github_actions_billing",
                source_url="https://docs.github.com/en/billing/managing-billing-for-github-actions/about-billing-for-github-actions",
                source_type="official_billing_docs",
                supported_dimensions=["runner_minutes", "os_multiplier", "included_allowance"],
                parsing_method="structured_rate_fixture_or_doc_check",
            ),
            supported_units=["minute"],
        ),
        _parse_gha_runner_fixture,
    )
    reg.register(
        PricingAdapterDefinition(
            adapter_id="adapter_vps_compute",
            category="compute",
            provider="vps_provider",
            source=PricingSource(
                source_id="src_vps_rate_card",
                provider="vps_provider",
                product="Cloud VPS",
                official_source_id="vps_public_rate_card",
                source_url="https://www.hetzner.com/cloud",
                source_type="official_rate_card",
                supported_dimensions=["monthly_instance", "hourly_instance"],
            ),
            supported_units=["month", "hour"],
        ),
        _parse_vps_compute_fixture,
    )
    reg.register(
        PricingAdapterDefinition(
            adapter_id="adapter_object_storage",
            category="storage",
            provider="aws",
            source=PricingSource(
                source_id="src_s3_pricing",
                provider="aws",
                product="Amazon S3",
                official_source_id="aws_s3_pricing",
                source_url="https://aws.amazon.com/s3/pricing/",
                source_type="official_pricing_page",
                supported_dimensions=["gb-month", "graduated_tiers"],
            ),
            supported_units=["gb-month", "gib-month"],
        ),
        _parse_storage_fixture,
    )
    reg.register(
        PricingAdapterDefinition(
            adapter_id="adapter_ai_tokens",
            category="ai_usage",
            provider="hosted_llm",
            source=PricingSource(
                source_id="src_llm_pricing",
                provider="hosted_llm",
                product="LLM Tokens",
                official_source_id="gemini_api_pricing",
                source_url="https://ai.google.dev/gemini-api/docs/pricing",
                source_type="official_pricing_page",
                supported_dimensions=["1m_tokens"],
            ),
            supported_units=["1m_tokens", "token"],
        ),
        _parse_ai_tokens_fixture,
    )
    return reg


def default_fixture_observations(registry: PricingAdapterRegistry | None = None) -> dict[str, PricingObservation]:
    reg = registry or build_default_pricing_registry()
    obs: dict[str, PricingObservation] = {}
    _, gha_fn = reg.get("adapter_github_actions_runner")
    _, vps_fn = reg.get("adapter_vps_compute")
    _, st_fn = reg.get("adapter_object_storage")
    _, ai_fn = reg.get("adapter_ai_tokens")
    if gha_fn:
        obs["gha_ubuntu"] = gha_fn({"os": "ubuntu", "rate_per_minute_usd": "0.008", "included_minutes": 2000, "plan": "free", "eligibility_verified": False})
        obs["gha_windows"] = gha_fn({"os": "windows", "rate_per_minute_usd": "0.016", "included_minutes": 2000, "plan": "free", "eligibility_verified": False})
        obs["gha_macos"] = gha_fn({"os": "macos", "rate_per_minute_usd": "0.080", "included_minutes": 2000, "plan": "free", "eligibility_verified": False})
    if vps_fn:
        obs["vps_small"] = vps_fn({"sku": "cx22", "provider": "hetzner", "monthly_rate_usd": "5.00"})
        obs["k8s_control"] = vps_fn({"sku": "managed_k8s_cluster", "provider": "cloud_k8s", "monthly_rate_usd": "72.00"})
    if st_fn:
        obs["storage_s3"] = st_fn({"sku": "s3_standard", "rate_per_gb_month_usd": "0.023"})
    if ai_fn:
        obs["ai_tokens"] = ai_fn({"sku": "gemini_flash", "rate_per_1m_tokens_usd": "0.35"})
    return obs


def fetch_official_pricing_status(source_url: str, gateway: Any | None = None) -> dict[str, Any]:
    """Bounded governed check of an official pricing URL via SafeFetchGateway; never fabricates prices."""
    if gateway is None:
        return {"status": "NOT RUN", "url": source_url, "reason": "No SafeFetchGateway configured for live fetch."}
    try:
        resp = gateway.fetch_text(source_url, max_bytes=32_000, timeout_sec=5.0)
        text = getattr(resp, "text", str(resp))
        return {
            "status": "PASS",
            "url": source_url,
            "bytes": len(text.encode("utf-8")),
            "source_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "retrieved_at": _now_iso(),
        }
    except Exception as exc:
        return {"status": "NOT RUN", "url": source_url, "reason": str(exc)}


# ---------------------------------------------------------------------------
# Bill of Resources & Deduplication
# ---------------------------------------------------------------------------


def build_bill_of_resources(
    profile: EngineeringRequirementsProfile,
    arch: ArchitectureCandidate,
    pipe: PipelineCandidate,
    *,
    scenario: UsageScenario,
    bundle: ArtifactBundle | None = None,
    handoff: M47CostIntelligenceHandoff | None = None,
) -> BillOfResources:
    """Derive deduplicated Bill of Resources from M43/M44/M46 inputs without inventing infrastructure."""
    items: list[BillOfResourcesItem] = []
    dedup_keys: list[str] = []
    discrepancies: list[str] = []

    comp_ids = [c.component_id for c in arch.components]
    stage_ids = [s.stage_id for s in pipe.stages]
    art_paths = [a.target_path for a in bundle.artifacts] if bundle else (handoff.evidence_refs if handoff else [])

    # 1. Compute / Hosting (deduplicate multiple app components sharing 1 VPS)
    uses_k8s = arch.deployment_topology == "kubernetes" or any(c.technology == "kubernetes" for c in arch.components)
    has_existing_vps = any(
        c.status == "existing" and c.technology in {"vps", "docker_compose", "systemd", "nginx"}
        for c in arch.components
    ) or "vps" in (profile.preferred_technologies + profile.required_technologies)

    if uses_k8s:
        items.append(BillOfResourcesItem(
            resource_id="res_k8s_cluster",
            category="compute",
            technology="kubernetes",
            provider="cloud_k8s",
            product_sku="managed_k8s_cluster",
            status="proposed",
            quantity=Decimal("1"),
            unit="month",
            billing_relationship="fixed_monthly",
            related_components=comp_ids,
            related_stages=[s.stage_id for s in pipe.stages if s.logical_role == "deploy"],
            related_artifacts=[p for p in art_paths if p.startswith("k8s/")],
        ))
    elif has_existing_vps:
        dedup_keys.append("vps_existing_host")
        items.append(BillOfResourcesItem(
            resource_id="res_vps_existing_host",
            category="compute",
            technology="vps",
            provider="existing_vps",
            product_sku="existing_vps_host",
            status="existing",
            quantity=Decimal("1"),
            unit="month",
            billing_relationship="fixed_monthly",
            allocation_note="Shared existing VPS hosting all backend/frontend/reverse-proxy components.",
            related_components=comp_ids,
            related_stages=[s.stage_id for s in pipe.stages if s.logical_role == "deploy"],
            related_artifacts=[p for p in art_paths if "compose" in p or "deploy/" in p],
            unknown_fields=(
                (["existing_vps_monthly_usd"] if scenario.existing_vps_monthly_usd is None else [])
                + (["existing_vps_spare_capacity"] if scenario.existing_vps_has_spare_capacity is None else [])
            ),
        ))
    else:
        items.append(BillOfResourcesItem(
            resource_id="res_compute_new_vps",
            category="compute",
            technology="vps",
            provider="hetzner",
            product_sku="cx22",
            status="proposed",
            quantity=Decimal("1"),
            unit="month",
            billing_relationship="fixed_monthly",
            related_components=comp_ids,
            related_stages=stage_ids,
        ))

    # 2. Database (deduplicate preserved PostgreSQL)
    preserved_pg = any("postgres" in p.lower() for p in pipe.preserved_configs) or any(
        c.logical_role == "database" and c.status == "existing" for c in arch.components
    )
    if preserved_pg:
        dedup_keys.append("db_existing_postgres")
        items.append(BillOfResourcesItem(
            resource_id="res_db_existing_postgres",
            category="database",
            technology="postgresql",
            provider="existing_db",
            product_sku="preserved_postgres",
            status="existing",
            quantity=Decimal("1"),
            unit="month",
            billing_relationship="fixed_monthly",
            allocation_note="Existing PostgreSQL preserved; no replacement managed DB added.",
            unknown_fields=["existing_db_monthly_usd"] if scenario.existing_db_monthly_usd is None else [],
        ))

    # 3. CI/CD Runner Execution
    ci_engine = pipe.ci_engine
    total_ci_minutes = Decimal(scenario.monthly_builds) * _d(scenario.build_duration_minutes) * Decimal(max(1, scenario.parallel_jobs))
    items.append(BillOfResourcesItem(
        resource_id=f"res_ci_{ci_engine}",
        category="ci_execution",
        technology=ci_engine,
        provider="github" if ci_engine == "github_actions" else ci_engine,
        product_sku=f"runner_{scenario.runner_os}",
        status="proposed",
        quantity=total_ci_minutes,
        unit="minute",
        billing_relationship="usage_based",
        allocation_note=f"{scenario.monthly_builds} builds x {scenario.build_duration_minutes} min x {scenario.parallel_jobs} parallel jobs",
        related_stages=[s.stage_id for s in pipe.stages if s.logical_role in {"build", "test"}],
        related_artifacts=[p for p in art_paths if "workflow" in p or "Jenkins" in p or "gitlab" in p],
    ))

    # 3b. Mage OSS runtime (license $0; runtime compute/storage unknown until provisioned)
    if ci_engine == "mage" or any(s.technology == "mage" for s in pipe.stages):
        items.append(BillOfResourcesItem(
            resource_id="res_mage_runtime",
            category="compute",
            technology="mage",
            provider="mage",
            product_sku="mage_oss_core",
            status="proposed",
            unit="month",
            billing_relationship="fixed_monthly",
            allocation_note="Mage OSS core license is $0; runtime compute/storage/orchestration remain unknown until provisioned and measured.",
            related_stages=[s.stage_id for s in pipe.stages if s.technology == "mage"],
            unknown_fields=["mage_runtime_monthly_usd", "mage_artifact_storage_monthly_usd"],
        ))

    # 4. Artifact / Container / Backup Storage
    if scenario.storage_gb > Decimal("0"):
        items.append(BillOfResourcesItem(
            resource_id="res_artifact_storage",
            category="storage",
            technology="object_storage",
            provider="aws",
            product_sku="s3_standard",
            status="proposed",
            quantity=_d(scenario.storage_gb),
            unit="gb-month",
            billing_relationship="usage_based",
        ))

    # 5. Network Egress (explicitly unknown unless user provides egress quantity)
    items.append(BillOfResourcesItem(
        resource_id="res_network_egress",
        category="networking",
        technology="egress",
        provider="unknown",
        product_sku="network_egress",
        status="proposed",
        quantity=_d(scenario.network_egress_gb) if scenario.network_egress_gb is not None else None,
        unit="gb",
        billing_relationship="usage_based",
        unknown_fields=["network_egress_gb", "egress_rate_usd_per_gb"] if scenario.network_egress_gb is None else ["egress_rate_usd_per_gb"],
    ))

    # 6. Optional AI usage
    if scenario.ai_input_tokens + scenario.ai_output_tokens > 0:
        items.append(BillOfResourcesItem(
            resource_id="res_ai_inference",
            category="ai_usage",
            technology="hosted_llm",
            provider="hosted_llm",
            product_sku="gemini_flash",
            status="proposed",
            quantity=Decimal(scenario.ai_input_tokens + scenario.ai_output_tokens),
            unit="token",
            billing_relationship="usage_based",
        ))

    # 7. Detect artifact discrepancies (e.g. M46 artifact introduces unexpected replacement DB)
    if bundle:
        for art in bundle.artifacts:
            if "image: postgres" in art.content.lower() and preserved_pg:
                discrepancies.append(f"Artifact {art.target_path} references postgres image despite preserved database.")

    return BillOfResources(
        bor_id=f"bor_{uuid.uuid4().hex[:10]}",
        architecture_candidate_id=arch.candidate_id,
        pipeline_candidate_id=pipe.candidate_id,
        artifact_bundle_id=bundle.bundle_id if bundle else None,
        items=items,
        deduplicated_keys=dedup_keys,
        artifact_discrepancies=discrepancies,
    )


# ---------------------------------------------------------------------------
# Cost Estimation, Budget Compatibility & M45 Integration
# ---------------------------------------------------------------------------


def estimate_candidate_cost(
    profile: EngineeringRequirementsProfile,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
    eval_result: CompatibilityEvaluationResult,
    *,
    request: CostEstimationRequest,
    bundle: ArtifactBundle | None = None,
    handoff: M47CostIntelligenceHandoff | None = None,
    observations: dict[str, PricingObservation] | None = None,
    source_revision: str = "rev1",
) -> CostEstimationResult:
    """Deterministic Decimal-safe M47 cost estimate preserving existing vs incremental & unknowns."""
    # Workspace & project binding check
    ws_ids = {request.workspace_id, profile.workspace_id, arch_result.workspace_id, pipe_result.workspace_id, eval_result.workspace_id}
    proj_ids = {request.project_id, profile.project_id, arch_result.project_id, pipe_result.project_id, eval_result.project_id}
    if bundle is not None:
        ws_ids.add(bundle.workspace_id)
        proj_ids.add(bundle.project_id)
    if len(ws_ids) != 1 or len(proj_ids) != 1:
        raise ValueError("Workspace or project identity mismatch across cost estimation inputs.")

    ev_item = next((e for e in eval_result.evaluations if e.candidate_id == request.candidate_id), None)
    if ev_item is None:
        raise ValueError(f"Evaluated candidate '{request.candidate_id}' not found.")
    if ev_item.ranking_group == "REJECTED_EXCLUDED":
        raise ValueError(f"Cannot estimate cost for REJECTED_EXCLUDED candidate '{request.candidate_id}'.")

    arch = next(
        (a for a in (arch_result.eligible_candidates + arch_result.conditional_candidates) if a.candidate_id == ev_item.architecture_candidate_id),
        None,
    )
    pipe = next(
        (p for p in (pipe_result.eligible_candidates + pipe_result.conditional_candidates) if p.candidate_id == ev_item.pipeline_candidate_id),
        None,
    )
    if arch is None or pipe is None:
        raise ValueError("Paired architecture or pipeline candidate not found.")

    obs_map = observations if observations is not None else default_fixture_observations()
    scen = request.scenario
    bor = build_bill_of_resources(profile, arch, pipe, scenario=scen, bundle=bundle, handoff=handoff)

    line_items: list[ResourceCostLineItem] = []
    unknowns: list[CostUnknown] = []
    shared_rem: dict[str, Decimal] = {}
    existing_monthly = Decimal("0.00")
    incremental_monthly = Decimal("0.00")
    one_time_usd = Decimal("0.00")
    legacy_items: list[CostLineItem] = []

    target_ccy = request.currency.upper()

    for res in bor.items:
        if res.resource_id == "res_vps_existing_host":
            if scen.existing_vps_monthly_usd is not None:
                amt = _q2(_d(scen.existing_vps_monthly_usd))
                existing_monthly += amt
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category=res.category, label="Existing VPS Host",
                    expenditure_kind="existing_recurring", currency=target_ccy, billing_unit="month",
                    normalized_quantity=Decimal("1"), unit_rate=amt, known_monthly_usd=amt, known_annual_usd=_q2(amt * 12),
                    status="VERIFIED", source_freshness="USER_CONFIRMED", explanation="User-confirmed existing VPS expense.",
                ))
            else:
                unknowns.append(CostUnknown(
                    resource_id=res.resource_id, missing_field="existing_vps_monthly_usd",
                    required_evidence="Current monthly invoice for existing VPS.", financial_relevance="HIGH",
                ))
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category=res.category, label="Existing VPS Host",
                    expenditure_kind="unknown", currency=target_ccy, billing_unit="month",
                    status="UNKNOWN", explanation="Existing VPS monthly expenditure not confirmed.",
                ))
            if scen.existing_vps_has_spare_capacity is False:
                # Needs upgrade -> add incremental VPS tier
                vps_obs = obs_map.get("vps_small")
                if vps_obs and (request.include_stale_prices or vps_obs.freshness_state != "STALE"):
                    inc_amt = convert_currency(vps_obs.rate, vps_obs.currency, target_ccy, request.fx_rates)
                    incremental_monthly += inc_amt
                    line_items.append(ResourceCostLineItem(
                        resource_id="res_vps_capacity_upgrade", category="compute", label="VPS Capacity Upgrade",
                        expenditure_kind="new_recurring", currency=target_ccy, billing_unit="month",
                        normalized_quantity=Decimal("1"), unit_rate=inc_amt, known_monthly_usd=inc_amt, known_annual_usd=_q2(inc_amt * 12),
                        status="VERIFIED", source_observation_id=vps_obs.observation_id, source_freshness=vps_obs.freshness_state,
                        explanation="Additional compute required because existing VPS lacks spare capacity.",
                    ))
                else:
                    unknowns.append(CostUnknown(
                        resource_id="res_vps_capacity_upgrade", missing_field="fresh_compute_price",
                        required_evidence="Current compute pricing observation for VPS upgrade.", financial_relevance="HIGH",
                    ))
                    line_items.append(ResourceCostLineItem(
                        resource_id="res_vps_capacity_upgrade", category="compute", label="VPS Capacity Upgrade",
                        expenditure_kind="unknown", currency=target_ccy, billing_unit="month",
                        status="UNKNOWN", source_freshness="STALE" if vps_obs else "MISSING",
                    ))
            elif scen.existing_vps_has_spare_capacity is None:
                unknowns.append(CostUnknown(
                    resource_id=res.resource_id, missing_field="existing_vps_spare_capacity",
                    required_evidence="Host RAM/CPU headroom check.", financial_relevance="HIGH",
                ))

        elif res.resource_id in {"res_compute_new_vps", "res_k8s_cluster"}:
            key = "k8s_control" if res.resource_id == "res_k8s_cluster" else "vps_small"
            obs = obs_map.get(key)
            if obs is None or (obs.freshness_state == "STALE" and not request.include_stale_prices):
                unknowns.append(CostUnknown(resource_id=res.resource_id, missing_field="fresh_compute_price", required_evidence="Current compute pricing observation.", financial_relevance="HIGH"))
                line_items.append(ResourceCostLineItem(resource_id=res.resource_id, category="compute", label=res.product_sku, expenditure_kind="unknown", currency=target_ccy, billing_unit="month", status="UNKNOWN", source_freshness="STALE" if obs else "MISSING"))
            else:
                amt = convert_currency(obs.rate, obs.currency, target_ccy, request.fx_rates)
                incremental_monthly += amt
                legacy_items.append(CostLineItem(category="compute", label=res.product_sku, currency=target_ccy, unit_rate=amt, source=obs.source_url, status="verified"))
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="compute", label=res.product_sku,
                    expenditure_kind="new_recurring", currency=target_ccy, billing_unit="month",
                    normalized_quantity=Decimal("1"), unit_rate=amt, known_monthly_usd=amt, known_annual_usd=_q2(amt * 12),
                    status="VERIFIED", source_observation_id=obs.observation_id, source_freshness=obs.freshness_state, tax_treatment=obs.tax_treatment,
                ))

        elif res.resource_id == "res_db_existing_postgres":
            if scen.existing_db_monthly_usd is not None:
                amt = _q2(_d(scen.existing_db_monthly_usd))
                existing_monthly += amt
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="database", label="Existing PostgreSQL",
                    expenditure_kind="existing_recurring", currency=target_ccy, billing_unit="month",
                    normalized_quantity=Decimal("1"), unit_rate=amt, known_monthly_usd=amt, known_annual_usd=_q2(amt * 12),
                    status="VERIFIED", source_freshness="USER_CONFIRMED",
                ))
            else:
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="database", label="Existing PostgreSQL (Preserved)",
                    expenditure_kind="existing_recurring", currency=target_ccy, billing_unit="month",
                    known_monthly_usd=Decimal("0.00"), status="CONDITIONAL",
                    explanation="Existing PostgreSQL preserved; incremental DB cost $0 unless separate managed billing applies.",
                ))

        elif res.category == "ci_execution":
            if res.technology == "github_actions" and scen.runner_os != "self_hosted":
                obs = obs_map.get(f"gha_{scen.runner_os}") or obs_map.get("gha_ubuntu")
                if obs is None or (obs.freshness_state == "STALE" and not request.include_stale_prices):
                    unknowns.append(CostUnknown(resource_id=res.resource_id, missing_field="ci_pricing_rate", required_evidence="Current GitHub Actions minute rate.", financial_relevance="MEDIUM"))
                    line_items.append(ResourceCostLineItem(resource_id=res.resource_id, category="ci_execution", label="GitHub Actions", expenditure_kind="unknown", currency=target_ccy, billing_unit="minute", status="UNKNOWN"))
                else:
                    qty = res.quantity or Decimal("0")
                    elig = scen.ci_free_allowance_eligible if scen.ci_free_allowance_eligible is not None else (obs.allowance.eligibility_verified if obs.allowance else False)
                    allowance_obj = obs.allowance if elig else None
                    cost, app_allow, ov_qty = calculate_tiered_cost(qty, unit_rate=obs.rate, allowance=allowance_obj, shared_allowance_remaining=shared_rem)
                    cost = convert_currency(cost, obs.currency, target_ccy, request.fx_rates)
                    incremental_monthly += cost
                    if not elig and obs.allowance is not None:
                        unknowns.append(CostUnknown(
                            resource_id=res.resource_id, missing_field="ci_free_allowance_eligibility",
                            required_evidence="Verify account GitHub Actions free-minute eligibility.", financial_relevance="MEDIUM",
                        ))
                    line_items.append(ResourceCostLineItem(
                        resource_id=res.resource_id, category="ci_execution", label=f"GitHub Actions ({scen.runner_os})",
                        expenditure_kind="new_usage", currency=target_ccy, billing_unit="minute",
                        normalized_quantity=qty, unit_rate=obs.rate, known_monthly_usd=cost, known_annual_usd=_q2(cost * 12),
                        allowance_applied=app_allow, overage_quantity=ov_qty, overage_cost_usd=cost,
                        status="VERIFIED" if elig else "CONDITIONAL",
                        source_observation_id=obs.observation_id, source_freshness=obs.freshness_state, tax_treatment=obs.tax_treatment,
                        explanation="Free allowance applied." if elig else "Free-tier eligibility unverified; calculated without assuming free minutes.",
                    ))
            else:
                # Self-hosted Jenkins / GitLab runner consumes host resources, not SaaS per-minute fee
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="ci_execution", label=f"{res.technology} Runner",
                    expenditure_kind="shared_allocated", currency=target_ccy, billing_unit="minute",
                    normalized_quantity=res.quantity, known_monthly_usd=Decimal("0.00"), status="CONDITIONAL",
                    explanation="No per-minute SaaS license fee; consumes host compute and maintenance effort.",
                ))

        elif res.category == "storage":
            obs = obs_map.get("storage_s3")
            if obs and (request.include_stale_prices or obs.freshness_state != "STALE"):
                qty = res.quantity or Decimal("0")
                cost, _, _ = calculate_tiered_cost(qty, unit_rate=obs.rate, tiers=obs.tiers or None)
                cost = convert_currency(cost, obs.currency, target_ccy, request.fx_rates)
                incremental_monthly += cost
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="storage", label="Artifact & Backup Storage",
                    expenditure_kind="new_usage", currency=target_ccy, billing_unit="gb-month",
                    normalized_quantity=qty, unit_rate=obs.rate, known_monthly_usd=cost, known_annual_usd=_q2(cost * 12),
                    status="VERIFIED", source_observation_id=obs.observation_id, source_freshness=obs.freshness_state,
                ))

        elif res.category == "networking":
            unknowns.append(CostUnknown(
                resource_id=res.resource_id, missing_field="network_egress_gb_and_rate",
                required_evidence="Expected monthly egress GB and provider egress rate.", financial_relevance="MEDIUM",
            ))
            line_items.append(ResourceCostLineItem(
                resource_id=res.resource_id, category="networking", label="Network Egress",
                expenditure_kind="unknown", currency=target_ccy, billing_unit="gb",
                normalized_quantity=res.quantity, status="UNKNOWN",
                explanation="Network egress cost unknown; not assumed to be $0.",
            ))

        elif res.category == "ai_usage":
            obs = obs_map.get("ai_tokens")
            if obs:
                norm_q = normalize_usage_quantity(res.quantity or Decimal("0"), "token", "1m_tokens")
                cost, _, _ = calculate_tiered_cost(norm_q, unit_rate=obs.rate)
                cost = convert_currency(cost, obs.currency, target_ccy, request.fx_rates)
                incremental_monthly += cost
                line_items.append(ResourceCostLineItem(
                    resource_id=res.resource_id, category="ai_usage", label="AI Model Tokens",
                    expenditure_kind="new_usage", currency=target_ccy, billing_unit="1m_tokens",
                    normalized_quantity=norm_q, unit_rate=obs.rate, known_monthly_usd=cost, known_annual_usd=_q2(cost * 12),
                    status="VERIFIED", source_observation_id=obs.observation_id, source_freshness=obs.freshness_state,
                ))

    # One-time migration & maintenance labor separated from recurring cash billing
    if scen.one_time_migration_hours > Decimal("0") and scen.engineering_hourly_rate_usd is not None:
        one_time_usd = _q2(_d(scen.one_time_migration_hours) * _d(scen.engineering_hourly_rate_usd))
    maint_labor = (
        _q2(_d(scen.maintenance_hours_monthly) * _d(scen.engineering_hourly_rate_usd))
        if scen.engineering_hourly_rate_usd is not None and scen.maintenance_hours_monthly > Decimal("0")
        else None
    )

    # Delegate summary validation check through M34 cost_engine
    if legacy_items:
        estimate_architecture_cost(legacy_items)

    known_subtotal = _q2(existing_monthly + incremental_monthly)
    known_annual = _q2(known_subtotal * Decimal("12"))
    has_material_unknowns = any(u.blocks_budget_certainty for u in unknowns)

    # Budget Compatibility Assessment
    budget = profile.normalized_budget
    b_limit = _d(budget.incremental_monthly_usd) if budget.incremental_monthly_usd is not None else None
    b_hard = any(r.category == "budget" and r.strength == "HARD_CONSTRAINT" for r in profile.requirements) or bool(getattr(budget, "hard_constraint", False))
    if b_limit is None:
        b_status: Literal["WITHIN_BUDGET", "EXCEEDS_BUDGET", "CONDITIONAL", "UNKNOWN", "NOT_APPLICABLE"] = "NOT_APPLICABLE"
        b_reason = "No numeric incremental monthly budget cap specified."
    elif incremental_monthly > b_limit:
        b_status = "EXCEEDS_BUDGET"
        b_reason = f"Known incremental monthly cost (${incremental_monthly}) exceeds budget cap (${b_limit})."
    elif has_material_unknowns:
        b_status = "CONDITIONAL"
        b_reason = f"Known incremental cost (${incremental_monthly}) <= budget (${b_limit}), but {len(unknowns)} material unknowns remain."
    else:
        b_status = "WITHIN_BUDGET"
        b_reason = f"Known incremental cost (${incremental_monthly}) is within budget (${b_limit}) with no blocking unknowns."

    est_status: Literal["ESTIMATED", "ESTIMATED_WITH_UNKNOWNS", "BUDGET_EXCEEDED", "STALE", "BLOCKED"]
    if b_status == "EXCEEDS_BUDGET" and b_hard:
        est_status = "BUDGET_EXCEEDED"
    elif unknowns:
        est_status = "ESTIMATED_WITH_UNKNOWNS"
    else:
        est_status = "ESTIMATED"

    # Sensitivity analysis reusing current pricing records without re-fetching
    sensitivity = [
        {"lever": "monthly_builds_2x", "delta_ci_minutes": int((scen.monthly_builds) * scen.build_duration_minutes), "note": "Doubling build frequency scales CI minute consumption proportionally."},
        {"lever": "storage_2x", "delta_gb": str(_d(scen.storage_gb)), "note": "Doubling retained artifacts scales GB-month storage linearly."},
    ]

    fp_payload = {
        "req_rev": profile.revision,
        "arch_fp": arch.fingerprint,
        "pipe_fp": pipe.fingerprint,
        "bundle_fp": bundle.bundle_fingerprint if bundle else None,
        "scen_rev": scen.revision,
        "scen_name": scen.name,
        "monthly_builds": scen.monthly_builds,
        "storage_gb": str(scen.storage_gb),
        "known_inc": str(incremental_monthly),
    }

    return CostEstimationResult(
        estimate_id=f"est_{uuid.uuid4().hex[:12]}",
        estimate_fingerprint=_sha256_obj(fp_payload),
        workspace_id=request.workspace_id,
        project_id=request.project_id,
        requirements_revision=profile.revision,
        architecture_candidate_id=arch.candidate_id,
        architecture_fingerprint=arch.fingerprint,
        pipeline_candidate_id=pipe.candidate_id,
        pipeline_fingerprint=pipe.fingerprint,
        evaluation_id=eval_result.evaluation_id,
        artifact_bundle_id=bundle.bundle_id if bundle else None,
        artifact_bundle_fingerprint=bundle.bundle_fingerprint if bundle else None,
        source_revision=source_revision,
        usage_scenario=scen,
        currency=target_ccy,
        bill_of_resources=bor,
        line_items=line_items,
        known_existing_monthly_usd=_q2(existing_monthly),
        known_incremental_monthly_usd=_q2(incremental_monthly),
        known_monthly_subtotal_usd=known_subtotal,
        known_annual_estimate_usd=known_annual,
        one_time_migration_usd=one_time_usd,
        maintenance_hours=_d(scen.maintenance_hours_monthly),
        maintenance_labor_usd=maint_labor,
        cost_range=CostRange(
            known_minimum_usd=known_subtotal,
            upper_bound_usd=None if unknowns else known_subtotal,
            upper_bound_known=not bool(unknowns),
        ),
        unknowns=unknowns,
        budget_assessment=BudgetAssessment(
            budget_amount_usd=b_limit,
            currency=target_ccy,
            scope="incremental",
            hard_constraint=b_hard,
            status=b_status,
            reason=b_reason,
        ),
        cost_sensitivity=sensitivity,
        status=est_status,
    )


def compute_break_even(
    *,
    candidate_a_id: str,
    fixed_a_monthly: Decimal,
    variable_a_per_unit: Decimal,
    candidate_b_id: str,
    fixed_b_monthly: Decimal,
    variable_b_per_unit: Decimal,
    unit: str = "minutes/month",
    has_unknowns: bool = False,
) -> BreakEvenResult:
    """Deterministic linear break-even analysis when both candidates have comparable known rates."""
    if has_unknowns:
        return BreakEvenResult(
            comparable=False, candidate_a_id=candidate_a_id, candidate_b_id=candidate_b_id,
            unit=unit, explanation="Break-even cannot be established while material cost unknowns remain.",
        )
    fa, va = _d(fixed_a_monthly), _d(variable_a_per_unit)
    fb, vb = _d(fixed_b_monthly), _d(variable_b_per_unit)
    denom = va - vb
    if denom == Decimal("0"):
        return BreakEvenResult(
            comparable=False, candidate_a_id=candidate_a_id, candidate_b_id=candidate_b_id,
            unit=unit, explanation="Variable rates are identical; no break-even crossing exists.",
        )
    crossing = (fb - fa) / denom
    if crossing <= Decimal("0"):
        return BreakEvenResult(
            comparable=False, candidate_a_id=candidate_a_id, candidate_b_id=candidate_b_id,
            unit=unit, explanation="No positive break-even crossing exists.",
        )
    return BreakEvenResult(
        comparable=True,
        candidate_a_id=candidate_a_id,
        candidate_b_id=candidate_b_id,
        break_even_quantity=_q2(crossing),
        unit=unit,
        explanation=f"Costs equalize at {_q2(crossing)} {unit}.",
    )


def apply_financial_evidence_to_evaluation(
    eval_result: CompatibilityEvaluationResult,
    estimates: list[CostEstimationResult],
) -> CompatibilityEvaluationResult:
    """Update M45 evaluation with M47 financial evidence without regenerating architectures or pipelines."""
    cost_by_cand = {c.architecture_candidate_id: c for c in estimates}
    # Prefer exact candidate_id match via pipeline/arch
    exact_by_cand: dict[str, CostEstimationResult] = {}
    for est in estimates:
        for ev in eval_result.evaluations:
            if ev.architecture_candidate_id == est.architecture_candidate_id and ev.pipeline_candidate_id == est.pipeline_candidate_id:
                exact_by_cand[ev.candidate_id] = est

    updated_evals = []
    eligible = list(eval_result.eligible_ranked)
    conditional = list(eval_result.conditional_opportunities)
    rejected = list(eval_result.rejected_excluded)

    for ev in eval_result.evaluations:
        est = exact_by_cand.get(ev.candidate_id) or cost_by_cand.get(ev.architecture_candidate_id)
        if est is None:
            updated_evals.append(ev)
            continue
        new_criteria = list(ev.criteria)
        new_group = ev.ranking_group
        new_tech = ev.technical_compatibility

        if est.budget_assessment.status == "EXCEEDS_BUDGET" and est.budget_assessment.hard_constraint:
            new_group = "REJECTED_EXCLUDED"
            new_tech = "INCOMPATIBLE"
            if ev.candidate_id in eligible:
                eligible.remove(ev.candidate_id)
            if ev.candidate_id in conditional:
                conditional.remove(ev.candidate_id)
            if ev.candidate_id not in rejected:
                rejected.append(ev.candidate_id)
            new_criteria = [
                c.model_copy(update={"lower_score": 0.0, "upper_score": 0.0, "status": "KNOWN", "explanation": est.budget_assessment.reason})
                if getattr(c, "criterion", "") in {"financial_efficiency", "cost"} else c
                for c in new_criteria
            ]
        elif est.budget_assessment.status == "WITHIN_BUDGET":
            new_criteria = [
                c.model_copy(update={"lower_score": 0.85, "upper_score": 0.95, "status": "KNOWN", "explanation": est.budget_assessment.reason})
                if getattr(c, "criterion", "") in {"financial_efficiency", "cost"} else c
                for c in new_criteria
            ]
        elif est.budget_assessment.status == "CONDITIONAL":
            new_criteria = [
                c.model_copy(update={"lower_score": 0.35, "upper_score": 0.80, "status": "PARTIAL", "explanation": est.budget_assessment.reason})
                if getattr(c, "criterion", "") in {"financial_efficiency", "cost"} else c
                for c in new_criteria
            ]
        updated_evals.append(ev.model_copy(update={
            "criteria": new_criteria,
            "ranking_group": new_group,
            "technical_compatibility": new_tech,
        }))

    updated = eval_result.model_copy(update={
        "evaluations": updated_evals,
        "eligible_ranked": eligible,
        "conditional_opportunities": conditional,
        "rejected_excluded": rejected,
    })
    return rerank_evaluation(updated, preference_profile_name=eval_result.preference_profile.name)


def invalidate_cost_estimate(
    estimate: CostEstimationResult,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    reason: str = "Upstream requirements or pricing evidence changed.",
) -> CostEstimationResult:
    reasons = list(estimate.invalidation_reasons)
    stale = estimate.stale
    if current_requirements_revision is not None and current_requirements_revision != estimate.requirements_revision:
        stale = True
        reasons.append(f"Requirements revision changed ({estimate.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and current_source_revision != estimate.source_revision:
        stale = True
        reasons.append(f"Source snapshot changed ({estimate.source_revision} -> {current_source_revision}).")
    if not stale:
        stale = True
        reasons.append(reason)
    return estimate.model_copy(update={"stale": stale, "status": "STALE", "invalidation_reasons": reasons})


def export_m48_handoff(estimate: CostEstimationResult) -> M48ComparativeExplorerHandoff:
    if estimate.stale or estimate.status == "STALE":
        raise ValueError("Cannot export M48 handoff from a STALE cost estimate.")
    freshness: dict[str, int] = {}
    for li in estimate.line_items:
        freshness[li.source_freshness] = freshness.get(li.source_freshness, 0) + 1
    return M48ComparativeExplorerHandoff(
        estimate_id=estimate.estimate_id,
        estimate_fingerprint=estimate.estimate_fingerprint,
        workspace_id=estimate.workspace_id,
        project_id=estimate.project_id,
        requirements_revision=estimate.requirements_revision,
        architecture_candidate_id=estimate.architecture_candidate_id,
        pipeline_candidate_id=estimate.pipeline_candidate_id,
        evaluation_id=estimate.evaluation_id,
        artifact_bundle_id=estimate.artifact_bundle_id,
        known_existing_monthly_usd=str(estimate.known_existing_monthly_usd),
        known_incremental_monthly_usd=str(estimate.known_incremental_monthly_usd),
        known_monthly_subtotal_usd=str(estimate.known_monthly_subtotal_usd),
        known_annual_estimate_usd=str(estimate.known_annual_estimate_usd),
        one_time_migration_usd=str(estimate.one_time_migration_usd),
        unknowns_count=len(estimate.unknowns),
        unknowns=[u.model_dump(mode="json") for u in estimate.unknowns],
        budget_status=estimate.budget_assessment.status,
        budget_reason=estimate.budget_assessment.reason,
        line_items=[li.model_dump(mode="json") for li in estimate.line_items],
        price_freshness_summary=freshness,
        ranking_implication=f"status={estimate.status}, budget={estimate.budget_assessment.status}",
    )
