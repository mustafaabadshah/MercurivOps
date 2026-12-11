"""M48 Unified Comparative Architecture Explorer & Canonical Engineering Decision Records.

Integrates M42 requirements, M43 architectures, M44 pipelines, M45 compatibility/ranking,
M46 artifact bundles, and M47 cost estimates without duplicating business logic or granting
execution/deployment authorization.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation.v3.architecture_engine import ArchitectureCandidate, ArchitectureGenerationResult
from foundation.v3.artifact_compiler import ArtifactBundle, validate_safe_artifact_path
from foundation.v3.compatibility_engine import CompatibilityEvaluationResult, rerank_evaluation
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import PipelineCandidate, PipelineGenerationResult
from foundation.v3.pricing_intelligence import (
    CostEstimationRequest,
    CostEstimationResult,
    UsageScenario,
    apply_financial_evidence_to_evaluation,
    estimate_candidate_cost,
)
from foundation.v3.requirements_engine import EngineeringRequirementsProfile

COMPARISON_POLICY_VERSION = "m48.compare.v1"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# Canonical M48 Contracts
# ---------------------------------------------------------------------------


class AlternativeIdentity(BaseModel):
    candidate_id: str
    architecture_candidate_id: str
    architecture_fingerprint: str
    pipeline_candidate_id: str
    pipeline_fingerprint: str
    requirements_revision: int
    source_revision: str
    evaluation_id: str


class ComparisonDimension(BaseModel):
    dimension: str
    value: str
    status: Literal["AVAILABLE", "NOT_GENERATED", "UNAVAILABLE", "STALE", "BLOCKED", "UNSUPPORTED"] = "AVAILABLE"
    evidence_refs: list[str] = Field(default_factory=list)


class ComparisonEvidence(BaseModel):
    evidence_id: str
    kind: Literal["inventory", "requirement", "official_docs", "evaluation", "artifact_validation", "pricing_observation", "user_invoice", "unknown"]
    source_label: str
    provenance: Literal["LIVE", "FIXTURE", "USER_CONFIRMED", "COMPUTED", "UNKNOWN"]
    summary: str


class ComparisonDifference(BaseModel):
    dimension: str
    alternative_a_id: str
    alternative_b_id: str
    value_a: str
    value_b: str
    material_impact: str


class ComparisonAlternative(BaseModel):
    identity: AlternativeIdentity
    title: str
    architecture_family: str
    deployment_topology: str
    ci_engine: str
    runner_environment: str
    ranking_group: Literal["ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES", "REJECTED_EXCLUDED", "STALE"]
    technical_compatibility: str
    operational_availability: str
    pareto_status: str
    score_interval: dict[str, float] | None = None
    constraint_trace: list[dict[str, Any]] = Field(default_factory=list)
    preserved_resources: list[str] = Field(default_factory=list)
    topology_components: list[dict[str, Any]] = Field(default_factory=list)
    pipeline_stages: list[dict[str, Any]] = Field(default_factory=list)
    artifact_summary: dict[str, Any] = Field(default_factory=dict)
    cost_summary: dict[str, Any] = Field(default_factory=dict)
    operational_prerequisites: list[str] = Field(default_factory=list)
    dimensions: list[ComparisonDimension] = Field(default_factory=list)
    evidence: list[ComparisonEvidence] = Field(default_factory=list)


class ComparisonCoverage(BaseModel):
    architectures_available: int
    pipelines_available: int
    evaluated_alternatives: int
    included_alternatives: int
    omitted_alternatives: int
    truncated: bool = False
    without_artifacts: int = 0
    without_costs: int = 0
    stale_alternatives: int = 0


class EngineeringComparisonRequest(BaseModel):
    workspace_id: str
    project_id: str
    max_alternatives: int = Field(default=12, ge=1, le=25)
    include_rejected: bool = True
    filter_ci_engine: str | None = None
    filter_preserves_vps: bool | None = None
    preference_profile_name: str | None = None
    scenario: UsageScenario | None = None


class EngineeringComparisonSnapshot(BaseModel):
    comparison_id: str
    comparison_fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    source_revision: str
    architecture_generation_id: str
    pipeline_generation_id: str
    evaluation_id: str
    preference_profile_name: str
    usage_scenario: UsageScenario | None = None
    comparison_policy_version: str = COMPARISON_POLICY_VERSION
    coverage: ComparisonCoverage
    alternatives: list[ComparisonAlternative] = Field(default_factory=list)
    differences: list[ComparisonDifference] = Field(default_factory=list)
    stale: bool = False
    invalidation_reasons: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)


class EngineeringDecisionRecord(BaseModel):
    decision_id: str
    revision: int = 1
    workspace_id: str
    project_id: str
    actor_id: str
    comparison_id: str
    selected_identity: AlternativeIdentity
    selected_title: str
    requirements_revision: int
    evaluation_id: str
    artifact_bundle_id: str | None = None
    cost_estimate_id: str | None = None
    rationale: str = ""
    known_tradeoffs: list[str] = Field(default_factory=list)
    unresolved_prerequisites: list[str] = Field(default_factory=list)
    status: Literal[
        "SELECTED_FOR_REVIEW",
        "SELECTED_CONDITIONAL",
        "SELECTED_FOR_COMPILATION",
        "STALE",
        "BLOCKED",
        "SUPERSEDED",
    ]
    previous_decision_id: str | None = None
    stale: bool = False
    invalidation_reasons: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)


class M49RecommendationVerificationHandoff(BaseModel):
    handoff_version: str = "m49.handoff.v1"
    workspace_id: str
    project_id: str
    source_revision: str
    requirements_revision: int
    architecture_generation_id: str
    pipeline_generation_id: str
    evaluation_id: str
    comparison_id: str
    decision_id: str
    decision_revision: int
    decision_status: str
    selected_identity: AlternativeIdentity
    artifact_bundle_id: str | None = None
    cost_estimate_id: str | None = None
    eligibility: str
    unresolved_prerequisites: list[str] = Field(default_factory=list)
    artifact_validation_status: str
    financial_uncertainty_count: int
    authorization_boundaries: list[str] = Field(
        default_factory=lambda: ["selection_is_not_approval", "export_is_not_deployment"]
    )
    comparison_coverage: ComparisonCoverage
    created_at: str = Field(default_factory=_now_iso)


# ---------------------------------------------------------------------------
# Comparison Snapshot Coordinator & Difference Engine
# ---------------------------------------------------------------------------


def _bind_candidates(
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
) -> tuple[dict[str, ArchitectureCandidate], dict[str, PipelineCandidate]]:
    archs = {c.candidate_id: c for c in (arch_result.eligible_candidates + arch_result.conditional_candidates + arch_result.rejected_candidates)}
    pipes = {p.candidate_id: p for p in (pipe_result.eligible_candidates + pipe_result.conditional_candidates + list(getattr(pipe_result, "rejected_candidates", [])))}
    return archs, pipes


def build_comparison_snapshot(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
    eval_result: CompatibilityEvaluationResult,
    *,
    request: EngineeringComparisonRequest,
    bundles: list[ArtifactBundle] | None = None,
    estimates: list[CostEstimationResult] | None = None,
) -> EngineeringComparisonSnapshot:
    """Build revision-bound, lazy-enriched comparison snapshot from authoritative M42-M47 records."""
    ws_ids = {
        request.workspace_id, profile.workspace_id, snapshot.workspace_id,
        arch_result.workspace_id, pipe_result.workspace_id, eval_result.workspace_id,
    }
    proj_ids = {
        request.project_id, profile.project_id, snapshot.project_id,
        arch_result.project_id, pipe_result.project_id, eval_result.project_id,
    }
    if len(ws_ids) != 1 or len(proj_ids) != 1:
        raise ValueError("Workspace or project identity mismatch across comparison inputs.")

    bundle_map: dict[tuple[str, str], ArtifactBundle] = {}
    for b in bundles or []:
        if b.workspace_id != request.workspace_id or b.project_id != request.project_id:
            raise ValueError(f"Foreign artifact bundle '{b.bundle_id}' rejected.")
        bundle_map[(b.architecture_candidate_id, b.pipeline_candidate_id)] = b

    est_map: dict[tuple[str, str], CostEstimationResult] = {}
    for est in estimates or []:
        if est.workspace_id != request.workspace_id or est.project_id != request.project_id:
            raise ValueError(f"Foreign cost estimate '{est.estimate_id}' rejected.")
        est_map[(est.architecture_candidate_id, est.pipeline_candidate_id)] = est

    archs, pipes = _bind_candidates(arch_result, pipe_result)
    alternatives: list[ComparisonAlternative] = []
    without_art = 0
    without_cost = 0
    stale_count = 0

    for ev in eval_result.evaluations:
        if not request.include_rejected and ev.ranking_group == "REJECTED_EXCLUDED":
            continue
        arch = archs.get(ev.architecture_candidate_id)
        pipe = pipes.get(ev.pipeline_candidate_id or "")
        if arch is None:
            continue
        if pipe is None and ev.ranking_group != "REJECTED_EXCLUDED":
            continue
        if request.filter_ci_engine and pipe is not None and pipe.ci_engine != request.filter_ci_engine:
            continue
        if request.filter_preserves_vps is True and not any("vps" in r.lower() for r in arch.preserved_resources):
            continue

        ident = AlternativeIdentity(
            candidate_id=ev.candidate_id,
            architecture_candidate_id=arch.candidate_id,
            architecture_fingerprint=arch.fingerprint,
            pipeline_candidate_id=pipe.candidate_id if pipe else (ev.pipeline_candidate_id or "none_rejected_arch"),
            pipeline_fingerprint=pipe.fingerprint if pipe else (ev.pipeline_fingerprint or "none"),
            requirements_revision=profile.revision,
            source_revision=snapshot.revision,
            evaluation_id=eval_result.evaluation_id,
        )

        bundle = bundle_map.get((arch.candidate_id, pipe.candidate_id)) if pipe else None
        if bundle is not None:
            art_sum: dict[str, Any] = {
                "status": "STALE" if bundle.stale else bundle.status,
                "bundle_id": bundle.bundle_id,
                "overall_maturity": bundle.overall_maturity,
                "artifact_count": len(bundle.artifacts),
                "preserved_count": sum(1 for a in bundle.artifacts if a.action == "PRESERVE"),
                "modified_count": sum(1 for a in bundle.artifacts if a.action == "MODIFY"),
                "created_count": sum(1 for a in bundle.artifacts if a.action == "CREATE"),
                "placeholder_count": len(bundle.placeholders),
                "paths": [a.target_path for a in bundle.artifacts],
            }
        else:
            without_art += 1
            art_sum = {"status": "NOT_GENERATED", "bundle_id": None, "artifact_count": 0}

        est = est_map.get((arch.candidate_id, pipe.candidate_id)) if pipe else None
        if est is not None:
            cost_sum: dict[str, Any] = {
                "status": "STALE" if est.stale else est.status,
                "estimate_id": est.estimate_id,
                "currency": est.currency,
                "known_existing_monthly_usd": str(est.known_existing_monthly_usd),
                "known_incremental_monthly_usd": str(est.known_incremental_monthly_usd),
                "known_monthly_subtotal_usd": str(est.known_monthly_subtotal_usd),
                "one_time_migration_usd": str(est.one_time_migration_usd),
                "budget_status": est.budget_assessment.status,
                "unknowns_count": len(est.unknowns),
                "unknown_fields": [u.missing_field for u in est.unknowns],
                "price_provenance": list({li.source_freshness for li in est.line_items}),
            }
        else:
            without_cost += 1
            cost_sum = {"status": "NOT_ESTIMATED", "estimate_id": None, "unknowns_count": None}

        is_alt_stale = bool(
            arch_result.stale or pipe_result.stale or eval_result.stale
            or (bundle and bundle.stale) or (est and est.stale)
        )
        if is_alt_stale:
            stale_count += 1

        ev_list: list[ComparisonEvidence] = [
            ComparisonEvidence(
                evidence_id=f"ev_eval_{ev.candidate_id[:12]}",
                kind="evaluation",
                source_label=f"M45 {eval_result.evaluation_id}",
                provenance="COMPUTED",
                summary=f"Compatibility={ev.technical_compatibility}, Availability={ev.operational_availability}, Group={ev.ranking_group}",
            )
        ]
        if est is not None:
            for li in est.line_items:
                prov = "USER_CONFIRMED" if li.source_freshness == "USER_CONFIRMED" else ("FIXTURE" if li.source_freshness == "FIXTURE" else ("LIVE" if li.source_freshness == "FRESH" else "UNKNOWN"))
                ev_list.append(ComparisonEvidence(
                    evidence_id=f"ev_cost_{li.resource_id}",
                    kind="user_invoice" if prov == "USER_CONFIRMED" else ("unknown" if prov == "UNKNOWN" else "pricing_observation"),
                    source_label=li.label,
                    provenance=prov,  # type: ignore[arg-type]
                    summary=f"{li.expenditure_kind}: {li.known_monthly_usd if li.known_monthly_usd is not None else 'UNKNOWN'} ({li.source_freshness})",
                ))

        dims = [
            ComparisonDimension(dimension="runtime_topology", value=arch.deployment_topology),
            ComparisonDimension(dimension="ci_engine", value=pipe.ci_engine if pipe else "none"),
            ComparisonDimension(dimension="compatibility", value=ev.technical_compatibility),
            ComparisonDimension(dimension="availability", value=ev.operational_availability),
            ComparisonDimension(dimension="artifacts", value=art_sum["status"], status="NOT_GENERATED" if bundle is None else ("STALE" if bundle.stale else "AVAILABLE")),
            ComparisonDimension(dimension="cost", value=cost_sum["status"], status="NOT_GENERATED" if est is None else ("STALE" if est.stale else "AVAILABLE")),
        ]

        alternatives.append(ComparisonAlternative(
            identity=ident,
            title=ev.title,
            architecture_family=arch.family,
            deployment_topology=arch.deployment_topology,
            ci_engine=pipe.ci_engine if pipe else "none",
            runner_environment=pipe.runner_environment if pipe else "none",
            ranking_group=ev.ranking_group,
            technical_compatibility=ev.technical_compatibility,
            operational_availability=ev.operational_availability,
            pareto_status=ev.pareto_status,
            score_interval=(
                {"lower": ev.score_interval.lower_score, "upper": ev.score_interval.upper_score}
                if ev.score_interval else None
            ),
            constraint_trace=[t.model_dump(mode="json") for t in ev.constraint_trace],
            preserved_resources=list(dict.fromkeys(arch.preserved_resources + (pipe.preserved_configs if pipe else []))),
            topology_components=[{"id": c.component_id, "role": c.logical_role, "tech": c.technology, "status": c.status} for c in arch.components],
            pipeline_stages=[{"id": s.stage_id, "role": s.logical_role, "tech": s.technology, "env": s.execution_environment} for s in (pipe.stages if pipe else [])],
            artifact_summary=art_sum,
            cost_summary=cost_sum,
            operational_prerequisites=list(dict.fromkeys(list(ev.prerequisites) + ([getattr(p, "description", str(p)) for p in pipe.prerequisites] if pipe else []))),
            dimensions=dims,
            evidence=ev_list,
        ))
        if len(alternatives) >= request.max_alternatives:
            break

    # Deterministic semantic differences between top alternatives
    diffs: list[ComparisonDifference] = []
    if len(alternatives) >= 2:
        a0, a1 = alternatives[0], alternatives[1]
        for dim_name, va, vb, impact in [
            ("ci_engine", a0.ci_engine, a1.ci_engine, "Changes CI runner billing and workflow format."),
            ("deployment_topology", a0.deployment_topology, a1.deployment_topology, "Changes runtime hosting footprint and operational complexity."),
            ("ranking_group", a0.ranking_group, a1.ranking_group, "Reflects hard-constraint eligibility differences."),
        ]:
            if va != vb:
                diffs.append(ComparisonDifference(
                    dimension=dim_name,
                    alternative_a_id=a0.identity.candidate_id,
                    alternative_b_id=a1.identity.candidate_id,
                    value_a=va,
                    value_b=vb,
                    material_impact=impact,
                ))

    total_eval = len(eval_result.evaluations)
    cov = ComparisonCoverage(
        architectures_available=len(archs),
        pipelines_available=len(pipes),
        evaluated_alternatives=total_eval,
        included_alternatives=len(alternatives),
        omitted_alternatives=max(0, total_eval - len(alternatives)),
        truncated=total_eval > len(alternatives),
        without_artifacts=without_art,
        without_costs=without_cost,
        stale_alternatives=stale_count,
    )

    is_stale = bool(arch_result.stale or pipe_result.stale or eval_result.stale)
    fp = _sha256_obj({
        "req": profile.revision,
        "src": snapshot.revision,
        "eval": eval_result.evaluation_id,
        "pref": eval_result.preference_profile.name,
        "alts": [a.identity.candidate_id for a in alternatives],
    })
    return EngineeringComparisonSnapshot(
        comparison_id=f"cmp_{uuid.uuid4().hex[:12]}",
        comparison_fingerprint=fp,
        workspace_id=request.workspace_id,
        project_id=request.project_id,
        requirements_revision=profile.revision,
        source_revision=snapshot.revision,
        architecture_generation_id=arch_result.generation_id,
        pipeline_generation_id=pipe_result.generation_id,
        evaluation_id=eval_result.evaluation_id,
        preference_profile_name=request.preference_profile_name or eval_result.preference_profile.name,
        usage_scenario=request.scenario,
        coverage=cov,
        alternatives=alternatives,
        differences=diffs,
        stale=is_stale,
    )


def recompare_with_preferences(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
    eval_result: CompatibilityEvaluationResult,
    *,
    preference_profile_name: str,
    request: EngineeringComparisonRequest,
    bundles: list[ArtifactBundle] | None = None,
    estimates: list[CostEstimationResult] | None = None,
) -> tuple[CompatibilityEvaluationResult, EngineeringComparisonSnapshot]:
    """Re-rank authoritative evaluation by preference and rebuild comparison without regenerating arch/pipeline."""
    updated_eval = rerank_evaluation(eval_result, preference_profile_name=preference_profile_name)
    snap_cmp = build_comparison_snapshot(
        profile, snapshot, arch_result, pipe_result, updated_eval,
        request=request.model_copy(update={"preference_profile_name": preference_profile_name}),
        bundles=bundles, estimates=estimates,
    )
    return updated_eval, snap_cmp


def recompare_with_scenario(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
    eval_result: CompatibilityEvaluationResult,
    *,
    scenario: UsageScenario,
    request: EngineeringComparisonRequest,
    bundles: list[ArtifactBundle] | None = None,
    max_to_estimate: int = 5,
) -> tuple[list[CostEstimationResult], CompatibilityEvaluationResult, EngineeringComparisonSnapshot]:
    """Recalculate costs for active alternatives under a shared scenario and update authoritative evaluation."""
    active_ids = (eval_result.eligible_ranked + eval_result.conditional_opportunities)[:max_to_estimate]
    estimates: list[CostEstimationResult] = []
    for cid in active_ids:
        estimates.append(estimate_candidate_cost(
            profile, arch_result, pipe_result, eval_result,
            request=CostEstimationRequest(workspace_id=request.workspace_id, project_id=request.project_id, candidate_id=cid, scenario=scenario),
            source_revision=snapshot.revision,
        ))
    updated_eval = apply_financial_evidence_to_evaluation(eval_result, estimates)
    snap_cmp = build_comparison_snapshot(
        profile, snapshot, arch_result, pipe_result, updated_eval,
        request=request.model_copy(update={"scenario": scenario}),
        bundles=bundles, estimates=estimates,
    )
    return estimates, updated_eval, snap_cmp


# ---------------------------------------------------------------------------
# Engineering Decision Selection, Invalidation & Safe Package Export
# ---------------------------------------------------------------------------


def select_engineering_alternative(
    comparison: EngineeringComparisonSnapshot,
    *,
    candidate_id: str,
    actor_id: str,
    rationale: str = "",
    prior_decision: EngineeringDecisionRecord | None = None,
) -> EngineeringDecisionRecord:
    """Persist explicit user selection; enforces eligibility and keeps selection separate from execution approval."""
    if comparison.stale:
        raise ValueError("Cannot select an alternative from a STALE comparison snapshot; refresh first.")
    alt = next((a for a in comparison.alternatives if a.identity.candidate_id == candidate_id), None)
    if alt is None:
        raise ValueError(f"Candidate '{candidate_id}' not found in comparison '{comparison.comparison_id}'.")
    if alt.ranking_group == "REJECTED_EXCLUDED":
        raise ValueError(f"Cannot select REJECTED_EXCLUDED candidate '{candidate_id}'.")
    if alt.ranking_group == "STALE":
        raise ValueError(f"Cannot select STALE candidate '{candidate_id}'.")

    status: Literal["SELECTED_FOR_REVIEW", "SELECTED_CONDITIONAL", "SELECTED_FOR_COMPILATION"] = (
        "SELECTED_CONDITIONAL" if alt.ranking_group == "CONDITIONAL_OPPORTUNITIES" else "SELECTED_FOR_COMPILATION"
    )
    rev = (prior_decision.revision + 1) if prior_decision else 1
    return EngineeringDecisionRecord(
        decision_id=f"dec_{uuid.uuid4().hex[:12]}",
        revision=rev,
        workspace_id=comparison.workspace_id,
        project_id=comparison.project_id,
        actor_id=actor_id,
        comparison_id=comparison.comparison_id,
        selected_identity=alt.identity,
        selected_title=alt.title,
        requirements_revision=comparison.requirements_revision,
        evaluation_id=comparison.evaluation_id,
        artifact_bundle_id=alt.artifact_summary.get("bundle_id"),
        cost_estimate_id=alt.cost_summary.get("estimate_id"),
        rationale=rationale or f"Selected {alt.title} ({alt.ranking_group}).",
        known_tradeoffs=[f"ci={alt.ci_engine}", f"topology={alt.deployment_topology}", f"cost_status={alt.cost_summary.get('status')}"],
        unresolved_prerequisites=list(alt.operational_prerequisites),
        status=status,
        previous_decision_id=prior_decision.decision_id if prior_decision else None,
    )


def invalidate_comparison_snapshot(
    comparison: EngineeringComparisonSnapshot,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    reason: str = "Upstream requirements or evidence changed.",
) -> EngineeringComparisonSnapshot:
    reasons = list(comparison.invalidation_reasons)
    stale = comparison.stale
    if current_requirements_revision is not None and current_requirements_revision != comparison.requirements_revision:
        stale = True
        reasons.append(f"Requirements revision changed ({comparison.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and current_source_revision != comparison.source_revision:
        stale = True
        reasons.append(f"Source snapshot changed ({comparison.source_revision} -> {current_source_revision}).")
    if not stale:
        stale = True
        reasons.append(reason)
    return comparison.model_copy(update={"stale": True, "invalidation_reasons": reasons})


def invalidate_engineering_decision(
    decision: EngineeringDecisionRecord,
    *,
    current_requirements_revision: int | None = None,
    hard_budget_violated: bool = False,
    reason: str = "Upstream engineering inputs changed.",
) -> EngineeringDecisionRecord:
    reasons = list(decision.invalidation_reasons)
    if hard_budget_violated:
        reasons.append("Hard budget constraint violated by updated cost evidence.")
        return decision.model_copy(update={"stale": True, "status": "BLOCKED", "invalidation_reasons": reasons})
    if current_requirements_revision is not None and current_requirements_revision != decision.requirements_revision:
        reasons.append(f"Requirements revision changed ({decision.requirements_revision} -> {current_requirements_revision}).")
    else:
        reasons.append(reason)
    return decision.model_copy(update={"stale": True, "status": "STALE", "invalidation_reasons": reasons})


def export_engineering_package_zip(
    decision: EngineeringDecisionRecord,
    comparison: EngineeringComparisonSnapshot,
    *,
    bundle: ArtifactBundle | None = None,
    estimate: CostEstimationResult | None = None,
) -> bytes:
    """Export safe, deterministic reviewable engineering package ZIP with SHA-256 manifest."""
    if decision.stale or decision.status in {"STALE", "BLOCKED"}:
        raise ValueError(f"Cannot export engineering package for decision with status={decision.status}.")
    if bundle is not None:
        if bundle.workspace_id != decision.workspace_id or bundle.project_id != decision.project_id:
            raise ValueError("Artifact bundle workspace/project mismatch.")
        if (bundle.architecture_candidate_id, bundle.pipeline_candidate_id) != (
            decision.selected_identity.architecture_candidate_id,
            decision.selected_identity.pipeline_candidate_id,
        ):
            raise ValueError("Artifact bundle does not belong to selected alternative.")

    alt = next((a for a in comparison.alternatives if a.identity.candidate_id == decision.selected_identity.candidate_id), None)
    files_to_write: dict[str, bytes] = {
        "decision-record.json": decision.model_dump_json(indent=2).encode("utf-8"),
        "comparison-summary.json": json.dumps(
            {
                "comparison_id": comparison.comparison_id,
                "selected": alt.model_dump(mode="json") if alt else None,
                "notice": "Reviewable engineering package only; selection and export do not authorize execution or deployment.",
            },
            indent=2,
        ).encode("utf-8"),
    }
    if estimate is not None:
        files_to_write["cost-estimate.json"] = estimate.model_dump_json(indent=2).encode("utf-8")
    if bundle is not None:
        for art in bundle.artifacts:
            safe_p = validate_safe_artifact_path(art.target_path)
            files_to_write[f"artifacts/{safe_p}"] = art.content.encode("utf-8")

    manifest = {
        "package_version": "m48.package.v1",
        "decision_id": decision.decision_id,
        "decision_status": decision.status,
        "artifact_maturity": bundle.overall_maturity if bundle else "NOT_COMPILED",
        "file_hashes": {p: hashlib.sha256(b).hexdigest() for p, b in sorted(files_to_write.items())},
    }
    files_to_write["package-manifest.json"] = json.dumps(manifest, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p, b in sorted(files_to_write.items()):
            zi = zipfile.ZipInfo(filename=p, date_time=(2026, 1, 1, 0, 0, 0))
            zf.writestr(zi, b)
    return buf.getvalue()


def export_m49_handoff(
    decision: EngineeringDecisionRecord,
    comparison: EngineeringComparisonSnapshot,
    *,
    bundle: ArtifactBundle | None = None,
    estimate: CostEstimationResult | None = None,
) -> M49RecommendationVerificationHandoff:
    if decision.stale or decision.status in {"STALE", "BLOCKED"}:
        raise ValueError(f"Cannot export M49 handoff from decision with status={decision.status}.")
    return M49RecommendationVerificationHandoff(
        workspace_id=decision.workspace_id,
        project_id=decision.project_id,
        source_revision=comparison.source_revision,
        requirements_revision=decision.requirements_revision,
        architecture_generation_id=comparison.architecture_generation_id,
        pipeline_generation_id=comparison.pipeline_generation_id,
        evaluation_id=decision.evaluation_id,
        comparison_id=comparison.comparison_id,
        decision_id=decision.decision_id,
        decision_revision=decision.revision,
        decision_status=decision.status,
        selected_identity=decision.selected_identity,
        artifact_bundle_id=bundle.bundle_id if bundle else decision.artifact_bundle_id,
        cost_estimate_id=estimate.estimate_id if estimate else decision.cost_estimate_id,
        eligibility=decision.status,
        unresolved_prerequisites=list(decision.unresolved_prerequisites),
        artifact_validation_status=bundle.overall_maturity if bundle else "NOT_COMPILED",
        financial_uncertainty_count=len(estimate.unknowns) if estimate else 0,
        comparison_coverage=comparison.coverage,
    )
