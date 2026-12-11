# Pricing & Cost Intelligence Architecture (M47)

## Overview

M47 extends `foundation/v3/cost_engine.py` with `foundation/v3/pricing_intelligence.py`, delivering deterministic, Decimal-safe, source-backed cost intelligence across M42 requirements, M43 architectures, M44 pipelines, M45 compatibility & ranking, and M46 compiled artifact bundles.

## Core Capabilities

1. **Canonical Bill of Resources & Deduplication**: `build_bill_of_resources` derives compute, database, CI runner, storage, networking, and AI token resources from M43/M44/M46 outputs, deduplicating shared physical hosts (`vps_existing_host`) and preserved databases (`db_existing_postgres`) and flagging M46 artifact discrepancies.
2. **Extensible Pricing Adapter Registry**: `PricingAdapterRegistry` (`build_default_pricing_registry()`) registers reviewed adapters for CI/CD runners (`adapter_github_actions_runner`), VPS/cloud compute (`adapter_vps_compute`), object storage (`adapter_object_storage`), and AI inference tokens (`adapter_ai_tokens`).
3. **Unit Normalization & Tiered Arithmetic**: `normalize_usage_quantity` handles `hour <-> month` (730h/month convention), `gib <-> gb` (`1.073741824`), and `request`/`token` scaling. `calculate_tiered_cost` supports linear rates, graduated tiers, volume tiers, shared/dedicated `FreeAllowance`, and minimum charges using exact `Decimal`.
4. **Existing vs Incremental & Unknown Accounting**: Separates `known_existing_monthly_usd`, `known_incremental_monthly_usd`, `known_monthly_subtotal_usd`, `known_annual_estimate_usd` (labeled constant-usage 12x extrapolation), `one_time_migration_usd`, and `maintenance_labor_usd`, never turning unknowns into `$0`.
5. **Budget Compatibility & M45 Integration**: `apply_financial_evidence_to_evaluation` updates M45 `criteria` and rejects candidates violating hard budget constraints without regenerating architectures or pipelines.
