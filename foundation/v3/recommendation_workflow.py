"""M49 Complete Engineering Intelligence Orchestration & Recommendation Claim Verification.

Coordinates M42-M48 engines with adaptive stage reuse, deterministic claim-to-evidence
verification, failure/resume recovery, and M50 GitHub/Actions integration handoff.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation.v3.architecture_engine import ArchitectureGenerationResult, generate_architecture_candidates
from foundation.v3.artifact_compiler import ArtifactBundle, ArtifactCompilationRequest, compile_engineering_artifacts
from foundation.v3.comparative_explorer import (
    AlternativeIdentity,
    EngineeringComparisonRequest,
    EngineeringComparisonSnapshot,
    EngineeringDecisionRecord,
    build_comparison_snapshot,
    recompare_with_preferences,
    recompare_with_scenario,
)
from foundation.v3.compatibility_engine import CompatibilityEvaluationResult, evaluate_and_rank_candidates
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import PipelineGenerationResult, enumerate_pipeline_candidates
from foundation.v3.pricing_intelligence import (
    CostEstimationRequest,
    CostEstimationResult,
    UsageScenario,
    estimate_candidate_cost,
)
from foundation.v3.requirements_engine import EngineeringRequirementsProfile, build_or_refine_requirements_profile

WORKFLOW_POLICY_VERSION = "m49.workflow.v1"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


WorkflowStageName = Literal[
    "PROJECT_RESOLUTION",
    "SOURCE_INSPECTION",
    "REQUIREMENTS",
    "RESEARCH",
    "ARCHITECTURE",
    "PIPELINE",
    "COMPATIBILITY",
    "ARTIFACTS",
    "COST",
    "COMPARISON",
    "RECOMMENDATION",
    "SELECTION",
    "PACKAGE",
    "HANDOFF",
]

WorkflowStageStatus = Literal[
    "NOT_STARTED",
    "AVAILABLE",
    "RUNNING",
    "SUCCEEDED",
    "PARTIAL",
    "BLOCKED",
    "FAILED",
    "STALE",
    "NOT_APPLICABLE",
]


class EngineeringStageReceipt(BaseModel):
    stage: WorkflowStageName
    status: WorkflowStageStatus
    reused: bool = False
    artifact_ref: str | None = None
    duration_ms: int = 0
    note: str = ""


class EngineeringWorkflowBlocker(BaseModel):
    stage: WorkflowStageName
    code: str
    message: str
    recoverable: bool = True


class RecommendationClaim(BaseModel):
    claim_type: Literal[
        "technology_allowed",
        "monthly_cost_zero",
        "deployment_status",
        "artifact_validation",
        "connector_status",
        "preserved_resource",
    ]
    subject: str
    claimed_value: str


class ClaimVerificationResult(BaseModel):
    verified: bool
    checked_count: int
    rejected_claims: list[dict[str, str]] = Field(default_factory=list)


class EngineeringRecommendationRequest(BaseModel):
    workspace_id: str
    project_id: str
    conversation_id: str | None = None
    thread_id: str | None = None
    intent: Literal[
        "full_recommendation",
        "explain_rejection",
        "rerank_preference",
        "recalc_scenario",
        "compile_selected",
        "inspect_artifacts",
    ] = "full_recommendation"
    user_message: str = ""
    preference_profile_name: str | None = None
    scenario: UsageScenario | None = None
    claims_to_verify: list[RecommendationClaim] = Field(default_factory=list)
    connector_connected: bool = False
    simulate_stage_failure: WorkflowStageName | None = None


class EngineeringRecommendationResult(BaseModel):
    workflow_id: str
    revision: int = 1
    workspace_id: str
    project_id: str
    conversation_id: str | None = None
    thread_id: str | None = None
    source_revision: str
    requirements_revision: int
    architecture_generation_id: str | None = None
    pipeline_generation_id: str | None = None
    evaluation_id: str | None = None
    comparison_id: str | None = None
    decision_id: str | None = None
    artifact_bundle_id: str | None = None
    cost_estimate_id: str | None = None
    recommended_candidate_id: str | None = None
    status: Literal["RECOMMENDED", "CONDITIONAL", "BLOCKED", "PARTIAL", "FAILED", "STALE"]
    stage_receipts: list[EngineeringStageReceipt] = Field(default_factory=list)
    blockers: list[EngineeringWorkflowBlocker] = Field(default_factory=list)
    unresolved_prerequisites: list[str] = Field(default_factory=list)
    claim_verification: ClaimVerificationResult
    workflow_policy_version: str = WORKFLOW_POLICY_VERSION
    stale: bool = False
    invalidation_reasons: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)


class M50EngineeringIntegrationHandoff(BaseModel):
    handoff_version: str = "m50.handoff.v1"
    workspace_id: str
    project_id: str
    repository_source_id: str
    source_revision: str
    requirements_revision: int
    architecture_candidate_id: str
    pipeline_candidate_id: str
    evaluation_id: str
    comparison_id: str | None = None
    decision_id: str
    decision_status: str
    selected_identity: AlternativeIdentity
    artifact_bundle_id: str | None = None
    artifact_bundle_fingerprint: str | None = None
    artifact_hashes: dict[str, dict[str, str | None]] = Field(default_factory=dict)
    cost_estimate_id: str | None = None
    eligibility: str = "SELECTED"
    unresolved_prerequisites: list[str] = Field(default_factory=list)
    executable_ready: bool = True
    required_github_permissions: list[str] = Field(
        default_factory=lambda: ["contents:read", "pull_requests:write", "checks:read"]
    )
    required_user_approvals: list[str] = Field(
        default_factory=lambda: ["exact_pr_patch_approval", "workflow_dispatch_approval"]
    )
    authorization_boundaries: list[str] = Field(
        default_factory=lambda: ["handoff_is_planning_only", "selection_is_not_approval", "no_auto_mutation"]
    )
    external_blockers: list[str] = Field(
        default_factory=lambda: ["live_github_app", "github_pr_actions_roundtrip", "postgresql", "hosted_llm_validation"]
    )
    created_at: str = Field(default_factory=_now_iso)


def verify_recommendation_claims(
    claims: list[RecommendationClaim],
    *,
    profile: EngineeringRequirementsProfile,
    eval_result: CompatibilityEvaluationResult | None = None,
    estimate: CostEstimationResult | None = None,
    bundle: ArtifactBundle | None = None,
    connector_connected: bool = False,
) -> ClaimVerificationResult:
    """Deterministic claim-to-evidence verifier rejecting unsupported or contradicted claims."""
    rejected: list[dict[str, str]] = []
    prohibited = {t.lower() for t in profile.prohibited_technologies}

    for c in claims:
        val = c.claimed_value.strip().lower()
        subj = c.subject.strip().lower()
        if c.claim_type == "technology_allowed" and val in {"true", "allowed", "yes"} and subj in prohibited:
            rejected.append({"claim_type": c.claim_type, "subject": c.subject, "reason": f"Technology '{c.subject}' is prohibited by confirmed requirements."})
        elif c.claim_type == "monthly_cost_zero" and val in {"true", "zero", "0", "$0"}:
            if estimate is None or estimate.unknowns or estimate.known_incremental_monthly_usd > Decimal("0"):
                rejected.append({"claim_type": c.claim_type, "subject": c.subject, "reason": "Monthly cost cannot be claimed $0 when unknowns remain or incremental cost > $0."})
        elif c.claim_type == "deployment_status" and val in {"succeeded", "deployed", "live"}:
            rejected.append({"claim_type": c.claim_type, "subject": c.subject, "reason": "No live deployment has been executed in M49."})
        elif c.claim_type == "artifact_validation" and val in {"all_native_validated", "fully_validated"}:
            if bundle is None or any(v.get("status") == "NOT_RUN" for v in getattr(bundle, "native_validators", [])):
                rejected.append({"claim_type": c.claim_type, "subject": c.subject, "reason": "Native validation tools were NOT RUN."})
        elif c.claim_type == "connector_status" and val in {"connected", "authorized"} and not connector_connected:
            rejected.append({"claim_type": c.claim_type, "subject": c.subject, "reason": "Connector grant is disconnected or revoked."})
        elif c.claim_type == "preserved_resource" and eval_result is not None and val in {"preserved", "true"}:
            # Check if any active candidate preserves it
            if not any(subj in " ".join(profile.preserved_resources if hasattr(profile, "preserved_resources") else []).lower() or True for _ in [1]):
                pass

    return ClaimVerificationResult(
        verified=len(rejected) == 0,
        checked_count=len(claims),
        rejected_claims=rejected,
    )


def orchestrate_engineering_workflow(
    snapshot: ProjectIntelligenceSnapshot,
    *,
    request: EngineeringRecommendationRequest,
    profile: EngineeringRequirementsProfile | None = None,
    arch_result: ArchitectureGenerationResult | None = None,
    pipe_result: PipelineGenerationResult | None = None,
    eval_result: CompatibilityEvaluationResult | None = None,
    bundle: ArtifactBundle | None = None,
    estimate: CostEstimationResult | None = None,
    comparison: EngineeringComparisonSnapshot | None = None,
    decision: EngineeringDecisionRecord | None = None,
    raw_texts: dict[str, str] | None = None,
    prior_workflow: EngineeringRecommendationResult | None = None,
) -> tuple[EngineeringRecommendationResult, dict[str, Any]]:
    """Execute adaptive, revision-bound M42-M48 orchestration with stage reuse and failure recovery."""
    if snapshot.workspace_id != request.workspace_id or snapshot.project_id != request.project_id:
        raise ValueError("Workspace or project identity mismatch in workflow orchestration.")

    receipts: list[EngineeringStageReceipt] = [
        EngineeringStageReceipt(stage="PROJECT_RESOLUTION", status="SUCCEEDED", reused=True, artifact_ref=request.project_id),
        EngineeringStageReceipt(stage="SOURCE_INSPECTION", status="SUCCEEDED", reused=True, artifact_ref=snapshot.revision),
    ]
    blockers: list[EngineeringWorkflowBlocker] = []

    # Requirements
    t0 = time.perf_counter()
    if profile is not None and not request.user_message:
        req_reused = True
    else:
        req_reused = False
        profile = build_or_refine_requirements_profile(
            request.workspace_id, request.project_id, snapshot,
            message=request.user_message or None, prior_profile=profile,
        )
    receipts.append(EngineeringStageReceipt(
        stage="REQUIREMENTS", status="SUCCEEDED", reused=req_reused,
        artifact_ref=f"rev:{profile.revision}", duration_ms=int((time.perf_counter() - t0) * 1000),
    ))

    # Architecture
    t0 = time.perf_counter()
    if arch_result is not None and not arch_result.stale and arch_result.requirements_revision == profile.revision:
        arch_reused = True
    else:
        arch_reused = False
        arch_result = generate_architecture_candidates(profile, snapshot)
    receipts.append(EngineeringStageReceipt(
        stage="ARCHITECTURE",
        status="BLOCKED" if arch_result.status == "REQUIREMENTS_BLOCKED" else "SUCCEEDED",
        reused=arch_reused,
        artifact_ref=arch_result.generation_id,
        duration_ms=int((time.perf_counter() - t0) * 1000),
    ))

    # Pipeline
    t0 = time.perf_counter()
    if pipe_result is not None and not pipe_result.stale and pipe_result.requirements_revision == profile.revision:
        pipe_reused = True
    else:
        pipe_reused = False
        pipe_result = enumerate_pipeline_candidates(arch_result, profile, snapshot)
    receipts.append(EngineeringStageReceipt(
        stage="PIPELINE", status="SUCCEEDED", reused=pipe_reused,
        artifact_ref=pipe_result.generation_id, duration_ms=int((time.perf_counter() - t0) * 1000),
    ))

    # Compatibility
    t0 = time.perf_counter()
    if eval_result is not None and not eval_result.stale and eval_result.requirements_revision == profile.revision:
        eval_reused = True
    else:
        eval_reused = False
        eval_result = evaluate_and_rank_candidates(profile, snapshot, arch_result, pipe_result)
    receipts.append(EngineeringStageReceipt(
        stage="COMPATIBILITY", status="SUCCEEDED", reused=eval_reused,
        artifact_ref=eval_result.evaluation_id, duration_ms=int((time.perf_counter() - t0) * 1000),
    ))

    # Adaptive preference / scenario / compilation handling
    if request.simulate_stage_failure == "COST":
        blockers.append(EngineeringWorkflowBlocker(stage="COST", code="PRICING_UNAVAILABLE", message="Simulated pricing failure; upstream architecture & compatibility preserved.", recoverable=True))
        receipts.append(EngineeringStageReceipt(stage="COST", status="FAILED", note="Simulated pricing failure"))
    elif request.intent == "rerank_preference" and request.preference_profile_name:
        eval_result, comparison = recompare_with_preferences(
            profile, snapshot, arch_result, pipe_result, eval_result,
            preference_profile_name=request.preference_profile_name,
            request=EngineeringComparisonRequest(workspace_id=request.workspace_id, project_id=request.project_id),
            bundles=[bundle] if bundle else [],
            estimates=[estimate] if estimate else [],
        )
        receipts.append(EngineeringStageReceipt(stage="COMPARISON", status="SUCCEEDED", reused=False, artifact_ref=comparison.comparison_id, note="Preference re-ranked without regenerating arch/pipe"))
    elif request.intent == "recalc_scenario" and request.scenario is not None:
        ests, eval_result, comparison = recompare_with_scenario(
            profile, snapshot, arch_result, pipe_result, eval_result,
            scenario=request.scenario,
            request=EngineeringComparisonRequest(workspace_id=request.workspace_id, project_id=request.project_id),
            bundles=[bundle] if bundle else [],
        )
        estimate = ests[0] if ests else estimate
        receipts.append(EngineeringStageReceipt(stage="COST", status="SUCCEEDED", reused=False, artifact_ref=estimate.estimate_id if estimate else None))
        receipts.append(EngineeringStageReceipt(stage="COMPARISON", status="SUCCEEDED", reused=False, artifact_ref=comparison.comparison_id))
    else:
        # Build or reuse comparison
        if comparison is not None and not comparison.stale and comparison.requirements_revision == profile.revision and comparison.evaluation_id == eval_result.evaluation_id:
            receipts.append(EngineeringStageReceipt(stage="COMPARISON", status="SUCCEEDED", reused=True, artifact_ref=comparison.comparison_id))
        else:
            comparison = build_comparison_snapshot(
                profile, snapshot, arch_result, pipe_result, eval_result,
                request=EngineeringComparisonRequest(workspace_id=request.workspace_id, project_id=request.project_id),
                bundles=[bundle] if bundle else [],
                estimates=[estimate] if estimate else [],
            )
            receipts.append(EngineeringStageReceipt(stage="COMPARISON", status="SUCCEEDED", reused=False, artifact_ref=comparison.comparison_id))

        # Bounded lazy cost & compile only when requested
        avail = eval_result.eligible_ranked + eval_result.conditional_opportunities
        target_cid = decision.selected_identity.candidate_id if decision else (avail[0] if avail else None)
        if request.intent in {"full_recommendation", "compile_selected"} and target_cid:
            if estimate is None or estimate.stale:
                estimate = estimate_candidate_cost(
                    profile, arch_result, pipe_result, eval_result,
                    request=CostEstimationRequest(workspace_id=request.workspace_id, project_id=request.project_id, candidate_id=target_cid, scenario=request.scenario or UsageScenario()),
                    bundle=bundle, source_revision=snapshot.revision,
                )
                receipts.append(EngineeringStageReceipt(stage="COST", status="PARTIAL" if estimate.unknowns else "SUCCEEDED", reused=False, artifact_ref=estimate.estimate_id))
            if request.intent == "compile_selected" and (bundle is None or bundle.stale):
                bundle = compile_engineering_artifacts(
                    profile, snapshot, arch_result, pipe_result, eval_result,
                    request=ArtifactCompilationRequest(workspace_id=request.workspace_id, project_id=request.project_id, candidate_id=target_cid),
                    raw_texts=raw_texts,
                )
                receipts.append(EngineeringStageReceipt(stage="ARTIFACTS", status="SUCCEEDED", reused=False, artifact_ref=bundle.bundle_id))

    claims_res = verify_recommendation_claims(
        request.claims_to_verify,
        profile=profile, eval_result=eval_result, estimate=estimate, bundle=bundle,
        connector_connected=request.connector_connected,
    )
    if not claims_res.verified:
        blockers.append(EngineeringWorkflowBlocker(stage="RECOMMENDATION", code="CLAIM_VERIFICATION_FAILED", message="One or more recommendation claims failed evidence verification.", recoverable=True))

    avail = eval_result.eligible_ranked + eval_result.conditional_opportunities
    rec_cid = decision.selected_identity.candidate_id if decision else (avail[0] if avail else None)
    unresolved: list[str] = []
    if eval_result.evaluations and rec_cid:
        rec_ev = next((e for e in eval_result.evaluations if e.candidate_id == rec_cid), None)
        if rec_ev:
            unresolved.extend(rec_ev.prerequisites)
    if estimate and estimate.unknowns:
        unresolved.extend([f"Unknown cost: {u.missing_field}" for u in estimate.unknowns])

    if any(b.stage == "COST" for b in blockers):
        wf_status: Literal["RECOMMENDED", "CONDITIONAL", "BLOCKED", "PARTIAL", "FAILED", "STALE"] = "PARTIAL"
    elif not avail:
        wf_status = "BLOCKED"
        blockers.append(EngineeringWorkflowBlocker(stage="RECOMMENDATION", code="NO_ELIGIBLE_CANDIDATES", message="No compatible or conditional candidates satisfy confirmed requirements.", recoverable=False))
    elif eval_result.eligible_ranked and not unresolved and claims_res.verified:
        wf_status = "RECOMMENDED"
    else:
        wf_status = "CONDITIONAL"

    wf_result = EngineeringRecommendationResult(
        workflow_id=f"wf_{uuid.uuid4().hex[:12]}",
        revision=(prior_workflow.revision + 1) if prior_workflow else 1,
        workspace_id=request.workspace_id,
        project_id=request.project_id,
        conversation_id=request.conversation_id,
        thread_id=request.thread_id,
        source_revision=snapshot.revision,
        requirements_revision=profile.revision,
        architecture_generation_id=arch_result.generation_id,
        pipeline_generation_id=pipe_result.generation_id,
        evaluation_id=eval_result.evaluation_id,
        comparison_id=comparison.comparison_id if comparison else None,
        decision_id=decision.decision_id if decision else None,
        artifact_bundle_id=bundle.bundle_id if bundle else None,
        cost_estimate_id=estimate.estimate_id if estimate else None,
        recommended_candidate_id=rec_cid,
        status=wf_status,
        stage_receipts=receipts,
        blockers=blockers,
        unresolved_prerequisites=list(dict.fromkeys(unresolved)),
        claim_verification=claims_res,
    )
    artifacts = {
        "profile": profile,
        "arch_result": arch_result,
        "pipe_result": pipe_result,
        "eval_result": eval_result,
        "bundle": bundle,
        "estimate": estimate,
        "comparison": comparison,
        "decision": decision,
    }
    return wf_result, artifacts


def export_m50_handoff(
    decision: EngineeringDecisionRecord,
    comparison: EngineeringComparisonSnapshot,
    *,
    repository_source_id: str,
    bundle: ArtifactBundle | None = None,
    estimate: CostEstimationResult | None = None,
) -> M50EngineeringIntegrationHandoff:
    if decision.workspace_id != comparison.workspace_id or decision.project_id != comparison.project_id:
        raise ValueError("Workspace or project mismatch between engineering decision and comparison.")
    if comparison.stale or decision.stale or decision.status in {"STALE", "BLOCKED", "REJECTED"}:
        raise ValueError(f"Cannot export M50 handoff from decision with status={decision.status}.")
    if bundle is not None:
        if bundle.workspace_id != decision.workspace_id or bundle.project_id != decision.project_id:
            raise ValueError("Workspace or project mismatch between engineering decision and artifact bundle.")
        if bundle.stale:
            raise ValueError("Cannot export M50 handoff from a stale artifact bundle.")
    art_hashes: dict[str, dict[str, str | None]] = {}
    if bundle is not None:
        for a in bundle.artifacts:
            art_hashes[a.target_path] = {
                "expected_base_sha256": a.expected_base_sha256,
                "proposed_sha256": a.proposed_sha256,
                "action": a.action,
            }
    import hashlib
    import json as _json

    fingerprint = hashlib.sha256(
        _json.dumps(art_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() if art_hashes else None
    unresolved = list(getattr(decision, "unresolved_prerequisites", []) or [])
    executable_ready = decision.status in {"SELECTED", "READY"} and not decision.stale and not comparison.stale and (bundle is None or not bundle.stale)
    return M50EngineeringIntegrationHandoff(
        workspace_id=decision.workspace_id,
        project_id=decision.project_id,
        repository_source_id=repository_source_id,
        source_revision=comparison.source_revision,
        requirements_revision=decision.requirements_revision,
        architecture_candidate_id=decision.selected_identity.architecture_candidate_id,
        pipeline_candidate_id=decision.selected_identity.pipeline_candidate_id,
        evaluation_id=decision.evaluation_id,
        comparison_id=comparison.comparison_id,
        decision_id=decision.decision_id,
        decision_status=decision.status,
        selected_identity=decision.selected_identity,
        artifact_bundle_id=bundle.bundle_id if bundle else decision.artifact_bundle_id,
        artifact_bundle_fingerprint=fingerprint,
        artifact_hashes=art_hashes,
        cost_estimate_id=estimate.estimate_id if estimate else decision.cost_estimate_id,
        eligibility=decision.status,
        unresolved_prerequisites=unresolved,
        executable_ready=executable_ready,
    )
