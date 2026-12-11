"""M45 Universal Compatibility Intelligence, Multi-Criteria Evaluation & Explainable Ranking."""

from __future__ import annotations

import math
import re
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, field_validator

from foundation.v3.architecture_engine import (
    ArchitectureCandidate,
    ArchitectureGenerationResult,
    _expand_technologies,
)
from foundation.v3.capability_registry import (
    UniversalCapabilityRegistry,
    build_default_capability_registry,
)
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import (
    PipelineArtifact,
    PipelineCandidate,
    PipelineDependency,
    PipelineGenerationResult,
    PipelineStage,
    validate_pipeline_dag,
)
from foundation.v3.requirements_engine import EngineeringRequirementsProfile
from foundation.v3.tech_knowledge import (
    TechnologyKnowledgeStore,
    build_seed_knowledge_store,
)

EVALUATION_SCHEMA_VERSION = "m45.evaluation.v1"
COMPAT_RULE_VERSION = "m45.rules.v1"
SCORING_POLICY_VERSION = "m45.scoring.v1"
M46_HANDOFF_VERSION = "m46.handoff.v1"

DEFAULT_CRITERIA_IDS = (
    "financial_efficiency",
    "security_posture",
    "reliability_recovery",
    "maintainability",
    "infrastructure_reuse",
)

DEFAULT_PREFERENCE_PROFILES: dict[str, dict[str, float]] = {
    "balanced": {
        "financial_efficiency": 0.25,
        "security_posture": 0.20,
        "reliability_recovery": 0.20,
        "maintainability": 0.20,
        "infrastructure_reuse": 0.15,
    },
    "minimize_cost": {
        "financial_efficiency": 0.45,
        "security_posture": 0.15,
        "reliability_recovery": 0.15,
        "maintainability": 0.10,
        "infrastructure_reuse": 0.15,
    },
    "security_first": {
        "financial_efficiency": 0.10,
        "security_posture": 0.45,
        "reliability_recovery": 0.20,
        "maintainability": 0.15,
        "infrastructure_reuse": 0.10,
    },
    "preserve_infrastructure": {
        "financial_efficiency": 0.20,
        "security_posture": 0.15,
        "reliability_recovery": 0.15,
        "maintainability": 0.15,
        "infrastructure_reuse": 0.35,
    },
    "minimize_complexity": {
        "financial_efficiency": 0.15,
        "security_posture": 0.15,
        "reliability_recovery": 0.15,
        "maintainability": 0.40,
        "infrastructure_reuse": 0.15,
    },
}


class StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompatibilityFinding(StrictEvalModel):
    finding_id: str
    rule_id: str
    dimension: str
    status: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    severity: Literal["info", "warning", "blocking"] = "info"
    blocking: bool = False
    explanation: str
    evidence_refs: list[str] = Field(default_factory=list)


class ConstraintTraceEntry(StrictEvalModel):
    requirement_id: str
    key: str
    description: str
    m43_status: str
    m44_status: str
    m45_status: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    final_decision: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    explanation: str
    blocking: bool = False


class CompatibilityRule(StrictEvalModel):
    rule_id: str
    version: str = "1.0.0"
    dimension: str
    title: str
    description: str
    applicable_roles: list[str] = Field(default_factory=list)
    supported: bool = True


class CriterionMeasurement(StrictEvalModel):
    criterion_id: str
    label: str
    observed_summary: str
    lower_bound: float | None = None
    upper_bound: float | None = None
    evidence_status: Literal["VERIFIED", "PARTIAL", "UNKNOWN", "NOT_APPLICABLE"] = "PARTIAL"
    reason: str
    assumptions: list[str] = Field(default_factory=list)


class PreferenceWeightProfile(StrictEvalModel):
    profile_id: str = Field(default_factory=lambda: f"pref_{uuid.uuid4().hex[:8]}")
    name: str = "balanced"
    weights: dict[str, float]
    normalized_weights: dict[str, float] = Field(default_factory=dict)
    origin: Literal["DEFAULT", "USER_EXPLICIT"] = "DEFAULT"
    confirmed_by_user: bool = False
    version: str = SCORING_POLICY_VERSION

    @field_validator("weights")
    @classmethod
    def _validate_weights(cls, v: dict[str, float]) -> dict[str, float]:
        if not v:
            raise ValueError("Preference weights cannot be empty.")
        total = 0.0
        for k, w in v.items():
            if not math.isfinite(w) or w < 0.0:
                raise ValueError(f"Invalid weight for '{k}': must be finite and non-negative.")
            total += w
        if total <= 0.0:
            raise ValueError("At least one preference weight must be strictly positive.")
        return v

    def normalize(self) -> PreferenceWeightProfile:
        total = sum(self.weights.values())
        norm = {k: round(v / total, 6) for k, v in self.weights.items()}
        return self.model_copy(update={"normalized_weights": norm})


class CandidateScoreInterval(StrictEvalModel):
    lower_score: float
    upper_score: float
    point_estimate: float | None = None
    evidence_coverage_ratio: float
    uncertain_criteria: list[str] = Field(default_factory=list)
    comparable: bool = True


class CandidateEvaluation(StrictEvalModel):
    evaluation_id: str
    candidate_id: str
    architecture_candidate_id: str
    architecture_fingerprint: str
    pipeline_candidate_id: str | None = None
    pipeline_fingerprint: str | None = None
    title: str
    technical_compatibility: Literal[
        "COMPATIBLE",
        "CONDITIONALLY_COMPATIBLE",
        "INCOMPATIBLE",
        "INSUFFICIENT_EVIDENCE",
        "STALE",
    ]
    operational_availability: Literal[
        "AVAILABLE_FOR_AUTHORIZED_OPERATION",
        "REQUIRES_CONNECTION",
        "REQUIRES_INSTALLATION",
        "REQUIRES_CREDENTIAL",
        "REQUIRES_APPROVAL",
        "UNVERIFIED",
        "BLOCKED_BY_POLICY",
        "UNKNOWN",
    ]
    findings: list[CompatibilityFinding] = Field(default_factory=list)
    constraint_trace: list[ConstraintTraceEntry] = Field(default_factory=list)
    criteria: list[CriterionMeasurement] = Field(default_factory=list)
    score_interval: CandidateScoreInterval | None = None
    ranking_group: Literal["ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES", "REJECTED_EXCLUDED", "STALE"]
    pareto_status: Literal["NON_DOMINATED", "DOMINATED", "UNCERTAIN_DOMINANCE", "EXCLUDED"] = "EXCLUDED"
    dominated_by: list[str] = Field(default_factory=list)
    dominance_explanation: str = ""
    tradeoff_summary: str = ""
    prerequisites: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)


class ParetoAnalysis(StrictEvalModel):
    frontier_candidate_ids: list[str] = Field(default_factory=list)
    dominated_candidate_ids: list[str] = Field(default_factory=list)
    uncertain_candidate_ids: list[str] = Field(default_factory=list)
    dominance_relation: str = "conservative_interval_dominance"
    notes: str = (
        "Conservative interval dominance: candidate A dominates B only when A.lower >= B.lower and "
        "A.upper >= B.upper across comparable criteria and A.lower > B.upper on at least one criterion."
    )


class SensitivityEntry(StrictEvalModel):
    profile_name: str
    weights: dict[str, float]
    top_candidate_id: str | None = None
    ranking_order: list[str] = Field(default_factory=list)
    changed_from_baseline: bool = False
    explanation: str = ""


class SensitivityAnalysis(StrictEvalModel):
    baseline_profile: str
    baseline_top_id: str | None = None
    robust: bool = True
    scenarios: list[SensitivityEntry] = Field(default_factory=list)


class CompatibilityEvaluationRequest(StrictEvalModel):
    workspace_id: str
    project_id: str
    preference_profile_name: str = "balanced"
    custom_weights: dict[str, float] | None = None


class CompatibilityEvaluationResult(StrictEvalModel):
    evaluation_id: str
    workspace_id: str
    project_id: str
    schema_version: str = EVALUATION_SCHEMA_VERSION
    rule_catalogue_version: str = COMPAT_RULE_VERSION
    scoring_policy_version: str = SCORING_POLICY_VERSION
    requirements_revision: int
    architecture_generation_id: str
    pipeline_generation_id: str | None = None
    source_revision: str | None = None
    preference_profile: PreferenceWeightProfile
    created_at: int = Field(default_factory=lambda: int(time.time()))
    status: Literal["COMPLETED", "COMPLETED_WITH_CONDITIONS", "NO_COMPATIBLE_CANDIDATES", "STALE"]
    evaluations: list[CandidateEvaluation] = Field(default_factory=list)
    eligible_ranked: list[str] = Field(default_factory=list)
    conditional_opportunities: list[str] = Field(default_factory=list)
    rejected_excluded: list[str] = Field(default_factory=list)
    pareto: ParetoAnalysis
    sensitivity: SensitivityAnalysis
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class M46ArtifactHandoff(StrictEvalModel):
    handoff_version: str = M46_HANDOFF_VERSION
    evaluation_id: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    source_revision: str | None = None
    architecture_candidate_id: str
    architecture_fingerprint: str
    pipeline_candidate_id: str
    pipeline_fingerprint: str
    technical_compatibility: str
    operational_availability: str
    selected_strategies: dict[str, str] = Field(default_factory=dict)
    stages: list[PipelineStage] = Field(default_factory=list)
    dependencies: list[PipelineDependency] = Field(default_factory=list)
    artifacts: list[PipelineArtifact] = Field(default_factory=list)
    deployment_targets: list[str] = Field(default_factory=list)
    preserved_configs: list[str] = Field(default_factory=list)
    required_approvals: list[str] = Field(default_factory=list)
    required_verification: list[str] = Field(default_factory=list)
    conditional_prerequisites: list[str] = Field(default_factory=list)
    unsupported_features: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


def check_python_version_compatibility(required_spec: str, available_version: str) -> tuple[Literal["SATISFIED", "VIOLATED", "UNKNOWN"], str]:
    """Evaluate Python PEP 440 specifier against an observed runtime version."""
    try:
        spec = SpecifierSet(required_spec.strip())
        ver = Version(available_version.strip())
    except (InvalidSpecifier, InvalidVersion):
        return "UNKNOWN", f"Unsupported Python version or specifier format ('{required_spec}' vs '{available_version}')."
    if ver in spec:
        return "SATISFIED", f"Python {ver} satisfies specifier '{spec}'."
    return "VIOLATED", f"Python {ver} violates required specifier '{spec}'."


def check_node_semver_compatibility(required_range: str, available_version: str) -> tuple[Literal["SATISFIED", "VIOLATED", "UNKNOWN"], str]:
    """Evaluate Node.js semver range (^, ~, >=, >, <=, <, exact, compound) without applying PEP 440."""
    m_avail = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", available_version.strip())
    if not m_avail:
        return "UNKNOWN", f"Unrecognized Node.js version '{available_version}'."
    avail_t = (int(m_avail.group(1)), int(m_avail.group(2)), int(m_avail.group(3)))
    tokens = [tok.strip() for tok in required_range.strip().split() if tok.strip()]
    if not tokens:
        return "UNKNOWN", "Empty Node.js range."
    for rng in tokens:
        m_op = re.match(r"^(\^|~|>=|<=|>|<|=)?(\d+)\.(\d+)\.(\d+)$", rng)
        if not m_op:
            return "UNKNOWN", f"Unsupported Node.js range format '{required_range}'."
        op = m_op.group(1) or "="
        req_t = (int(m_op.group(2)), int(m_op.group(3)), int(m_op.group(4)))
        ok = False
        if op == "^":
            ok = avail_t[0] == req_t[0] and avail_t >= req_t
        elif op == "~":
            ok = avail_t[0] == req_t[0] and avail_t[1] == req_t[1] and avail_t >= req_t
        elif op == ">=":
            ok = avail_t >= req_t
        elif op == "<=":
            ok = avail_t <= req_t
        elif op == ">":
            ok = avail_t > req_t
        elif op == "<":
            ok = avail_t < req_t
        elif op == "=":
            ok = avail_t == req_t
        if not ok:
            return "VIOLATED", f"Node {available_version} violates semver range '{required_range}'."
    return "SATISFIED", f"Node {available_version} satisfies semver range '{required_range}'."


RuleEvaluator = Callable[
    [ArchitectureCandidate, PipelineCandidate | None, EngineeringRequirementsProfile, ProjectIntelligenceSnapshot, TechnologyKnowledgeStore],
    CompatibilityFinding,
]


class CompatibilityRuleRegistry:
    """Extensible versioned compatibility rule catalogue."""

    def __init__(self, version: str = COMPAT_RULE_VERSION) -> None:
        self.version = version
        self._rules: dict[str, CompatibilityRule] = {}
        self._evaluators: dict[str, RuleEvaluator] = {}

    def register(self, rule: CompatibilityRule, evaluator: RuleEvaluator) -> None:
        self._rules[rule.rule_id] = rule
        self._evaluators[rule.rule_id] = evaluator

    def list_rules(self) -> list[CompatibilityRule]:
        return list(self._rules.values())

    def evaluate_all(
        self,
        arch: ArchitectureCandidate,
        pipe: PipelineCandidate | None,
        profile: EngineeringRequirementsProfile,
        snapshot: ProjectIntelligenceSnapshot,
        knowledge: TechnologyKnowledgeStore,
    ) -> list[CompatibilityFinding]:
        return [
            self._evaluators[r.rule_id](arch, pipe, profile, snapshot, knowledge)
            for r in self._rules.values()
            if r.supported
        ]


def _rule_pairing(
    arch: ArchitectureCandidate,
    pipe: PipelineCandidate | None,
    _profile: EngineeringRequirementsProfile,
    _snapshot: ProjectIntelligenceSnapshot,
    _knowledge: TechnologyKnowledgeStore,
) -> CompatibilityFinding:
    if pipe is None:
        return CompatibilityFinding(
            finding_id="f_pairing", rule_id="rule_arch_pipe_pairing", dimension="structural_feasibility",
            status="NOT_APPLICABLE", explanation="Architecture-only evaluation without paired pipeline.",
        )
    if pipe.architecture_candidate_id != arch.candidate_id or pipe.architecture_fingerprint != arch.fingerprint:
        return CompatibilityFinding(
            finding_id="f_pairing", rule_id="rule_arch_pipe_pairing", dimension="structural_feasibility",
            status="VIOLATED", severity="blocking", blocking=True,
            explanation=f"Pipeline {pipe.candidate_id} is paired with a different architecture ({pipe.architecture_candidate_id}).",
        )
    return CompatibilityFinding(
        finding_id="f_pairing", rule_id="rule_arch_pipe_pairing", dimension="structural_feasibility",
        status="SATISFIED", explanation="Pipeline matches architecture identity and fingerprint.",
        evidence_refs=[arch.candidate_id, pipe.candidate_id],
    )


def _rule_dag_and_governance(
    _arch: ArchitectureCandidate,
    pipe: PipelineCandidate | None,
    _profile: EngineeringRequirementsProfile,
    _snapshot: ProjectIntelligenceSnapshot,
    _knowledge: TechnologyKnowledgeStore,
) -> CompatibilityFinding:
    if pipe is None:
        return CompatibilityFinding(
            finding_id="f_dag", rule_id="rule_dag_governance", dimension="security_governance",
            status="NOT_APPLICABLE", explanation="No pipeline attached.",
        )
    errs, _ = validate_pipeline_dag(pipe.stages, pipe.dependencies, pipe.artifacts)
    if errs:
        return CompatibilityFinding(
            finding_id="f_dag", rule_id="rule_dag_governance", dimension="security_governance",
            status="VIOLATED", severity="blocking", blocking=True,
            explanation="; ".join(errs),
        )
    return CompatibilityFinding(
        finding_id="f_dag", rule_id="rule_dag_governance", dimension="security_governance",
        status="SATISFIED", explanation="Pipeline DAG is acyclic with valid artifacts and mandatory approval gates.",
        evidence_refs=[pipe.candidate_id],
    )


def _rule_runtime_os(
    arch: ArchitectureCandidate,
    pipe: PipelineCandidate | None,
    _profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    _knowledge: TechnologyKnowledgeStore,
) -> CompatibilityFinding:
    has_win_only = any("windows_only" in p.lower() for p in snapshot.files)
    if has_win_only and pipe and "windows" not in pipe.runner_environment:
        return CompatibilityFinding(
            finding_id="f_os", rule_id="rule_runtime_os", dimension="operating_system",
            status="VIOLATED", severity="blocking", blocking=True,
            explanation="Windows-only project dependency is incompatible with Linux runner environment.",
        )
    return CompatibilityFinding(
        finding_id="f_os", rule_id="rule_runtime_os", dimension="operating_system",
        status="SATISFIED", explanation="Target runtime and runner OS are compatible within observed evidence.",
        evidence_refs=[snapshot.revision or "snapshot"],
    )


def build_default_compatibility_rule_registry() -> CompatibilityRuleRegistry:
    reg = CompatibilityRuleRegistry(version=COMPAT_RULE_VERSION)
    reg.register(
        CompatibilityRule(
            rule_id="rule_arch_pipe_pairing", dimension="structural_feasibility",
            title="Architecture-Pipeline Pairing", description="Ensures pipeline matches architecture identity and fingerprint.",
        ),
        _rule_pairing,
    )
    reg.register(
        CompatibilityRule(
            rule_id="rule_dag_governance", dimension="security_governance",
            title="Pipeline DAG & Governance", description="Validates acyclic DAG, artifact producers, and mandatory approval gates.",
        ),
        _rule_dag_and_governance,
    )
    reg.register(
        CompatibilityRule(
            rule_id="rule_runtime_os", dimension="operating_system",
            title="Runtime & OS Compatibility", description="Checks OS and runner compatibility against observed project files.",
        ),
        _rule_runtime_os,
    )
    return reg


def _build_constraint_trace(
    arch: ArchitectureCandidate,
    pipe: PipelineCandidate | None,
    profile: EngineeringRequirementsProfile,
    knowledge: TechnologyKnowledgeStore,
) -> list[ConstraintTraceEntry]:
    """End-to-end M42 -> M43 -> M44 -> M45 trace ensuring no hard constraint disappears."""
    trace: list[ConstraintTraceEntry] = []
    arch_map = {r.requirement_id: r for r in arch.constraint_evaluations}
    pipe_map = {r.requirement_id: r for r in (pipe.constraint_evaluations if pipe else [])}

    prohibited = {t.lower() for t in profile.prohibited_technologies}
    required = {t.lower() for t in profile.required_technologies}
    arch_techs = _expand_technologies(
        {c.technology.lower() for c in arch.components},
        knowledge=knowledge,
        deployment_topology=arch.deployment_topology,
    )
    pipe_techs = _expand_technologies(
        ({pipe.ci_engine.lower(), pipe.runner_environment.lower()} | {s.technology.lower() for s in pipe.stages}) if pipe else set(),
        knowledge=knowledge,
        deployment_topology=arch.deployment_topology,
    )
    all_techs = arch_techs | pipe_techs

    for p_tech in sorted(prohibited):
        m43_st = arch_map.get(f"prohibit_{p_tech}").status if f"prohibit_{p_tech}" in arch_map else "NOT_EVALUATED"
        violated = p_tech in all_techs
        final: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"] = "VIOLATED" if violated else "SATISFIED"
        trace.append(ConstraintTraceEntry(
            requirement_id=f"prohibit_{p_tech}", key="prohibited_technology", description=f"Avoid {p_tech}",
            m43_status=m43_st, m44_status="VIOLATED" if p_tech in pipe_techs else "SATISFIED",
            m45_status=final, final_decision=final,
            explanation=f"Technology '{p_tech}' {'detected' if violated else 'absent'} across architecture & pipeline.",
            blocking=violated,
        ))

    for r_tech in sorted(required):
        m43_st = arch_map.get(f"require_{r_tech}").status if f"require_{r_tech}" in arch_map else "NOT_EVALUATED"
        is_ci = r_tech in {"github_actions", "jenkins", "gitlab_ci", "tekton", "azure_pipelines"}
        if is_ci and pipe is not None:
            sat = pipe.ci_engine.lower() == r_tech
            final = "SATISFIED" if sat else "VIOLATED"
            trace.append(ConstraintTraceEntry(
                requirement_id=f"require_{r_tech}", key="required_ci", description=f"Require CI {r_tech}",
                m43_status=m43_st, m44_status="SATISFIED" if sat else "VIOLATED",
                m45_status=final, final_decision=final,
                explanation=f"Deferred CI constraint '{r_tech}' {'satisfied' if sat else 'violated'} by '{pipe.ci_engine}'.",
                blocking=not sat,
            ))
        elif r_tech == "vps":
            sat = arch.deployment_topology in {"single_vps", "existing_infrastructure"}
            final = "SATISFIED" if sat else "VIOLATED"
            trace.append(ConstraintTraceEntry(
                requirement_id="require_vps", key="required_infrastructure", description="Require VPS",
                m43_status=m43_st, m44_status="NOT_APPLICABLE", m45_status=final, final_decision=final,
                explanation=f"Topology '{arch.deployment_topology}' {'satisfies' if sat else 'violates'} VPS requirement.",
                blocking=not sat,
            ))
        else:
            sat = r_tech in all_techs or any(r_tech in p.lower() for p in arch.preserved_resources)
            final = "SATISFIED" if sat else "VIOLATED"
            trace.append(ConstraintTraceEntry(
                requirement_id=f"require_{r_tech}", key="required_technology", description=f"Require {r_tech}",
                m43_status=m43_st, m44_status="SATISFIED" if r_tech in pipe_techs else "NOT_APPLICABLE",
                m45_status=final, final_decision=final,
                explanation=f"Required technology '{r_tech}' {'present' if sat else 'missing'}.",
                blocking=not sat,
            ))

    for req in profile.requirements:
        if req.strength != "HARD_CONSTRAINT" or req.key.lower() in {"prohibited_technology", "required_technology"}:
            continue
        m43_res = arch_map.get(req.req_id)
        m44_res = pipe_map.get(req.req_id)
        if m43_res is not None:
            final = m43_res.status
            expl = m43_res.explanation
            blk = m43_res.blocking
        elif m44_res is not None:
            final = m44_res.status
            expl = m44_res.explanation
            blk = m44_res.blocking
        else:
            final = "UNKNOWN"
            expl = f"Hard constraint '{req.key}' has no verified evaluator outcome; preserved as UNKNOWN."
            blk = False
        trace.append(ConstraintTraceEntry(
            requirement_id=req.req_id, key=req.key, description=req.description,
            m43_status=m43_res.status if m43_res else "NOT_EVALUATED",
            m44_status=m44_res.status if m44_res else "NOT_EVALUATED",
            m45_status=final, final_decision=final, explanation=expl, blocking=blk,
        ))
    return trace


def _measure_criteria(
    arch: ArchitectureCandidate,
    pipe: PipelineCandidate | None,
    profile: EngineeringRequirementsProfile,
) -> list[CriterionMeasurement]:
    budget_dec = profile.normalized_budget.as_decimal()
    # 1. Financial efficiency: never fabricate point estimates when costs are unknown
    if budget_dec is not None and budget_dec == Decimal("0") and arch.deployment_topology in {"single_vps", "existing_infrastructure"}:
        fin = CriterionMeasurement(
            criterion_id="financial_efficiency", label="Financial efficiency",
            observed_summary="Existing VPS avoids new hosting fees, but capacity & CI quota remain unverified.",
            lower_bound=0.4, upper_bound=0.95, evidence_status="PARTIAL",
            reason="Zero incremental fee possible on existing VPS if spare capacity suffices.",
            assumptions=["Existing VPS has adequate RAM/CPU."],
        )
    elif arch.deployment_topology in {"split_managed", "kubernetes_cluster"}:
        fin = CriterionMeasurement(
            criterion_id="financial_efficiency", label="Financial efficiency",
            observed_summary="Managed/cluster infrastructure introduces unverified recurring charges until M47.",
            lower_bound=0.0, upper_bound=0.6, evidence_status="UNKNOWN",
            reason="Pricing unverified until M47.",
        )
    else:
        fin = CriterionMeasurement(
            criterion_id="financial_efficiency", label="Financial efficiency",
            observed_summary="Hosting & CI costs unverified until M47.",
            lower_bound=0.0, upper_bound=1.0, evidence_status="UNKNOWN",
            reason="No verified cost ledger entry.",
        )

    # 2. Security posture
    has_approval = bool(pipe and any(s.requires_approval for s in pipe.stages))
    has_scan = bool(pipe and any(s.logical_role == "security" for s in pipe.stages))
    sec_score = 0.35 + (0.3 if has_approval else 0.0) + (0.2 if has_scan else 0.0)
    sec = CriterionMeasurement(
        criterion_id="security_posture", label="Security posture",
        observed_summary="Includes owner approval gate and static secret scan." if (has_approval and has_scan) else "Design-level controls only; runtime isolation unverified.",
        lower_bound=round(sec_score - 0.1, 2), upper_bound=round(min(1.0, sec_score + 0.15), 2),
        evidence_status="PARTIAL", reason="Governance gates verified in DAG; live runtime hardening unverified.",
    )

    # 3. Reliability & recovery
    has_verify = bool(pipe and any(s.logical_role == "verify" for s in pipe.stages))
    has_rec = bool(pipe and pipe.recovery_plans)
    rel_base = 0.3 + (0.25 if has_verify else 0.0) + (0.2 if has_rec else 0.0)
    rel = CriterionMeasurement(
        criterion_id="reliability_recovery", label="Reliability & recovery",
        observed_summary="Includes post-deploy smoke verification and explicit failure recovery plan." if (has_verify and has_rec) else "Limited verification evidence.",
        lower_bound=round(rel_base - 0.1, 2), upper_bound=round(min(1.0, rel_base + 0.15), 2),
        evidence_status="PARTIAL", reason="Proposed recovery/verification in DAG; live restore not tested.",
    )

    # 4. Maintainability (fewer independently managed infra layers = simpler)
    comp_count = len(arch.components)
    maint_val = max(0.2, min(0.9, 1.0 - 0.1 * max(0, comp_count - 2)))
    if arch.deployment_topology == "single_vps" and not any(c.technology == "docker_compose" for c in arch.components):
        maint_val = min(0.9, maint_val + 0.05)
    maint = CriterionMeasurement(
        criterion_id="maintainability", label="Maintainability",
        observed_summary=f"{comp_count} architecture components on {arch.deployment_topology}.",
        lower_bound=round(max(0.0, maint_val - 0.1), 2), upper_bound=round(min(1.0, maint_val + 0.1), 2),
        evidence_status="VERIFIED", reason="Derived deterministically from component and topology count.",
    )

    # 5. Infrastructure reuse
    preserved_n = len(arch.preserved_resources) + (len(pipe.preserved_configs) if pipe else 0)
    reuse_val = min(1.0, 0.25 + 0.2 * preserved_n)
    reuse = CriterionMeasurement(
        criterion_id="infrastructure_reuse", label="Infrastructure reuse",
        observed_summary=f"Preserves {preserved_n} existing resources/configs.",
        lower_bound=round(max(0.0, reuse_val - 0.05), 2), upper_bound=round(min(1.0, reuse_val + 0.05), 2),
        evidence_status="VERIFIED" if preserved_n > 0 else "PARTIAL",
        reason="Measured from preserved database/VPS/CI configuration bindings.",
    )
    return [fin, sec, rel, maint, reuse]


def _compute_score_interval(criteria: list[CriterionMeasurement], profile: PreferenceWeightProfile) -> CandidateScoreInterval:
    norm = profile.normalized_weights
    lower = 0.0
    upper = 0.0
    uncertain: list[str] = []
    verified_weight = 0.0
    for c in criteria:
        w = norm.get(c.criterion_id, 0.0)
        if c.evidence_status == "NOT_APPLICABLE":
            continue
        if c.lower_bound is None or c.upper_bound is None or c.evidence_status == "UNKNOWN":
            uncertain.append(c.criterion_id)
            lo = c.lower_bound if c.lower_bound is not None else 0.0
            hi = c.upper_bound if c.upper_bound is not None else 1.0
        else:
            lo = c.lower_bound
            hi = c.upper_bound
            verified_weight += w
        lower += w * lo
        upper += w * hi
    lo_r = round(lower * 100.0, 2)
    hi_r = round(upper * 100.0, 2)
    pt = round((lo_r + hi_r) / 2.0, 2)
    return CandidateScoreInterval(
        lower_score=lo_r,
        upper_score=hi_r,
        point_estimate=pt,
        evidence_coverage_ratio=round(verified_weight, 3),
        uncertain_criteria=uncertain,
        comparable=True,
    )


def _compute_pareto_and_rank(
    evals: list[CandidateEvaluation],
    profile: PreferenceWeightProfile,
) -> tuple[list[str], list[str], list[str], ParetoAnalysis]:
    eligible_group = [e for e in evals if e.ranking_group == "ELIGIBLE_RANKED"]
    cond_group = [e for e in evals if e.ranking_group == "CONDITIONAL_OPPORTUNITIES"]
    rej_group = [e for e in evals if e.ranking_group in {"REJECTED_EXCLUDED", "STALE"}]

    for group in (eligible_group, cond_group):
        group.sort(
            key=lambda e: (
                -(e.score_interval.lower_score if e.score_interval else 0.0),
                -(e.score_interval.upper_score if e.score_interval else 0.0),
                e.candidate_id,
            )
        )

    # Conservative interval Pareto dominance within each comparable group
    frontier_ids: list[str] = []
    dominated_ids: list[str] = []
    uncertain_ids: list[str] = []

    for group in (eligible_group, cond_group):
        if not group:
            continue
        for a in group:
            a_crit = {c.criterion_id: c for c in a.criteria if c.lower_bound is not None and c.upper_bound is not None}
            dom_by: list[str] = []
            overlapping = False
            for b in group:
                if b.candidate_id == a.candidate_id:
                    continue
                b_crit = {c.criterion_id: c for c in b.criteria if c.lower_bound is not None and c.upper_bound is not None}
                no_worse = True
                strictly_better = False
                for cid, bc in b_crit.items():
                    ac = a_crit.get(cid)
                    if ac is None:
                        no_worse = False
                        break
                    if (bc.lower_bound or 0.0) < (ac.lower_bound or 0.0) or (bc.upper_bound or 0.0) < (ac.upper_bound or 0.0):
                        no_worse = False
                        break
                    if (bc.lower_bound or 0.0) > (ac.upper_bound or 0.0):
                        strictly_better = True
                if no_worse and strictly_better:
                    dom_by.append(b.candidate_id)
                elif b.score_interval and a.score_interval:
                    if not (b.score_interval.upper_score < a.score_interval.lower_score or a.score_interval.upper_score < b.score_interval.lower_score):
                        overlapping = True
            if dom_by:
                a.pareto_status = "DOMINATED"
                a.dominated_by = dom_by
                a.dominance_explanation = f"Conservatively dominated across evaluated criteria by {', '.join(dom_by)}."
                dominated_ids.append(a.candidate_id)
            elif overlapping and len(group) > 1:
                a.pareto_status = "NON_DOMINATED"
                a.dominance_explanation = "Non-dominated; score intervals overlap with peer alternatives."
                frontier_ids.append(a.candidate_id)
                uncertain_ids.append(a.candidate_id)
            else:
                a.pareto_status = "NON_DOMINATED"
                a.dominance_explanation = "Pareto non-dominated within evaluated scope."
                frontier_ids.append(a.candidate_id)

    pareto = ParetoAnalysis(
        frontier_candidate_ids=frontier_ids,
        dominated_candidate_ids=dominated_ids,
        uncertain_candidate_ids=uncertain_ids,
    )
    return (
        [e.candidate_id for e in eligible_group],
        [e.candidate_id for e in cond_group],
        [e.candidate_id for e in rej_group],
        pareto,
    )


def _compute_sensitivity(
    evals: list[CandidateEvaluation],
    baseline_profile: PreferenceWeightProfile,
) -> SensitivityAnalysis:
    comparable = [e for e in evals if e.ranking_group in {"ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES"}]
    base_order = [
        e.candidate_id
        for e in sorted(
            comparable,
            key=lambda e: (-(e.score_interval.lower_score if e.score_interval else 0.0), e.candidate_id),
        )
    ]
    base_top = base_order[0] if base_order else None
    scenarios: list[SensitivityEntry] = []
    any_changed = False

    for pname, weights in DEFAULT_PREFERENCE_PROFILES.items():
        if pname == baseline_profile.name:
            continue
        prof = PreferenceWeightProfile(name=pname, weights=weights).normalize()
        rescored = sorted(
            comparable,
            key=lambda e: (
                -_compute_score_interval(e.criteria, prof).lower_score,
                -_compute_score_interval(e.criteria, prof).upper_score,
                e.candidate_id,
            ),
        )
        order = [e.candidate_id for e in rescored]
        top_id = order[0] if order else None
        changed = top_id != base_top
        if changed:
            any_changed = True
        scenarios.append(SensitivityEntry(
            profile_name=pname,
            weights=prof.normalized_weights,
            top_candidate_id=top_id,
            ranking_order=order,
            changed_from_baseline=changed,
            explanation="Top recommendation shifts under this priority profile." if changed else "Top recommendation remains stable.",
        ))

    return SensitivityAnalysis(
        baseline_profile=baseline_profile.name,
        baseline_top_id=base_top,
        robust=not any_changed,
        scenarios=scenarios,
    )


def evaluate_and_rank_candidates(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult | None = None,
    *,
    request: CompatibilityEvaluationRequest | None = None,
    rule_registry: CompatibilityRuleRegistry | None = None,
    knowledge_store: TechnologyKnowledgeStore | None = None,
    capability_registry: UniversalCapabilityRegistry | None = None,
) -> CompatibilityEvaluationResult:
    """Evaluate compatibility, enforce hard gates before ranking, compute uncertainty intervals, Pareto & sensitivity."""
    req = request or CompatibilityEvaluationRequest(workspace_id=profile.workspace_id, project_id=profile.project_id)
    rules = rule_registry or build_default_compatibility_rule_registry()
    knowledge = knowledge_store or build_seed_knowledge_store()
    _ = capability_registry or build_default_capability_registry()
    eval_id = f"eval_{uuid.uuid4().hex[:12]}"

    if req.custom_weights is not None:
        pref = PreferenceWeightProfile(
            name="custom", weights=req.custom_weights, origin="USER_EXPLICIT", confirmed_by_user=True
        ).normalize()
    else:
        w = DEFAULT_PREFERENCE_PROFILES.get(req.preference_profile_name, DEFAULT_PREFERENCE_PROFILES["balanced"])
        pref = PreferenceWeightProfile(name=req.preference_profile_name, weights=w).normalize()

    if arch_result.stale or (pipe_result is not None and pipe_result.stale):
        return CompatibilityEvaluationResult(
            evaluation_id=eval_id,
            workspace_id=profile.workspace_id,
            project_id=profile.project_id,
            requirements_revision=profile.revision,
            architecture_generation_id=arch_result.generation_id,
            pipeline_generation_id=pipe_result.generation_id if pipe_result else None,
            source_revision=snapshot.revision,
            preference_profile=pref,
            status="STALE",
            pareto=ParetoAnalysis(),
            sensitivity=SensitivityAnalysis(baseline_profile=pref.name),
            stale=True,
            stale_reasons=["Upstream architecture or pipeline generation is stale."],
        )

    all_archs = arch_result.eligible_candidates + arch_result.conditional_candidates + arch_result.rejected_candidates
    arch_by_id = {a.candidate_id: a for a in all_archs}
    pipes = (pipe_result.eligible_candidates + pipe_result.conditional_candidates) if pipe_result else []

    pairs: list[tuple[ArchitectureCandidate, PipelineCandidate | None]] = []
    if pipes:
        paired_arch_ids: set[str] = set()
        for p in pipes:
            a = arch_by_id.get(p.architecture_candidate_id)
            if a is not None:
                pairs.append((a, p))
                paired_arch_ids.add(a.candidate_id)
        for a in all_archs:
            if a.candidate_id not in paired_arch_ids:
                pairs.append((a, None))
    else:
        pairs = [(a, None) for a in all_archs]

    evaluations: list[CandidateEvaluation] = []
    for arch, pipe in pairs:
        cid = f"{arch.candidate_id}__{pipe.candidate_id}" if pipe else arch.candidate_id
        title = f"{arch.title} + {pipe.ci_engine} ({pipe.deployment_strategy})" if pipe else arch.title
        findings = rules.evaluate_all(arch, pipe, profile, snapshot, knowledge)
        trace = _build_constraint_trace(arch, pipe, profile, knowledge)

        has_violation = (
            arch.eligibility == "REJECTED"
            or (pipe is not None and pipe.eligibility == "REJECTED")
            or any(f.blocking and f.status == "VIOLATED" for f in findings)
            or any(t.blocking and t.final_decision == "VIOLATED" for t in trace)
        )
        has_unknown = (
            bool(arch.unknowns)
            or (pipe is not None and bool(pipe.unknowns))
            or any(f.status == "UNKNOWN" for f in findings)
            or any(t.final_decision == "UNKNOWN" for t in trace)
        )

        # Operational availability kept strictly separate from technical compatibility
        all_prereqs = [p.description for p in arch.prerequisites if p.availability_state != "CURRENTLY_EXECUTABLE"]
        if pipe:
            all_prereqs.extend([p.description for p in pipe.prerequisites if p.availability_state != "CURRENTLY_EXECUTABLE"])

        if has_violation:
            op_avail: Literal[
                "AVAILABLE_FOR_AUTHORIZED_OPERATION",
                "REQUIRES_CONNECTION",
                "REQUIRES_INSTALLATION",
                "REQUIRES_CREDENTIAL",
                "REQUIRES_APPROVAL",
                "UNVERIFIED",
                "BLOCKED_BY_POLICY",
                "UNKNOWN",
            ] = "BLOCKED_BY_POLICY"
        elif all_prereqs:
            op_avail = "REQUIRES_CONNECTION"
        else:
            op_avail = "AVAILABLE_FOR_AUTHORIZED_OPERATION"

        if has_violation:
            tech_compat: Literal[
                "COMPATIBLE",
                "CONDITIONALLY_COMPATIBLE",
                "INCOMPATIBLE",
                "INSUFFICIENT_EVIDENCE",
                "STALE",
            ] = "INCOMPATIBLE"
            ranking_group: Literal["ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES", "REJECTED_EXCLUDED", "STALE"] = "REJECTED_EXCLUDED"
            criteria = []
            interval = None
            reasons = list(arch.rejection_reasons) + [t.explanation for t in trace if t.final_decision == "VIOLATED"] + [f.explanation for f in findings if f.status == "VIOLATED"]
            tradeoff = f"Rejected: {'; '.join(dict.fromkeys(reasons))}"
        elif has_unknown or all_prereqs:
            tech_compat = "CONDITIONALLY_COMPATIBLE"
            ranking_group = "CONDITIONAL_OPPORTUNITIES"
            criteria = _measure_criteria(arch, pipe, profile)
            interval = _compute_score_interval(criteria, pref)
            tradeoff = f"Conditional compatibility: {len(all_prereqs)} prerequisite(s) and {len(interval.uncertain_criteria)} uncertain criterion(ia)."
        else:
            tech_compat = "COMPATIBLE"
            ranking_group = "ELIGIBLE_RANKED"
            criteria = _measure_criteria(arch, pipe, profile)
            interval = _compute_score_interval(criteria, pref)
            tradeoff = "Satisfies evaluated hard constraints and structural compatibility checks."

        unknowns = list(dict.fromkeys(arch.unknowns + (pipe.unknowns if pipe else []) + [t.explanation for t in trace if t.final_decision == "UNKNOWN"]))
        ev_refs = list(dict.fromkeys([e.ref for e in arch.evidence] + ([e.ref for e in pipe.evidence] if pipe else [])))

        evaluations.append(CandidateEvaluation(
            evaluation_id=eval_id,
            candidate_id=cid,
            architecture_candidate_id=arch.candidate_id,
            architecture_fingerprint=arch.fingerprint,
            pipeline_candidate_id=pipe.candidate_id if pipe else None,
            pipeline_fingerprint=pipe.fingerprint if pipe else None,
            title=title,
            technical_compatibility=tech_compat,
            operational_availability=op_avail,
            findings=findings,
            constraint_trace=trace,
            criteria=criteria,
            score_interval=interval,
            ranking_group=ranking_group,
            tradeoff_summary=tradeoff,
            prerequisites=list(dict.fromkeys(all_prereqs)),
            evidence_refs=ev_refs,
            unknowns=unknowns,
        ))

    elig_ids, cond_ids, rej_ids, pareto = _compute_pareto_and_rank(evaluations, pref)
    sens = _compute_sensitivity(evaluations, pref)

    if not elig_ids and not cond_ids:
        status: Literal["COMPLETED", "COMPLETED_WITH_CONDITIONS", "NO_COMPATIBLE_CANDIDATES", "STALE"] = "NO_COMPATIBLE_CANDIDATES"
    elif cond_ids and not elig_ids:
        status = "COMPLETED_WITH_CONDITIONS"
    else:
        status = "COMPLETED"

    return CompatibilityEvaluationResult(
        evaluation_id=eval_id,
        workspace_id=profile.workspace_id,
        project_id=profile.project_id,
        requirements_revision=profile.revision,
        architecture_generation_id=arch_result.generation_id,
        pipeline_generation_id=pipe_result.generation_id if pipe_result else None,
        source_revision=snapshot.revision,
        preference_profile=pref,
        status=status,
        evaluations=evaluations,
        eligible_ranked=elig_ids,
        conditional_opportunities=cond_ids,
        rejected_excluded=rej_ids,
        pareto=pareto,
        sensitivity=sens,
    )


def rerank_evaluation(
    result: CompatibilityEvaluationResult,
    *,
    preference_profile_name: str = "balanced",
    custom_weights: dict[str, float] | None = None,
) -> CompatibilityEvaluationResult:
    """Re-rank stored evaluations under new preference weights without regenerating architectures/pipelines."""
    if result.stale:
        raise ValueError("Cannot re-rank a stale evaluation.")
    if custom_weights is not None:
        pref = PreferenceWeightProfile(
            name="custom", weights=custom_weights, origin="USER_EXPLICIT", confirmed_by_user=True
        ).normalize()
    else:
        w = DEFAULT_PREFERENCE_PROFILES.get(preference_profile_name, DEFAULT_PREFERENCE_PROFILES["balanced"])
        pref = PreferenceWeightProfile(name=preference_profile_name, weights=w).normalize()

    updated = result.model_copy(deep=True)
    updated.preference_profile = pref
    for e in updated.evaluations:
        if e.ranking_group in {"ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES"} and e.criteria:
            e.score_interval = _compute_score_interval(e.criteria, pref)
    elig_ids, cond_ids, rej_ids, pareto = _compute_pareto_and_rank(updated.evaluations, pref)
    updated.eligible_ranked = elig_ids
    updated.conditional_opportunities = cond_ids
    updated.rejected_excluded = rej_ids
    updated.pareto = pareto
    updated.sensitivity = _compute_sensitivity(updated.evaluations, pref)
    return updated


def invalidate_compatibility_evaluation(
    result: CompatibilityEvaluationResult,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    architecture_stale: bool = False,
    pipeline_stale: bool = False,
) -> CompatibilityEvaluationResult:
    """Mark stored evaluation stale when upstream requirements, source, architecture, or pipeline changes."""
    reasons = list(result.stale_reasons)
    if architecture_stale:
        reasons.append("Upstream M43 architecture generation is stale.")
    if pipeline_stale:
        reasons.append("Upstream M44 pipeline generation is stale.")
    if current_requirements_revision is not None and result.requirements_revision != current_requirements_revision:
        reasons.append(f"Requirements revision changed ({result.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and result.source_revision != current_source_revision:
        reasons.append(f"Source snapshot changed ({result.source_revision} -> {current_source_revision}).")
    if not reasons:
        return result

    dedup = list(dict.fromkeys(reasons))
    updated = result.model_copy(deep=True)
    updated.stale = True
    updated.stale_reasons = dedup
    updated.status = "STALE"
    for e in updated.evaluations:
        e.technical_compatibility = "STALE"
        e.ranking_group = "STALE"
    return updated


def export_m46_handoff(
    result: CompatibilityEvaluationResult,
    candidate_id: str,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
) -> M46ArtifactHandoff:
    """Export versioned M46 artifact compilation handoff for a non-stale, non-rejected candidate."""
    if result.stale or result.status == "STALE":
        raise ValueError("Cannot export M46 handoff from a stale compatibility evaluation.")
    ev = next((e for e in result.evaluations if e.candidate_id == candidate_id), None)
    if ev is None:
        raise ValueError(f"Evaluated candidate '{candidate_id}' not found.")
    if ev.technical_compatibility in {"INCOMPATIBLE", "STALE"} or ev.ranking_group in {"REJECTED_EXCLUDED", "STALE"}:
        raise ValueError(f"Candidate '{candidate_id}' is not eligible for M46 artifact compilation (status={ev.technical_compatibility}).")
    if not ev.pipeline_candidate_id or not ev.pipeline_fingerprint:
        raise ValueError(f"Candidate '{candidate_id}' has no paired pipeline DAG for M46 artifact compilation.")

    pipe = next((p for p in (pipe_result.eligible_candidates + pipe_result.conditional_candidates) if p.candidate_id == ev.pipeline_candidate_id), None)
    if pipe is None:
        raise ValueError(f"Paired pipeline '{ev.pipeline_candidate_id}' not found.")

    return M46ArtifactHandoff(
        evaluation_id=result.evaluation_id,
        workspace_id=result.workspace_id,
        project_id=result.project_id,
        requirements_revision=result.requirements_revision,
        source_revision=result.source_revision,
        architecture_candidate_id=ev.architecture_candidate_id,
        architecture_fingerprint=ev.architecture_fingerprint,
        pipeline_candidate_id=pipe.candidate_id,
        pipeline_fingerprint=pipe.fingerprint,
        technical_compatibility=ev.technical_compatibility,
        operational_availability=ev.operational_availability,
        selected_strategies={
            "ci_engine": pipe.ci_engine,
            "runner": pipe.runner_environment,
            "build": pipe.build_strategy,
            "packaging": pipe.packaging_strategy,
            "deploy": pipe.deployment_strategy,
            "verify": pipe.verification_strategy,
        },
        stages=pipe.stages,
        dependencies=pipe.dependencies,
        artifacts=pipe.artifacts,
        deployment_targets=[s.execution_environment for s in pipe.stages if s.logical_role == "deploy"],
        preserved_configs=pipe.preserved_configs,
        required_approvals=[s.stage_id for s in pipe.stages if s.requires_approval],
        required_verification=[s.stage_id for s in pipe.stages if s.logical_role == "verify"],
        conditional_prerequisites=ev.prerequisites,
        evidence_refs=ev.evidence_refs,
    )
