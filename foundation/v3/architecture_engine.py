"""M43 Evidence-Grounded Architecture Candidate Generation Engine."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from foundation.v3.capability_registry import (
    UniversalCapabilityRegistry,
    build_default_capability_registry,
)
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.pipeline_synthesis import PipelineSynthesizer
from foundation.v3.requirements_engine import (
    EngineeringRequirementsProfile,
    M43ArchitectureHandoff,
    apply_to_pipeline_constraints,
    export_m43_handoff,
)
from foundation.v3.tech_knowledge import (
    TechnologyKnowledgeStore,
    build_seed_knowledge_store,
)

ARCHITECTURE_SCHEMA_VERSION = "m43.architecture.v1"
CATALOGUE_VERSION = "m43.patterns.v1"
GENERATION_POLICY_VERSION = "m43.policy.v1"
HANDOFF_SCHEMA_VERSION = "m44.handoff.v1"

# Transitive technology dependencies so prohibiting a foundational technology (e.g. kubernetes)
# also catches higher-level services/tools that depend on it.
TRANSITIVE_TECH_DEPENDENCIES: dict[str, set[str]] = {
    "helm": {"kubernetes"},
    "argocd": {"kubernetes"},
    "flux": {"kubernetes"},
    "tekton": {"kubernetes"},
    "eks": {"kubernetes", "aws"},
    "gke": {"kubernetes", "gcp"},
    "aks": {"kubernetes", "azure"},
    "docker_compose": {"docker"},
    "ecs": {"docker", "aws"},
}


class StrictArchModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArchitectureComponent(StrictArchModel):
    component_id: str
    logical_role: str
    technology: str
    version_constraint: str | None = None
    deployment_environment: str
    status: Literal["existing", "proposed", "preserved"]
    source_evidence: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    security_constraints: list[str] = Field(default_factory=list)
    verification_state: Literal["OBSERVED", "UNVERIFIED", "REQUIRES_PREREQUISITES"] = "UNVERIFIED"


class ArchitectureRelationship(StrictArchModel):
    rel_id: str
    source_id: str
    target_id: str
    relationship_type: Literal[
        "data_flow",
        "deployment_containment",
        "runtime_dependency",
        "network_dependency",
        "operational_dependency",
        "security_dependency",
    ]
    description: str


class ArchitectureEvidence(StrictArchModel):
    evidence_id: str
    kind: Literal[
        "source_snapshot",
        "parsed_config",
        "requirement",
        "technology_knowledge",
        "capability_registry",
        "connector_receipt",
    ]
    ref: str
    summary: str
    source_revision: str | None = None
    content_hash: str | None = None


class ArchitectureAssumption(StrictArchModel):
    assumption_id: str
    statement: str
    impact: str
    requires_verification: bool = True


class ArchitecturePrerequisite(StrictArchModel):
    prereq_id: str
    kind: str
    technology: str
    capability_id: str | None = None
    description: str
    availability_state: Literal[
        "TECHNICALLY_ELIGIBLE",
        "REQUIRES_PREREQUISITES",
        "CURRENTLY_EXECUTABLE",
        "BLOCKED_BY_POLICY",
        "UNKNOWN",
    ] = "REQUIRES_PREREQUISITES"
    connector_available: bool = False
    authorized: bool = False


class ArchitectureConstraintResult(StrictArchModel):
    requirement_id: str
    candidate_id: str
    target_component_id: str | None = None
    status: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    evidence: list[str] = Field(default_factory=list)
    explanation: str
    blocking: bool = False


class ArchitecturePattern(StrictArchModel):
    pattern_id: str
    version: str = "1.0.0"
    family: str
    title: str
    description: str
    supported_project_types: list[str] = Field(default_factory=list)
    required_roles: list[str] = Field(default_factory=list)
    optional_roles: list[str] = Field(default_factory=list)
    default_topology: str
    required_technologies: list[str] = Field(default_factory=list)
    prohibited_with: list[str] = Field(default_factory=list)
    required_assumptions: list[str] = Field(default_factory=list)
    supported: bool = True
    evidence_refs: list[str] = Field(default_factory=list)


class ArchitectureCandidate(StrictArchModel):
    candidate_id: str
    workspace_id: str
    project_id: str
    schema_version: str = ARCHITECTURE_SCHEMA_VERSION
    requirements_profile_id: str
    requirements_revision: int
    source_revision: str | None = None
    fingerprint: str = ""
    pattern_id: str
    pattern_version: str = "1.0.0"
    family: str
    title: str
    summary: str
    components: list[ArchitectureComponent] = Field(default_factory=list)
    relationships: list[ArchitectureRelationship] = Field(default_factory=list)
    deployment_topology: str
    preserved_resources: list[str] = Field(default_factory=list)
    required_changes: list[str] = Field(default_factory=list)
    prerequisites: list[ArchitecturePrerequisite] = Field(default_factory=list)
    constraint_evaluations: list[ArchitectureConstraintResult] = Field(default_factory=list)
    evidence: list[ArchitectureEvidence] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    assumptions: list[ArchitectureAssumption] = Field(default_factory=list)
    eligibility: Literal["ELIGIBLE", "CONDITIONAL", "REJECTED", "UNASSESSED", "STALE", "SUPERSEDED"] = "UNASSESSED"
    rejection_reasons: list[str] = Field(default_factory=list)
    eligible_for_m44: bool = False
    capability_maturity: dict[str, str] = Field(default_factory=dict)
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class CoverageSummary(StrictArchModel):
    catalogue_version: str = CATALOGUE_VERSION
    patterns_considered: int = 0
    patterns_unsupported: int = 0
    patterns_excluded_by_constraints: int = 0
    raw_combinations_examined: int = 0
    candidates_generated: int = 0
    duplicates_removed: int = 0
    candidates_eligible: int = 0
    candidates_conditional: int = 0
    candidates_rejected: int = 0
    candidates_omitted_due_to_limits: int = 0
    truncated: bool = False
    coverage_scope_note: str = (
        "Bounded deterministic generation over registered ArchitecturePattern catalogue; "
        "not an exhaustive enumeration of all possible real-world architectures."
    )


class ArchitectureGenerationRequest(StrictArchModel):
    workspace_id: str
    project_id: str
    requirements_revision: int | None = None
    max_candidates: int = Field(default=10, ge=1, le=25)
    include_rejected: bool = True


class ArchitectureGenerationResult(StrictArchModel):
    generation_id: str
    workspace_id: str
    project_id: str
    schema_version: str = ARCHITECTURE_SCHEMA_VERSION
    requirements_profile_id: str
    requirements_revision: int
    source_revision: str | None = None
    catalogue_version: str = CATALOGUE_VERSION
    policy_version: str = GENERATION_POLICY_VERSION
    created_at: int = Field(default_factory=lambda: int(time.time()))
    duration_ms: int = 0
    status: Literal[
        "COMPLETED",
        "COMPLETED_WITH_CONDITIONS",
        "NO_ELIGIBLE_CANDIDATES",
        "REQUIREMENTS_BLOCKED",
        "STALE",
        "TRUNCATED",
    ]
    eligible_candidates: list[ArchitectureCandidate] = Field(default_factory=list)
    conditional_candidates: list[ArchitectureCandidate] = Field(default_factory=list)
    rejected_candidates: list[ArchitectureCandidate] = Field(default_factory=list)
    unresolved_requirements: list[str] = Field(default_factory=list)
    research_requirements: list[str] = Field(default_factory=list)
    coverage: CoverageSummary
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class M44PipelineHandoff(StrictArchModel):
    handoff_version: str = HANDOFF_SCHEMA_VERSION
    generation_id: str
    candidate_id: str
    fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    source_revision: str | None = None
    application_roles: list[str] = Field(default_factory=list)
    runtime_requirements: list[str] = Field(default_factory=list)
    existing_ci_configs: list[str] = Field(default_factory=list)
    existing_deployment_configs: list[str] = Field(default_factory=list)
    required_build_artifacts: list[str] = Field(default_factory=list)
    test_capabilities: list[str] = Field(default_factory=list)
    deployment_targets: list[str] = Field(default_factory=list)
    infrastructure_dependencies: list[str] = Field(default_factory=list)
    preserved_resources: list[str] = Field(default_factory=list)
    prohibited_technologies: list[str] = Field(default_factory=list)
    required_technologies: list[str] = Field(default_factory=list)
    financial_constraints: dict[str, Any] = Field(default_factory=dict)
    security_constraints: list[str] = Field(default_factory=list)
    operational_prerequisites: list[str] = Field(default_factory=list)
    connected_capabilities: list[str] = Field(default_factory=list)
    eligibility: str
    remaining_unknowns: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


@dataclass
class _ProjectFacts:
    has_backend: bool
    has_frontend: bool
    is_static_frontend: bool
    has_ssr_frontend: bool
    has_worker: bool
    has_db: bool
    db_tech: str
    backend_tech: str
    frontend_tech: str
    has_dockerfile: bool
    has_compose: bool
    has_k8s_manifests: bool
    has_gha: bool
    has_jenkins: bool
    has_existing_vps: bool
    observed_files: list[str]
    ci_configs: list[str]
    deploy_configs: list[str]
    source_revision: str | None


def _extract_project_facts(
    snapshot: ProjectIntelligenceSnapshot,
    handoff: M43ArchitectureHandoff,
) -> _ProjectFacts:
    files = list(snapshot.files.keys())
    lower_files = [f.lower() for f in files]
    langs = {f.language for f in snapshot.files.values()}
    symbols = {
        s.name.lower() if hasattr(s, "name") else str(s).lower()
        for f in snapshot.files.values()
        for s in f.symbols
    }
    obs_text = " ".join(handoff.observed_stack).lower() + " " + handoff.objective.lower()

    has_dockerfile = any("dockerfile" in f for f in lower_files)
    has_compose = any("docker-compose" in f or "compose.yaml" in f or "compose.yml" in f for f in lower_files)
    has_k8s = any("k8s/" in f or "helm" in f or "deployment.yaml" in f or "kubernetes" in f for f in lower_files)
    has_gha = any(".github/workflows/" in f for f in lower_files)
    has_jenkins = any("jenkinsfile" in f for f in lower_files)

    has_backend = (
        "python" in langs
        or "fastapi" in obs_text
        or any("server" in f or "app.py" in f or "main.py" in f or "api" in f for f in lower_files)
        or "fastapi" in symbols
    )
    has_frontend = (
        "typescript" in langs
        or "javascript" in langs
        or any("package.json" in f or "next.config" in f or "index.html" in f for f in lower_files)
    )
    has_ssr = any("next.config" in f or "app/api/" in f or "ssr" in obs_text for f in lower_files)
    is_static_frontend = has_frontend and not has_backend and not has_ssr
    has_worker = any("worker" in f or "celery" in f or "queue" in f for f in lower_files) or "worker" in obs_text

    has_db = (
        "postgresql" in handoff.required_technologies
        or "postgres" in obs_text
        or any("postgres" in f or "schema.sql" in f or "alembic" in f or "store.py" in f for f in lower_files)
    )
    db_tech = "postgresql" if ("postgresql" in handoff.required_technologies or "postgres" in obs_text or has_db) else "sqlite"
    backend_tech = "fastapi" if ("fastapi" in obs_text or "python" in langs) else "python_service"
    frontend_tech = "nextjs" if any("next" in f for f in lower_files) or "next" in obs_text else "static_web"

    has_existing_vps = (
        "vps" in handoff.required_technologies
        or any("vps" in str(r.key).lower() or "vps" in str(r.value).lower() for r in handoff.hard_constraints)
        or "vps" in obs_text
    )

    ci_configs = [f for f in files if ".github/workflows/" in f.lower() or "jenkinsfile" in f.lower() or ".gitlab-ci" in f.lower()]
    deploy_configs = [
        f for f in files
        if any(k in f.lower() for k in ("dockerfile", "compose", "k8s", "helm", "terraform", ".tf", "nginx"))
    ]

    return _ProjectFacts(
        has_backend=has_backend,
        has_frontend=has_frontend,
        is_static_frontend=is_static_frontend,
        has_ssr_frontend=has_ssr,
        has_worker=has_worker,
        has_db=has_db,
        db_tech=db_tech,
        backend_tech=backend_tech,
        frontend_tech=frontend_tech,
        has_dockerfile=has_dockerfile,
        has_compose=has_compose,
        has_k8s_manifests=has_k8s,
        has_gha=has_gha,
        has_jenkins=has_jenkins,
        has_existing_vps=has_existing_vps,
        observed_files=files[:25],
        ci_configs=ci_configs,
        deploy_configs=deploy_configs,
        source_revision=snapshot.revision,
    )


def _expand_technologies(
    techs: set[str],
    *,
    knowledge: TechnologyKnowledgeStore | None = None,
    deployment_topology: str | None = None,
) -> set[str]:
    """Resolve scoped transitive dependencies via TechnologyKnowledgeStore and deployment context."""
    store = knowledge or build_seed_knowledge_store()
    expanded = set(techs)
    changed = True
    while changed:
        changed = False
        for t in list(expanded):
            rec = store.lookup(t)
            cat = rec.get("category") if isinstance(rec, dict) else getattr(rec, "category", None)
            compat = (rec.get("compatible_with") or []) if isinstance(rec, dict) else getattr(rec, "compatible_with", [])
            if rec is not None and cat in {"kubernetes_pkg", "gitops"} and "kubernetes" in compat:
                if "kubernetes" not in expanded:
                    expanded.add("kubernetes")
                    changed = True
            if t == "docker_compose" and "docker" not in expanded:
                expanded.add("docker")
                changed = True
            if deployment_topology == "kubernetes_cluster" and t in {"eks", "gke", "aks"}:
                if "kubernetes" not in expanded:
                    expanded.add("kubernetes")
                    changed = True
            for dep in TRANSITIVE_TECH_DEPENDENCIES.get(t, set()):
                if rec is None and dep not in expanded:
                    expanded.add(dep)
                    changed = True
    return expanded


def validate_candidate_topology(candidate: ArchitectureCandidate) -> list[str]:
    """Validate component IDs and relationship references."""
    errors: list[str] = []
    ids = [c.component_id for c in candidate.components]
    if len(ids) != len(set(ids)):
        errors.append("Duplicate component_id detected in candidate topology.")
    id_set = set(ids)
    for rel in candidate.relationships:
        if rel.source_id not in id_set or rel.target_id not in id_set:
            errors.append(f"Relationship {rel.rel_id} references unknown component ({rel.source_id} -> {rel.target_id}).")
    return errors


def compute_candidate_fingerprint(candidate: ArchitectureCandidate) -> str:
    """Compute canonical semantic fingerprint excluding incidental presentation fields."""
    comp_sig = sorted(
        (
            c.logical_role,
            c.technology,
            c.deployment_environment,
            c.status,
            c.version_constraint or "",
            tuple(sorted(c.security_constraints)),
        )
        for c in candidate.components
    )
    id_to_role = {c.component_id: f"{c.logical_role}:{c.technology}" for c in candidate.components}
    rel_sig = sorted(
        (
            id_to_role.get(r.source_id, r.source_id),
            id_to_role.get(r.target_id, r.target_id),
            r.relationship_type,
        )
        for r in candidate.relationships
    )
    payload = {
        "family": candidate.family,
        "topology": candidate.deployment_topology,
        "components": comp_sig,
        "relationships": rel_sig,
        "preserved": sorted(candidate.preserved_resources),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def evaluate_candidate_constraints(
    candidate: ArchitectureCandidate,
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> tuple[
    list[ArchitectureConstraintResult],
    Literal["ELIGIBLE", "CONDITIONAL", "REJECTED"],
    list[str],
    list[str],
]:
    """Generalized deterministic constraint evaluator consuming M42 canonical contracts."""
    results: list[ArchitectureConstraintResult] = []
    rejection_reasons: list[str] = []
    unknowns: list[str] = list(candidate.unknowns)

    direct_techs = {c.technology.lower() for c in candidate.components}
    all_techs = _expand_technologies(
        direct_techs,
        knowledge=knowledge,
        deployment_topology=candidate.deployment_topology,
    )
    topology_errors = validate_candidate_topology(candidate)
    if topology_errors:
        rejection_reasons.extend(topology_errors)

    # 1. Evaluate explicit prohibited technologies
    for p_tech in handoff.prohibited_technologies:
        p_low = p_tech.lower()
        if p_low in all_techs:
            msg = f"Violates prohibition on '{p_tech}' (present directly or via transitive dependency)."
            results.append(ArchitectureConstraintResult(
                requirement_id=f"prohibit_{p_low}",
                candidate_id=candidate.candidate_id,
                status="VIOLATED",
                evidence=[f"candidate_technologies:{sorted(all_techs)}"],
                explanation=msg,
                blocking=True,
            ))
            rejection_reasons.append(msg)
        else:
            results.append(ArchitectureConstraintResult(
                requirement_id=f"prohibit_{p_low}",
                candidate_id=candidate.candidate_id,
                status="SATISFIED",
                evidence=[f"candidate_technologies:{sorted(all_techs)}"],
                explanation=f"Candidate does not use prohibited technology '{p_tech}'.",
                blocking=False,
            ))

    # 2. Evaluate explicit required technologies
    for r_tech in handoff.required_technologies:
        r_low = r_tech.lower()
        if r_low == "vps":
            if candidate.deployment_topology in {"single_vps", "existing_infrastructure"}:
                results.append(ArchitectureConstraintResult(
                    requirement_id="require_vps",
                    candidate_id=candidate.candidate_id,
                    status="SATISFIED",
                    evidence=[f"topology:{candidate.deployment_topology}"],
                    explanation="Uses existing/single VPS deployment topology.",
                ))
            else:
                msg = f"Violates required VPS infrastructure (topology is '{candidate.deployment_topology}')."
                results.append(ArchitectureConstraintResult(
                    requirement_id="require_vps",
                    candidate_id=candidate.candidate_id,
                    status="VIOLATED",
                    explanation=msg,
                    blocking=True,
                ))
                rejection_reasons.append(msg)
            continue

        if r_low in all_techs or any(r_low in p.lower() for p in candidate.preserved_resources):
            results.append(ArchitectureConstraintResult(
                requirement_id=f"require_{r_low}",
                candidate_id=candidate.candidate_id,
                status="SATISFIED",
                evidence=[f"candidate_technologies:{sorted(all_techs)}"],
                explanation=f"Includes required technology '{r_tech}'.",
            ))
        else:
            known = knowledge.lookup(r_low)
            cat = None
            if isinstance(known, dict):
                cat = known.get("category")
                if not cat and known.get("records"):
                    first_rec = known["records"][0]
                    cat = first_rec.get("category") if isinstance(first_rec, dict) else getattr(first_rec, "category", None)
            elif known is not None:
                cat = getattr(known, "category", None)
            if cat == "ci_cd" or r_low in {"github_actions", "jenkins", "gitlab_ci", "tekton", "azure_pipelines"}:
                results.append(ArchitectureConstraintResult(
                    requirement_id=f"require_{r_low}",
                    candidate_id=candidate.candidate_id,
                    status="NOT_APPLICABLE",
                    evidence=[f"ci_cd_technology:{r_low}"],
                    explanation=f"CI/CD requirement '{r_tech}' is evaluated during M44 pipeline enumeration.",
                ))
                continue
            msg = f"Missing required technology '{r_tech}'."
            results.append(ArchitectureConstraintResult(
                requirement_id=f"require_{r_low}",
                candidate_id=candidate.candidate_id,
                status="VIOLATED",
                evidence=[f"knowledge_known:{known is not None}"],
                explanation=msg,
                blocking=True,
            ))
            rejection_reasons.append(msg)

    # 3. Evaluate structured hard constraints (preservation, budget, region, version, unknown keys)
    budget_cap = handoff.normalized_budget.as_decimal()
    for req in handoff.hard_constraints:
        key_low = req.key.lower()
        val_text = str(req.value).lower() if req.value is not None else req.description.lower()

        if key_low in {"prohibited_technology", "required_technology"}:
            continue

        if "preserve" in key_low or "existing_db" in key_low or "preserve existing database" in req.description.lower():
            replaces_db = any(c.logical_role == "database" and c.status == "proposed" for c in candidate.components)
            if replaces_db:
                msg = "Proposes replacing an existing database without authorization."
                results.append(ArchitectureConstraintResult(
                    requirement_id=req.req_id,
                    candidate_id=candidate.candidate_id,
                    status="VIOLATED",
                    explanation=msg,
                    blocking=True,
                ))
                rejection_reasons.append(msg)
            else:
                results.append(ArchitectureConstraintResult(
                    requirement_id=req.req_id,
                    candidate_id=candidate.candidate_id,
                    status="SATISFIED",
                    evidence=candidate.preserved_resources,
                    explanation="Preserves existing database resource.",
                ))
        elif "budget" in key_low or "cost" in key_low or "spending" in key_low:
            uses_new_paid = any(
                c.status == "proposed" and c.deployment_environment in {"managed_cloud", "managed_paas", "managed_k8s"}
                for c in candidate.components
            )
            if budget_cap is not None and budget_cap == Decimal("0") and uses_new_paid:
                msg = "Violates zero additional monthly cost constraint by introducing new managed infrastructure."
                results.append(ArchitectureConstraintResult(
                    requirement_id=req.req_id,
                    candidate_id=candidate.candidate_id,
                    status="VIOLATED",
                    explanation=msg,
                    blocking=True,
                ))
                rejection_reasons.append(msg)
            elif budget_cap is not None and budget_cap == Decimal("0"):
                reason = "Existing infrastructure capacity and recurring network/storage charges are not yet verified."
                unknowns.append(reason)
                results.append(ArchitectureConstraintResult(
                    requirement_id=req.req_id,
                    candidate_id=candidate.candidate_id,
                    status="UNKNOWN",
                    explanation=reason,
                    blocking=False,
                ))
            else:
                results.append(ArchitectureConstraintResult(
                    requirement_id=req.req_id,
                    candidate_id=candidate.candidate_id,
                    status="UNKNOWN",
                    explanation="Exact provider pricing requires M47 pricing verification.",
                    blocking=False,
                ))
                unknowns.append("Cloud/hosting pricing remains unverified until M47.")
        elif any(k in key_low for k in ("region", "memory", "cpu", "storage", "version", "windows", "security", "compliance")):
            reason = f"Hard constraint '{req.key}' ({req.description}) requires environment/runtime verification."
            unknowns.append(reason)
            results.append(ArchitectureConstraintResult(
                requirement_id=req.req_id,
                candidate_id=candidate.candidate_id,
                status="UNKNOWN",
                explanation=reason,
                blocking=False,
            ))
        elif "incompatible" in key_low or "impossible" in val_text:
            msg = f"Unsatisfied hard constraint '{req.key}': {req.description}"
            results.append(ArchitectureConstraintResult(
                requirement_id=req.req_id,
                candidate_id=candidate.candidate_id,
                status="VIOLATED",
                explanation=msg,
                blocking=True,
            ))
            rejection_reasons.append(msg)
        else:
            reason = f"Unsupported hard constraint '{req.key}' cannot be silently treated as satisfied."
            unknowns.append(reason)
            results.append(ArchitectureConstraintResult(
                requirement_id=req.req_id,
                candidate_id=candidate.candidate_id,
                status="UNKNOWN",
                explanation=reason,
                blocking=False,
            ))

    # 4. Evaluate budget cap even if not duplicated in hard_constraints
    if budget_cap is not None and budget_cap == Decimal("0") and not any(
        "budget" in r.requirement_id or "cost" in r.requirement_id for r in results
    ):
        uses_new_paid = any(
            c.status == "proposed" and c.deployment_environment in {"managed_cloud", "managed_paas", "managed_k8s"}
            for c in candidate.components
        )
        if uses_new_paid:
            msg = "Violates zero additional monthly budget by requiring new managed hosting."
            results.append(ArchitectureConstraintResult(
                requirement_id="normalized_budget_zero",
                candidate_id=candidate.candidate_id,
                status="VIOLATED",
                explanation=msg,
                blocking=True,
            ))
            rejection_reasons.append(msg)
        else:
            reason = "Zero incremental budget depends on unverified existing VPS capacity."
            unknowns.append(reason)
            results.append(ArchitectureConstraintResult(
                requirement_id="normalized_budget_zero",
                candidate_id=candidate.candidate_id,
                status="UNKNOWN",
                explanation=reason,
                blocking=False,
            ))

    # Check static frontend incompatible with SSR requirement
    if facts.has_ssr_frontend and candidate.pattern_id == "static_frontend_hosting":
        msg = "Static-only frontend hosting cannot run required Next.js server-side features."
        results.append(ArchitectureConstraintResult(
            requirement_id="ssr_runtime_support",
            candidate_id=candidate.candidate_id,
            status="VIOLATED",
            explanation=msg,
            blocking=True,
        ))
        rejection_reasons.append(msg)

    # Check capability maturity / prerequisites
    has_missing_prereq = any(
        p.availability_state in {"REQUIRES_PREREQUISITES", "UNKNOWN", "BLOCKED_BY_POLICY"}
        for p in candidate.prerequisites
    )
    has_unknown_constraint = any(r.status == "UNKNOWN" for r in results)

    dedup_unknowns = list(dict.fromkeys(unknowns))
    if rejection_reasons:
        eligibility: Literal["ELIGIBLE", "CONDITIONAL", "REJECTED"] = "REJECTED"
    elif has_unknown_constraint or has_missing_prereq or dedup_unknowns:
        eligibility = "CONDITIONAL"
    else:
        eligibility = "ELIGIBLE"

    return results, eligibility, list(dict.fromkeys(rejection_reasons)), dedup_unknowns


PatternBuilder = Callable[
    [M43ArchitectureHandoff, _ProjectFacts, TechnologyKnowledgeStore, UniversalCapabilityRegistry],
    ArchitectureCandidate | None,
]


class ArchitecturePatternRegistry:
    """Extensible reviewed architecture pattern catalogue."""

    def __init__(self, version: str = CATALOGUE_VERSION) -> None:
        self.version = version
        self._patterns: dict[str, ArchitecturePattern] = {}
        self._builders: dict[str, PatternBuilder] = {}

    def register(self, pattern: ArchitecturePattern, builder: PatternBuilder | None = None) -> None:
        self._patterns[pattern.pattern_id] = pattern
        if builder is not None:
            self._builders[pattern.pattern_id] = builder

    def list_patterns(self) -> list[ArchitecturePattern]:
        return list(self._patterns.values())

    def get_builder(self, pattern_id: str) -> PatternBuilder | None:
        return self._builders.get(pattern_id)


def _prereqs_for_techs(
    techs: list[str],
    connected: set[str],
    capabilities: UniversalCapabilityRegistry,
) -> tuple[list[ArchitecturePrerequisite], dict[str, str]]:
    prereqs: list[ArchitecturePrerequisite] = []
    maturity_map: dict[str, str] = {}
    for tech in techs:
        caps = capabilities.list_all(technology=tech)
        mat = caps[0].maturity if caps else "T0"
        maturity_map[tech] = mat
        cap_id = caps[0].capability_id if caps else None
        is_conn = tech in connected or (tech == "github_actions" and "github" in connected)
        prereqs.append(ArchitecturePrerequisite(
            prereq_id=f"prereq_{tech}",
            kind="connector_or_runtime",
            technology=tech,
            capability_id=cap_id,
            description=f"Verify {tech} runtime/connector access before execution.",
            availability_state="CURRENTLY_EXECUTABLE" if is_conn else "REQUIRES_PREREQUISITES",
            connector_available=is_conn,
            authorized=is_conn,
        ))
    return prereqs, maturity_map


def _build_vps_compose(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    if facts.is_static_frontend:
        return None
    cid = f"cand_vps_compose_{uuid.uuid4().hex[:8]}"
    comps: list[ArchitectureComponent] = []
    rels: list[ArchitectureRelationship] = []

    comps.append(ArchitectureComponent(
        component_id="vm_vps",
        logical_role="virtual_machine",
        technology="vps",
        deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
        status="preserved" if facts.has_existing_vps else "proposed",
        source_evidence=facts.observed_files[:3],
        verification_state="OBSERVED" if facts.has_existing_vps else "REQUIRES_PREREQUISITES",
    ))
    comps.append(ArchitectureComponent(
        component_id="rt_docker",
        logical_role="container_runtime",
        technology="docker_compose",
        deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
        status="preserved" if facts.has_compose else "proposed",
        source_evidence=[f for f in facts.deploy_configs if "compose" in f.lower()],
        dependencies=["vm_vps"],
    ))
    rels.append(ArchitectureRelationship(
        rel_id="rel_vps_compose",
        source_id="rt_docker",
        target_id="vm_vps",
        relationship_type="deployment_containment",
        description="Docker Compose runs on the VPS host.",
    ))
    if facts.has_backend:
        comps.append(ArchitectureComponent(
            component_id="app_backend",
            logical_role="backend_application",
            technology=facts.backend_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="existing",
            source_evidence=facts.observed_files[:5],
            dependencies=["rt_docker"],
            verification_state="OBSERVED",
        ))
        rels.append(ArchitectureRelationship(
            rel_id="rel_be_compose",
            source_id="app_backend",
            target_id="rt_docker",
            relationship_type="runtime_dependency",
            description="Backend service runs as a Compose container.",
        ))
    if facts.has_frontend:
        comps.append(ArchitectureComponent(
            component_id="app_frontend",
            logical_role="frontend_application",
            technology=facts.frontend_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="existing",
            source_evidence=facts.observed_files[:5],
            dependencies=["rt_docker"],
            verification_state="OBSERVED",
        ))
        if facts.has_backend:
            rels.append(ArchitectureRelationship(
                rel_id="rel_fe_be",
                source_id="app_frontend",
                target_id="app_backend",
                relationship_type="data_flow",
                description="Frontend calls Backend API over internal Compose network.",
            ))
    if facts.has_db:
        comps.append(ArchitectureComponent(
            component_id="db_primary",
            logical_role="database",
            technology=facts.db_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="preserved",
            source_evidence=facts.observed_files[:3],
            verification_state="OBSERVED",
        ))
        if facts.has_backend:
            rels.append(ArchitectureRelationship(
                rel_id="rel_be_db",
                source_id="app_backend",
                target_id="db_primary",
                relationship_type="data_flow",
                description="Backend reads and writes preserved PostgreSQL database.",
            ))

    prereqs, maturity = _prereqs_for_techs(["ssh", "docker"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=facts.source_revision,
        pattern_id="single_vps_compose",
        family="single_vps_containerized",
        title="Existing VPS with Docker Compose",
        summary="Runs application services in Docker Compose on the VPS while preserving existing database resources.",
        components=comps,
        relationships=rels,
        deployment_topology="single_vps",
        preserved_resources=(["existing_vps"] if facts.has_existing_vps else []) + ([facts.db_tech] if facts.has_db else []) + facts.deploy_configs,
        required_changes=([] if facts.has_compose else ["Add compose.yaml service definitions"]),
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_snap_compose",
            kind="source_snapshot",
            ref=facts.source_revision or "current_snapshot",
            summary=f"Observed {len(facts.observed_files)} project files and {len(facts.deploy_configs)} deployment configs.",
            source_revision=facts.source_revision,
        )],
        unknowns=["VPS CPU/memory capacity and Docker daemon availability require host verification."],
        assumptions=[ArchitectureAssumption(
            assumption_id="asm_vps_docker",
            statement="Existing VPS has sufficient RAM/CPU for containerized services.",
            impact="Determines whether zero-additional-cost VPS hosting is viable.",
        )],
        capability_maturity=maturity,
    )


def _build_vps_native(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    if facts.is_static_frontend:
        return None
    cid = f"cand_vps_native_{uuid.uuid4().hex[:8]}"
    comps: list[ArchitectureComponent] = [
        ArchitectureComponent(
            component_id="vm_vps",
            logical_role="virtual_machine",
            technology="vps",
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="preserved" if facts.has_existing_vps else "proposed",
            verification_state="OBSERVED" if facts.has_existing_vps else "REQUIRES_PREREQUISITES",
        ),
        ArchitectureComponent(
            component_id="proxy_nginx",
            logical_role="reverse_proxy",
            technology="nginx",
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="proposed",
            dependencies=["vm_vps"],
        ),
    ]
    rels: list[ArchitectureRelationship] = [
        ArchitectureRelationship(
            rel_id="rel_proxy_vps",
            source_id="proxy_nginx",
            target_id="vm_vps",
            relationship_type="deployment_containment",
            description="Reverse proxy runs on the VPS host.",
        ),
    ]
    if facts.has_backend:
        comps.append(ArchitectureComponent(
            component_id="app_backend",
            logical_role="backend_application",
            technology=facts.backend_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="existing",
            dependencies=["vm_vps"],
            verification_state="OBSERVED",
        ))
        rels.append(ArchitectureRelationship(
            rel_id="rel_proxy_be",
            source_id="proxy_nginx",
            target_id="app_backend",
            relationship_type="network_dependency",
            description="Reverse proxy routes API traffic to native backend process.",
        ))
    if facts.has_frontend:
        comps.append(ArchitectureComponent(
            component_id="app_frontend",
            logical_role="frontend_application",
            technology=facts.frontend_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="existing",
            dependencies=["vm_vps"],
            verification_state="OBSERVED",
        ))
    if facts.has_db:
        comps.append(ArchitectureComponent(
            component_id="db_primary",
            logical_role="database",
            technology=facts.db_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "vps",
            status="preserved",
            verification_state="OBSERVED",
        ))
        if facts.has_backend:
            rels.append(ArchitectureRelationship(
                rel_id="rel_be_db",
                source_id="app_backend",
                target_id="db_primary",
                relationship_type="data_flow",
                description="Backend connects to preserved local/existing database.",
            ))

    prereqs, maturity = _prereqs_for_techs(["ssh"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=facts.source_revision,
        pattern_id="single_vps_native",
        family="single_vps_native",
        title="Existing VPS with Native Services",
        summary="Runs services natively under process supervision behind Nginx without requiring Docker or Kubernetes.",
        components=comps,
        relationships=rels,
        deployment_topology="single_vps",
        preserved_resources=(["existing_vps"] if facts.has_existing_vps else []) + ([facts.db_tech] if facts.has_db else []),
        required_changes=["Configure systemd process supervision and Nginx reverse proxy"],
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_snap_native",
            kind="source_snapshot",
            ref=facts.source_revision or "current_snapshot",
            summary="Derived from observed application stack without container dependency.",
            source_revision=facts.source_revision,
        )],
        unknowns=["Target VPS OS version and available RAM remain unverified."],
        assumptions=[ArchitectureAssumption(
            assumption_id="asm_native_os",
            statement="Host OS provides compatible Python/Node runtimes and systemd.",
            impact="Required for native non-containerized execution.",
        )],
        capability_maturity=maturity,
    )


def _build_static_frontend(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    if not facts.has_frontend or facts.has_backend:
        return None
    cid = f"cand_static_{uuid.uuid4().hex[:8]}"
    comps = [
        ArchitectureComponent(
            component_id="app_static",
            logical_role="static_hosting",
            technology="static_web",
            deployment_environment="static_cdn",
            status="existing",
            source_evidence=facts.observed_files[:3],
            verification_state="OBSERVED",
        )
    ]
    prereqs, maturity = _prereqs_for_techs(["github"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=facts.source_revision,
        pattern_id="static_frontend_hosting",
        family="static_frontend",
        title="Static Frontend Hosting",
        summary="Serves static web assets directly without unnecessary backend, database, or Kubernetes components.",
        components=comps,
        relationships=[],
        deployment_topology="static_hosting",
        preserved_resources=facts.ci_configs,
        required_changes=["Configure static asset build output directory"],
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_static",
            kind="source_snapshot",
            ref=facts.source_revision or "current_snapshot",
            summary="Frontend-only repository detected; no database or orchestration needed.",
            source_revision=facts.source_revision,
        )],
        capability_maturity=maturity,
    )


def _build_split_managed(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    if not (facts.has_frontend and facts.has_backend):
        return None
    cid = f"cand_split_{uuid.uuid4().hex[:8]}"
    comps = [
        ArchitectureComponent(
            component_id="fe_managed",
            logical_role="managed_application_platform",
            technology=facts.frontend_tech,
            deployment_environment="managed_paas",
            status="proposed",
        ),
        ArchitectureComponent(
            component_id="be_managed",
            logical_role="managed_application_platform",
            technology=facts.backend_tech,
            deployment_environment="managed_paas",
            status="proposed",
        ),
    ]
    rels = [
        ArchitectureRelationship(
            rel_id="rel_split_fe_be",
            source_id="fe_managed",
            target_id="be_managed",
            relationship_type="data_flow",
            description="Managed frontend invokes managed backend API over HTTPS.",
        )
    ]
    if facts.has_db:
        comps.append(ArchitectureComponent(
            component_id="db_primary",
            logical_role="database",
            technology=facts.db_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "managed_cloud",
            status="preserved" if facts.has_existing_vps else "proposed",
        ))
        rels.append(ArchitectureRelationship(
            rel_id="rel_split_be_db",
            source_id="be_managed",
            target_id="db_primary",
            relationship_type="data_flow",
            description="Backend connects to database.",
        ))
    prereqs, maturity = _prereqs_for_techs(["github"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=facts.source_revision,
        pattern_id="split_frontend_backend",
        family="split_managed_hosting",
        title="Split Frontend and Backend Hosting",
        summary="Deploys frontend and backend independently on managed application platforms.",
        components=comps,
        relationships=rels,
        deployment_topology="split_managed",
        preserved_resources=[facts.db_tech] if (facts.has_db and facts.has_existing_vps) else [],
        required_changes=["Configure CORS and managed platform environment variables"],
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_split",
            kind="source_snapshot",
            ref=facts.source_revision or "current_snapshot",
            summary="Full-stack frontend + backend structure eligible for split hosting.",
            source_revision=facts.source_revision,
        )],
        unknowns=["Managed hosting pricing and free-tier limits require M47 verification."],
        capability_maturity=maturity,
    )


def _build_kubernetes_gitops(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    if facts.is_static_frontend:
        return None
    cid = f"cand_k8s_{uuid.uuid4().hex[:8]}"
    comps = [
        ArchitectureComponent(
            component_id="orch_k8s",
            logical_role="orchestration_environment",
            technology="kubernetes",
            deployment_environment="managed_k8s",
            status="preserved" if facts.has_k8s_manifests else "proposed",
            source_evidence=[f for f in facts.deploy_configs if "k8s" in f.lower() or "helm" in f.lower()],
        ),
        ArchitectureComponent(
            component_id="gitops_argocd",
            logical_role="artifact_registry",
            technology="argocd",
            deployment_environment="managed_k8s",
            status="proposed",
            dependencies=["orch_k8s"],
        ),
    ]
    rels = [
        ArchitectureRelationship(
            rel_id="rel_argo_k8s",
            source_id="gitops_argocd",
            target_id="orch_k8s",
            relationship_type="operational_dependency",
            description="Argo CD reconciles manifests onto Kubernetes cluster.",
        )
    ]
    if facts.has_backend:
        comps.append(ArchitectureComponent(
            component_id="app_backend",
            logical_role="backend_application",
            technology=facts.backend_tech,
            deployment_environment="managed_k8s",
            status="existing",
            dependencies=["orch_k8s"],
        ))
    if facts.has_db:
        comps.append(ArchitectureComponent(
            component_id="db_primary",
            logical_role="database",
            technology=facts.db_tech,
            deployment_environment="existing_vps" if facts.has_existing_vps else "managed_k8s",
            status="preserved" if facts.has_existing_vps else "proposed",
        ))
    prereqs, maturity = _prereqs_for_techs(["kubernetes", "github"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=facts.source_revision,
        pattern_id="kubernetes_gitops",
        family="kubernetes_gitops",
        title="Kubernetes with GitOps Reconciliation",
        summary="Deploys containerized workloads on Kubernetes reconciled via Argo CD.",
        components=comps,
        relationships=rels,
        deployment_topology="kubernetes_cluster",
        preserved_resources=[facts.db_tech] if facts.has_db else [],
        required_changes=["Provision Kubernetes cluster and Helm/Argo CD manifests"],
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_k8s",
            kind="technology_knowledge",
            ref="kubernetes",
            summary="Kubernetes + Argo CD compatibility verified in TechnologyKnowledgeStore.",
        )],
        unknowns=["Cluster access and recurring cluster costs are unverified."],
        capability_maturity=maturity,
    )


def _dataops_signals(handoff: M43ArchitectureHandoff) -> tuple[bool, bool, bool]:
    """Detect DataOps/MLOps intent. Explicit structured requirements are authoritative over heuristics."""
    if handoff.dataops is not None:
        d = handoff.dataops
        return True, d.kind == "mlops", d.execution_mode == "streaming"
    parts = [handoff.objective]
    parts.extend(f"{r.key} {r.description} {r.value or ''}" for r in handoff.hard_constraints + handoff.soft_preferences)
    text = " ".join(parts).lower()
    techs = {t.lower() for t in handoff.required_technologies + handoff.preferred_technologies}
    mlops = "mlops" in techs or any(w in text for w in (
        "mlops", "machine learning", "model training", "model evaluation", "inference", "feature engineering", "training data",
    ))
    dataops = mlops or "mage" in techs or any(w in text for w in (
        "data pipeline", "etl", "elt", "ingest", "dataops", "data quality", "data warehouse", "csv", "schema validation",
    ))
    streaming = any(w in text for w in ("streaming", "real-time", "realtime", "kafka", "kinesis", "continuous processing"))
    return dataops, mlops, streaming


def _build_mage_dataops(
    handoff: M43ArchitectureHandoff,
    facts: _ProjectFacts,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
) -> ArchitectureCandidate | None:
    """Optional Mage OSS candidate. Inapplicable to non-DataOps/MLOps and to streaming-only workloads."""
    is_dataops, is_mlops, streaming = _dataops_signals(handoff)
    if not is_dataops or streaming:
        return None
    cid = f"cand_mage_{'mlops' if is_mlops else 'dataops'}_{uuid.uuid4().hex[:8]}"
    comps: list[ArchitectureComponent] = [ArchitectureComponent(
        component_id="mage_orchestrator", logical_role="data_pipeline_orchestrator", technology="mage",
        deployment_environment="mage_runtime", status="proposed", verification_state="REQUIRES_PREREQUISITES",
    )]
    if is_mlops:
        block_roles = [
            ("prep", "data_preparation"), ("train", "model_training"), ("eval", "model_evaluation"),
            ("artifact", "model_artifact_store"), ("batch", "batch_inference"),
        ]
    else:
        block_roles = [
            ("ingest", "data_ingestion"), ("schema", "schema_validation"), ("transform", "data_transformation"),
            ("load", "data_loading"), ("quality", "data_quality"),
        ]
    rels: list[ArchitectureRelationship] = []
    for suffix, role in block_roles:
        comp_id = f"mage_{suffix}"
        comps.append(ArchitectureComponent(
            component_id=comp_id, logical_role=role, technology="mage", deployment_environment="mage_runtime",
            status="proposed", dependencies=["mage_orchestrator"], verification_state="REQUIRES_PREREQUISITES",
        ))
        rels.append(ArchitectureRelationship(
            rel_id=f"rel_{comp_id}", source_id=comp_id, target_id="mage_orchestrator",
            relationship_type="operational_dependency", description="Executes as a Mage pipeline block.",
        ))
    prereqs, maturity = _prereqs_for_techs(["mage"], set(handoff.connected_capabilities), capabilities)
    return ArchitectureCandidate(
        candidate_id=cid,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_profile_id=f"reqprof_{handoff.project_id}_r{handoff.requirements_revision}",
        requirements_revision=handoff.requirements_revision,
        source_revision=handoff.source_revision,
        pattern_id="dataops_mage_pipeline",
        family="dataops_pipeline",
        title="Mage MLOps Pipeline" if is_mlops else "Mage DataOps Pipeline",
        summary="Batch data/ML pipeline orchestrated by Mage OSS blocks with an authorized API connection.",
        components=comps,
        relationships=rels,
        deployment_topology="mlops_pipeline" if is_mlops else "data_pipeline",
        preserved_resources=[],
        required_changes=[
            "Provision a Mage OSS runtime and record a verified Mage API connection.",
            "Authorize the exact pipeline for inspection and, separately, for governed execution.",
        ],
        prerequisites=prereqs,
        evidence=[ArchitectureEvidence(
            evidence_id="ev_mage_intent", kind="requirement", ref=handoff.revision_digest,
            summary="Reviewed requirements indicate a Mage-eligible batch DataOps/MLOps pipeline.",
            source_revision=handoff.source_revision,
        )],
        unknowns=["Mage OSS runtime availability, execution cost and per-pipeline authorization are unverified until provisioned."],
        assumptions=[ArchitectureAssumption(
            assumption_id="asm_mage_batch",
            statement="Workload is batch-oriented and expressible with Mage OSS blocks.",
            impact="Streaming-only workloads are excluded from this candidate.",
        )],
        capability_maturity=maturity,
    )


def build_default_pattern_registry() -> ArchitecturePatternRegistry:
    reg = ArchitecturePatternRegistry(version=CATALOGUE_VERSION)
    reg.register(
        ArchitecturePattern(
            pattern_id="single_vps_compose",
            family="single_vps_containerized",
            title="Existing VPS with Docker Compose",
            description="Containerized services on a single/existing VPS using Docker Compose.",
            supported_project_types=["backend", "fullstack", "multi_service"],
            required_roles=["virtual_machine", "container_runtime"],
            optional_roles=["database", "reverse_proxy"],
            default_topology="single_vps",
            required_technologies=["docker_compose"],
            supported=True,
        ),
        _build_vps_compose,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="single_vps_native",
            family="single_vps_native",
            title="Existing VPS with Native Services",
            description="Native OS processes with Nginx reverse proxy on a single/existing VPS.",
            supported_project_types=["backend", "fullstack"],
            required_roles=["virtual_machine", "reverse_proxy"],
            optional_roles=["database"],
            default_topology="single_vps",
            required_technologies=["nginx"],
            supported=True,
        ),
        _build_vps_native,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="static_frontend_hosting",
            family="static_frontend",
            title="Static Frontend Hosting",
            description="Lightweight static asset hosting for frontend-only projects.",
            supported_project_types=["static_frontend"],
            required_roles=["static_hosting"],
            default_topology="static_hosting",
            supported=True,
        ),
        _build_static_frontend,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="split_frontend_backend",
            family="split_managed_hosting",
            title="Split Frontend and Backend Hosting",
            description="Independent managed hosting for frontend and backend services.",
            supported_project_types=["fullstack"],
            required_roles=["managed_application_platform"],
            optional_roles=["database"],
            default_topology="split_managed",
            supported=True,
        ),
        _build_split_managed,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="kubernetes_gitops",
            family="kubernetes_gitops",
            title="Kubernetes with GitOps Reconciliation",
            description="Declarative Kubernetes deployment reconciled by Argo CD.",
            supported_project_types=["backend", "fullstack", "multi_service"],
            required_roles=["orchestration_environment"],
            optional_roles=["database", "artifact_registry"],
            default_topology="kubernetes_cluster",
            required_technologies=["kubernetes", "argocd"],
            supported=True,
        ),
        _build_kubernetes_gitops,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="dataops_mage_pipeline",
            family="dataops_pipeline",
            title="Mage DataOps/MLOps Pipeline",
            description="Optional batch data/ML pipeline orchestrated by Mage OSS blocks (requires a verified connection).",
            supported_project_types=["dataops", "mlops"],
            required_roles=["data_pipeline_orchestrator"],
            default_topology="data_pipeline",
            required_technologies=["mage"],
            supported=True,
        ),
        _build_mage_dataops,
    )
    reg.register(
        ArchitecturePattern(
            pattern_id="serverless_api",
            family="serverless",
            title="Serverless Function Execution",
            description="FaaS event-driven serverless execution (unsupported in M43 local engine).",
            supported_project_types=["backend"],
            required_roles=["serverless_execution"],
            default_topology="serverless",
            supported=False,
        ),
        None,
    )
    return reg


def generate_architecture_candidates(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    *,
    request: ArchitectureGenerationRequest | None = None,
    pattern_registry: ArchitecturePatternRegistry | None = None,
    knowledge_store: TechnologyKnowledgeStore | None = None,
    capability_registry: UniversalCapabilityRegistry | None = None,
) -> ArchitectureGenerationResult:
    """Deterministically generate, validate, deduplicate, and account for architecture candidates."""
    t0 = time.monotonic()
    req = request or ArchitectureGenerationRequest(workspace_id=profile.workspace_id, project_id=profile.project_id)
    reg = pattern_registry or build_default_pattern_registry()
    knowledge = knowledge_store or build_seed_knowledge_store()
    capabilities = capability_registry or build_default_capability_registry()
    handoff = export_m43_handoff(profile)
    gen_id = f"archgen_{uuid.uuid4().hex[:12]}"

    if profile.readiness.status in {"CONFLICTED", "BLOCKED_BY_CONFLICT"}:
        return ArchitectureGenerationResult(
            generation_id=gen_id,
            workspace_id=profile.workspace_id,
            project_id=profile.project_id,
            requirements_profile_id=profile.profile_id,
            requirements_revision=profile.revision,
            source_revision=snapshot.revision,
            catalogue_version=reg.version,
            duration_ms=int((time.monotonic() - t0) * 1000),
            status="REQUIREMENTS_BLOCKED",
            unresolved_requirements=[c.explanation for c in profile.conflicts if c.blocking],
            coverage=CoverageSummary(catalogue_version=reg.version),
        )

    facts = _extract_project_facts(snapshot, handoff)
    patterns = reg.list_patterns()

    # Reuse existing PipelineSynthesizer constraints check as cross-check bridge
    _ = PipelineSynthesizer().synthesize(
        constraints=apply_to_pipeline_constraints(profile),
        has_docker=facts.has_dockerfile or facts.has_compose,
        is_static_frontend_only=facts.is_static_frontend,
    )

    eligible: list[ArchitectureCandidate] = []
    conditional: list[ArchitectureCandidate] = []
    rejected: list[ArchitectureCandidate] = []
    seen_fingerprints: set[str] = set()
    duplicates_removed = 0
    unsupported_count = 0
    excluded_by_constraints = 0
    omitted_due_to_limits = 0
    raw_examined = 0
    research_reqs: set[str] = set()

    for pat in patterns:
        raw_examined += 1
        if not pat.supported:
            unsupported_count += 1
            continue
        builder = reg.get_builder(pat.pattern_id)
        if builder is None:
            unsupported_count += 1
            continue
        cand = builder(handoff, facts, knowledge, capabilities)
        if cand is None:
            continue
        cand.fingerprint = compute_candidate_fingerprint(cand)
        if cand.fingerprint in seen_fingerprints:
            duplicates_removed += 1
            continue
        seen_fingerprints.add(cand.fingerprint)

        eval_results, eligibility, rej_reasons, unknowns = evaluate_candidate_constraints(
            cand, handoff, facts, knowledge, capabilities
        )
        cand.constraint_evaluations = eval_results
        cand.eligibility = eligibility
        cand.rejection_reasons = rej_reasons
        cand.unknowns = unknowns
        cand.eligible_for_m44 = eligibility in {"ELIGIBLE", "CONDITIONAL"}

        for u in unknowns:
            if "pricing" in u.lower() or "capacity" in u.lower() or "verification" in u.lower():
                research_reqs.add(u)

        total_kept = len(eligible) + len(conditional)
        if eligibility == "REJECTED":
            excluded_by_constraints += 1
            if req.include_rejected:
                rejected.append(cand)
        elif total_kept >= req.max_candidates:
            omitted_due_to_limits += 1
        elif eligibility == "ELIGIBLE":
            eligible.append(cand)
        else:
            conditional.append(cand)

    truncated = omitted_due_to_limits > 0
    if truncated:
        status: Literal[
            "COMPLETED",
            "COMPLETED_WITH_CONDITIONS",
            "NO_ELIGIBLE_CANDIDATES",
            "REQUIREMENTS_BLOCKED",
            "STALE",
            "TRUNCATED",
        ] = "TRUNCATED"
    elif not eligible and not conditional:
        status = "NO_ELIGIBLE_CANDIDATES"
    elif conditional and not eligible:
        status = "COMPLETED_WITH_CONDITIONS"
    else:
        status = "COMPLETED"

    cov = CoverageSummary(
        catalogue_version=reg.version,
        patterns_considered=len(patterns),
        patterns_unsupported=unsupported_count,
        patterns_excluded_by_constraints=excluded_by_constraints,
        raw_combinations_examined=raw_examined,
        candidates_generated=len(eligible) + len(conditional) + len(rejected),
        duplicates_removed=duplicates_removed,
        candidates_eligible=len(eligible),
        candidates_conditional=len(conditional),
        candidates_rejected=len(rejected),
        candidates_omitted_due_to_limits=omitted_due_to_limits,
        truncated=truncated,
    )

    return ArchitectureGenerationResult(
        generation_id=gen_id,
        workspace_id=profile.workspace_id,
        project_id=profile.project_id,
        requirements_profile_id=profile.profile_id,
        requirements_revision=profile.revision,
        source_revision=snapshot.revision,
        catalogue_version=reg.version,
        duration_ms=int((time.monotonic() - t0) * 1000),
        status=status,
        eligible_candidates=eligible,
        conditional_candidates=conditional,
        rejected_candidates=rejected,
        unresolved_requirements=list(profile.unknowns),
        research_requirements=sorted(research_reqs),
        coverage=cov,
    )


def invalidate_architecture_generation(
    result: ArchitectureGenerationResult,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    current_catalogue_version: str | None = None,
) -> ArchitectureGenerationResult:
    """Mark stored architecture generation stale when inputs change without deleting historical evidence."""
    reasons: list[str] = list(result.stale_reasons)
    if current_requirements_revision is not None and result.requirements_revision != current_requirements_revision:
        reasons.append(f"Requirements revision changed ({result.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and result.source_revision != current_source_revision:
        reasons.append(f"Source snapshot changed ({result.source_revision} -> {current_source_revision}).")
    if current_catalogue_version is not None and result.catalogue_version != current_catalogue_version:
        reasons.append(f"Pattern catalogue changed ({result.catalogue_version} -> {current_catalogue_version}).")

    if not reasons:
        return result

    dedup = list(dict.fromkeys(reasons))
    updated = result.model_copy(deep=True)
    updated.stale = True
    updated.stale_reasons = dedup
    updated.status = "STALE"
    for cand in updated.eligible_candidates + updated.conditional_candidates:
        cand.stale = True
        cand.stale_reasons = dedup
        cand.eligibility = "STALE"
        cand.eligible_for_m44 = False
    return updated


def export_m44_handoff(
    result: ArchitectureGenerationResult,
    candidate_id: str,
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
) -> M44PipelineHandoff:
    """Export versioned M44 pipeline-generation handoff for an eligible/conditional non-stale candidate."""
    if result.stale:
        raise ValueError("Cannot export M44 handoff from a stale architecture generation.")
    all_cands = result.eligible_candidates + result.conditional_candidates + result.rejected_candidates
    cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
    if cand is None:
        raise ValueError(f"Architecture candidate '{candidate_id}' not found in generation '{result.generation_id}'.")
    if cand.stale or cand.eligibility in {"REJECTED", "STALE", "SUPERSEDED", "UNASSESSED"} or not cand.eligible_for_m44:
        raise ValueError(f"Candidate '{candidate_id}' is not eligible for M44 pipeline handoff (status={cand.eligibility}).")

    facts = _extract_project_facts(snapshot, export_m43_handoff(profile))
    return M44PipelineHandoff(
        generation_id=result.generation_id,
        candidate_id=cand.candidate_id,
        fingerprint=cand.fingerprint,
        workspace_id=cand.workspace_id,
        project_id=cand.project_id,
        requirements_revision=cand.requirements_revision,
        source_revision=cand.source_revision,
        application_roles=sorted({c.logical_role for c in cand.components}),
        runtime_requirements=sorted({c.technology for c in cand.components}),
        existing_ci_configs=facts.ci_configs,
        existing_deployment_configs=facts.deploy_configs,
        required_build_artifacts=["container_image"] if "docker_compose" in {c.technology for c in cand.components} else ["source_bundle"],
        test_capabilities=["pytest"] if facts.has_backend else ["npm_test"],
        deployment_targets=[cand.deployment_topology],
        infrastructure_dependencies=sorted({c.technology for c in cand.components if c.logical_role in {"virtual_machine", "database", "orchestration_environment"}}),
        preserved_resources=cand.preserved_resources,
        prohibited_technologies=profile.prohibited_technologies,
        required_technologies=profile.required_technologies,
        financial_constraints=profile.normalized_budget.model_dump(mode="json"),
        security_constraints=[c for comp in cand.components for c in comp.security_constraints],
        operational_prerequisites=[p.description for p in cand.prerequisites],
        connected_capabilities=profile.connected_capabilities,
        eligibility=cand.eligibility,
        remaining_unknowns=cand.unknowns,
        evidence_refs=[e.ref for e in cand.evidence],
    )
