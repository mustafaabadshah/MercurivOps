from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field

from foundation.v3.continuous_knowledge import resolve_canonical_technology
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.project_context import ProjectConstraints

RequirementStrength = Literal[
    "HARD_CONSTRAINT",
    "SOFT_PREFERENCE",
    "OPTIMIZATION_OBJECTIVE",
    "OBSERVED_EXISTING_STATE",
    "ASSUMPTION",
    "UNKNOWN",
]

RequirementOrigin = Literal[
    "USER_EXPLICIT",
    "USER_CONFIRMED",
    "PROJECT_FILE",
    "PROJECT_INTELLIGENCE",
    "ENVIRONMENT_INVENTORY",
    "CONNECTOR_EVIDENCE",
    "TECHNOLOGY_KNOWLEDGE",
    "OFFICIAL_RESEARCH",
    "SYSTEM_POLICY",
    "MODEL_INFERENCE",
    "DEFAULT_PROPOSAL",
]

ReadinessStatus = Literal[
    "DRAFT",
    "NEEDS_CLARIFICATION",
    "CONFLICTED",
    "READY_WITH_ASSUMPTIONS",
    "READY_FOR_ARCHITECTURE_GENERATION",
    "STALE",
    "SUPERSEDED",
]

ConflictKind = Literal[
    "CONFIRMED_CONFLICT",
    "POTENTIAL_CONFLICT",
    "MISSING_EVIDENCE",
    "COMPATIBILITY_UNKNOWN",
    "USER_DECISION_REQUIRED",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequirementRecord(StrictModel):
    req_id: str
    category: str
    key: str
    description: str
    value: Any = None
    unit: str | None = None
    strength: RequirementStrength
    origin: RequirementOrigin
    confidence: Literal["verified", "high", "medium", "low", "unknown"] = "high"
    confirmed_by_user: bool = False
    stale: bool = False
    evidence_refs: list[str] = Field(default_factory=list)
    scope: str = "project"
    revision: int = 1
    updated_at: int = Field(default_factory=lambda: int(time.time()))


class NormalizedBudget(StrictModel):
    incremental_monthly_usd: str | None = None  # Decimal string to preserve exact precision
    existing_infra_already_paid: bool = False
    currency: str = "USD"
    period: Literal["monthly", "annual", "unknown"] = "monthly"
    original_text: str = ""
    is_unknown: bool = True

    def as_decimal(self) -> Decimal | None:
        if self.incremental_monthly_usd is None:
            return None
        try:
            return Decimal(self.incremental_monthly_usd)
        except InvalidOperation:
            return None


class DataOpsRequirements(StrictModel):
    """Structured DataOps/MLOps requirements. Optional and additive; unknown values stay unknown."""

    kind: Literal["dataops", "mlops"] = "dataops"
    source_systems: list[str] = Field(default_factory=list)
    destination_systems: list[str] = Field(default_factory=list)
    data_formats: list[str] = Field(default_factory=list)
    data_volume: str | None = None
    ingestion_frequency: str | None = None
    execution_mode: Literal["batch", "streaming", "micro_batch", "unknown"] = "unknown"
    processing: Literal["etl", "elt", "unknown"] = "unknown"
    schema_requirements: list[str] = Field(default_factory=list)
    transformation_requirements: list[str] = Field(default_factory=list)
    data_quality_requirements: list[str] = Field(default_factory=list)
    scheduling: str | None = None
    storage: str | None = None
    compute_constraints: list[str] = Field(default_factory=list)
    recovery: str | None = None
    data_residency: str | None = None
    credential_refs: list[str] = Field(default_factory=list)
    training_data: str | None = None
    preprocessing: list[str] = Field(default_factory=list)
    feature_transformation: list[str] = Field(default_factory=list)
    evaluation_metrics: list[str] = Field(default_factory=list)
    model_artifact_persistence: bool | None = None
    batch_inference: bool | None = None
    reproducibility: str | None = None
    monitoring: list[str] = Field(default_factory=list)


class RequirementConflict(StrictModel):
    conflict_id: str
    kind: ConflictKind
    requirement_ids: list[str] = Field(default_factory=list)
    explanation: str
    evidence: list[str] = Field(default_factory=list)
    severity: Literal["high", "medium", "low"] = "high"
    blocking: bool = True
    choices: list[str] = Field(default_factory=list)


class ClarificationQuestion(StrictModel):
    question_id: str
    category: str
    prompt: str
    blocking: bool = True
    reason: str = ""
    allowed_responses: list[str] = Field(default_factory=lambda: ["answer", "unknown", "defer", "accept_assumption"])


class ReadinessAssessment(StrictModel):
    status: ReadinessStatus
    blocking_requirements: list[str] = Field(default_factory=list)
    nonblocking_unknowns: list[str] = Field(default_factory=list)
    unconfirmed_assumptions: list[str] = Field(default_factory=list)
    required_user_decisions: list[str] = Field(default_factory=list)
    profile_revision: int = 1
    source_revision: str | None = None
    reasons: list[str] = Field(default_factory=list)


class EngineeringRequirementsProfile(StrictModel):
    profile_id: str
    workspace_id: str
    project_id: str
    revision: int = 1
    parent_revision: int | None = None
    conversation_id: str | None = None
    source_snapshot_id: str | None = None
    source_revision: str | None = None
    objective: str = ""
    requirements: list[RequirementRecord] = Field(default_factory=list)
    normalized_budget: NormalizedBudget = Field(default_factory=NormalizedBudget)
    required_technologies: list[str] = Field(default_factory=list)
    preferred_technologies: list[str] = Field(default_factory=list)
    prohibited_technologies: list[str] = Field(default_factory=list)
    preserve_existing_configs: list[str] = Field(default_factory=list)
    connected_capabilities: list[str] = Field(default_factory=list)
    dataops: DataOpsRequirements | None = None
    unknowns: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    conflicts: list[RequirementConflict] = Field(default_factory=list)
    clarifications: list[ClarificationQuestion] = Field(default_factory=list)
    readiness: ReadinessAssessment = Field(default_factory=lambda: ReadinessAssessment(status="DRAFT"))
    revision_digest: str = ""
    created_at: int = Field(default_factory=lambda: int(time.time()))
    updated_at: int = Field(default_factory=lambda: int(time.time()))

    def compute_digest(self) -> str:
        payload = self.model_dump(mode="json", exclude={"revision_digest", "updated_at"})
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class M43ArchitectureHandoff(StrictModel):
    project_id: str
    workspace_id: str
    requirements_revision: int
    revision_digest: str
    source_revision: str | None = None
    objective: str
    observed_stack: list[str] = Field(default_factory=list)
    hard_constraints: list[RequirementRecord] = Field(default_factory=list)
    soft_preferences: list[RequirementRecord] = Field(default_factory=list)
    optimization_objectives: list[RequirementRecord] = Field(default_factory=list)
    normalized_budget: NormalizedBudget
    required_technologies: list[str] = Field(default_factory=list)
    preferred_technologies: list[str] = Field(default_factory=list)
    prohibited_technologies: list[str] = Field(default_factory=list)
    preserve_existing_configs: list[str] = Field(default_factory=list)
    connected_capabilities: list[str] = Field(default_factory=list)
    dataops: DataOpsRequirements | None = None
    conflicts: list[RequirementConflict] = Field(default_factory=list)
    unconfirmed_assumptions: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    readiness: ReadinessAssessment


def extract_requirements_from_project(
    snapshot: ProjectIntelligenceSnapshot,
    *,
    raw_docs: list[Any] | None = None,
    connected_capabilities: list[str] | None = None,
) -> list[RequirementRecord]:
    """Deterministically extract OBSERVED_EXISTING_STATE records from indexed project evidence."""
    out: list[RequirementRecord] = []
    now_ts = int(time.time())
    langs = sorted({f.language for f in snapshot.files.values() if f.language != "other"})
    if langs:
        out.append(RequirementRecord(
            req_id="obs_languages",
            category="technology_stack",
            key="observed_languages",
            description=f"Observed repository languages: {', '.join(langs)}",
            value=langs,
            strength="OBSERVED_EXISTING_STATE",
            origin="PROJECT_INTELLIGENCE",
            confidence="verified",
            evidence_refs=[f"rev:{snapshot.revision}"],
            updated_at=now_ts,
        ))
    for path, frec in snapshot.files.items():
        if frec.kind == "container":
            out.append(RequirementRecord(
                req_id=f"obs_container_{hashlib.sha256(path.encode()).hexdigest()[:6]}",
                category="existing_configuration",
                key="existing_dockerfile",
                description=f"Observed container definition at {path}",
                value=path,
                strength="OBSERVED_EXISTING_STATE",
                origin="PROJECT_FILE",
                confidence="verified",
                evidence_refs=[f"{path}@{frec.sha256[:12]}"],
                updated_at=now_ts,
            ))
        elif frec.kind == "ci":
            eng = frec.metadata.get("ci_engine", "ci")
            out.append(RequirementRecord(
                req_id=f"obs_ci_{eng}",
                category="existing_configuration",
                key="existing_ci",
                description=f"Observed CI workflow ({eng}) at {path}",
                value=eng,
                strength="OBSERVED_EXISTING_STATE",
                origin="PROJECT_FILE",
                confidence="verified",
                evidence_refs=[f"{path}@{frec.sha256[:12]}"],
                updated_at=now_ts,
            ))
        elif frec.kind == "kubernetes":
            out.append(RequirementRecord(
                req_id=f"obs_k8s_{hashlib.sha256(path.encode()).hexdigest()[:6]}",
                category="existing_configuration",
                key="existing_kubernetes_manifest",
                description=f"Observed Kubernetes manifest at {path} (does not imply user requirement)",
                value=path,
                strength="OBSERVED_EXISTING_STATE",
                origin="PROJECT_FILE",
                confidence="verified",
                evidence_refs=[f"{path}@{frec.sha256[:12]}"],
                updated_at=now_ts,
            ))
    for d in raw_docs or []:
        if getattr(d, "path", "") == "pyproject.toml":
            try:
                parsed = tomllib.loads(str(getattr(d, "text", "")))
                req_py = (parsed.get("project") or {}).get("requires-python")
                if req_py:
                    out.append(RequirementRecord(
                        req_id="obs_requires_python",
                        category="runtime",
                        key="declared_requires_python",
                        description=f"Repository pyproject.toml declares requires-python = {req_py}",
                        value=req_py,
                        strength="OBSERVED_EXISTING_STATE",
                        origin="PROJECT_FILE",
                        confidence="verified",
                        evidence_refs=["pyproject.toml"],
                        updated_at=now_ts,
                    ))
            except tomllib.TOMLDecodeError:
                pass
    if connected_capabilities:
        out.append(RequirementRecord(
            req_id="obs_connected_capabilities",
            category="connected_capabilities",
            key="connected_capabilities",
            description=f"Connected capabilities: {', '.join(sorted(connected_capabilities))}",
            value=sorted(connected_capabilities),
            strength="OBSERVED_EXISTING_STATE",
            origin="CONNECTOR_EVIDENCE",
            confidence="verified",
            updated_at=now_ts,
        ))
    return out


_TECH_TOKENS = [
    ("kubernetes", r"\b(?:kubernetes|k8s)\b"),
    ("github_actions", r"\bgithub\s+actions?\b"),
    ("jenkins", r"\bjenkins\b"),
    ("gitlab_ci", r"\bgitlab\s*ci\b"),
    ("docker", r"\bdocker\b"),
    ("postgresql", r"\b(?:postgresql|postgres)\b"),
    ("opentofu", r"\b(?:opentofu|tofu)\b"),
    ("terraform", r"\bterraform\b"),
    ("aws", r"\baws\b"),
    ("vps", r"\bvps\b"),
]


def extract_requirements_from_message(
    message: str,
    *,
    origin: RequirementOrigin = "USER_EXPLICIT",
    confirmed: bool = True,
) -> tuple[list[RequirementRecord], NormalizedBudget | None, list[str], list[str], list[str], list[str]]:
    """Extract typed requirements, budget, required/preferred/prohibited techs, and preservations."""
    text = (message or "").strip()
    low = text.lower()
    now_ts = int(time.time())
    reqs: list[RequirementRecord] = []
    required: list[str] = []
    preferred: list[str] = []
    prohibited: list[str] = []
    preserve: list[str] = []
    budget: NormalizedBudget | None = None

    # 1. Budget extraction (Decimal-safe, incremental vs existing)
    if re.search(r"(?:additional|incremental|extra).{0,25}(?:zero|\$0\b|nothing|no\s+(?:extra|additional)\s+money)", low) or "don't want to spend additional money" in low:
        budget = NormalizedBudget(
            incremental_monthly_usd="0.00",
            existing_infra_already_paid="existing" in low or "already have" in low,
            original_text=text[:200],
            is_unknown=False,
        )
        reqs.append(RequirementRecord(
            req_id="req_budget_zero_incremental",
            category="financial",
            key="incremental_monthly_budget_usd",
            description="Zero additional monthly infrastructure spend",
            value="0.00",
            unit="USD/month",
            strength="HARD_CONSTRAINT",
            origin=origin,
            confirmed_by_user=confirmed,
            evidence_refs=["user_message"],
            updated_at=now_ts,
        ))
    else:
        m_usd = re.search(r"(?:below|under|max(?:imum)?|budget(?:\s+of)?)\s*\$\s*(\d+(?:\.\d{1,2})?)\s*(?:/|per\s+)?(month|mo|year|yr)?", low)
        if m_usd:
            amt = Decimal(m_usd.group(1))
            per = "annual" if (m_usd.group(2) or "").startswith("y") else "monthly"
            budget = NormalizedBudget(
                incremental_monthly_usd=str(amt.quantize(Decimal("0.01"))),
                period=per,
                original_text=m_usd.group(0),
                is_unknown=False,
            )
            reqs.append(RequirementRecord(
                req_id="req_budget_cap",
                category="financial",
                key="max_monthly_budget_usd",
                description=f"Maximum {per} budget ${budget.incremental_monthly_usd}",
                value=budget.incremental_monthly_usd,
                unit=f"USD/{per}",
                strength="HARD_CONSTRAINT",
                origin=origin,
                confirmed_by_user=confirmed,
                evidence_refs=["user_message"],
                updated_at=now_ts,
            ))

    # 2. Technology rules (prohibit, require, prefer)
    for raw_tech, pat in _TECH_TOKENS:
        if not re.search(pat, low):
            continue
        canon = resolve_canonical_technology(raw_tech)["canonical_id"]
        matched_hard = False
        if re.search(rf"(?:no|avoid|do\s+not\s+use|don't\s+use|prohibit|without|never\s+use)\s+{pat}", low):
            matched_hard = True
            prohibited.append(canon)
            reqs.append(RequirementRecord(
                req_id=f"req_prohibit_{canon}",
                category="technology_constraint",
                key=f"prohibit_{canon}",
                description=f"Prohibit {canon}",
                value=canon,
                strength="HARD_CONSTRAINT",
                origin=origin,
                confirmed_by_user=confirmed,
                evidence_refs=["user_message"],
                updated_at=now_ts,
            ))
        if re.search(rf"(?:must(?:\s+use)?|require|using\s+my\s+(?:current|existing)|only|keep\s+my\s+existing|remain\s+on)\s+(?!.*\bno\b)(?:.*?\b)?{pat}|{pat}\s+(?:is\s+required|must)", low) and re.search(rf"(?:must(?:\s+use)?|require)\s+(?:\w+\s+){{0,3}}{pat}", low):
            matched_hard = True
            required.append(canon)
            reqs.append(RequirementRecord(
                req_id=f"req_require_{canon}",
                category="technology_constraint",
                key=f"require_{canon}",
                description=f"Require {canon}",
                value=canon,
                strength="HARD_CONSTRAINT",
                origin=origin,
                confirmed_by_user=confirmed,
                evidence_refs=["user_message"],
                updated_at=now_ts,
            ))
        if not matched_hard:
            if re.search(rf"(?:prefer|if\s+possible|ideally)\s+.*{pat}|{pat}.*(?:if\s+possible)", low):
                preferred.append(canon)
                reqs.append(RequirementRecord(
                    req_id=f"req_prefer_{canon}",
                    category="technology_preference",
                    key=f"prefer_{canon}",
                    description=f"Prefer {canon}",
                    value=canon,
                    strength="SOFT_PREFERENCE",
                    origin=origin,
                    confirmed_by_user=confirmed,
                    evidence_refs=["user_message"],
                    updated_at=now_ts,
                ))
            else:
                preferred.append(canon)
                reqs.append(RequirementRecord(
                    req_id=f"req_prefer_{canon}",
                    category="technology_preference",
                    key=f"prefer_{canon}",
                    description=f"Candidate technology mentioned: {canon}",
                    value=canon,
                    strength="SOFT_PREFERENCE",
                    origin=origin,
                    confirmed_by_user=confirmed,
                    evidence_refs=["user_message"],
                    updated_at=now_ts,
                ))

    # 3. Preservation & Python version constraints
    if re.search(r"(?:preserve|keep|untouched|do\s+not\s+modify).{0,30}(?:database|docker|ci|workflow|production|existing|working)", low):
        preserve.append("existing_working_configs")
        reqs.append(RequirementRecord(
            req_id="req_preserve_existing",
            category="preservation",
            key="preserve_existing_configs",
            description="Preserve existing working infrastructure/database/configuration",
            value=True,
            strength="HARD_CONSTRAINT",
            origin=origin,
            confirmed_by_user=confirmed,
            evidence_refs=["user_message"],
            updated_at=now_ts,
        ))
    m_py = re.search(r"\bpython\s+(\d+\.\d+(?:\.\d+)?)\b", low)
    if m_py:
        reqs.append(RequirementRecord(
            req_id="req_python_version",
            category="runtime",
            key="requested_python_version",
            description=f"Requested Python version {m_py.group(1)}",
            value=m_py.group(1),
            strength="HARD_CONSTRAINT",
            origin=origin,
            confirmed_by_user=confirmed,
            evidence_refs=["user_message"],
            updated_at=now_ts,
        ))
    if ("minimize" in low and "cost" in low) or "free tools" in low:
        reqs.append(RequirementRecord(
            req_id="req_opt_cost",
            category="optimization",
            key="minimize_cost",
            description="Minimize monthly operating cost",
            value="minimize_cost",
            strength="OPTIMIZATION_OBJECTIVE",
            origin=origin,
            confirmed_by_user=confirmed,
            evidence_refs=["user_message"],
            updated_at=now_ts,
        ))
    return reqs, budget, sorted(set(required)), sorted(set(preferred)), sorted(set(prohibited)), sorted(set(preserve))


def detect_requirement_conflicts(profile: EngineeringRequirementsProfile) -> list[RequirementConflict]:
    """Deterministically detect confirmed conflicts across technologies, budgets, and runtime versions."""
    conflicts: list[RequirementConflict] = []
    overlap = sorted(set(profile.required_technologies) & set(profile.prohibited_technologies))
    for tech in overlap:
        conflicts.append(RequirementConflict(
            conflict_id=f"conf_tech_{tech}",
            kind="CONFIRMED_CONFLICT",
            requirement_ids=[f"req_require_{tech}", f"req_prohibit_{tech}"],
            explanation=f"Technology '{tech}' is both required and prohibited.",
            severity="high",
            blocking=True,
            choices=[f"Allow {tech}", f"Keep {tech} prohibited and remove requirement"],
        ))

    # Python version vs declared requires-python
    req_py = next((r for r in profile.requirements if r.key == "requested_python_version"), None)
    obs_py = next((r for r in profile.requirements if r.key == "declared_requires_python" and not r.stale), None)
    if req_py and obs_py:
        try:
            spec = SpecifierSet(str(obs_py.value))
            if not spec.contains(Version(str(req_py.value)), prereleases=True):
                conflicts.append(RequirementConflict(
                    conflict_id="conf_python_compat",
                    kind="CONFIRMED_CONFLICT",
                    requirement_ids=[req_py.req_id, obs_py.req_id],
                    explanation=f"Requested Python {req_py.value} violates repository constraint {obs_py.value}.",
                    evidence=obs_py.evidence_refs,
                    severity="high",
                    blocking=True,
                    choices=[f"Update target Python to satisfy {obs_py.value}", "Plan explicit Python constraint migration"],
                ))
        except (InvalidSpecifier, ValueError):
            pass

    # Zero incremental budget vs paid-only managed cloud requirement
    budget_dec = profile.normalized_budget.as_decimal()
    if budget_dec is not None and budget_dec == Decimal("0") and "aws" in profile.required_technologies and "vps" not in profile.required_technologies:
        conflicts.append(RequirementConflict(
            conflict_id="conf_budget_aws",
            kind="POTENTIAL_CONFLICT",
            requirement_ids=["req_budget_zero_incremental", "req_require_aws"],
            explanation="Zero incremental monthly budget may conflict with non-free-tier AWS resources.",
            severity="medium",
            blocking=False,
            choices=["Confirm free-tier-only AWS scope", "Specify non-zero monthly budget"],
        ))
    return conflicts


def build_clarifications_and_readiness(profile: EngineeringRequirementsProfile) -> tuple[list[ClarificationQuestion], list[str], ReadinessAssessment]:
    questions: list[ClarificationQuestion] = []
    unknowns: list[str] = []
    has_target = any(t in (profile.required_technologies + profile.preferred_technologies) for t in ("vps", "kubernetes", "aws"))
    if not has_target:
        unknowns.append("deployment_target")
        questions.append(ClarificationQuestion(
            question_id="clar_deployment_target",
            category="deployment",
            prompt="Which deployment target should be used (existing VPS, managed containers, or cloud)?",
            blocking=True,
            reason="Deployment target materially changes candidate architectures.",
        ))
    elif "vps" in (profile.required_technologies + profile.preferred_technologies) and not any(
        r.key == "vps_dedicated" for r in profile.requirements
    ):
        unknowns.append("vps_dedication")
        questions.append(ClarificationQuestion(
            question_id="clar_vps_dedicated",
            category="infrastructure",
            prompt="Is the existing VPS dedicated to this project or shared with other applications?",
            blocking=False,
            reason="Shared VPS requires port/reverse-proxy isolation.",
        ))
    if profile.normalized_budget.is_unknown:
        unknowns.append("monthly_budget")

    blocking_conflicts = [c for c in profile.conflicts if c.blocking]
    unconfirmed = [r.req_id for r in profile.requirements if r.strength == "ASSUMPTION" and not r.confirmed_by_user]
    if any(r.stale for r in profile.requirements):
        status: ReadinessStatus = "STALE"
    elif blocking_conflicts:
        status = "CONFLICTED"
    elif any(q.blocking for q in questions):
        status = "NEEDS_CLARIFICATION"
    elif unconfirmed:
        status = "READY_WITH_ASSUMPTIONS"
    else:
        status = "READY_FOR_ARCHITECTURE_GENERATION"

    readiness = ReadinessAssessment(
        status=status,
        blocking_requirements=[c.conflict_id for c in blocking_conflicts] + [q.question_id for q in questions if q.blocking],
        nonblocking_unknowns=unknowns,
        unconfirmed_assumptions=unconfirmed,
        required_user_decisions=[q.prompt for q in questions],
        profile_revision=profile.revision,
        source_revision=profile.source_revision,
        reasons=[c.explanation for c in blocking_conflicts] or [q.reason for q in questions if q.blocking] or ["Requirements sufficient for M43 architecture candidate generation."],
    )
    return questions, unknowns, readiness


def apply_to_pipeline_constraints(profile: EngineeringRequirementsProfile) -> ProjectConstraints:
    """Bridge verified M42 requirements into M33-M39 PipelineSynthesizer constraints."""
    prohibited = set(profile.prohibited_technologies)
    required = set(profile.required_technologies)
    budget_dec = profile.normalized_budget.as_decimal()
    return ProjectConstraints(
        require_kubernetes=("kubernetes" in required and "kubernetes" not in prohibited),
        allow_kubernetes=("kubernetes" not in prohibited),
        allow_self_hosted=("vps" not in prohibited),
        prefer_managed=("kubernetes" not in prohibited and "vps" not in required),
        budget_sensitivity="cost_conscious" if (budget_dec is None or budget_dec <= Decimal("25")) else "balanced",
    )


def export_m43_handoff(profile: EngineeringRequirementsProfile) -> M43ArchitectureHandoff:
    return M43ArchitectureHandoff(
        project_id=profile.project_id,
        workspace_id=profile.workspace_id,
        requirements_revision=profile.revision,
        revision_digest=profile.revision_digest or profile.compute_digest(),
        source_revision=profile.source_revision,
        objective=profile.objective,
        observed_stack=[
            str(r.value) for r in profile.requirements if r.strength == "OBSERVED_EXISTING_STATE"
        ],
        hard_constraints=[r for r in profile.requirements if r.strength == "HARD_CONSTRAINT"],
        soft_preferences=[r for r in profile.requirements if r.strength == "SOFT_PREFERENCE"],
        optimization_objectives=[r for r in profile.requirements if r.strength == "OPTIMIZATION_OBJECTIVE"],
        normalized_budget=profile.normalized_budget,
        required_technologies=profile.required_technologies,
        preferred_technologies=profile.preferred_technologies,
        prohibited_technologies=profile.prohibited_technologies,
        preserve_existing_configs=profile.preserve_existing_configs,
        connected_capabilities=profile.connected_capabilities,
        dataops=profile.dataops,
        conflicts=profile.conflicts,
        unconfirmed_assumptions=profile.assumptions,
        unknowns=profile.unknowns,
        readiness=profile.readiness,
    )


def invalidate_on_source_change(
    profile: EngineeringRequirementsProfile,
    new_snapshot: ProjectIntelligenceSnapshot,
    *,
    raw_docs: list[Any] | None = None,
) -> EngineeringRequirementsProfile:
    """Refresh observed project facts on source change while preserving user-confirmed constraints."""
    preserved = [r for r in profile.requirements if r.origin in {"USER_EXPLICIT", "USER_CONFIRMED", "SYSTEM_POLICY"}]
    refreshed_obs = extract_requirements_from_project(
        new_snapshot, raw_docs=raw_docs, connected_capabilities=profile.connected_capabilities
    )
    updated = profile.model_copy(
        update={
            "revision": profile.revision + 1,
            "parent_revision": profile.revision,
            "source_revision": new_snapshot.revision,
            "requirements": preserved + refreshed_obs,
            "updated_at": int(time.time()),
        }
    )
    updated.conflicts = detect_requirement_conflicts(updated)
    questions, unknowns, readiness = build_clarifications_and_readiness(updated)
    updated.clarifications = questions
    updated.unknowns = unknowns
    updated.readiness = readiness
    updated.revision_digest = updated.compute_digest()
    return updated


def build_or_refine_requirements_profile(
    workspace_id: str,
    project_id: str,
    snapshot: ProjectIntelligenceSnapshot,
    *,
    raw_docs: list[Any] | None = None,
    message: str = "",
    dataops: DataOpsRequirements | None = None,
    prior_profile: EngineeringRequirementsProfile | None = None,
    conversation_id: str | None = None,
    connected_capabilities: list[str] | None = None,
    confirm_req_ids: list[str] | None = None,
    reject_req_ids: list[str] | None = None,
    clarification_answers: dict[str, str] | None = None,
) -> EngineeringRequirementsProfile:
    """Create or refine a versioned EngineeringRequirementsProfile from project + conversational evidence."""
    now_ts = int(time.time())
    obs_reqs = extract_requirements_from_project(
        snapshot, raw_docs=raw_docs, connected_capabilities=connected_capabilities
    )
    msg_reqs, msg_budget, msg_req_t, msg_pref_t, msg_proh_t, msg_pres = (
        extract_requirements_from_message(message)
        if message.strip()
        else ([], None, [], [], [], [])
    )

    prior_user_reqs = (
        [r for r in prior_profile.requirements if r.origin in {"USER_EXPLICIT", "USER_CONFIRMED", "ASSUMPTION", "SYSTEM_POLICY"}]
        if prior_profile
        else []
    )
    merged_by_key: dict[str, RequirementRecord] = {r.req_id: r for r in prior_user_reqs}
    for r in msg_reqs:
        merged_by_key[r.req_id] = r

    for rid in confirm_req_ids or []:
        if rid in merged_by_key:
            merged_by_key[rid] = merged_by_key[rid].model_copy(
                update={"confirmed_by_user": True, "origin": "USER_CONFIRMED"}
            )
    for rid in reject_req_ids or []:
        merged_by_key.pop(rid, None)
    for qkey, ans in (clarification_answers or {}).items():
        merged_by_key[f"req_clar_{qkey}"] = RequirementRecord(
            req_id=f"req_clar_{qkey}",
            category="clarification",
            key=qkey,
            description=f"User answered {qkey}: {ans}",
            value=ans,
            strength="HARD_CONSTRAINT",
            origin="USER_CONFIRMED",
            confirmed_by_user=True,
            evidence_refs=["user_clarification"],
            updated_at=now_ts,
        )

    prohibited = set(prior_profile.prohibited_technologies if prior_profile else []) | set(msg_proh_t)
    required = (set(prior_profile.required_technologies if prior_profile else []) | set(msg_req_t)) - (set(msg_proh_t) - set(msg_req_t))
    preferred = (set(prior_profile.preferred_technologies if prior_profile else []) | set(msg_pref_t)) - prohibited
    preserve = sorted(set(prior_profile.preserve_existing_configs if prior_profile else []) | set(msg_pres))

    # Keep prohibited/required consistent when a later turn explicitly prohibits a prior preferred tech
    for p in msg_proh_t:
        merged_by_key.pop(f"req_prefer_{p}", None)

    budget = msg_budget or (prior_profile.normalized_budget if prior_profile else NormalizedBudget())
    objective = (prior_profile.objective if prior_profile and prior_profile.objective else "") or message.strip()[:240]

    profile = EngineeringRequirementsProfile(
        profile_id=prior_profile.profile_id if prior_profile else f"reqp_{hashlib.sha256(f'{workspace_id}:{project_id}'.encode()).hexdigest()[:12]}",
        workspace_id=workspace_id,
        project_id=project_id,
        revision=(prior_profile.revision + 1) if prior_profile else 1,
        parent_revision=prior_profile.revision if prior_profile else None,
        conversation_id=conversation_id or (prior_profile.conversation_id if prior_profile else None),
        source_snapshot_id=snapshot.project_id,
        source_revision=snapshot.revision,
        objective=objective,
        requirements=list(merged_by_key.values()) + obs_reqs,
        normalized_budget=budget,
        required_technologies=sorted(required),
        preferred_technologies=sorted(preferred),
        prohibited_technologies=sorted(prohibited),
        preserve_existing_configs=preserve,
        connected_capabilities=sorted(connected_capabilities or (prior_profile.connected_capabilities if prior_profile else [])),
        dataops=dataops or (prior_profile.dataops if prior_profile else None),
        created_at=prior_profile.created_at if prior_profile else now_ts,
        updated_at=now_ts,
    )
    profile.conflicts = detect_requirement_conflicts(profile)
    questions, unknowns, readiness = build_clarifications_and_readiness(profile)
    profile.clarifications = questions
    profile.unknowns = unknowns
    profile.readiness = readiness
    profile.revision_digest = profile.compute_digest()
    return profile
