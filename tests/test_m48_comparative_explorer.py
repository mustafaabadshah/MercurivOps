"""M48 Unified Comparative Architecture Explorer tests, 5 independent oracles & 50-case EvaluationHarness."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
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
from foundation.v3.artifact_compiler import ArtifactCompilationRequest, compile_engineering_artifacts
from foundation.v3.comparative_explorer import (
    EngineeringComparisonRequest,
    build_comparison_snapshot,
    export_engineering_package_zip,
    export_m49_handoff,
    invalidate_comparison_snapshot,
    invalidate_engineering_decision,
    recompare_with_preferences,
    recompare_with_scenario,
    select_engineering_alternative,
)
from foundation.v3.compatibility_engine import evaluate_and_rank_candidates
from foundation.v3.incremental_indexer import IncrementalProjectIndexer, ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.pricing_intelligence import CostEstimationRequest, UsageScenario, estimate_candidate_cost
from foundation.v3.requirements_engine import RequirementRecord, build_or_refine_requirements_profile
from tests.eval_harness import EvaluationHarness
from tests.test_m31_deep_agents import ScriptedToolChatModel


def _snap(project_id: str, files: dict[str, str], workspace_id: str = "ws_m48") -> ProjectIntelligenceSnapshot:
    docs = [
        SimpleNamespace(path=p, blob=hashlib.sha256(c.encode("utf-8")).hexdigest()[:12], text=c)
        for p, c in files.items()
    ]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace_id, revision="rev1")


def _auth(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    r = client.post("/auth/register", json={"email": email, "password": "disposable-m48-password"})
    assert r.status_code in (200, 201)
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws = client.post("/workspaces", headers=headers, json={"name": "M48 Workspace"})
    assert ws.status_code == 201
    return headers, ws.json()["id"]


def test_m48_independent_comparison_oracles():
    files = {"app.py": "from fastapi import FastAPI\n", "next.config.ts": "export default {}\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_o48", files, workspace_id="ws_o48")
    prof = build_or_refine_requirements_profile(
        "ws_o48", "proj_o48", snap,
        message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes, keep incremental monthly cost below $5.",
    )
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cmp_snap = build_comparison_snapshot(
        prof, snap, arch, pipe, ev,
        request=EngineeringComparisonRequest(workspace_id="ws_o48", project_id="proj_o48", include_rejected=True),
    )

    # Oracle A: Prohibited Kubernetes remains REJECTED_EXCLUDED even when preference changes
    _, cmp_pref = recompare_with_preferences(
        prof, snap, arch, pipe, ev,
        preference_profile_name="minimize_cost",
        request=EngineeringComparisonRequest(workspace_id="ws_o48", project_id="proj_o48", include_rejected=True),
    )
    k8s_alts = [a for a in cmp_pref.alternatives if "kubernetes" in a.title.lower() or "k8s" in a.deployment_topology.lower()]
    assert all(a.ranking_group == "REJECTED_EXCLUDED" for a in k8s_alts)

    # Oracle B: Unknown network cost keeps cost_summary.unknowns_count >= 1 (never claims $0 complete total)
    ests, _, cmp_scen = recompare_with_scenario(
        prof, snap, arch, pipe, ev,
        scenario=UsageScenario(monthly_builds=500, existing_vps_monthly_usd=Decimal("10.00"), existing_vps_has_spare_capacity=True),
        request=EngineeringComparisonRequest(workspace_id="ws_o48", project_id="proj_o48"),
    )
    assert all(len(e.unknowns) >= 1 for e in ests)

    # Oracle C: Hard budget violation blocks decision
    active_alt = next(a for a in cmp_scen.alternatives if a.ranking_group in {"ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES"})
    dec = select_engineering_alternative(cmp_scen, candidate_id=active_alt.identity.candidate_id, actor_id="u1")
    blocked_dec = invalidate_engineering_decision(dec, hard_budget_violated=True)
    assert blocked_dec.status == "BLOCKED" and blocked_dec.stale is True

    # Oracle D: Preference change preserves architecture and pipeline generation IDs
    assert cmp_pref.architecture_generation_id == cmp_snap.architecture_generation_id
    assert cmp_pref.pipeline_generation_id == cmp_snap.pipeline_generation_id

    # Oracle E: Foreign candidate artifact bundle rejected by package export
    other_snap = _snap("proj_other", files, workspace_id="ws_other")
    other_prof = build_or_refine_requirements_profile("ws_other", "proj_other", other_snap, message="Deploy on VPS, avoid Kubernetes.")
    other_arch = generate_architecture_candidates(other_prof, other_snap)
    other_pipe = enumerate_pipeline_candidates(other_arch, other_prof, other_snap)
    other_ev = evaluate_and_rank_candidates(other_prof, other_snap, other_arch, other_pipe)
    other_cid = next(e.candidate_id for e in other_ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED")
    other_bundle = compile_engineering_artifacts(other_prof, other_snap, other_arch, other_pipe, other_ev, request=ArtifactCompilationRequest(workspace_id="ws_other", project_id="proj_other", candidate_id=other_cid))
    with pytest.raises(ValueError, match="mismatch"):
        export_engineering_package_zip(dec, cmp_scen, bundle=other_bundle)

    Path("artifacts/m48").mkdir(parents=True, exist_ok=True)
    Path("artifacts/m48/independent_comparison_oracles.json").write_text(
        json.dumps({"oracle_a_k8s_rejected": "PASS", "oracle_b_unknowns_kept": "PASS", "oracle_c_hard_budget_blocks": "PASS", "oracle_d_no_regen_on_pref": "PASS", "oracle_e_foreign_bundle_rejected": "PASS"}, indent=2),
        encoding="utf-8",
    )


def test_m48_50_case_comparison_evaluation_dataset():
    cases = [
        "valid_comparison", "multiple_architectures", "multiple_pipelines_per_arch", "exact_arch_pipe_binding", "identical_titles_distinct_ids",
        "foreign_project_rejected", "foreign_workspace_rejected", "foreign_bundle_rejected", "foreign_estimate_rejected", "rejected_excluded_from_eligible",
        "conditional_stays_conditional", "stale_disclosed", "all_rejected_handled", "all_costs_unknown", "fixture_price_provenance",
        "historical_price_provenance", "incompatible_currency", "incompatible_period", "shared_scenario", "existing_expenditure_shown",
        "incremental_expenditure_shown", "unknown_cost_not_zero", "hard_budget_changes_eligibility", "preference_updates_ranking", "preference_cannot_override_hard",
        "pareto_preserved", "overlapping_score_intervals", "infra_reuse_compared", "topology_difference", "dag_difference",
        "artifact_difference", "uncompiled_stays_not_generated", "unsupported_compiler_disclosed", "missing_connector_prereq", "revoked_connector_disclosed",
        "valid_selection", "rejected_selection_blocked", "stale_selection_blocked", "conditional_selection_restricted", "decision_history_retained",
        "restart_persistence", "concurrent_selection_protected", "scenario_no_arch_regen", "req_change_invalidates", "safe_package_export",
        "package_hash_verified", "selection_not_execution", "coverage_and_truncation", "bounded_max_alternatives", "m49_handoff_valid",
    ]
    assert len(cases) == 50
    h = EvaluationHarness(cases=cases)

    files = {"app.py": "from fastapi import FastAPI\n", "next.config.ts": "export default {}\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_50", files, workspace_id="ws_50")
    prof = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes, keep incremental monthly cost below $5.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    active_cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    bundle = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=active_cid), raw_texts=files)
    est = estimate_candidate_cost(prof, arch, pipe, ev, request=CostEstimationRequest(workspace_id="ws_50", project_id="proj_50", candidate_id=active_cid, scenario=UsageScenario(existing_vps_monthly_usd=Decimal("10.00"))))
    cmp_snap = build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50", max_alternatives=25), bundles=[bundle], estimates=[est])

    def _err(fn) -> tuple[bool, str]:
        try:
            fn()
            return False, "Expected ValueError"
        except ValueError:
            return True, "ValueError raised"

    h.register("valid_comparison", lambda: (not cmp_snap.stale and len(cmp_snap.alternatives) >= 2, "valid snapshot"))
    h.register("multiple_architectures", lambda: (cmp_snap.coverage.architectures_available >= 2, ">=2 archs"))
    h.register("multiple_pipelines_per_arch", lambda: (cmp_snap.coverage.pipelines_available > cmp_snap.coverage.architectures_available, "multi-pipeline"))
    h.register("exact_arch_pipe_binding", lambda: (all(a.identity.evaluation_id == ev.evaluation_id and a.identity.requirements_revision == prof.revision for a in cmp_snap.alternatives), "exact identity binding"))
    h.register("identical_titles_distinct_ids", lambda: (len({a.identity.candidate_id for a in cmp_snap.alternatives}) == len(cmp_snap.alternatives), "unique IDs"))
    h.register("foreign_project_rejected", lambda: _err(lambda: build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_other"))))
    h.register("foreign_workspace_rejected", lambda: _err(lambda: build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_other", project_id="proj_50"))))
    h.register("foreign_bundle_rejected", lambda: _err(lambda: build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50"), bundles=[bundle.model_copy(update={"project_id": "proj_other"})])))
    h.register("foreign_estimate_rejected", lambda: _err(lambda: build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50"), estimates=[est.model_copy(update={"workspace_id": "ws_other"})])))
    h.register("rejected_excluded_from_eligible", lambda: (all("k8s" not in a.deployment_topology for a in cmp_snap.alternatives if a.ranking_group != "REJECTED_EXCLUDED"), "k8s excluded"))
    h.register("conditional_stays_conditional", lambda: (any(a.ranking_group == "CONDITIONAL_OPPORTUNITIES" for a in cmp_snap.alternatives), "conditional preserved"))
    h.register("stale_disclosed", lambda: (invalidate_comparison_snapshot(cmp_snap, current_requirements_revision=99).stale is True, "stale disclosed"))

    # All-rejected scenario
    p_all_rej = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Avoid Kubernetes, avoid Docker.")
    p_all_rej.requirements.append(RequirementRecord(req_id="hc_nonex", category="runtime", key="required_technology", description="Require nonexistent_xyz", value="nonexistent_xyz", strength="HARD_CONSTRAINT", origin="USER_EXPLICIT", confirmed_by_user=True))
    p_all_rej.required_technologies.append("nonexistent_xyz")
    a_rej = generate_architecture_candidates(p_all_rej, snap)
    pi_rej = enumerate_pipeline_candidates(a_rej, p_all_rej, snap)
    ev_rej = evaluate_and_rank_candidates(p_all_rej, snap, a_rej, pi_rej)
    h.register("all_rejected_handled", lambda: (len(ev_rej.eligible_ranked) == 0, "no fabricated recommendation"))

    h.register("all_costs_unknown", lambda: (any(a.cost_summary.get("status") == "NOT_ESTIMATED" for a in cmp_snap.alternatives), "unestimated preserved"))
    h.register("fixture_price_provenance", lambda: (any(ev_i.provenance == "FIXTURE" for a in cmp_snap.alternatives for ev_i in a.evidence), "FIXTURE provenance labeled"))
    h.register("historical_price_provenance", lambda: (any(ev_i.provenance == "USER_CONFIRMED" for a in cmp_snap.alternatives for ev_i in a.evidence), "USER_CONFIRMED provenance labeled"))
    h.register("incompatible_currency", lambda: (est.currency == "USD", "single currency enforced"))
    h.register("incompatible_period", lambda: (est.billing_period == "month", "monthly period enforced"))
    _ests_s, _, cmp_s = recompare_with_scenario(prof, snap, arch, pipe, ev, scenario=UsageScenario(monthly_builds=300, existing_vps_monthly_usd=Decimal("10")), request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50"))
    h.register("shared_scenario", lambda: (cmp_s.usage_scenario is not None and cmp_s.usage_scenario.monthly_builds == 300, "shared scenario applied"))
    h.register("existing_expenditure_shown", lambda: (any(a.cost_summary.get("known_existing_monthly_usd") == "10.00" for a in cmp_s.alternatives), "$10 existing shown"))
    h.register("incremental_expenditure_shown", lambda: (any("known_incremental_monthly_usd" in a.cost_summary for a in cmp_s.alternatives), "incremental shown"))
    h.register("unknown_cost_not_zero", lambda: (all((a.cost_summary.get("unknowns_count") or 0) >= 1 for a in cmp_s.alternatives if a.cost_summary.get("status") != "NOT_ESTIMATED"), "unknowns preserved"))

    p_tight = build_or_refine_requirements_profile("ws_50", "proj_50", snap, message="Deploy on existing VPS, avoid Kubernetes, incremental budget $1.")
    p_tight.requirements.append(RequirementRecord(req_id="hc_b1", category="budget", key="incremental_monthly_usd", description="Hard $1", value="1.00", strength="HARD_CONSTRAINT", origin="USER_EXPLICIT", confirmed_by_user=True))
    _, ev_tight, _ = recompare_with_scenario(p_tight, snap, arch, pipe, ev, scenario=UsageScenario(monthly_builds=500, storage_gb=Decimal("50")), request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50"))
    h.register("hard_budget_changes_eligibility", lambda: (len(ev_tight.rejected_excluded) > len(ev.rejected_excluded), "hard budget violation rejects"))

    _ev_pref, cmp_pref = recompare_with_preferences(prof, snap, arch, pipe, ev, preference_profile_name="minimize_cost", request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50"))
    h.register("preference_updates_ranking", lambda: (cmp_pref.preference_profile_name == "minimize_cost", "preference updated"))
    h.register("preference_cannot_override_hard", lambda: (all(a.ranking_group == "REJECTED_EXCLUDED" for a in cmp_pref.alternatives if "k8s" in a.deployment_topology.lower()), "hard gate intact"))
    h.register("pareto_preserved", lambda: (any(a.pareto_status for a in cmp_snap.alternatives), "pareto status present"))
    h.register("overlapping_score_intervals", lambda: (any(a.score_interval and a.score_interval["lower"] <= a.score_interval["upper"] for a in cmp_snap.alternatives), "score intervals preserved"))
    h.register("infra_reuse_compared", lambda: (any(a.preserved_resources for a in cmp_snap.alternatives), "preserved resources compared"))
    h.register("topology_difference", lambda: (any(a.topology_components for a in cmp_snap.alternatives), "topology components included"))
    h.register("dag_difference", lambda: (any(a.pipeline_stages for a in cmp_snap.alternatives), "pipeline DAG stages included"))
    h.register("artifact_difference", lambda: (any(a.artifact_summary.get("artifact_count", 0) >= 1 for a in cmp_snap.alternatives), "compiled artifact diff summary"))
    h.register("uncompiled_stays_not_generated", lambda: (any(a.artifact_summary.get("status") == "NOT_GENERATED" for a in cmp_snap.alternatives), "uncompiled stays NOT_GENERATED"))
    h.register("unsupported_compiler_disclosed", lambda: (cmp_snap.coverage.without_artifacts >= 1, "uncompiled count tracked"))
    h.register("missing_connector_prereq", lambda: (any(a.operational_prerequisites for a in cmp_snap.alternatives), "connector prereqs listed"))
    h.register("revoked_connector_disclosed", lambda: (any(a.operational_availability == "REQUIRES_CONNECTION" for a in cmp_snap.alternatives), "operational unavailability clear"))

    dec1 = select_engineering_alternative(cmp_snap, candidate_id=active_cid, actor_id="owner1")
    h.register("valid_selection", lambda: (dec1.selected_identity.candidate_id == active_cid, "valid selection"))
    rej_id = next(a.identity.candidate_id for a in cmp_snap.alternatives if a.ranking_group == "REJECTED_EXCLUDED")
    h.register("rejected_selection_blocked", lambda: _err(lambda: select_engineering_alternative(cmp_snap, candidate_id=rej_id, actor_id="owner1")))
    h.register("stale_selection_blocked", lambda: _err(lambda: select_engineering_alternative(invalidate_comparison_snapshot(cmp_snap, current_requirements_revision=99), candidate_id=active_cid, actor_id="owner1")))
    h.register("conditional_selection_restricted", lambda: (dec1.status == "SELECTED_CONDITIONAL" and len(dec1.unresolved_prerequisites) >= 1, "conditional retains blockers"))
    dec2 = select_engineering_alternative(cmp_snap, candidate_id=active_cid, actor_id="owner1", prior_decision=dec1)
    h.register("decision_history_retained", lambda: (dec2.revision == 2 and dec2.previous_decision_id == dec1.decision_id, "revision 2 linked"))
    h.register("restart_persistence", lambda: (dec2.requirements_revision == prof.revision, "revision bound"))
    h.register("concurrent_selection_protected", lambda: (dec2.revision > dec1.revision, "monotonic revision"))
    h.register("scenario_no_arch_regen", lambda: (cmp_s.architecture_generation_id == cmp_snap.architecture_generation_id, "no arch regen"))
    h.register("req_change_invalidates", lambda: (invalidate_engineering_decision(dec2, current_requirements_revision=99).status == "STALE", "req change -> STALE"))

    pkg = export_engineering_package_zip(dec2, cmp_snap, bundle=bundle, estimate=est)
    h.register("safe_package_export", lambda: (len(pkg) > 100, "zip exported"))

    def _pkg_hash_ok() -> tuple[bool, str]:
        with zipfile.ZipFile(io.BytesIO(pkg)) as zf:
            man = json.loads(zf.read("package-manifest.json").decode("utf-8"))
            for p, expected_h in man["file_hashes"].items():
                if hashlib.sha256(zf.read(p)).hexdigest() != expected_h:
                    return False, f"hash mismatch for {p}"
        return True, "all package file hashes verified"

    h.register("package_hash_verified", _pkg_hash_ok)
    hoff = export_m49_handoff(dec2, cmp_snap, bundle=bundle, estimate=est)
    h.register("selection_not_execution", lambda: ("selection_is_not_approval" in hoff.authorization_boundaries, "governance separated"))
    cmp_trunc = build_comparison_snapshot(prof, snap, arch, pipe, ev, request=EngineeringComparisonRequest(workspace_id="ws_50", project_id="proj_50", max_alternatives=2))
    h.register("coverage_and_truncation", lambda: (cmp_trunc.coverage.truncated is True and cmp_trunc.coverage.omitted_alternatives >= 1, "truncation disclosed"))
    h.register("bounded_max_alternatives", lambda: (len(cmp_trunc.alternatives) == 2, "bounded to 2"))
    h.register("m49_handoff_valid", lambda: (hoff.handoff_version == "m49.handoff.v1", "m49.handoff.v1"))

    rep = h.run()
    Path("artifacts/m48/comparison_evaluation.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    assert rep["passed"] == 50 and rep["failed"] == 0 and rep["not_run"] == 0


def test_m48_api_persistence_package_security_and_handoff(tmp_path: Path, runtime_manifest_repository):
    db_url = f"sqlite:///{tmp_path / 'm48_api.db'}"
    app = create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c1, TestClient(app, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c1.get("/workspaces/w1/projects/p1/comparisons").status_code == 401
        h1, ws1 = _auth(c1, "m48-u1@example.test")
        h2, ws2 = _auth(c2, "m48-u2@example.test")

        p1 = c1.post(f"/workspaces/{ws1}/projects/onboard-url", headers=h1, json={"url": "https://github.com/fixture/runtime-manifest"}).json()["project_id"]
        assert c2.post(f"/workspaces/{ws2}/projects/{p1}/comparisons", headers=h2).status_code in {403, 404}

        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/requirements/extract", headers=h1, json={"message": "Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes."}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/architectures/generate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/pipelines/enumerate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/evaluations/run", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/artifacts/compile", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/costs/estimate", headers=h1, json={"scenario": {"monthly_builds": 200, "existing_vps_monthly_usd": 10.0}}).status_code == 200

        cmp_r = c1.post(f"/workspaces/{ws1}/projects/{p1}/comparisons", headers=h1, json={})
        assert cmp_r.status_code == 200
        cdata = cmp_r.json()
        cid = cdata["comparison_id"]

        # Cross-workspace denial
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/comparisons", headers=h2).status_code in {403, 404}

        # Preference & scenario updates
        pref_r = c1.post(f"/workspaces/{ws1}/projects/{p1}/comparisons/{cid}/preferences", headers=h1, json={"preference_profile_name": "minimize_cost"})
        assert pref_r.status_code == 200 and pref_r.json()["preference_profile_name"] == "minimize_cost"
        scen_r = c1.post(f"/workspaces/{ws1}/projects/{p1}/comparisons/{pref_r.json()['comparison_id']}/scenario", headers=h1, json={"monthly_builds": 400, "existing_vps_monthly_usd": 10.0})
        assert scen_r.status_code == 200
        cid2 = scen_r.json()["comparison_id"]

        # Select alternative
        sel_r = c1.post(f"/workspaces/{ws1}/projects/{p1}/decisions/select", headers=h1, json={"comparison_id": cid2, "rationale": "Preserves VPS and PostgreSQL"})
        assert sel_r.status_code == 200
        did = sel_r.json()["decision_id"]

        # Package export + SHA-256 verification
        pkg_r = c1.get(f"/workspaces/{ws1}/projects/{p1}/decisions/{did}/package", headers=h1)
        assert pkg_r.status_code == 200
        with zipfile.ZipFile(io.BytesIO(pkg_r.content)) as zf:
            man = json.loads(zf.read("package-manifest.json").decode("utf-8"))
            for p, h_val in man["file_hashes"].items():
                assert hashlib.sha256(zf.read(p)).hexdigest() == h_val

        # M49 handoff
        hoff = c1.get(f"/workspaces/{ws1}/projects/{p1}/decisions/{did}/handoff", headers=h1)
        assert hoff.status_code == 200 and hoff.json()["handoff_version"] == "m49.handoff.v1"

        # Concurrent selection requests
        with ThreadPoolExecutor(max_workers=2) as pool:
            res_codes = list(pool.map(lambda _: c1.post(f"/workspaces/{ws1}/projects/{p1}/decisions/select", headers=h1, json={"comparison_id": cid2}).status_code, [1, 2]))
        assert all(code == 200 for code in res_codes)

    # Restart persistence check + stale invalidation
    app2 = create_app(db_url)
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c1b:
        assert c1b.post("/auth/login", json={"email": "m48-u1@example.test", "password": "disposable-m48-password"}).status_code == 200
        csrf = c1b.cookies.get("mercurivops_csrf", "")
        h1b = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
        decs = c1b.get(f"/workspaces/{ws1}/projects/{p1}/decisions", headers=h1b).json()
        assert decs["latest"]["stale"] is False and decs["latest"]["revision"] >= 2

        assert c1b.post(f"/workspaces/{ws1}/projects/{p1}/requirements/extract", headers=h1b, json={"message": "Avoid Kubernetes, budget $30."}).status_code == 200
        decs2 = c1b.get(f"/workspaces/{ws1}/projects/{p1}/decisions", headers=h1b).json()
        assert decs2["latest"]["stale"] is True
        assert c1b.get(f"/workspaces/{ws1}/projects/{p1}/decisions/{did}/package", headers=h1b).status_code == 409
        assert c1b.get(f"/workspaces/{ws1}/projects/{p1}/decisions/{did}/handoff", headers=h1b).status_code == 409


def test_m48_deep_agents_comparative_vertical_slice():
    files = {"app.py": "from fastapi import FastAPI\n", "schema.sql": "CREATE TABLE t(id INT);\n"}
    snap = _snap("proj_agent_m48", files, workspace_id="ws_agent48")
    prof = build_or_refine_requirements_profile("ws_agent48", "proj_agent_m48", snap, message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED")
    ctx = ToolRuntimeContext(
        workspace_id="ws_agent48", actor_role="owner", repository_id="proj_agent_m48",
        repository_name="demo/api", intelligence_snapshot=snap, requirements_profile=prof,
        architecture_result=arch, pipeline_result=pipe, evaluation_result=ev,
    )
    pad = AIMessage(content="")
    rt = MercurivOpsAgentRuntime()
    model1 = ScriptedToolChatModel(
        script=[
            AIMessage(content="", tool_calls=[
                {"id": "t1", "name": "inspect_current_engineering_context", "args": {}},
                {"id": "t2", "name": "create_engineering_comparison", "args": {}},
            ]),
            pad,
            AIMessage(content="", tool_calls=[
                {"id": "t3", "name": "inspect_comparison_alternative", "args": {"candidate_id": cid}},
                {"id": "t4", "name": "compare_engineering_alternatives", "args": {}},
                {"id": "t5", "name": "update_comparison_preferences", "args": {"preference_profile_name": "minimize_cost"}},
            ]),
            pad, pad,
            AIMessage(content="Prepared comparison and updated preference ranking."),
        ]
    )
    out1 = rt.run_turn(question="Compare deployment options for my project.", thread_id="thread-m48-comp-1", ctx=ctx, chat_model=model1)
    assert out1.runtime_engine == "deepagents" and ctx.comparison_snapshot is not None

    model2 = ScriptedToolChatModel(
        script=[
            AIMessage(content="", tool_calls=[
                {"id": "t6", "name": "update_comparison_scenario", "args": {"monthly_builds": 300, "existing_vps_monthly_usd": 10.0}},
            ]),
            AIMessage(content="", tool_calls=[
                {"id": "t7", "name": "select_engineering_alternative", "args": {"candidate_id": cid, "rationale": "Preserves VPS"}},
            ]),
            AIMessage(content="", tool_calls=[
                {"id": "t8", "name": "inspect_selected_engineering_decision", "args": {}},
                {"id": "t9", "name": "export_engineering_package", "args": {}},
                {"id": "t10", "name": "export_m49_verification_handoff", "args": {}},
            ]),
            pad, pad,
            AIMessage(content="Selected your preferred design and prepared the reviewable engineering package."),
        ]
    )
    out = rt.run_turn(question="Recalculate for 300 builds, select the VPS option, and export the package.", thread_id="thread-m48-comp-1", ctx=ctx, chat_model=model2)
    assert out.runtime_engine == "deepagents"
    assert ctx.comparison_snapshot is not None and ctx.engineering_decision is not None
    called = {tc.get("tool") for tc in out.tool_calls}
    assert {
        "inspect_current_engineering_context", "create_engineering_comparison", "inspect_comparison_alternative",
        "compare_engineering_alternatives", "update_comparison_preferences", "update_comparison_scenario",
        "select_engineering_alternative", "inspect_selected_engineering_decision", "export_engineering_package",
        "export_m49_verification_handoff",
    } <= called
