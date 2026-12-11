from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CostLineItem(BaseModel):
    category: Literal[
        "compute",
        "storage",
        "database",
        "networking",
        "ci_execution",
        "artifact_registry",
        "monitoring",
        "software_licensing",
        "ai_usage",
        "maintenance_labor",
    ]
    label: str
    currency: str = "USD"
    region: str = "us-east-1"
    unit: str = "month"
    quantity: Decimal = Decimal(1)
    included_allowance: Decimal = Decimal(0)
    unit_rate: Decimal | None = None
    source: str = "illustrative_fixture"
    status: Literal["verified", "illustrative", "unknown", "excluded"] = "illustrative"

    @field_validator("quantity", "included_allowance")
    @classmethod
    def _non_negative(cls, v: Decimal) -> Decimal:
        if v < Decimal(0):
            raise ValueError("Usage quantity and allowance must be non-negative.")
        return v

    @field_validator("unit_rate")
    @classmethod
    def _rate_non_negative(cls, v: Decimal | None) -> Decimal | None:
        if v is not None and v < Decimal(0):
            raise ValueError("Unit rate must be non-negative.")
        return v


class CostEstimateResult(BaseModel):
    currency: str
    monthly_total: str
    annual_total: str
    known_subtotal: str
    unknown_costs: list[str] = Field(default_factory=list)
    excluded_costs: list[str] = Field(default_factory=list)
    completeness: Literal["complete", "partial"]
    breakdown: list[dict[str, str]] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def estimate_architecture_cost(
    items: list[CostLineItem],
    *,
    assumptions: list[str] | None = None,
) -> CostEstimateResult:
    """Deterministic Decimal-safe monthly/annual TCO calculator."""
    if not items:
        return CostEstimateResult(
            currency="USD",
            monthly_total="0.00",
            annual_total="0.00",
            known_subtotal="0.00",
            completeness="partial",
            unknown_costs=["no_line_items_provided"],
            assumptions=assumptions or [],
        )

    currencies = {item.currency.upper() for item in items if item.status != "excluded"}
    if len(currencies) > 1:
        raise ValueError(f"Currency mismatch: cannot sum {sorted(currencies)} without explicit FX conversion.")
    currency = next(iter(currencies), "USD")

    subtotal = Decimal("0.00")
    unknowns: list[str] = []
    excluded: list[str] = []
    breakdown: list[dict[str, str]] = []

    for item in items:
        if item.status == "excluded":
            excluded.append(f"{item.category}:{item.label}")
            continue
        if item.status == "unknown" or item.unit_rate is None:
            unknowns.append(f"{item.category}:{item.label}")
            breakdown.append(
                {
                    "category": item.category,
                    "label": item.label,
                    "monthly_cost": "UNKNOWN",
                    "status": "unknown",
                    "source": item.source,
                }
            )
            continue

        billable_qty = max(Decimal(0), item.quantity - item.included_allowance)
        line_total = _q2(billable_qty * item.unit_rate)
        subtotal += line_total
        breakdown.append(
            {
                "category": item.category,
                "label": item.label,
                "monthly_cost": str(line_total),
                "status": item.status,
                "source": item.source,
            }
        )

    subtotal = _q2(subtotal)
    annual = _q2(subtotal * Decimal(12))
    return CostEstimateResult(
        currency=currency,
        monthly_total=str(subtotal),
        annual_total=str(annual),
        known_subtotal=str(subtotal),
        unknown_costs=unknowns,
        excluded_costs=excluded,
        completeness="partial" if unknowns else "complete",
        breakdown=breakdown,
        assumptions=assumptions or [],
    )


def estimate_for_pipeline(ci: str, runtime: str) -> CostEstimateResult:
    """Illustrative deterministic cost profile for a synthesized pipeline architecture."""
    items = [
        CostLineItem(
            category="ci_execution",
            label=f"{ci}_runner_minutes",
            quantity=Decimal(1500),
            included_allowance=Decimal(2000) if ci == "github_actions" else Decimal(0),
            unit_rate=Decimal("0.008") if ci == "github_actions" else Decimal("0.02"),
            source="illustrative_ci_fixture",
        ),
        CostLineItem(
            category="compute",
            label=f"{runtime}_compute",
            quantity=Decimal(1),
            unit_rate=Decimal("18.00") if runtime == "vps" else (Decimal("45.00") if runtime == "managed_containers" else Decimal("95.00")),
            source="illustrative_compute_fixture",
        ),
        CostLineItem(
            category="database",
            label="managed_postgres_small",
            quantity=Decimal(1),
            unit_rate=Decimal("15.00"),
            source="illustrative_db_fixture",
        ),
        CostLineItem(
            category="software_licensing",
            label="oss_core_license",
            quantity=Decimal(1),
            unit_rate=Decimal("0.00"),
            source="open_source_license",
        ),
        CostLineItem(
            category="networking",
            label="egress_bandwidth",
            unit_rate=None,
            status="unknown",
            source="traffic_dependent",
        ),
    ]
    return estimate_architecture_cost(
        items,
        assumptions=[
            "Illustrative fixture rates (not live cloud quotations).",
            "Network egress marked unknown until traffic estimate is confirmed.",
        ],
    )

def estimate_for_mage_pipeline() -> CostEstimateResult:
    """Mage OSS DataOps cost profile: OSS core license is $0, everything runtime-dependent is UNKNOWN."""
    items = [
        CostLineItem(
            category="software_licensing", label="mage_oss_core_license",
            quantity=Decimal(1), unit_rate=Decimal("0.00"), status="verified", source="mage_oss_license",
        ),
        CostLineItem(
            category="compute", label="mage_runtime_compute",
            unit_rate=None, status="unknown", source="runtime_unprovisioned",
        ),
        CostLineItem(
            category="storage", label="mage_artifact_storage",
            unit_rate=None, status="unknown", source="runtime_unprovisioned",
        ),
        CostLineItem(
            category="maintenance_labor", label="mage_pipeline_operations",
            unit_rate=None, status="unknown", source="unmeasured_operational_overhead",
        ),
        CostLineItem(
            category="networking", label="mage_egress_bandwidth",
            unit_rate=None, status="unknown", source="traffic_dependent",
        ),
    ]
    return estimate_architecture_cost(
        items,
        assumptions=[
            "Mage OSS core is licensed at $0; Mage Pro/Agent commercial tiers are not assumed.",
            "Compute, storage, orchestration labor and network cost stay UNKNOWN until a runtime is provisioned and measured.",
        ],
    )

def estimate_pipeline_cost(ci: str, runtime: str) -> CostEstimateResult:
    """Dispatch pipeline cost by engine: Mage pipelines use the Mage OSS profile (license $0, runtime UNKNOWN)."""
    if ci == "mage" or runtime == "mage_runtime":
        return estimate_for_mage_pipeline()
    return estimate_for_pipeline(ci, runtime)
