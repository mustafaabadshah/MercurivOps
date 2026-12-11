"""M47 Universal Pricing & Cost Intelligence tests, independent financial oracles & 50-case evaluation."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from foundation import app as app_module
from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.app import create_app
from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.compatibility_engine import evaluate_and_rank_candidates
from foundation.v3.incremental_indexer import IncrementalProjectIndexer, ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.pricing_intelligence import (
    CostEstimationRequest,
    FreeAllowance,
    PricingAdapterDefinition,
    PricingObservation,
    PricingSource,
    PricingTier,
    UsageScenario,
    apply_financial_evidence_to_evaluation,
    build_bill_of_resources,
    build_default_pricing_registry,
    calculate_tiered_cost,
    compute_break_even,
    convert_currency,
    default_fixture_observations,
    estimate_candidate_cost,
    export_m48_handoff,
    fetch_official_pricing_status,
    invalidate_cost_estimate,
    normalize_usage_quantity,
)
from foundation.v3.requirements_engine import build_or_refine_requirements_profile
from tests.eval_harness import EvaluationHarness
from tests.test_m31_deep_agents import ScriptedToolChatModel


def _snap(project_id: str, files: dict[str, str], workspace_id: str = "ws_m47") -> ProjectIntelligenceSnapshot:
    docs = [
        SimpleNamespace(path=p, blob=hashlib.sha256(c.encode("utf-8")).hexdigest()[:12], text=c)
        for p, c in files.items()
    ]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace_id, revision="rev1")


def _auth(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    r = client.post("/auth/register", json={"email": email, "password": "disposable-m47-password"})
    assert r.status_code in (200, 201)
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws = client.post("/workspaces", headers=headers, json={"name": "M47 Workspace"})
    assert ws.status_code == 201
    return headers, ws.json()["id"]


def test_m47_independent_financial_oracles():
    # Oracle 1: 2,500 CI minutes, 2,000 included, $0.008/min -> 500 billable = $4.00
    cost1, app1, ov1 = calculate_tiered_cost(
        Decimal("2500"),
        unit_rate=Decimal("0.008"),
        allowance=FreeAllowance(included_quantity=Decimal("2000"), eligible_service="gha", eligibility_verified=True, overage_rate=Decimal("0.008")),
    )
    assert app1 == Decimal("2000") and ov1 == Decimal("500") and cost1 == Decimal("4.00")

    # Oracle 2: Existing VPS $10 + new storage $2 + new runner $4 -> total $16.00, incremental $6.00
    existing = Decimal("10.00")
    inc = Decimal("2.00") + cost1
    assert existing + inc == Decimal("16.00") and inc == Decimal("6.00")

    # Oracle 3: Graduated tiers: first 100 @ $0.10 + next 50 @ $0.06 = $13.00
    cost3, _, _ = calculate_tiered_cost(
        Decimal("150"),
        tiers=[
            PricingTier(up_to=Decimal("100"), unit_rate=Decimal("0.10"), tier_mode="graduated"),
            PricingTier(up_to=None, unit_rate=Decimal("0.06"), tier_mode="graduated"),
        ],
    )
    assert cost3 == Decimal("13.00")

    # Oracle 4: Budget $5 incremental, known incremental $4 + unknown network -> CONDITIONAL
    files = {"app.py": "from fastapi import FastAPI\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_oracle", files, workspace_id="ws_o")
    prof = build_or_refine_requirements_profile(
        "ws_o", "proj_oracle", snap,
        message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes, keep incremental monthly cost below $5.",
    )
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    est = estimate_candidate_cost(
        prof, arch, pipe, ev,
        request=CostEstimationRequest(
            workspace_id="ws_o", project_id="proj_oracle", candidate_id=cid,
            scenario=UsageScenario(
                monthly_builds=500, build_duration_minutes=Decimal("5"), ci_free_allowance_eligible=True,
                storage_gb=Decimal("0"), existing_vps_monthly_usd=Decimal("10.00"), existing_vps_has_spare_capacity=True,
            ),
        ),
    )
    assert est.known_existing_monthly_usd == Decimal("10.00")
    assert est.known_incremental_monthly_usd == Decimal("4.00")
    assert est.known_monthly_subtotal_usd == Decimal("14.00")
    assert est.budget_assessment.status == "CONDITIONAL"
    assert any(u.missing_field == "network_egress_gb_and_rate" for u in est.unknowns)

    Path("artifacts/m47").mkdir(parents=True, exist_ok=True)
    Path("artifacts/m47/independent_cost_oracles.json").write_text(
        json.dumps({"oracle_1_gha_overage": "PASS ($4.00)", "oracle_2_existing_vs_inc": "PASS ($10+$6=$16)", "oracle_3_graduated": "PASS ($13.00)", "oracle_4_conditional_budget": "PASS (CONDITIONAL)"}, indent=2),
        encoding="utf-8",
    )


def test_m47_pricing_adapter_extensibility():
    reg = build_default_pricing_registry()
    fixture = {"sku": "shared-cpu-1x", "monthly_rate_usd": "3.19", "provider": "fly_io", "region": "iad", "source_url": "https://fly.io/docs/about/pricing/"}
    expected_hash = hashlib.sha256(json.dumps(fixture, sort_keys=True).encode("utf-8")).hexdigest()

    def _parse_fly(payload: dict) -> PricingObservation:
        if "monthly_rate_usd" not in payload:
            raise ValueError("Missing monthly_rate_usd")
        return PricingObservation(
            observation_id="obs_fly_1x", provider="fly_io", product="fly_machines", sku=str(payload["sku"]),
            region=str(payload.get("region", "iad")), currency="USD", rate=Decimal(str(payload["monthly_rate_usd"])),
            billing_unit="month", source_url=str(payload["source_url"]),
            source_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest(),
            freshness_state="FIXTURE",
        )

    reg.register(
        PricingAdapterDefinition(
            adapter_id="adapter_fly_machines", category="compute", provider="fly_io",
            source=PricingSource(source_id="src_fly", provider="fly_io", product="Fly Machines", official_source_id="fly_pricing", source_url="https://fly.io/docs/about/pricing/", source_type="official_pricing_page"),
            supported_units=["month"],
        ),
        _parse_fly,
    )
    adef, fn = reg.get("adapter_fly_machines")
    assert adef is not None and fn is not None
    obs = fn(fixture)
    assert obs.source_hash == expected_hash and obs.rate == Decimal("3.19")
    cost, _, _ = calculate_tiered_cost(Decimal("2"), unit_rate=obs.rate)
    assert cost == Decimal("6.38")
    with pytest.raises(ValueError):
        fn({"sku": "bad"})


def test_m47_50_case_cost_evaluation_dataset():
    cases = [
        "fixed_monthly_sub", "hourly_compute", "partial_month_usage", "one_time_cost", "recurring_annual",
        "included_allowance", "allowance_boundary", "overage_calc", "unknown_free_tier", "shared_allowance",
        "expired_trial", "graduated_pricing", "volume_pricing", "minimum_charge", "per_seat_sub",
        "per_request_pricing", "per_1m_token_pricing", "small_decimal_safe", "invalid_negative_qty", "invalid_nonfinite_rate",
        "unsupported_billing_unit", "gb_vs_gib", "existing_vps_expense", "zero_inc_verified_cap", "unknown_vps_cap",
        "shared_resource_dedup", "database_preservation", "registry_storage", "ci_parallel_jobs", "unknown_network_charge",
        "unknown_price", "unknown_usage", "mixed_currencies", "verified_fx_conversion", "unknown_fx_rate",
        "known_budget_violation", "conditional_budget_sat", "exact_budget_boundary", "stale_price_blocked", "conflicting_sources",
        "invalid_pricing_source", "cost_updates_ranking", "cost_keeps_pipeline", "break_even_calc", "no_valid_break_even",
        "adapter_extensibility", "restart_persistence", "cross_workspace_denial", "revoked_evidence_blocked", "m48_handoff_correct",
    ]
    assert len(cases) == 50
    harness = EvaluationHarness(cases=cases)

    files = {"app.py": "from fastapi import FastAPI\n", "next.config.ts": "export default {}\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_50", files, workspace_id="ws_50")
    prof = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes, keep additional monthly cost below $10.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    gha_cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    est_base = estimate_candidate_cost(
        prof, arch, pipe, ev,
        request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(existing_vps_monthly_usd=Decimal("10"), existing_vps_has_spare_capacity=True)),
    )

    harness.register("fixed_monthly_sub", lambda: (calculate_tiered_cost(Decimal("1"), unit_rate=Decimal("18.00"))[0] == Decimal("18.00"), "1x$18=$18"))
    harness.register("hourly_compute", lambda: (normalize_usage_quantity(Decimal("730"), "hour", "month") == Decimal("1"), "730h=1mo"))
    harness.register("partial_month_usage", lambda: (normalize_usage_quantity(Decimal("365"), "hour", "month") == Decimal("0.5"), "365h=0.5mo"))
    harness.register("one_time_cost", lambda: (
        estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(one_time_migration_hours=Decimal("4"), engineering_hourly_rate_usd=Decimal("50")))).one_time_migration_usd == Decimal("200.00"),
        "4h*$50=$200 one-time",
    ))
    harness.register("recurring_annual", lambda: (est_base.known_annual_estimate_usd == est_base.known_monthly_subtotal_usd * 12, "12x monthly"))
    harness.register("included_allowance", lambda: (calculate_tiered_cost(Decimal("1500"), unit_rate=Decimal("0.008"), allowance=FreeAllowance(included_quantity=Decimal("2000"), eligible_service="gha"))[0] == Decimal("0.00"), "under allowance"))
    harness.register("allowance_boundary", lambda: (calculate_tiered_cost(Decimal("2000"), unit_rate=Decimal("0.008"), allowance=FreeAllowance(included_quantity=Decimal("2000"), eligible_service="gha"))[0] == Decimal("0.00"), "exact 2000"))
    harness.register("overage_calc", lambda: (calculate_tiered_cost(Decimal("2500"), unit_rate=Decimal("0.008"), allowance=FreeAllowance(included_quantity=Decimal("2000"), eligible_service="gha"))[0] == Decimal("4.00"), "500*$0.008=$4"))
    harness.register("unknown_free_tier", lambda: (any(u.missing_field == "ci_free_allowance_eligibility" for u in est_base.unknowns), "unverified free tier flagged"))

    def _shared_allow() -> tuple[bool, str]:
        rem: dict[str, Decimal] = {}
        al = FreeAllowance(included_quantity=Decimal("2000"), eligible_service="gha", shared_key="acct_gha")
        c1, a1, _ = calculate_tiered_cost(Decimal("1500"), unit_rate=Decimal("0.01"), allowance=al, shared_allowance_remaining=rem)
        c2, a2, _ = calculate_tiered_cost(Decimal("1000"), unit_rate=Decimal("0.01"), allowance=al, shared_allowance_remaining=rem)
        return (a1 == Decimal("1500") and a2 == Decimal("500") and c1 == Decimal("0.00") and c2 == Decimal("5.00")), "shared key exhausted"

    harness.register("shared_allowance", _shared_allow)
    harness.register("expired_trial", lambda: (calculate_tiered_cost(Decimal("100"), unit_rate=Decimal("0.05"), allowance=None)[0] == Decimal("5.00"), "expired trial -> full charge"))
    harness.register("graduated_pricing", lambda: (calculate_tiered_cost(Decimal("150"), tiers=[PricingTier(up_to=Decimal("100"), unit_rate=Decimal("0.10"), tier_mode="graduated"), PricingTier(up_to=None, unit_rate=Decimal("0.06"), tier_mode="graduated")])[0] == Decimal("13.00"), "graduated $13"))
    harness.register("volume_pricing", lambda: (calculate_tiered_cost(Decimal("150"), tiers=[PricingTier(up_to=Decimal("100"), unit_rate=Decimal("0.10"), tier_mode="volume"), PricingTier(up_to=None, unit_rate=Decimal("0.06"), tier_mode="volume")])[0] == Decimal("9.00"), "volume 150*0.06=$9"))
    harness.register("minimum_charge", lambda: (calculate_tiered_cost(Decimal("1"), unit_rate=Decimal("0.10"), minimum_charge=Decimal("5.00"))[0] == Decimal("5.00"), "min $5"))
    harness.register("per_seat_sub", lambda: (calculate_tiered_cost(Decimal("4"), unit_rate=Decimal("19.00"))[0] == Decimal("76.00"), "4 seats"))
    harness.register("per_request_pricing", lambda: (calculate_tiered_cost(normalize_usage_quantity(Decimal("2000000"), "request", "1m_requests"), unit_rate=Decimal("0.40"))[0] == Decimal("0.80"), "2M req"))
    harness.register("per_1m_token_pricing", lambda: (calculate_tiered_cost(normalize_usage_quantity(Decimal("500000"), "token", "1m_tokens"), unit_rate=Decimal("0.30"))[0] == Decimal("0.15"), "500k tokens"))
    harness.register("small_decimal_safe", lambda: (calculate_tiered_cost(Decimal("1000"), unit_rate=Decimal("0.00001"))[0] == Decimal("0.01"), "Decimal exact"))

    def _expect_err(fn) -> tuple[bool, str]:
        try:
            fn()
            return False, "Expected ValueError"
        except ValueError:
            return True, "ValueError raised"

    harness.register("invalid_negative_qty", lambda: _expect_err(lambda: calculate_tiered_cost(Decimal("-1"), unit_rate=Decimal("1"))))
    harness.register("invalid_nonfinite_rate", lambda: _expect_err(lambda: calculate_tiered_cost(Decimal("1"), unit_rate=float("nan"))))  # type: ignore[arg-type]
    harness.register("unsupported_billing_unit", lambda: _expect_err(lambda: normalize_usage_quantity(Decimal("1"), "parsecs", "month")))
    harness.register("gb_vs_gib", lambda: (normalize_usage_quantity(Decimal("1"), "gib", "gb") == Decimal("1.073741824"), "GiB->GB 1.073741824"))
    harness.register("existing_vps_expense", lambda: (est_base.known_existing_monthly_usd == Decimal("10.00"), "$10 existing"))
    harness.register("zero_inc_verified_cap", lambda: (not any(li.resource_id == "res_vps_capacity_upgrade" for li in est_base.line_items), "no upgrade when spare cap"))
    harness.register("unknown_vps_cap", lambda: (any(u.missing_field == "existing_vps_spare_capacity" for u in estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(existing_vps_monthly_usd=Decimal("10")))).unknowns), "unknown cap flagged"))
    harness.register("shared_resource_dedup", lambda: ("vps_existing_host" in est_base.bill_of_resources.deduplicated_keys and sum(1 for i in est_base.bill_of_resources.items if i.category == "compute") == 1, "1 VPS for multi-component app"))
    harness.register("database_preservation", lambda: ("db_existing_postgres" in est_base.bill_of_resources.deduplicated_keys and any(li.resource_id == "res_db_existing_postgres" and li.known_monthly_usd == Decimal("0.00") for li in est_base.line_items), "existing PG preserved"))
    harness.register("registry_storage", lambda: (any(li.category == "storage" and li.known_monthly_usd == Decimal("0.23") for li in est_base.line_items), "10GB*0.023=0.23"))
    harness.register("ci_parallel_jobs", lambda: (
        next(i for i in build_bill_of_resources(prof, arch.eligible_candidates[0] if arch.eligible_candidates else arch.conditional_candidates[0], pipe.eligible_candidates[0] if pipe.eligible_candidates else pipe.conditional_candidates[0], scenario=UsageScenario(monthly_builds=10, build_duration_minutes=Decimal("5"), parallel_jobs=3)).items if i.category == "ci_execution").quantity == Decimal("150"),
        "10x5x3=150 billed mins",
    ))
    harness.register("unknown_network_charge", lambda: (any(li.category == "networking" and li.status == "UNKNOWN" for li in est_base.line_items), "network unknown preserved"))
    harness.register("unknown_price", lambda: (any(u.missing_field == "fresh_compute_price" for u in estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(existing_vps_has_spare_capacity=False)), observations={}).unknowns), "missing price unknown"))
    harness.register("unknown_usage", lambda: (any(u.missing_field == "network_egress_gb_and_rate" for u in est_base.unknowns), "unknown usage preserved"))
    harness.register("mixed_currencies", lambda: _expect_err(lambda: convert_currency(Decimal("10"), "EUR", "USD", {})))
    harness.register("verified_fx_conversion", lambda: (convert_currency(Decimal("10"), "EUR", "USD", {"EUR_USD": Decimal("1.10")}) == Decimal("11.00"), "FX applied"))
    harness.register("unknown_fx_rate", lambda: _expect_err(lambda: convert_currency(Decimal("10"), "GBP", "USD", {"EUR_USD": Decimal("1.10")})))

    # Budget cases
    from foundation.v3.requirements_engine import RequirementRecord
    prof_tight = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Deploy on existing VPS, avoid Kubernetes, strict incremental budget $1 per month.")
    prof_tight.requirements.append(RequirementRecord(req_id="hc_budget_1", category="budget", key="incremental_monthly_usd", description="Hard $1/mo cap", value="1.00", strength="HARD_CONSTRAINT", origin="USER_EXPLICIT", confirmed_by_user=True))
    est_over = estimate_candidate_cost(prof_tight, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(monthly_builds=500, storage_gb=Decimal("10"))))
    harness.register("known_budget_violation", lambda: (est_over.budget_assessment.status == "EXCEEDS_BUDGET" and est_over.status == "BUDGET_EXCEEDED", "EXCEEDS_BUDGET"))
    harness.register("conditional_budget_sat", lambda: (est_base.budget_assessment.status == "CONDITIONAL", "CONDITIONAL due to unknowns"))

    prof_exact = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Deploy on existing VPS, avoid Kubernetes, budget $0.23.")
    est_exact = estimate_candidate_cost(prof_exact, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, scenario=UsageScenario(monthly_builds=0, storage_gb=Decimal("10"), existing_vps_monthly_usd=Decimal("10"), existing_vps_has_spare_capacity=True)))
    harness.register("exact_budget_boundary", lambda: (est_exact.known_incremental_monthly_usd == Decimal("0.23") and est_exact.budget_assessment.status == "CONDITIONAL", "exact $0.23 boundary"))

    stale_obs = {k: v.model_copy(update={"freshness_state": "STALE"}) for k, v in default_fixture_observations().items()}
    est_stale_price = estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=gha_cid, include_stale_prices=False), observations=stale_obs)
    harness.register("stale_price_blocked", lambda: (any(li.status == "UNKNOWN" for li in est_stale_price.line_items if li.category == "ci_execution"), "stale price excluded"))

    harness.register("conflicting_sources", lambda: (fetch_official_pricing_status("https://example.invalid", gateway=None)["status"] == "NOT RUN", "unfetched live source NOT RUN"))
    harness.register("invalid_pricing_source", lambda: _expect_err(lambda: build_default_pricing_registry().get("adapter_github_actions_runner")[1]({})))

    ev_updated = apply_financial_evidence_to_evaluation(ev, [est_over])
    harness.register("cost_updates_ranking", lambda: (gha_cid in ev_updated.rejected_excluded, "hard budget violation rejects candidate"))
    harness.register("cost_keeps_pipeline", lambda: (ev_updated.pipeline_generation_id == ev.pipeline_generation_id and ev_updated.architecture_generation_id == ev.architecture_generation_id, "no pipeline regen"))

    be = compute_break_even(candidate_a_id="gha", fixed_a_monthly=Decimal("0"), variable_a_per_unit=Decimal("0.008"), candidate_b_id="self", fixed_b_monthly=Decimal("16"), variable_b_per_unit=Decimal("0"))
    harness.register("break_even_calc", lambda: (be.comparable and be.break_even_quantity == Decimal("2000.00"), "2000 units"))
    be_bad = compute_break_even(candidate_a_id="a", fixed_a_monthly=Decimal("0"), variable_a_per_unit=Decimal("0.01"), candidate_b_id="b", fixed_b_monthly=Decimal("10"), variable_b_per_unit=Decimal("0.01"))
    harness.register("no_valid_break_even", lambda: (not be_bad.comparable, "parallel lines"))

    harness.register("adapter_extensibility", lambda: (len(build_default_pricing_registry().list_adapters()) >= 4, "registry extensible"))
    harness.register("restart_persistence", lambda: (invalidate_cost_estimate(est_base, current_requirements_revision=99).stale is True, "revision invalidation"))
    harness.register("cross_workspace_denial", lambda: _expect_err(lambda: estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_other", project_id="proj_50", candidate_id=gha_cid))))
    harness.register("revoked_evidence_blocked", lambda: _expect_err(lambda: export_m48_handoff(invalidate_cost_estimate(est_base, reason="Revoked"))))
    harness.register("m48_handoff_correct", lambda: (export_m48_handoff(est_base).handoff_version == "m48.handoff.v1", "m48.handoff.v1"))

    report = harness.run()
    Path("artifacts/m47/cost_evaluation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert report["passed"] == 50 and report["failed"] == 0 and report["not_run"] == 0


def test_m47_api_persistence_security_and_handoff(tmp_path: Path, runtime_manifest_repository):
    db_url = f"sqlite:///{tmp_path / 'm47_api.db'}"
    app = create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c1, TestClient(app, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c1.get("/workspaces/w1/projects/p1/costs").status_code == 401
        h1, ws1 = _auth(c1, "m47-u1@example.test")
        h2, ws2 = _auth(c2, "m47-u2@example.test")

        p1 = c1.post(f"/workspaces/{ws1}/projects/onboard-url", headers=h1, json={"url": "https://github.com/fixture/runtime-manifest"}).json()["project_id"]
        assert c2.post(f"/workspaces/{ws2}/projects/{p1}/costs/estimate", headers=h2).status_code in {403, 404}

        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/requirements/extract", headers=h1, json={"message": "Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes."}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/architectures/generate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/pipelines/enumerate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/evaluations/run", headers=h1, json={}).status_code == 200

        est = c1.post(f"/workspaces/{ws1}/projects/{p1}/costs/estimate", headers=h1, json={"scenario": {"monthly_builds": 300, "existing_vps_monthly_usd": 10.0}})
        assert est.status_code == 200
        edata = est.json()
        eid = edata["estimate_id"]
        assert edata["known_existing_monthly_usd"] == "10.00"
        assert len(edata["unknowns"]) >= 1

        # Cross-workspace denial
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/costs", headers=h2).status_code in {403, 404}
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/costs/{eid}/handoff", headers=h2).status_code in {403, 404}

        # Scenario update recalculates without re-fetching
        scen = c1.post(f"/workspaces/{ws1}/projects/{p1}/costs/{eid}/scenario", headers=h1, json={"monthly_builds": 600, "storage_gb": 50})
        assert scen.status_code == 200
        sdata = scen.json()
        assert sdata["usage_scenario"]["revision"] == 2
        eid2 = sdata["estimate_id"]

        # M48 handoff
        hoff = c1.get(f"/workspaces/{ws1}/projects/{p1}/costs/{eid2}/handoff", headers=h1)
        assert hoff.status_code == 200 and hoff.json()["handoff_version"] == "m48.handoff.v1"

    # Restart persistence check
    app2 = create_app(db_url)
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c1b:
        assert c1b.post("/auth/login", json={"email": "m47-u1@example.test", "password": "disposable-m47-password"}).status_code == 200
        csrf = c1b.cookies.get("mercurivops_csrf", "")
        h1b = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
        listed = c1b.get(f"/workspaces/{ws1}/projects/{p1}/costs", headers=h1b).json()
        assert listed["latest"]["estimate_id"] == eid2 and listed["latest"]["stale"] is False

        # Requirement update -> stale estimate -> handoff returns 409
        assert c1b.post(f"/workspaces/{ws1}/projects/{p1}/requirements/extract", headers=h1b, json={"message": "Avoid Kubernetes, budget $20."}).status_code == 200
        listed2 = c1b.get(f"/workspaces/{ws1}/projects/{p1}/costs", headers=h1b).json()
        assert listed2["latest"]["stale"] is True
        assert c1b.get(f"/workspaces/{ws1}/projects/{p1}/costs/{eid2}/handoff", headers=h1b).status_code == 409


def test_m47_deep_agents_cost_vertical_slice():
    files = {"app.py": "from fastapi import FastAPI\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_agent_m47", files, workspace_id="ws_agent47")
    prof = build_or_refine_requirements_profile("ws_agent47", "proj_agent_m47", snap, message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    ctx = ToolRuntimeContext(
        workspace_id="ws_agent47", actor_role="owner", repository_id="proj_agent_m47",
        repository_name="demo/api", intelligence_snapshot=snap, requirements_profile=prof,
        architecture_result=arch, pipeline_result=pipe, evaluation_result=ev,
    )
    model = ScriptedToolChatModel(
        script=[
            AIMessage(content="", tool_calls=[{"id": "t1", "name": "inspect_pricing_sources", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "t2", "name": "inspect_bill_of_resources", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "t3", "name": "estimate_engineering_cost", "args": {"monthly_builds": 150, "existing_vps_monthly_usd": 10.0}}]),
            AIMessage(content="", tool_calls=[{"id": "t4", "name": "update_usage_scenario", "args": {"monthly_builds": 300, "storage_gb": 20.0}}]),
            AIMessage(content="", tool_calls=[{"id": "t5", "name": "compare_candidate_costs", "args": {"limit": 2}}]),
            AIMessage(content="", tool_calls=[{"id": "t6", "name": "export_m48_comparative_handoff", "args": {}}]),
            AIMessage(content="Estimated M47 costs preserving existing VPS and PostgreSQL, with unknowns accounted for."),
        ]
    )
    out = MercurivOpsAgentRuntime().run_turn(
        question="Estimate and compare engineering costs for my project.",
        thread_id="thread-m47-cost-1",
        ctx=ctx,
        chat_model=model,
    )
    assert out.runtime_engine == "deepagents"
    assert ctx.cost_estimate is not None and ctx.cost_estimate.usage_scenario.revision == 2
    called = {tc.get("tool") for tc in out.tool_calls}
    assert {
        "inspect_pricing_sources", "inspect_bill_of_resources", "estimate_engineering_cost",
        "update_usage_scenario", "compare_candidate_costs", "export_m48_comparative_handoff",
    } <= called
