"""M44 Universal Engineering Pipeline DAG Enumeration Engine."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import deque
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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
from foundation.v3.requirements_engine import EngineeringRequirementsProfile
from foundation.v3.tech_knowledge import (
    TechnologyKnowledgeStore,
    build_seed_knowledge_store,
)

PIPELINE_SCHEMA_VERSION = "m44.pipeline.v1"
STAGE_CATALOGUE_VERSION = "m44.stages.v1"
M45_HANDOFF_VERSION = "m45.handoff.v1"

PLATFORM_MAX_EXPANDED_STATES = 120
PLATFORM_MAX_CANDIDATES = 16
PLATFORM_MAX_STAGES = 16
PLATFORM_MAX_DURATION_MS = 3000


class StrictPipeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchBudget(StrictPipeModel):
    max_expanded_states: int = Field(default=64, ge=1, le=PLATFORM_MAX_EXPANDED_STATES)
    max_accepted_candidates: int = Field(default=8, ge=1, le=PLATFORM_MAX_CANDIDATES)
    max_conditional_candidates: int = Field(default=8, ge=1, le=PLATFORM_MAX_CANDIDATES)
    max_rejected_summaries: int = Field(default=20, ge=1, le=50)
    max_stages_per_candidate: int = Field(default=14, ge=2, le=PLATFORM_MAX_STAGES)
    max_duration_ms: int = Field(default=2500, ge=100, le=PLATFORM_MAX_DURATION_MS)
    per_architecture_quota: int = Field(default=4, ge=1, le=8)


class PipelineArtifact(StrictPipeModel):
    artifact_id: str
    artifact_type: str
    producer_stage_id: str
    consumer_stage_ids: list[str] = Field(default_factory=list)
    platform_compatibility: str = "linux/amd64"
    integrity_required: bool = True
    confidentiality: Literal["public", "internal", "restricted"] = "internal"
    persisted: bool = False


class PipelineStage(StrictPipeModel):
    stage_id: str
    logical_role: str
    strategy_id: str
    technology: str
    execution_environment: str
    target_component_id: str | None = None
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    optional: bool = False
    condition: str | None = None
    required_permissions: list[str] = Field(default_factory=list)
    risk_level: Literal["R0", "R1", "R2", "R3"] = "R0"
    mutates_state: bool = False
    requires_approval: bool = False
    timeout_seconds: int = 300
    failure_behavior: Literal["fail_fast", "manual_escalation", "reconciliation_required"] = "fail_fast"
    verification_expectation: str = "exit_code_zero"


class PipelineDependency(StrictPipeModel):
    edge_id: str
    source_stage_id: str
    target_stage_id: str
    edge_type: Literal["execution", "artifact", "governance", "failure_recovery"] = "execution"
    description: str = ""


class PipelineRecoveryPlan(StrictPipeModel):
    recovery_id: str
    trigger_stage_id: str
    strategy: Literal[
        "fail_fast",
        "manual_escalation",
        "reconciliation_required",
        "rollback_previous_artifact",
    ]
    prerequisites: list[str] = Field(default_factory=list)
    reversible: bool = False
    description: str


class PipelineStageStrategy(StrictPipeModel):
    strategy_id: str
    version: str = "1.0.0"
    logical_role: Literal[
        "ci_engine", "runner", "build", "test", "security", "packaging", "deploy", "verify", "recovery",
        "data_pipeline_orchestrator", "data_ingestion", "schema_validation", "data_transformation",
        "data_loading", "data_quality", "data_preparation", "model_training", "model_evaluation",
        "model_artifact_store", "batch_inference",
    ]
    technology: str
    title: str
    supported_project_types: list[str] = Field(default_factory=list)
    supported_topologies: list[str] = Field(default_factory=list)
    supported_os: list[str] = Field(default_factory=lambda: ["linux"])
    input_artifacts: list[str] = Field(default_factory=list)
    output_artifacts: list[str] = Field(default_factory=list)
    required_environment: str = "ci_runner"
    required_capabilities: list[str] = Field(default_factory=list)
    mutates_state: bool = False
    requires_approval: bool = False
    supported: bool = True
    evidence_refs: list[str] = Field(default_factory=list)


class PipelineConstraintResult(StrictPipeModel):
    requirement_id: str
    candidate_id: str
    stage_id: str | None = None
    status: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    explanation: str
    evidence: list[str] = Field(default_factory=list)
    blocking: bool = False


class PipelinePrerequisite(StrictPipeModel):
    prereq_id: str
    technology: str
    capability_id: str | None = None
    description: str
    availability_state: Literal[
        "MODELLED",
        "CONNECTION_REQUIRED",
        "INSTALLATION_REQUIRED",
        "CREDENTIAL_REQUIRED",
        "APPROVAL_REQUIRED",
        "CURRENTLY_EXECUTABLE",
        "BLOCKED_BY_POLICY",
        "UNKNOWN",
    ] = "CONNECTION_REQUIRED"
    connector_available: bool = False
    authorized: bool = False


class PipelineEvidence(StrictPipeModel):
    evidence_id: str
    kind: Literal["architecture_candidate", "existing_ci_config", "requirement", "technology_knowledge", "capability_registry"]
    ref: str
    summary: str


class PipelineRejectionSummary(StrictPipeModel):
    architecture_candidate_id: str
    ci_engine: str
    strategy_summary: str
    violated_constraint: str
    reason: str
    count: int = 1


class PipelineCandidate(StrictPipeModel):
    candidate_id: str
    workspace_id: str
    project_id: str
    architecture_candidate_id: str
    architecture_fingerprint: str
    requirements_revision: int
    source_revision: str | None = None
    schema_version: str = PIPELINE_SCHEMA_VERSION
    catalogue_version: str = STAGE_CATALOGUE_VERSION
    fingerprint: str = ""
    trigger_model: str = "git_push_and_pr"
    ci_engine: str
    runner_environment: str
    build_strategy: str
    test_strategy: str
    packaging_strategy: str
    deployment_strategy: str
    verification_strategy: str
    stages: list[PipelineStage] = Field(default_factory=list)
    dependencies: list[PipelineDependency] = Field(default_factory=list)
    artifacts: list[PipelineArtifact] = Field(default_factory=list)
    recovery_plans: list[PipelineRecoveryPlan] = Field(default_factory=list)
    preserved_configs: list[str] = Field(default_factory=list)
    prerequisites: list[PipelinePrerequisite] = Field(default_factory=list)
    constraint_evaluations: list[PipelineConstraintResult] = Field(default_factory=list)
    evidence: list[PipelineEvidence] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    parallel_stage_groups: list[list[str]] = Field(default_factory=list)
    eligibility: Literal["ELIGIBLE", "CONDITIONAL", "REJECTED", "UNASSESSED", "STALE", "SUPERSEDED"] = "UNASSESSED"
    rejection_reasons: list[str] = Field(default_factory=list)
    eligible_for_m45: bool = False
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class PipelineCoverageSummary(StrictPipeModel):
    catalogue_version: str = STAGE_CATALOGUE_VERSION
    architectures_considered: int = 0
    architectures_omitted: int = 0
    strategies_registered: int = 0
    theoretical_combinations: int = 0
    search_states_expanded: int = 0
    partial_branches_pruned: int = 0
    candidates_constructed: int = 0
    candidates_eligible: int = 0
    candidates_conditional: int = 0
    candidates_rejected: int = 0
    duplicates_removed: int = 0
    omitted_branches_or_unknown: str = "0"
    termination_reason: str = "completed"
    truncated: bool = False
    duration_ms: int = 0
    scope_note: str = (
        "Bounded lazy enumeration over registered PipelineStageStrategy catalogue; "
        "not an exhaustive enumeration of every global CI/CD workflow."
    )


class PipelineGenerationRequest(StrictPipeModel):
    workspace_id: str
    project_id: str
    architecture_generation_id: str | None = None
    architecture_candidate_ids: list[str] = Field(default_factory=list)
    max_candidates: int = Field(default=8, ge=1, le=PLATFORM_MAX_CANDIDATES)
    max_expanded_states: int = Field(default=64, ge=1, le=PLATFORM_MAX_EXPANDED_STATES)


class PipelineGenerationResult(StrictPipeModel):
    generation_id: str
    workspace_id: str
    project_id: str
    architecture_generation_id: str
    requirements_revision: int
    source_revision: str | None = None
    catalogue_version: str = STAGE_CATALOGUE_VERSION
    created_at: int = Field(default_factory=lambda: int(time.time()))
    status: Literal[
        "COMPLETED",
        "COMPLETED_WITH_CONDITIONS",
        "NO_ELIGIBLE_PIPELINES",
        "ARCHITECTURE_BLOCKED",
        "STALE",
        "TRUNCATED",
    ]
    architectures_considered: list[str] = Field(default_factory=list)
    eligible_candidates: list[PipelineCandidate] = Field(default_factory=list)
    conditional_candidates: list[PipelineCandidate] = Field(default_factory=list)
    rejected_summaries: list[PipelineRejectionSummary] = Field(default_factory=list)
    coverage: PipelineCoverageSummary
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class M45CompatibilityHandoff(StrictPipeModel):
    handoff_version: str = M45_HANDOFF_VERSION
    generation_id: str
    candidate_id: str
    candidate_fingerprint: str
    architecture_candidate_id: str
    architecture_fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    source_revision: str | None = None
    ci_engine: str
    runner_environment: str
    stages: list[PipelineStage] = Field(default_factory=list)
    dependencies: list[PipelineDependency] = Field(default_factory=list)
    artifacts: list[PipelineArtifact] = Field(default_factory=list)
    deployment_targets: list[str] = Field(default_factory=list)
    constraint_evaluations: list[PipelineConstraintResult] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    preserved_configs: list[str] = Field(default_factory=list)
    financial_unknowns: list[str] = Field(default_factory=list)
    operational_prerequisites: list[str] = Field(default_factory=list)
    security_requirements: list[str] = Field(default_factory=list)
    coverage: PipelineCoverageSummary
    eligibility: str
    evidence_refs: list[str] = Field(default_factory=list)


class PipelineStageRegistry:
    """Extensible versioned registry of pipeline stage strategies."""

    def __init__(self, version: str = STAGE_CATALOGUE_VERSION) -> None:
        self.version = version
        self._strategies: dict[str, PipelineStageStrategy] = {}

    def register(self, strategy: PipelineStageStrategy) -> None:
        self._strategies[strategy.strategy_id] = strategy

    def list_by_role(self, role: str, *, include_unsupported: bool = False) -> list[PipelineStageStrategy]:
        return [
            s for s in self._strategies.values()
            if s.logical_role == role and (include_unsupported or s.supported)
        ]

    def all_strategies(self) -> list[PipelineStageStrategy]:
        return list(self._strategies.values())


def build_default_stage_registry() -> PipelineStageRegistry:
    reg = PipelineStageRegistry(version=STAGE_CATALOGUE_VERSION)
    strategies = [
        # CI engines
        PipelineStageStrategy(
            strategy_id="ci_github_actions", logical_role="ci_engine", technology="github_actions",
            title="GitHub Actions", supported_project_types=["all"], supported_topologies=["all"],
            required_capabilities=["mercurivops.github.branch_pr"],
        ),
        PipelineStageStrategy(
            strategy_id="ci_jenkins", logical_role="ci_engine", technology="jenkins",
            title="Jenkins", supported_project_types=["all"], supported_topologies=["single_vps", "kubernetes_cluster"],
            required_capabilities=["jenkins.pipeline.generate"],
        ),
        PipelineStageStrategy(
            strategy_id="ci_gitlab", logical_role="ci_engine", technology="gitlab_ci",
            title="GitLab CI/CD", supported_project_types=["all"], supported_topologies=["all"],
        ),
        PipelineStageStrategy(
            strategy_id="ci_tekton", logical_role="ci_engine", technology="tekton",
            title="Tekton", supported_project_types=["all"], supported_topologies=["kubernetes_cluster"],
        ),
        # Runners
        PipelineStageStrategy(
            strategy_id="runner_hosted_linux", logical_role="runner", technology="hosted_linux",
            title="Hosted Linux Runner", supported_project_types=["all"], supported_topologies=["all"],
        ),
        PipelineStageStrategy(
            strategy_id="runner_self_hosted", logical_role="runner", technology="self_hosted_runner",
            title="Self-Hosted Runner", supported_project_types=["all"], supported_topologies=["single_vps", "existing_infrastructure"],
        ),
        PipelineStageStrategy(
            strategy_id="runner_jenkins_agent", logical_role="runner", technology="jenkins_agent",
            title="Jenkins Agent", supported_project_types=["all"], supported_topologies=["single_vps", "kubernetes_cluster"],
        ),
        # Build & Packaging
        PipelineStageStrategy(
            strategy_id="build_app_bundle", logical_role="build", technology="source_bundle",
            title="Application Build & Test Bundle", supported_project_types=["backend", "fullstack", "static_frontend"],
            supported_topologies=["single_vps", "static_hosting", "split_managed"],
            input_artifacts=["source_snapshot"], output_artifacts=["build_output", "test_report"],
        ),
        PipelineStageStrategy(
            strategy_id="pkg_container_image", logical_role="packaging", technology="docker",
            title="Container Image Packaging", supported_project_types=["backend", "fullstack"],
            supported_topologies=["single_vps", "kubernetes_cluster", "split_managed"],
            input_artifacts=["source_snapshot", "build_output"], output_artifacts=["container_image"],
        ),
        PipelineStageStrategy(
            strategy_id="pkg_source_archive", logical_role="packaging", technology="archive",
            title="Source Release Archive", supported_project_types=["backend", "fullstack", "static_frontend"],
            supported_topologies=["single_vps", "static_hosting", "split_managed"],
            input_artifacts=["build_output"], output_artifacts=["release_package"],
        ),
        # Deploy
        PipelineStageStrategy(
            strategy_id="deploy_ssh_native", logical_role="deploy", technology="ssh",
            title="Approved SSH Native Service Deploy", supported_project_types=["backend", "fullstack"],
            supported_topologies=["single_vps", "existing_infrastructure"],
            input_artifacts=["release_package"], output_artifacts=["deployment_receipt"],
            required_capabilities=["ssh.remote.inspect"], mutates_state=True, requires_approval=True,
        ),
        PipelineStageStrategy(
            strategy_id="deploy_docker_compose", logical_role="deploy", technology="docker_compose",
            title="Docker Compose Deploy", supported_project_types=["backend", "fullstack"],
            supported_topologies=["single_vps", "existing_infrastructure"],
            input_artifacts=["container_image"], output_artifacts=["deployment_receipt"],
            required_capabilities=["ssh.remote.inspect"], mutates_state=True, requires_approval=True,
        ),
        PipelineStageStrategy(
            strategy_id="deploy_k8s_gitops", logical_role="deploy", technology="argocd",
            title="Kubernetes GitOps Deploy", supported_project_types=["backend", "fullstack"],
            supported_topologies=["kubernetes_cluster"],
            input_artifacts=["container_image"], output_artifacts=["deployment_receipt"],
            required_capabilities=["kubernetes.manifest.generate"], mutates_state=True, requires_approval=True,
        ),
        PipelineStageStrategy(
            strategy_id="deploy_static_cdn", logical_role="deploy", technology="static_web",
            title="Static Asset Publication", supported_project_types=["static_frontend"],
            supported_topologies=["static_hosting"],
            input_artifacts=["release_package"], output_artifacts=["deployment_receipt"],
            mutates_state=True, requires_approval=True,
        ),
        PipelineStageStrategy(
            strategy_id="deploy_managed_paas", logical_role="deploy", technology="managed_paas",
            title="Managed Platform Deploy", supported_project_types=["fullstack", "backend"],
            supported_topologies=["split_managed"],
            input_artifacts=["release_package"], output_artifacts=["deployment_receipt"],
            mutates_state=True, requires_approval=True,
        ),
        # Verify
        PipelineStageStrategy(
            strategy_id="verify_health_smoke", logical_role="verify", technology="http_smoke",
            title="Post-Deploy Health & Smoke Verification", supported_project_types=["all"],
            supported_topologies=["all"], input_artifacts=["deployment_receipt"], output_artifacts=["verification_report"],
        ),
        # DataOps (Mage OSS batch pipeline) — topology-gated, not part of CI/CD enumeration
        PipelineStageStrategy(
            strategy_id="mage_ingest_csv", logical_role="data_ingestion", technology="mage",
            title="Mage CSV Ingestion", supported_project_types=["dataops"], supported_topologies=["data_pipeline"],
            required_environment="mage_runtime", output_artifacts=["raw_dataset"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_schema_validate", logical_role="schema_validation", technology="mage",
            title="Mage Schema Validation", supported_project_types=["dataops"], supported_topologies=["data_pipeline"],
            required_environment="mage_runtime", input_artifacts=["raw_dataset"], output_artifacts=["validated_dataset"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_transform", logical_role="data_transformation", technology="mage",
            title="Mage Deterministic Transformation", supported_project_types=["dataops"], supported_topologies=["data_pipeline"],
            required_environment="mage_runtime", input_artifacts=["validated_dataset"], output_artifacts=["transformed_dataset"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_load", logical_role="data_loading", technology="mage",
            title="Mage Output Load", supported_project_types=["dataops"], supported_topologies=["data_pipeline"],
            required_environment="mage_runtime", input_artifacts=["transformed_dataset"], output_artifacts=["loaded_dataset"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_data_quality", logical_role="data_quality", technology="mage",
            title="Mage Data-Quality Assertions", supported_project_types=["dataops"], supported_topologies=["data_pipeline"],
            required_environment="mage_runtime", input_artifacts=["loaded_dataset"], output_artifacts=["data_quality_report"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        # MLOps (Mage OSS batch pipeline) — topology-gated
        PipelineStageStrategy(
            strategy_id="mage_data_prep", logical_role="data_preparation", technology="mage",
            title="Mage Data Preparation", supported_project_types=["mlops"], supported_topologies=["mlops_pipeline"],
            required_environment="mage_runtime", output_artifacts=["prepared_dataset"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_train", logical_role="model_training", technology="mage",
            title="Mage Model Training", supported_project_types=["mlops"], supported_topologies=["mlops_pipeline"],
            required_environment="mage_runtime", input_artifacts=["prepared_dataset"], output_artifacts=["trained_model"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_evaluate", logical_role="model_evaluation", technology="mage",
            title="Mage Model Evaluation", supported_project_types=["mlops"], supported_topologies=["mlops_pipeline"],
            required_environment="mage_runtime", input_artifacts=["trained_model"], output_artifacts=["evaluation_report"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_persist_model", logical_role="model_artifact_store", technology="mage",
            title="Mage Model Artifact Persistence", supported_project_types=["mlops"], supported_topologies=["mlops_pipeline"],
            required_environment="mage_runtime", input_artifacts=["trained_model"], output_artifacts=["model_artifact"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
        PipelineStageStrategy(
            strategy_id="mage_batch_inference", logical_role="batch_inference", technology="mage",
            title="Mage Batch Inference", supported_project_types=["mlops"], supported_topologies=["mlops_pipeline"],
            required_environment="mage_runtime", input_artifacts=["model_artifact"], output_artifacts=["inference_output"],
            required_capabilities=["mage.pipeline.inspect"],
        ),
    ]
    for s in strategies:
        reg.register(s)
    return reg


DATAOPS_ROLE_SEQUENCE = (
    "data_ingestion", "schema_validation", "data_transformation", "data_loading", "data_quality",
)
MLOPS_ROLE_SEQUENCE = (
    "data_preparation", "model_training", "model_evaluation", "model_artifact_store", "batch_inference",
)


def synthesize_dataops_pipeline(
    arch: ArchitectureCandidate,
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    *,
    registry: PipelineStageRegistry | None = None,
) -> PipelineCandidate | None:
    """Synthesize a Mage DataOps/MLOps DAG for a data_pipeline/mlops_pipeline architecture.

    Returns None for non-DataOps/MLOps architectures so historical CI/CD candidate
    generation is unchanged.
    """
    topo = arch.deployment_topology
    if topo not in {"data_pipeline", "mlops_pipeline"}:
        return None
    reg = registry or build_default_stage_registry()
    roles = MLOPS_ROLE_SEQUENCE if topo == "mlops_pipeline" else DATAOPS_ROLE_SEQUENCE

    stages: list[PipelineStage] = []
    deps: list[PipelineDependency] = []
    prev_sid: str | None = None
    for role in roles:
        opts = reg.list_by_role(role)
        if not opts:
            return None
        strat = opts[0]
        sid = f"stg_{role}"
        stages.append(PipelineStage(
            stage_id=sid, logical_role=role, strategy_id=strat.strategy_id, technology=strat.technology,
            execution_environment=strat.required_environment, inputs=list(strat.input_artifacts),
            outputs=list(strat.output_artifacts), failure_behavior="manual_escalation",
            verification_expectation="mage_data_quality_assertions",
        ))
        if prev_sid is not None:
            deps.append(PipelineDependency(
                edge_id=f"edge_{prev_sid}_{sid}", source_stage_id=prev_sid, target_stage_id=sid,
                edge_type="execution", description="Data stage ordering.",
            ))
        prev_sid = sid

    artifacts: list[PipelineArtifact] = []
    for st in stages:
        for out in st.outputs:
            consumers = [s.stage_id for s in stages if out in s.inputs]
            artifacts.append(PipelineArtifact(
                artifact_id=f"art_{out}", artifact_type=out, producer_stage_id=st.stage_id,
                consumer_stage_ids=consumers,
            ))

    dag_errors, parallel_groups = validate_pipeline_dag(stages, deps, artifacts)
    prereqs = [
        PipelinePrerequisite(
            prereq_id=p.prereq_id, technology=p.technology, capability_id=p.capability_id,
            description=p.description,
            availability_state="CURRENTLY_EXECUTABLE" if p.availability_state == "CURRENTLY_EXECUTABLE" else "CONNECTION_REQUIRED",
            connector_available=p.availability_state == "CURRENTLY_EXECUTABLE",
            authorized=p.availability_state == "CURRENTLY_EXECUTABLE",
        )
        for p in arch.prerequisites
    ]
    executable = bool(prereqs) and all(p.availability_state == "CURRENTLY_EXECUTABLE" for p in prereqs)
    unknowns = list(dict.fromkeys([*arch.unknowns, "Mage OSS execution cost remains unknown until provisioned and measured."]))

    if dag_errors:
        eligibility = "REJECTED"
    elif unknowns or not executable:
        eligibility = "CONDITIONAL"
    else:
        eligibility = "ELIGIBLE"

    cid = f"pipe_mage_{uuid.uuid4().hex[:8]}"
    cand = PipelineCandidate(
        candidate_id=cid,
        workspace_id=arch.workspace_id,
        project_id=arch.project_id,
        architecture_candidate_id=arch.candidate_id,
        architecture_fingerprint=arch.fingerprint,
        requirements_revision=profile.revision,
        source_revision=snapshot.revision,
        trigger_model="manual_or_schedule",
        ci_engine="mage",
        runner_environment="mage_runtime",
        build_strategy="mage_pipeline",
        test_strategy="mage_data_quality",
        packaging_strategy="mage_artifacts",
        deployment_strategy="mage_governed_run",
        verification_strategy="mage_run_verification",
        stages=stages,
        dependencies=deps,
        artifacts=artifacts,
        preserved_configs=list(arch.preserved_resources),
        prerequisites=prereqs,
        evidence=[PipelineEvidence(
            evidence_id="ev_mage_arch", kind="architecture_candidate", ref=arch.candidate_id,
            summary=f"DataOps/MLOps DAG derived from Mage architecture '{arch.title}'.",
        )],
        unknowns=unknowns,
        assumptions=[a.statement for a in arch.assumptions],
        parallel_stage_groups=parallel_groups,
        eligibility=eligibility,
        rejection_reasons=dag_errors,
        eligible_for_m45=eligibility in {"ELIGIBLE", "CONDITIONAL"},
    )
    cand.fingerprint = compute_pipeline_fingerprint(cand)
    return cand


def validate_pipeline_dag(
    stages: list[PipelineStage],
    dependencies: list[PipelineDependency],
    artifacts: list[PipelineArtifact],
) -> tuple[list[str], list[list[str]]]:
    """Validate DAG acyclicity (excluding failure_recovery edges), reachability, governance, and parallel groups."""
    errors: list[str] = []
    stage_ids = [s.stage_id for s in stages]
    if len(stage_ids) != len(set(stage_ids)):
        errors.append("Duplicate stage_id detected in pipeline DAG.")
    id_set = set(stage_ids)

    in_deg: dict[str, int] = {sid: 0 for sid in stage_ids}
    adj: dict[str, list[str]] = {sid: [] for sid in stage_ids}
    for edge in dependencies:
        if edge.source_stage_id not in id_set or edge.target_stage_id not in id_set:
            errors.append(f"Edge {edge.edge_id} references unknown stage.")
            continue
        if edge.edge_type == "failure_recovery":
            continue
        adj[edge.source_stage_id].append(edge.target_stage_id)
        in_deg[edge.target_stage_id] += 1

    # Kahn's topological sort + parallel level grouping
    q: deque[str] = deque([sid for sid, d in in_deg.items() if d == 0])
    visited = 0
    parallel_groups: list[list[str]] = []
    while q:
        level = sorted(q)
        q.clear()
        parallel_groups.append(level)
        for u in level:
            visited += 1
            for v in adj[u]:
                in_deg[v] -= 1
                if in_deg[v] == 0:
                    q.append(v)

    if visited != len(stage_ids):
        errors.append("Cycle detected in normal pipeline execution DAG.")

    # Governance & test ordering check: mutating deploy must depend on approval and tests
    order_pos = {sid: idx for idx, grp in enumerate(parallel_groups) for sid in grp}
    test_ids = [s.stage_id for s in stages if s.logical_role == "test"]
    approval_ids = [s.stage_id for s in stages if s.logical_role == "approval"]
    for s in stages:
        if s.logical_role == "deploy" and s.mutates_state:
            if not approval_ids:
                errors.append("Mutating deploy stage missing mandatory approval gate.")
            elif s.stage_id in order_pos:
                for aid in approval_ids:
                    if aid in order_pos and order_pos[aid] >= order_pos[s.stage_id]:
                        errors.append("Approval gate must precede mutating deploy stage.")
                for tid in test_ids:
                    if tid in order_pos and order_pos[tid] >= order_pos[s.stage_id]:
                        errors.append("Test stage must precede mutating deploy stage.")

    # Artifact producer-consumer check
    produced_by_stage = {a.producer_stage_id: a.artifact_type for a in artifacts}
    for a in artifacts:
        if a.producer_stage_id not in id_set:
            errors.append(f"Artifact {a.artifact_id} references missing producer stage {a.producer_stage_id}.")
        for cid in a.consumer_stage_ids:
            if cid not in id_set:
                errors.append(f"Artifact {a.artifact_id} references missing consumer stage {cid}.")
            elif a.producer_stage_id in order_pos and cid in order_pos and order_pos[a.producer_stage_id] >= order_pos[cid]:
                errors.append(f"Artifact {a.artifact_id} consumer {cid} executes before producer {a.producer_stage_id}.")
    for s in stages:
        for req_in in s.inputs:
            if req_in != "source_snapshot" and req_in not in produced_by_stage.values():
                errors.append(f"Stage {s.stage_id} requires missing input artifact '{req_in}'.")

    return errors, parallel_groups


def compute_pipeline_fingerprint(candidate: PipelineCandidate) -> str:
    """Compute canonical semantic DAG fingerprint excluding incidental IDs and descriptions."""
    id_to_sig = {s.stage_id: f"{s.logical_role}:{s.strategy_id}:{s.technology}" for s in candidate.stages}
    stage_sig = sorted(
        (s.logical_role, s.strategy_id, s.technology, s.execution_environment, s.requires_approval, s.mutates_state)
        for s in candidate.stages
    )
    edge_sig = sorted(
        (id_to_sig.get(e.source_stage_id, e.source_stage_id), id_to_sig.get(e.target_stage_id, e.target_stage_id), e.edge_type)
        for e in candidate.dependencies
    )
    art_sig = sorted(
        (a.artifact_type, id_to_sig.get(a.producer_stage_id, a.producer_stage_id), tuple(sorted(id_to_sig.get(c, c) for c in a.consumer_stage_ids)))
        for a in candidate.artifacts
    )
    rec_sig = sorted((r.strategy, r.reversible) for r in candidate.recovery_plans)
    payload = {
        "arch_fp": candidate.architecture_fingerprint,
        "ci": candidate.ci_engine,
        "runner": candidate.runner_environment,
        "stages": stage_sig,
        "edges": edge_sig,
        "artifacts": art_sig,
        "recovery": rec_sig,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _check_strategy_constraints(
    tech: str,
    prohibited: set[str],
    required_ci: set[str],
    role: str,
    knowledge: TechnologyKnowledgeStore,
    topology: str,
) -> str | None:
    expanded = _expand_technologies({tech.lower()}, knowledge=knowledge, deployment_topology=topology)
    hit = prohibited & expanded
    if hit:
        return f"{role} strategy using '{tech}' violates prohibited technology {sorted(hit)}."
    if role == "ci_engine" and required_ci and tech.lower() not in required_ci:
        return f"CI engine '{tech}' excluded by required CI constraint {sorted(required_ci)}."
    return None


def _build_pipeline_candidate(
    arch: ArchitectureCandidate,
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    ci: PipelineStageStrategy,
    runner: PipelineStageStrategy,
    build: PipelineStageStrategy,
    pkg: PipelineStageStrategy,
    deploy: PipelineStageStrategy,
    verify: PipelineStageStrategy,
    capabilities: UniversalCapabilityRegistry,
) -> PipelineCandidate:
    cid = f"pipe_{uuid.uuid4().hex[:10]}"
    has_db = any(c.logical_role == "database" for c in arch.components)
    preserved_ci = [p for p in snapshot.files if ".github/workflows/" in p.lower() or "jenkinsfile" in p.lower() or ".gitlab-ci" in p.lower()]

    s_checkout = PipelineStage(
        stage_id="stg_checkout", logical_role="checkout", strategy_id="git_checkout",
        technology="git", execution_environment=runner.technology, outputs=["source_snapshot"],
    )
    s_test = PipelineStage(
        stage_id="stg_test", logical_role="test", strategy_id="unit_test_suite",
        technology="pytest" if any(f.language == "python" for f in snapshot.files.values()) else "npm_test",
        execution_environment=runner.technology, inputs=["source_snapshot"], outputs=["test_report"],
        depends_on=["stg_checkout"],
    )
    s_sec = PipelineStage(
        stage_id="stg_security", logical_role="security", strategy_id="sec_static_scan",
        technology="gitleaks", execution_environment=runner.technology, inputs=["source_snapshot"],
        outputs=["security_report"], depends_on=["stg_checkout"],
    )
    s_build = PipelineStage(
        stage_id="stg_build", logical_role="build", strategy_id=build.strategy_id,
        technology=build.technology, execution_environment=runner.technology,
        inputs=["source_snapshot"], outputs=["build_output"], depends_on=["stg_checkout"],
    )
    s_pkg = PipelineStage(
        stage_id="stg_package", logical_role="packaging", strategy_id=pkg.strategy_id,
        technology=pkg.technology, execution_environment=runner.technology,
        inputs=["build_output"], outputs=pkg.output_artifacts, depends_on=["stg_build"],
    )
    s_approve = PipelineStage(
        stage_id="stg_approval", logical_role="approval", strategy_id="owner_approval_gate",
        technology="mercurivops_policy", execution_environment="control_plane",
        depends_on=["stg_test", "stg_security", "stg_package"], requires_approval=True,
    )
    s_deploy = PipelineStage(
        stage_id="stg_deploy", logical_role="deploy", strategy_id=deploy.strategy_id,
        technology=deploy.technology, execution_environment=arch.deployment_topology,
        inputs=deploy.input_artifacts, outputs=["deployment_receipt"],
        depends_on=["stg_approval"], required_permissions=["deploy:approved"],
        risk_level="R2", mutates_state=True, requires_approval=True,
        failure_behavior="reconciliation_required",
    )
    s_verify = PipelineStage(
        stage_id="stg_verify", logical_role="verify", strategy_id=verify.strategy_id,
        technology=verify.technology, execution_environment=arch.deployment_topology,
        inputs=["deployment_receipt"], outputs=["verification_report"], depends_on=["stg_deploy"],
    )

    stages = [s_checkout, s_test, s_sec, s_build, s_pkg, s_approve, s_deploy, s_verify]
    if has_db:
        stages.insert(6, PipelineStage(
            stage_id="stg_db_check", logical_role="db_migration_guard", strategy_id="preserve_db_check",
            technology="postgresql", execution_environment=arch.deployment_topology,
            depends_on=["stg_approval"], optional=True,
            condition="Run only if schema migration is explicitly authorized; preserve existing DB.",
        ))

    deps: list[PipelineDependency] = []
    for s in stages:
        for d in s.depends_on:
            deps.append(PipelineDependency(
                edge_id=f"edge_{d}_{s.stage_id}",
                source_stage_id=d,
                target_stage_id=s.stage_id,
                edge_type="governance" if s.logical_role == "approval" or d == "stg_approval" else "execution",
            ))

    artifacts = [
        PipelineArtifact(artifact_id="art_src", artifact_type="source_snapshot", producer_stage_id="stg_checkout", consumer_stage_ids=["stg_test", "stg_security", "stg_build"]),
        PipelineArtifact(artifact_id="art_build", artifact_type="build_output", producer_stage_id="stg_build", consumer_stage_ids=["stg_package"]),
        PipelineArtifact(artifact_id="art_pkg", artifact_type=pkg.output_artifacts[0], producer_stage_id="stg_package", consumer_stage_ids=["stg_deploy"]),
        PipelineArtifact(artifact_id="art_dep", artifact_type="deployment_receipt", producer_stage_id="stg_deploy", consumer_stage_ids=["stg_verify"]),
    ]

    recovery_plans = [
        PipelineRecoveryPlan(
            recovery_id="rec_deploy_fail",
            trigger_stage_id="stg_deploy",
            strategy="manual_escalation" if has_db else "rollback_previous_artifact",
            prerequisites=["Previous verified release artifact", "Approved rollback target"] if not has_db else ["Database backup snapshot verified", "Operator escalation"],
            reversible=not has_db,
            description="Escalate or revert to prior artifact without creating a normal DAG cycle.",
        )
    ]

    connected = set(profile.connected_capabilities)
    prereqs: list[PipelinePrerequisite] = []
    for strat in (ci, deploy):
        for cap_id in strat.required_capabilities:
            is_conn = strat.technology in connected or (strat.technology == "github_actions" and "github" in connected)
            prereqs.append(PipelinePrerequisite(
                prereq_id=f"prereq_{cap_id}",
                technology=strat.technology,
                capability_id=cap_id,
                description=f"Connector/capability '{cap_id}' required for {strat.title}.",
                availability_state="CURRENTLY_EXECUTABLE" if is_conn else "CONNECTION_REQUIRED",
                connector_available=is_conn,
                authorized=is_conn,
            ))
    if runner.technology == "self_hosted_runner":
        prereqs.append(PipelinePrerequisite(
            prereq_id="prereq_self_hosted_runner",
            technology="self_hosted_runner",
            description="Self-hosted runner availability and isolation must be verified.",
            availability_state="INSTALLATION_REQUIRED",
        ))

    constraints: list[PipelineConstraintResult] = []
    unknowns: list[str] = list(arch.unknowns)
    budget_dec = profile.normalized_budget.as_decimal()
    if budget_dec is not None and budget_dec == Decimal("0"):
        unknowns.append("CI runner quota and deployment bandwidth costs remain unverified until M47.")
        constraints.append(PipelineConstraintResult(
            requirement_id="budget_zero_pipeline",
            candidate_id=cid,
            status="UNKNOWN",
            explanation="Zero incremental budget depends on free runner quota / existing VPS headroom.",
        ))

    if has_db:
        constraints.append(PipelineConstraintResult(
            requirement_id="preserve_existing_db",
            candidate_id=cid,
            status="SATISFIED",
            explanation="Pipeline preserves existing database and guards migrations behind approval.",
        ))

    dag_errors, parallel_groups = validate_pipeline_dag(stages, deps, artifacts)
    if dag_errors:
        eligibility: Literal["ELIGIBLE", "CONDITIONAL", "REJECTED"] = "REJECTED"
    elif unknowns or any(p.availability_state != "CURRENTLY_EXECUTABLE" for p in prereqs):
        eligibility = "CONDITIONAL"
    else:
        eligibility = "ELIGIBLE"

    cand = PipelineCandidate(
        candidate_id=cid,
        workspace_id=arch.workspace_id,
        project_id=arch.project_id,
        architecture_candidate_id=arch.candidate_id,
        architecture_fingerprint=arch.fingerprint,
        requirements_revision=profile.revision,
        source_revision=snapshot.revision,
        ci_engine=ci.technology,
        runner_environment=runner.technology,
        build_strategy=build.strategy_id,
        test_strategy="stg_test",
        packaging_strategy=pkg.strategy_id,
        deployment_strategy=deploy.strategy_id,
        verification_strategy=verify.strategy_id,
        stages=stages,
        dependencies=deps,
        artifacts=artifacts,
        recovery_plans=recovery_plans,
        preserved_configs=preserved_ci + arch.preserved_resources,
        prerequisites=prereqs,
        constraint_evaluations=constraints,
        evidence=[
            PipelineEvidence(
                evidence_id="ev_arch", kind="architecture_candidate",
                ref=arch.candidate_id, summary=f"Derived from M43 architecture '{arch.title}' ({arch.deployment_topology}).",
            )
        ],
        unknowns=list(dict.fromkeys(unknowns)),
        assumptions=[a.statement for a in arch.assumptions],
        parallel_stage_groups=parallel_groups,
        eligibility=eligibility,
        rejection_reasons=dag_errors,
        eligible_for_m45=(eligibility in {"ELIGIBLE", "CONDITIONAL"}),
    )
    cand.fingerprint = compute_pipeline_fingerprint(cand)
    return cand


def _lazy_enumerate_for_arch(
    arch: ArchitectureCandidate,
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    registry: PipelineStageRegistry,
    knowledge: TechnologyKnowledgeStore,
    capabilities: UniversalCapabilityRegistry,
    stats: dict[str, Any],
    budget: SearchBudget,
    t0: float,
) -> Iterator[PipelineCandidate]:
    """Lazy generator yielding constraint-checked pipeline candidates for one architecture."""
    if arch.deployment_topology in {"data_pipeline", "mlops_pipeline"}:
        cand = synthesize_dataops_pipeline(arch, profile, snapshot, registry=registry)
        if cand is not None:
            stats["theoretical_combinations"] += 1
            stats["expanded"] += 1
            yield cand
        return
    prohibited = {t.lower() for t in profile.prohibited_technologies}
    required = {t.lower() for t in profile.required_technologies}
    ci_names = {"github_actions", "jenkins", "gitlab_ci", "tekton", "azure_pipelines"}
    required_ci = required & ci_names

    ci_opts = registry.list_by_role("ci_engine")
    runner_opts = registry.list_by_role("runner")
    build_opts = registry.list_by_role("build")
    pkg_opts = registry.list_by_role("packaging")
    deploy_opts = registry.list_by_role("deploy")
    verify_opts = registry.list_by_role("verify")

    stats["theoretical_combinations"] += (
        len(ci_opts) * len(runner_opts) * len(build_opts) * len(pkg_opts) * len(deploy_opts) * len(verify_opts)
    )
    topo = arch.deployment_topology
    arch_techs = {c.technology.lower() for c in arch.components}

    for ci in ci_opts:
        if (time.monotonic() - t0) * 1000 > budget.max_duration_ms or stats["expanded"] >= budget.max_expanded_states:
            stats["truncated"] = True
            stats["termination_reason"] = "budget_reached"
            return
        stats["expanded"] += 1
        if "all" not in ci.supported_topologies and topo not in ci.supported_topologies:
            stats["pruned"] += 1
            continue
        ci_err = _check_strategy_constraints(ci.technology, prohibited, required_ci, "ci_engine", knowledge, topo)
        if ci_err:
            stats["pruned"] += 1
            stats["rejections"].append(PipelineRejectionSummary(
                architecture_candidate_id=arch.candidate_id, ci_engine=ci.technology,
                strategy_summary=ci.title, violated_constraint="ci_constraint", reason=ci_err,
            ))
            continue

        for runner in runner_opts:
            if "all" not in runner.supported_topologies and topo not in runner.supported_topologies:
                stats["pruned"] += 1
                continue
            if ci.technology == "jenkins" and runner.technology != "jenkins_agent":
                continue
            if ci.technology != "jenkins" and runner.technology == "jenkins_agent":
                continue

            for build in build_opts:
                for pkg in pkg_opts:
                    if "all" not in pkg.supported_topologies and topo not in pkg.supported_topologies:
                        stats["pruned"] += 1
                        continue
                    pkg_err = _check_strategy_constraints(pkg.technology, prohibited, required_ci, "packaging", knowledge, topo)
                    if pkg_err:
                        stats["pruned"] += 1
                        stats["rejections"].append(PipelineRejectionSummary(
                            architecture_candidate_id=arch.candidate_id, ci_engine=ci.technology,
                            strategy_summary=f"{ci.title} + {pkg.title}", violated_constraint="packaging_constraint", reason=pkg_err,
                        ))
                        continue
                    if "docker_compose" in arch_techs and pkg.technology != "docker":
                        continue
                    if "docker_compose" not in arch_techs and topo == "single_vps" and pkg.technology == "docker":
                        continue

                    for deploy in deploy_opts:
                        if "all" not in deploy.supported_topologies and topo not in deploy.supported_topologies:
                            continue
                        if not any(art in pkg.output_artifacts for art in deploy.input_artifacts):
                            stats["pruned"] += 1
                            continue
                        if topo == "single_vps":
                            if "docker_compose" in arch_techs and deploy.technology != "docker_compose":
                                continue
                            if "docker_compose" not in arch_techs and deploy.technology != "ssh":
                                continue
                        dep_err = _check_strategy_constraints(deploy.technology, prohibited, required_ci, "deploy", knowledge, topo)
                        if dep_err:
                            stats["pruned"] += 1
                            stats["rejections"].append(PipelineRejectionSummary(
                                architecture_candidate_id=arch.candidate_id, ci_engine=ci.technology,
                                strategy_summary=f"{ci.title} + {deploy.title}", violated_constraint="deploy_constraint", reason=dep_err,
                            ))
                            continue

                        for verify in verify_opts:
                            if (time.monotonic() - t0) * 1000 > budget.max_duration_ms or stats["expanded"] >= budget.max_expanded_states:
                                stats["truncated"] = True
                                stats["termination_reason"] = "budget_reached"
                                return
                            stats["expanded"] += 1
                            yield _build_pipeline_candidate(
                                arch, profile, snapshot, ci, runner, build, pkg, deploy, verify, capabilities
                            )


def enumerate_pipeline_candidates(
    arch_result: ArchitectureGenerationResult,
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    *,
    request: PipelineGenerationRequest | None = None,
    stage_registry: PipelineStageRegistry | None = None,
    knowledge_store: TechnologyKnowledgeStore | None = None,
    capability_registry: UniversalCapabilityRegistry | None = None,
) -> PipelineGenerationResult:
    """Bounded, lazy, constraint-aware multi-architecture pipeline DAG enumerator."""
    t0 = time.monotonic()
    req = request or PipelineGenerationRequest(workspace_id=profile.workspace_id, project_id=profile.project_id)
    reg = stage_registry or build_default_stage_registry()
    knowledge = knowledge_store or build_seed_knowledge_store()
    capabilities = capability_registry or build_default_capability_registry()
    gen_id = f"pipegen_{uuid.uuid4().hex[:12]}"

    if arch_result.stale or arch_result.status in {"STALE", "REQUIREMENTS_BLOCKED", "NO_ELIGIBLE_CANDIDATES"}:
        return PipelineGenerationResult(
            generation_id=gen_id,
            workspace_id=profile.workspace_id,
            project_id=profile.project_id,
            architecture_generation_id=arch_result.generation_id,
            requirements_revision=profile.revision,
            source_revision=snapshot.revision,
            catalogue_version=reg.version,
            status="STALE" if arch_result.stale else "ARCHITECTURE_BLOCKED",
            coverage=PipelineCoverageSummary(catalogue_version=reg.version, strategies_registered=len(reg.all_strategies())),
            stale=arch_result.stale,
            stale_reasons=list(arch_result.stale_reasons),
        )

    candidate_pool = arch_result.eligible_candidates + arch_result.conditional_candidates
    if req.architecture_candidate_ids:
        wanted = set(req.architecture_candidate_ids)
        candidate_pool = [c for c in candidate_pool if c.candidate_id in wanted]
    candidate_pool = [c for c in candidate_pool if not c.stale and c.eligibility in {"ELIGIBLE", "CONDITIONAL"}]

    if not candidate_pool:
        return PipelineGenerationResult(
            generation_id=gen_id,
            workspace_id=profile.workspace_id,
            project_id=profile.project_id,
            architecture_generation_id=arch_result.generation_id,
            requirements_revision=profile.revision,
            source_revision=snapshot.revision,
            catalogue_version=reg.version,
            status="NO_ELIGIBLE_PIPELINES",
            coverage=PipelineCoverageSummary(catalogue_version=reg.version, strategies_registered=len(reg.all_strategies())),
        )

    budget = SearchBudget(
        max_accepted_candidates=min(req.max_candidates, PLATFORM_MAX_CANDIDATES),
        max_conditional_candidates=min(req.max_candidates, PLATFORM_MAX_CANDIDATES),
        max_expanded_states=min(req.max_expanded_states, PLATFORM_MAX_EXPANDED_STATES),
    )

    stats: dict[str, Any] = {
        "theoretical_combinations": 0,
        "expanded": 0,
        "pruned": 0,
        "rejections": [],
        "truncated": False,
        "termination_reason": "completed",
    }

    # Fair round-robin lazy generators across architectures
    gens = [
        (arch, _lazy_enumerate_for_arch(arch, profile, snapshot, reg, knowledge, capabilities, stats, budget, t0))
        for arch in candidate_pool
    ]
    per_arch_count: dict[str, int] = {a.candidate_id: 0 for a in candidate_pool}
    eligible: list[PipelineCandidate] = []
    conditional: list[PipelineCandidate] = []
    seen_fps: set[str] = set()
    duplicates = 0
    constructed = 0

    active_gens = list(gens)
    while active_gens and (len(eligible) + len(conditional)) < budget.max_accepted_candidates:
        next_round = []
        for arch, it in active_gens:
            if (len(eligible) + len(conditional)) >= budget.max_accepted_candidates:
                stats["truncated"] = True
                stats["termination_reason"] = "max_candidates_reached"
                break
            if per_arch_count[arch.candidate_id] >= budget.per_architecture_quota:
                continue
            try:
                cand = next(it)
            except StopIteration:
                continue
            constructed += 1
            if cand.fingerprint in seen_fps:
                duplicates += 1
                next_round.append((arch, it))
                continue
            seen_fps.add(cand.fingerprint)
            per_arch_count[arch.candidate_id] += 1
            if cand.eligibility == "ELIGIBLE":
                eligible.append(cand)
            elif cand.eligibility == "CONDITIONAL":
                conditional.append(cand)
            else:
                stats["rejections"].append(PipelineRejectionSummary(
                    architecture_candidate_id=arch.candidate_id, ci_engine=cand.ci_engine,
                    strategy_summary=cand.deployment_strategy, violated_constraint="dag_validation",
                    reason="; ".join(cand.rejection_reasons) or "Validation failed",
                ))
            next_round.append((arch, it))
        active_gens = next_round
        if stats["truncated"]:
            break

    # Aggregate equivalent rejections
    agg_rej: dict[tuple[str, str, str], PipelineRejectionSummary] = {}
    for r in stats["rejections"]:
        key = (r.architecture_candidate_id, r.violated_constraint, r.reason)
        if key in agg_rej:
            agg_rej[key].count += 1
        elif len(agg_rej) < budget.max_rejected_summaries:
            agg_rej[key] = r

    duration_ms = int((time.monotonic() - t0) * 1000)
    if stats["truncated"]:
        status: Literal[
            "COMPLETED",
            "COMPLETED_WITH_CONDITIONS",
            "NO_ELIGIBLE_PIPELINES",
            "ARCHITECTURE_BLOCKED",
            "STALE",
            "TRUNCATED",
        ] = "TRUNCATED"
    elif not eligible and not conditional:
        status = "NO_ELIGIBLE_PIPELINES"
    elif conditional and not eligible:
        status = "COMPLETED_WITH_CONDITIONS"
    else:
        status = "COMPLETED"

    cov = PipelineCoverageSummary(
        catalogue_version=reg.version,
        architectures_considered=len(candidate_pool),
        architectures_omitted=max(0, len(candidate_pool) - sum(1 for v in per_arch_count.values() if v > 0)),
        strategies_registered=len(reg.all_strategies()),
        theoretical_combinations=stats["theoretical_combinations"],
        search_states_expanded=stats["expanded"],
        partial_branches_pruned=stats["pruned"],
        candidates_constructed=constructed,
        candidates_eligible=len(eligible),
        candidates_conditional=len(conditional),
        candidates_rejected=sum(r.count for r in agg_rej.values()),
        duplicates_removed=duplicates,
        omitted_branches_or_unknown="unknown (pruned/bounded)" if stats["truncated"] else "0",
        termination_reason=stats["termination_reason"],
        truncated=stats["truncated"],
        duration_ms=duration_ms,
    )

    return PipelineGenerationResult(
        generation_id=gen_id,
        workspace_id=profile.workspace_id,
        project_id=profile.project_id,
        architecture_generation_id=arch_result.generation_id,
        requirements_revision=profile.revision,
        source_revision=snapshot.revision,
        catalogue_version=reg.version,
        status=status,
        architectures_considered=[a.candidate_id for a in candidate_pool],
        eligible_candidates=eligible,
        conditional_candidates=conditional,
        rejected_summaries=list(agg_rej.values()),
        coverage=cov,
    )


def invalidate_pipeline_generation(
    result: PipelineGenerationResult,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    current_catalogue_version: str | None = None,
    architecture_stale: bool = False,
) -> PipelineGenerationResult:
    """Mark stored pipeline generation stale when upstream inputs change."""
    reasons = list(result.stale_reasons)
    if architecture_stale:
        reasons.append("Upstream M43 architecture generation is stale.")
    if current_requirements_revision is not None and result.requirements_revision != current_requirements_revision:
        reasons.append(f"Requirements revision changed ({result.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and result.source_revision != current_source_revision:
        reasons.append(f"Source snapshot changed ({result.source_revision} -> {current_source_revision}).")
    if current_catalogue_version is not None and result.catalogue_version != current_catalogue_version:
        reasons.append(f"Stage catalogue changed ({result.catalogue_version} -> {current_catalogue_version}).")
    if not reasons:
        return result

    dedup = list(dict.fromkeys(reasons))
    updated = result.model_copy(deep=True)
    updated.stale = True
    updated.stale_reasons = dedup
    updated.status = "STALE"
    for c in updated.eligible_candidates + updated.conditional_candidates:
        c.stale = True
        c.stale_reasons = dedup
        c.eligibility = "STALE"
        c.eligible_for_m45 = False
    return updated


def export_m45_handoff(
    result: PipelineGenerationResult,
    candidate_id: str,
) -> M45CompatibilityHandoff:
    """Export versioned M45 compatibility and ranking handoff for an eligible/conditional non-stale pipeline."""
    if result.stale or result.status == "STALE":
        raise ValueError("Cannot export M45 handoff from a stale pipeline generation.")
    cand = next((c for c in (result.eligible_candidates + result.conditional_candidates) if c.candidate_id == candidate_id), None)
    if cand is None:
        raise ValueError(f"Pipeline candidate '{candidate_id}' not found or rejected.")
    if cand.stale or cand.eligibility in {"REJECTED", "STALE", "SUPERSEDED", "UNASSESSED"} or not cand.eligible_for_m45:
        raise ValueError(f"Pipeline candidate '{candidate_id}' is not eligible for M45 handoff (status={cand.eligibility}).")

    return M45CompatibilityHandoff(
        generation_id=result.generation_id,
        candidate_id=cand.candidate_id,
        candidate_fingerprint=cand.fingerprint,
        architecture_candidate_id=cand.architecture_candidate_id,
        architecture_fingerprint=cand.architecture_fingerprint,
        workspace_id=cand.workspace_id,
        project_id=cand.project_id,
        requirements_revision=cand.requirements_revision,
        source_revision=cand.source_revision,
        ci_engine=cand.ci_engine,
        runner_environment=cand.runner_environment,
        stages=cand.stages,
        dependencies=cand.dependencies,
        artifacts=cand.artifacts,
        deployment_targets=[s.execution_environment for s in cand.stages if s.logical_role == "deploy"],
        constraint_evaluations=cand.constraint_evaluations,
        required_capabilities=[p.capability_id for p in cand.prerequisites if p.capability_id],
        preserved_configs=cand.preserved_configs,
        financial_unknowns=[u for u in cand.unknowns if "cost" in u.lower() or "budget" in u.lower() or "quota" in u.lower()],
        operational_prerequisites=[p.description for p in cand.prerequisites],
        security_requirements=[s.strategy_id for s in cand.stages if s.logical_role in {"security", "approval"}],
        coverage=result.coverage,
        eligibility=cand.eligibility,
        evidence_refs=[e.ref for e in cand.evidence],
    )
