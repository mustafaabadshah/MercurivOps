from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from types import SimpleNamespace
from typing import Any

from langchain_core.tools import tool
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from foundation import github, intelligence, models, plans, security_scan, tools
from foundation.agent_runtime.capability_catalog import build_runtime_catalog
from foundation.agent_runtime.chat_contract import safe_text, sanitize_payload
from foundation.agent_runtime.turn_budget import current_stage_report
from foundation.agent_runtime.verification import verify_orchestrator_results_detailed
from foundation.v3 import (
    IncrementalProjectIndexer,
    PipelineSynthesizer,
    ProjectConstraints,
    ResearchBudget,
    ResearchService,
    SafeFetchError,
    analyze_change_impact,
    build_default_compiler_registry,
    build_engineering_assessment,
    build_engineering_graph,
    build_or_refine_requirements_profile,
    estimate_for_pipeline,
    export_m43_handoff,
    export_m44_handoff,
    export_m45_handoff,
    export_m46_handoff,
    export_m47_handoff,
    hybrid_search,
    query_engineering_graph,
    rerank_evaluation,
    resolve_canonical_technology,
    search_technology_knowledge,
)
from foundation.v3 import (
    compile_engineering_artifacts as run_artifact_compilation,
)
from foundation.v3 import (
    enumerate_pipeline_candidates as run_pipeline_enumeration,
)
from foundation.v3 import (
    evaluate_and_rank_candidates as run_compat_evaluation,
)
from foundation.v3 import (
    generate_architecture_candidates as run_architecture_generation,
)
from foundation.v3.connector_contract import Contract, RegisteredOperation
from foundation.v3.knowledge_connector import CAPABILITY_ID as KNOWLEDGE_SEARCH
from foundation.v3.plan_changes import ChangeList, shape_problems


@dataclass(frozen=True)
class ConnectorOffer:
    operation: RegisteredOperation
    invoke: Callable[[Contract], dict[str, Any]]
    available: Callable[[], bool]
    instance_id: str | None = None
    normalized: bool = False
    tool_key: str | None = None
    invoke_with_control: Callable[[Contract, Any], dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        # Stable conversation-scoped selection key. Connection ids, project
        # connector ids, device:<id>, github:<repo>, knowledge and operational
        # are supplied by the caller; otherwise the capability id is used.
        if self.tool_key is None:
            object.__setattr__(self, "tool_key", self.operation.contract.capability_id)


class CIInvestigationInput(BaseModel):
    """Strict typed schema for the governed P7 CI investigation workflow tool."""

    model_config = ConfigDict(extra="forbid")

    objective: str = Field(
        default="Investigate the failing CI run and prepare a minimal verified fix.",
        min_length=1,
        max_length=2000,
    )
    run_id: str | None = Field(default=None)
    base_branch: str = Field(default="", max_length=256)
    repository_id: str | None = Field(default=None, max_length=64)
    evidence_paths: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("run_id", mode="before")
    @classmethod
    def _validate_run_id(cls, value: Any) -> str | None:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        from foundation.v3.workflow_integration import (
            WorkflowIntegrationError,
            normalize_workflow_run_id,
        )

        try:
            return normalize_workflow_run_id(value)
        except WorkflowIntegrationError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("base_branch", mode="before")
    @classmethod
    def _trim_branch(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("repository_id", mode="before")
    @classmethod
    def _trim_repo(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("evidence_paths", mode="before")
    @classmethod
    def _clean_paths(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("evidence_paths must be a list of repository paths.")
        cleaned: list[str] = []
        for raw in value:
            if not isinstance(raw, str):
                raise ValueError("evidence_paths entries must be strings.")
            path = raw.strip().replace("\\", "/")
            if not path or path.startswith("/") or ".." in path.split("/"):
                raise ValueError("evidence_paths must be safe relative repository paths.")
            cleaned.append(path)
        if len(cleaned) > 12:
            raise ValueError("evidence_paths must contain at most 12 paths.")
        return cleaned


@dataclass
class ToolRuntimeContext:
    """Scoped execution context passed into every Deep Agent tool wrapper."""

    workspace_id: str
    actor_role: str = "operator"
    repository_id: str | None = None
    repository_record_id: str | None = None
    evidence_revision: str | None = None
    execution_profile: str | None = None
    managed_read_only: bool = False
    repository_name: str | None = None
    commit_sha: str | None = None
    documents: list[Any] = field(default_factory=list)
    kill_switch_state: str = "normal"
    max_autonomy: str = "L2"
    allow_mutation: bool = False
    repo_revoked: bool = False
    needs_index: bool = False
    approved_plan_digests: set[str] = field(default_factory=set)
    plan_digest_aliases: dict[str, str] = field(default_factory=dict)
    plan_awaiting_changes: bool = False  # this chat has an approved plan whose changes are not saved yet
    plan_wanted: bool = False  # the user ordered a change, so the answer has to be a plan and not the text itself
    changes_saved: bool = False  # this turn saved file changes for review
    consumed_plan_digests: set[str] = field(default_factory=set)
    consume_plan_fn: Callable[[str], bool] | None = None
    kill_switch_fn: Callable[[], str] | None = None
    audit_fn: Callable[[str, dict[str, Any]], None] | None = None
    local_devices: list[dict[str, Any]] = field(default_factory=list)
    connector_reads: dict[str, ConnectorOffer] = field(default_factory=dict)
    excluded_tool_keys: set[str] = field(default_factory=set)
    mage_prepare_fn: Callable[..., str] | None = None
    mage_receipt_fn: Callable[..., str] | None = None
    eng_recommendation_fn: Callable[..., str] | None = None
    artifact_evidence_fn: Callable[..., str] | None = None
    exec_workspace_root: str | None = None
    intelligence_snapshot: Any = None
    requirements_profile: Any = None
    architecture_result: Any = None
    pipeline_result: Any = None
    evaluation_result: Any = None
    artifact_bundle: Any = None
    cost_estimate: Any = None
    comparison_snapshot: Any = None
    engineering_decision: Any = None
    workflow_result: Any = None
    github_engine: Any = None
    github_installation_id: int | None = None
    github_repo_numeric_id: int | None = None
    github_proposal: Any = None
    github_approval: Any = None
    github_last_pr: Any = None
    jenkins_engine: Any = None
    jenkins_proposal: Any = None
    jenkins_approval: Any = None
    jenkins_last_build: Any = None
    working_memory: Any = None
    turn_budget: Any = None
    capability_registry: Any = None
    authorized_capabilities: set[str] | None = None
    revoked_capabilities: set[str] | None = None
    tool_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    actor_id: str | None = None
    authority_fn: Callable[[], bool] | None = None
    conversation_id: str | None = None
    project_id: str | None = None
    research_service: ResearchService | None = None
    research_budget: ResearchBudget | None = None
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    schema_measurements: list[dict[str, Any]] = field(default_factory=list)
    run_control: Any = None
    allowance: Any = None
    model_identity: dict[str, Any] = field(default_factory=dict)
    managed_discovery_fn: Callable[[str], list[dict[str, Any]]] | None = None
    managed_auth_fn: Callable[[str, str, str | None], dict[str, Any]] | None = None
    managed_execute_fn: Callable[[str, str, dict[str, Any], str | None, str | None], dict[str, Any]] | None = None
    # M41 unified harness context
    resource_grant_id: str | None = None
    harness_profile: str | None = None
    task_contract: dict[str, Any] | None = None
    ci_investigation_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    propose_changes_fn: Callable[..., dict[str, Any]] | None = None
    saved_changes_key: str | None = None
    review_changes_fn: Callable[..., list[str] | None] | None = None
    working_memory_save_fn: Callable[[Any], None] | None = None
    working_memory_thread_id: str = "active"
    workflow_results: list[dict[str, Any]] = field(default_factory=list)
    evidence_receipts: list[dict[str, Any]] = field(default_factory=list)
    # The user's message for this turn; scopes reuse of checkpointed specialist answers.
    turn_question: str | None = None
    partial_index: bool = False
    delegation_records: list[dict[str, Any]] = field(default_factory=list)
    model_mode: str = "unknown"
    catalog_extra: list[dict[str, Any]] = field(default_factory=list)
    workflow_project_id: str | None = None
    workflow_repository_id: str | None = None
    workflow_repository_name: str | None = None
    fallback_used: bool = False
    fallback_resolution: dict[str, Any] | None = None
    managed_resume_value: dict[str, Any] | None = None
    managed_prior_requirement: str | None = None
    prior_stage_state: dict[str, Any] | None = None
    evidence_query_cache: dict[str, Any] = field(default_factory=dict)
    repository_stack_snapshot: dict[str, Any] | None = None

    def add_receipt(self, receipt: dict[str, Any]) -> None:
        cleaned = sanitize_payload(receipt)
        self.evidence_receipts.append(cleaned)
        stage = current_stage_report()
        if stage is not None and stage.receipts is not None:
            stage.receipts.append(cleaned)
        if len(self.evidence_receipts) > 64:
            del self.evidence_receipts[:-64]

    def add_workflow_result(self, result: dict[str, Any]) -> None:
        self.workflow_results.append(result)
        if len(self.workflow_results) > 4:
            del self.workflow_results[:-4]

    def add_delegation_record(self, record: dict[str, Any]) -> None:
        self.delegation_records.append(sanitize_payload(record))
        if len(self.delegation_records) > 32:
            del self.delegation_records[:-32]

    def get_research(self) -> tuple[ResearchService, ResearchBudget]:
        if self.research_service is None:
            self.research_service = ResearchService()
        if self.research_budget is None:
            self.research_budget = ResearchBudget()
        return self.research_service, self.research_budget

    def get_intelligence(self) -> Any:
        if self.intelligence_snapshot is None:
            snap = IncrementalProjectIndexer().index(
                self.documents,
                project_id=self.repository_id or self.workspace_id,
                workspace_id=self.workspace_id,
                revision=self.commit_sha or "HEAD",
            )
            self.intelligence_snapshot = build_engineering_graph(snap)
        return self.intelligence_snapshot
    drafted_plans: list[dict[str, Any]] = field(default_factory=list)

    def current_kill_switch(self) -> str:
        if self.kill_switch_fn is not None:
            return self.kill_switch_fn()
        return self.kill_switch_state

    def is_excluded(self, *, tool_key: str | None = None, capability_id: str | None = None,
                    connector_id: str | None = None) -> bool:
        """Return True when a conversation preference excludes the given tool identity.

        This is a preference filter, not an authorization boundary: grants and
        policy still decide whether an offered capability may run.
        """
        excluded = self.excluded_tool_keys
        if not excluded:
            return False
        if {value for value in (tool_key, capability_id, connector_id) if value} & excluded:
            return True
        if capability_id:
            prefix = capability_id.split(".", 1)[0]
            if prefix in excluded:
                return True
            offer = self.connector_reads.get(capability_id)
            if offer is not None and offer.tool_key in excluded:
                return True
        if connector_id == "local-agent" and any(key.startswith("device:") for key in excluded):
            return True
        if connector_id == "github" and any(key.startswith("github:") for key in excluded):
            return True
        return False

    def record(self, tool_name: str, verdict: dict[str, Any], detail: dict[str, Any] | None = None) -> None:
        detail = detail or {}
        allowed = bool(verdict.get("allowed"))
        entry = {
            "tool_name": tool_name,
            "allowed": allowed,
            "reason": verdict.get("reason", ""),
            "risk_level": verdict.get("risk_level", "R0"),
            "policy_decision": "allowed" if allowed else "denied",
            "timestamp_ms": int(time.time() * 1000),
            "detail": detail,
        }
        if detail.get("specialist") or detail.get("specialist_name"):
            entry["specialist"] = detail.get("specialist") or detail.get("specialist_name")
        if detail.get("delegation_id"):
            entry["delegation_id"] = detail.get("delegation_id")
        if detail.get("child_task_id"):
            entry["child_task_id"] = detail.get("child_task_id")
        self.tool_log.append(entry)
        if self.audit_fn is not None:
            self.audit_fn(tool_name, entry)


def _is_managed_read_only_context(ctx: ToolRuntimeContext) -> bool:
    if bool(getattr(ctx, "managed_read_only", False)):
        return True
    profile = str(getattr(ctx, "execution_profile", None) or "").strip().lower()
    if profile in {"managed_read_only", "composio_managed_read_only"}:
        return True
    engine = getattr(ctx, "github_engine", None)
    return bool(
        engine is not None
        and getattr(engine, "provider", None) == "composio_managed"
        and getattr(engine, "managed_read_only", False)
    )


MANIFEST_FILENAMES = frozenset({
    "package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
    "go.mod", "cargo.toml", "pom.xml", "build.gradle", "pipfile", "environment.yml",
    "conda.yaml", "conda.yml", "poetry.lock", "pnpm-lock.yaml", "package-lock.json",
})
CODE_SUFFIXES = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java",
    ".kt", ".rb", ".php", ".cs", ".c", ".cpp", ".h", ".ipynb", ".r", ".jl", ".sql",
)
ENTRYPOINT_NAMES = frozenset({
    "main.py", "app.py", "server.py", "manage.py", "streamlit_app.py", "wsgi.py",
    "asgi.py", "index.js", "index.ts", "main.ts", "main.js", "main.go", "main.rs",
    "app.ipynb", "notebook.ipynb", "train.py", "inference.py", "predict.py",
})
MODEL_ARTIFACT_SUFFIXES = (".pt", ".pth", ".h5", ".keras", ".onnx", ".pkl", ".joblib", ".tflite", ".bin", ".safetensors", ".ckpt", ".pb")
DATA_ARTIFACT_SUFFIXES = (".csv", ".parquet", ".jsonl", ".npy", ".npz", ".tfrecord")


def repository_inventory(documents: Any, *, max_files: int = 200, partial_index: bool = False) -> dict[str, Any]:
    """Return a bounded, honest inventory of the indexed repository documents.

    Distinguishes complete vs partial coverage so callers never claim a full
    repository analysis when only a tiny subset (e.g. README + LICENSE) is indexed.
    """
    docs = list(documents or [])
    paths = [str(getattr(doc, "path", "") or "").replace("\\", "/") for doc in docs]
    paths = [path for path in paths if path]
    lower = [path.lower() for path in paths]
    names = [lp.rsplit("/", 1)[-1] for lp in lower]
    manifests = [p for p, n in zip(paths, names, strict=False) if n in MANIFEST_FILENAMES]
    dockerfiles = [p for p, n in zip(paths, names, strict=False) if n == "dockerfile" or n.startswith("dockerfile.")]
    compose = [p for p, n in zip(paths, names, strict=False) if n in {"compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"}]
    workflows = [p for p, lp in zip(paths, lower, strict=False) if lp.startswith(".github/workflows/") and lp.endswith((".yml", ".yaml"))]
    code_files = [p for p, lp in zip(paths, lower, strict=False) if lp.endswith(CODE_SUFFIXES)]
    entrypoints = [
        p for p, n in zip(paths, names, strict=False)
        if n in ENTRYPOINT_NAMES or (n.startswith(("app.", "main.", "server.", "streamlit_app.")) and n.endswith(CODE_SUFFIXES))
    ]
    model_artifacts = [p for p, lp in zip(paths, lower, strict=False) if lp.endswith(MODEL_ARTIFACT_SUFFIXES)]
    data_artifacts = [p for p, lp in zip(paths, lower, strict=False) if lp.endswith(DATA_ARTIFACT_SUFFIXES)]
    if not paths:
        status = "empty"
        warning = "No repository files are indexed; repository discovery has not produced evidence."
    elif not manifests and not code_files:
        status = "partial"
        warning = (
            f"Partial repository inventory: only {len(paths)} indexed file(s) are available and none are "
            "dependency manifests or source files. Do not claim a complete repository analysis."
        )
    elif len(paths) < 3 and not manifests:
        status = "partial"
        warning = (
            f"Partial repository inventory: only {len(paths)} indexed file(s) and no dependency manifest. "
            "Do not claim a complete repository analysis."
        )
    else:
        status = "complete"
        warning = None
    if partial_index and paths:
        status = "partial"
        warning = " ".join(filter(None, [warning, (
            f"The index holds only a bounded subset ({len(paths)} file(s)) of this repository. "
            "Do not claim a complete repository analysis."
        )]))
    truncated = len(paths) > max_files
    if truncated:
        truncation_warning = (
            f"Repository inventory truncated: showing {max_files} of {len(paths)} indexed file(s). "
            "Coverage beyond the listed files is not reported and must not be assumed complete."
        )
        warning = f"{warning} {truncation_warning}".strip() if warning else truncation_warning
    return {
        "indexed_files": len(paths),
        "coverage_status": status,
        "coverage_warning": warning,
        "truncated": truncated,
        "files": paths[:max_files],
        "manifests": sorted(set(manifests)),
        "dockerfiles": sorted(set(dockerfiles)),
        "compose_files": sorted(set(compose)),
        "workflows": sorted(set(workflows)),
        "entrypoints": sorted(set(entrypoints))[:50],
        "model_artifacts": sorted(set(model_artifacts))[:50],
        "data_artifacts": sorted(set(data_artifacts))[:50],
        "has_dependency_manifests": bool(manifests),
        "has_source_code": bool(code_files),
    }


# "Stage B: ..." or "cost estimation" describe a report, not work someone can approve and run.
_REPORT_HEADING_RE = re.compile(
    r"^\W*(?:\d+[.)]\s*)?\**\s*(?:(?:stage|phase|section|part)\s+[a-z0-9]{1,2}\s*[:.)\u2013\u2014-]"
    r"|(?:review|compare|estimate|assess|evaluate|analy[sz]e|draft|submit)\b)",
    re.IGNORECASE,
)


_WHOLE_FILE = 8000
_END_OF_FILE = 3000


def _start_and_end(text: str) -> str:
    """Exact first and last lines of a long file, so text can still be changed or added there."""
    if len(text) <= _WHOLE_FILE:
        return text
    start = text[:_END_OF_FILE].rsplit("\n", 1)[0]
    end = text[-_END_OF_FILE:].split("\n", 1)[-1]
    return (f"{start}\n\n[MercurivOps left out the middle of this long file. The lines above and below are exact; "
            f"the file ends with the last line shown.]\n\n{end}")


def _files_named_in(query: str, documents: Any) -> dict[str, str]:
    """Text of up to two indexed files whose path or file name the query names.

    Excerpts are too short to write an exact edit from. A long file gives its exact start and end;
    credential-like text stays excerpts.
    """
    words = {word.strip(".,:;'\"`()").lstrip("/").lower() for word in (query or "").split()}
    found: dict[str, str] = {}
    for match_name in (False, True):  # a full path wins over another file with the same name
        for document in documents or ():
            path = str(getattr(document, "path", "") or "")
            key = path.rsplit("/", 1)[-1] if match_name else path
            text = str(getattr(document, "text", "") or "")
            if key.lower() in words and len(found) < 2 and github.safe_text(text):
                found.setdefault(path, _start_and_end(text))
        if found:
            break
    return found


# Words that ask for a plan again, so an approved one no longer stops a new draft.
_NEW_PLAN = re.compile(
    r"\b(?:new|another|different|revised|updated)\s+plan\b|\b(?:make|draft|create|write|redo)\b[^.?!]{0,40}\bplan\b",
    re.IGNORECASE,
)


def drafting_blocked(ctx: ToolRuntimeContext) -> bool:
    """After approval the next step is saving the changes; a second plan only confuses the user."""
    return ctx.plan_awaiting_changes and not _NEW_PLAN.search(ctx.turn_question or "")


def drafting_refusal(ctx: ToolRuntimeContext) -> dict[str, Any]:
    return {"status": "blocked",
            "reason": "The user already approved a plan in this chat and its changes are not saved yet. Do not draft "
                      "another plan. Save the exact edits with propose_plan_changes, using approved_plan_digests.",
            "approved_plan_digests": sorted(ctx.approved_plan_digests)}


def build_governed_tools(ctx: ToolRuntimeContext) -> dict[str, Any]:
    """Create policy-enforced LangChain @tool wrappers bound to a workspace context."""
    managed_read_only = _is_managed_read_only_context(ctx)

    def knowledge_allowed():
        if ctx.is_excluded(capability_id=KNOWLEDGE_SEARCH, connector_id="knowledge", tool_key="knowledge"):
            return False
        offer = ctx.connector_reads.get(KNOWLEDGE_SEARCH)
        return ctx.current_kill_switch() != "emergency_halt" and (offer is None or offer.available())

    def knowledge_blocked(tool_name):
        ctx.record(tool_name, {"allowed": False, "reason": "Stored knowledge access unavailable."})
        return json.dumps({"status": "blocked", "reason": "Stored knowledge access is unavailable."})

    def emit_managed_phase(kind: str, **payload: Any) -> None:
        if ctx.run_control:
            ctx.run_control.emit(kind, {"phase": kind, **payload})

    def resume_payload() -> dict[str, Any] | None:
        value = getattr(ctx, "managed_resume_value", None)
        return value if isinstance(value, dict) else None

    def resume_is_cancel() -> bool:
        value = resume_payload()
        return bool(value and str(value.get("type", "")).lower() in {"cancel", "cancelled", "reject", "denied"})

    def emit_resumed_phases(toolkit: str, *, connection_id: Any = None, resource_id: Any = None) -> None:
        prior_req = str(getattr(ctx, "managed_prior_requirement", "") or "")
        if connection_id:
            emit_managed_phase("connected", toolkit=toolkit, connection_id=connection_id)
        if prior_req in {"AUTH_REQUIRED", "REAUTH_REQUIRED", "ACCOUNT_SELECTION_REQUIRED"} and resource_id:
            emit_managed_phase(
                "grant_required", toolkit=toolkit, requirement="RESOURCE_GRANT_REQUIRED", resource_id=resource_id,
            )
        if resource_id:
            emit_managed_phase("granted", toolkit=toolkit, resource_id=resource_id)
        emit_managed_phase("resumed", toolkit=toolkit, requirement=prior_req or "AUTH_REQUIRED")

    @tool
    def discover_connector_reads(connector_id: str = "", objective: str = "") -> str:
        """Find up to six relevant connector operations, including proposals that require owner approval."""
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "capabilities": []})
        def relevance(offer):
            contract = offer.operation.contract
            label = f"{contract.name} {contract.capability_id}".lower()
            return sum(word in label for word in set(objective[:180].lower().split()) if len(word) > 2)

        operations = []
        offers = sorted(ctx.connector_reads.values(), key=relevance, reverse=True)
        for offer in offers:
            contract = offer.operation.contract
            if (connector_id and connector_id != contract.connector_id) or not offer.available():
                continue
            operations.append({
                "capability_id": contract.capability_id, "connector_id": contract.connector_id, "maturity": contract.maturity,
                "instance_id": offer.instance_id, "schema_version": contract.schema_version, "tool_key": offer.tool_key,
                "name": contract.name, "availability": "REQUIRES_APPROVAL" if contract.mutates_state else "AVAILABLE",
                "mutates_state": contract.mutates_state, "risk": contract.risk,
            })
            if len(operations) == 6:
                break
        return json.dumps({"status": "ok", "capabilities": operations})

    @tool
    def inspect_connector_read(capability_id: str, instance_id: str | None = None) -> str:
        """Inspect one authorized connector operation's typed arguments after discovery."""
        offer = ctx.connector_reads.get(capability_id)
        if (offer is None or offer.instance_id != instance_id
                or ctx.current_kill_switch() == "emergency_halt" or not offer.available()):
            return json.dumps({"status": "blocked"})
        contract = offer.operation.contract
        receipt = json.dumps({"status": "ok", "operation": {
            "capability_id": contract.capability_id, "schema_version": contract.schema_version,
            "required_permissions": contract.required_permissions, "risk": contract.risk,
            "mutates_state": contract.mutates_state, "approval": contract.approval,
            "input_schema": offer.operation.input_type.model_json_schema(),
        }})
        return receipt if len(receipt.encode("utf-8")) <= 8_192 else json.dumps({"status": "blocked"})

    @tool
    def invoke_connector_read(capability_id: str, arguments: dict[str, Any],
                              instance_id: str | None = None, schema_version: int = 1) -> str:
        """Use an offered read capability with its declared arguments. Cannot change the resource target."""
        offer = ctx.connector_reads.get(capability_id)
        if (offer is None or offer.instance_id != instance_id
                or offer.operation.contract.schema_version != schema_version or offer.operation.contract.mutates_state
                or ctx.current_kill_switch() == "emergency_halt"):
            ctx.record("connector.invoke_read", {"allowed": False, "reason": "Connector capability unavailable."})
            return json.dumps({"status": "blocked", "reason": "Connector capability is unavailable in this context."})
        try:
            typed = offer.operation.input_type.model_validate(arguments)
            result = offer.invoke_with_control(typed, ctx.run_control) if offer.invoke_with_control else offer.invoke(typed)
        except (ValueError, PermissionError, TimeoutError):
            ctx.record(capability_id, {"allowed": False, "reason": "Connector read denied."})
            return json.dumps({"status": "blocked", "reason": "Connector input, authorization or state check failed."})
        ctx.record(capability_id, {"allowed": True, "reason": "Connector result verified."})
        if offer.normalized:
            return json.dumps(result)
        return json.dumps({"status": "ok", "result": result})

    @tool
    def propose_connector_mutation(capability_id: str, instance_id: str, arguments: dict[str, Any],
                                   schema_version: int = 1) -> str:
        """Propose a typed connector change for owner approval or retrieve its established operation receipt."""
        offer = ctx.connector_reads.get(capability_id)
        if (offer is None or not offer.operation.contract.mutates_state or offer.instance_id != instance_id
                or offer.operation.contract.schema_version != schema_version or ctx.current_kill_switch() != "normal"):
            return json.dumps({"status": "blocked"})
        try:
            result = offer.invoke(offer.operation.input_type.model_validate(arguments))
        except (ValueError, PermissionError, TimeoutError):
            ctx.record(capability_id, {"allowed": False, "reason": "Mutation proposal denied."})
            return json.dumps({"status": "blocked"})
        ctx.record(capability_id, {"allowed": True, "reason": "Retrieved or proposed a governed operation."})
        return json.dumps(result)

    retrieval_by_stage: dict[str, dict[str, Any]] = {}
    stage_limits = {"investigation": 4, "architecture": 2, "cicd": 3}

    def _stage_state(stage: str) -> tuple[str, dict[str, Any], int]:
        key = (stage or "investigation").strip().lower()
        if key not in stage_limits:
            key = "investigation"
        state = retrieval_by_stage.get(key)
        if state is None:
            state = {"attempted": 0, "succeeded": 0, "matches_found": 0, "unique_paths": set(), "seen": set()}
            retrieval_by_stage[key] = state
        return key, state, stage_limits[key]

    @tool
    def retrieve_repository_evidence(query: str, limit: int = 5, stage: str = "investigation") -> str:
        """Search indexed repository documents for evidence matching a technical query.

        Results are short excerpts. To read a whole file before changing it, put its path in the query.
        """
        from foundation.agent_runtime.repo_handoff import build_repo_evidence_handoff
        from foundation.agent_runtime.repository_intent import classify_repository_retrieval_outcome

        stage_key, retrieval_state, max_retrieval_calls = _stage_state(stage)
        norm_q = re.sub(r"\s+", " ", (query or "").strip().lower())
        inventory = repository_inventory(ctx.documents, partial_index=ctx.partial_index)
        coverage = {
            "indexed_files": inventory["indexed_files"],
            "coverage_status": inventory["coverage_status"],
            "coverage_warning": inventory["coverage_warning"],
            "truncated": inventory["truncated"],
        }
        if norm_q and norm_q in retrieval_state["seen"]:
            handoff = build_repo_evidence_handoff(
                repository=ctx.repository_name,
                commit_sha=ctx.commit_sha,
                files_examined=sorted(retrieval_state["unique_paths"]),
                attempted_retrievals=retrieval_state["attempted"],
                succeeded_retrievals=retrieval_state["succeeded"],
                max_retrievals=max_retrieval_calls,
            )
            return json.dumps({
                "status": "duplicate_query_skipped",
                "outcome": "duplicate_query",
                "stage": stage_key,
                "repository": ctx.repository_name,
                "commit_sha": ctx.commit_sha,
                "matches": [],
                "coverage": coverage,
                "handoff": handoff.as_dict(),
                "reason": "This query was already executed in this stage. Stop searching and synthesize findings or report remaining uncertainty.",
            })
        # Reading a file by name is needed to edit it, so a spent search limit allows a few more of those.
        named = _files_named_in(query, ctx.documents)
        if retrieval_state["attempted"] >= max_retrieval_calls + (3 if named else 0):
            handoff = build_repo_evidence_handoff(
                repository=ctx.repository_name,
                commit_sha=ctx.commit_sha,
                files_examined=sorted(retrieval_state["unique_paths"]),
                attempted_retrievals=retrieval_state["attempted"],
                succeeded_retrievals=retrieval_state["succeeded"],
                max_retrievals=max_retrieval_calls,
            )
            unique_count = len(retrieval_state["unique_paths"])
            return json.dumps({
                "status": "evidence_cap_reached",
                "outcome": "limit_reached",
                "stage": stage_key,
                "repository": ctx.repository_name,
                "commit_sha": ctx.commit_sha,
                "matches": [],
                "coverage": coverage,
                "handoff": handoff.as_dict(),
                "reason": (
                    f"Retrieval limit reached for stage '{stage_key}' ({max_retrieval_calls} attempts, "
                    f"{retrieval_state['succeeded']} succeeded, {unique_count} unique file(s) examined). "
                    "Do NOT call retrieve_repository_evidence again in this stage; synthesize findings "
                    "and note any remaining uncertainty."
                ),
            })
        retrieval_state["attempted"] += 1
        if norm_q:
            retrieval_state["seen"].add(norm_q)

        ks = ctx.current_kill_switch()
        verdict = tools.invoke_tool(
            "mercurivops.repository.read",
            actor_role=ctx.actor_role,
            dry_run=False,
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        if not verdict["allowed"]:
            outcome = "inaccessible" if ctx.repo_revoked else ("missing_index" if ctx.needs_index else "blocked")
            ctx.record("mercurivops.repository.read", verdict, {"query": query[:120], "outcome": outcome})
            return json.dumps({
                "status": "blocked",
                "outcome": outcome,
                "repository": ctx.repository_name,
                "commit_sha": ctx.commit_sha,
                "coverage": coverage,
                "reason": verdict["reason"],
            })

        bounded_limit = max(1, min(int(limit), 6))
        cached = ctx.evidence_query_cache.get(norm_q) if norm_q else None
        if (
            not named
            and isinstance(cached, dict)
            and cached.get("repository") == ctx.repository_name
            and cached.get("commit_sha") == ctx.commit_sha
            and isinstance(cached.get("matches"), list)
        ):
            cached_matches = cached["matches"][:bounded_limit]
            payload = {
                "status": "ok",
                "outcome": "ok",
                "from_cache": True,
                "reason": "Reusing previously retrieved evidence from checkpointed stage state.",
                "repository": ctx.repository_name,
                "commit_sha": ctx.commit_sha,
                "retrieval_source": "checkpointed_evidence_cache",
                "search_scope": f"indexed_documents({len(ctx.documents)})" if ctx.documents else "none",
                "match_count": len(cached_matches),
                "matches": cached_matches,
                "coverage": coverage,
            }
            ctx.record("mercurivops.repository.read", verdict, {"query": query[:120], "hits": len(cached_matches), "outcome": "ok", "from_cache": True})
            return json.dumps(payload)
        has_documents = bool(ctx.documents)
        raw_hits = models.retrieve(query, ctx.documents, limit=bounded_limit) if has_documents else []
        query_terms = {
            t for t in re.findall(r"[a-zA-Z][\w-]{2,}", (query or "").lower())
            if t not in {"the", "and", "with", "from", "for", "what", "how", "this", "are", "can"}
        }
        if raw_hits and query_terms:
            hits = [
                item for item in raw_hits
                if (item.get("score") or 0) > 0
                or any(
                    term in f"{item.get('path', '')} {' '.join(item.get('symbols') or ())} {item.get('excerpt', '')}".lower()
                    for term in query_terms
                )
            ]
        else:
            hits = raw_hits
        whole = named
        hits = [{"path": path, "score": 1.0, "excerpt": text} for path, text in whole.items()] + [
            item for item in hits if item.get("path") not in whole]
        outcome, outcome_reason = classify_repository_retrieval_outcome(
            repository_name=ctx.repository_name,
            commit_sha=ctx.commit_sha,
            has_documents=has_documents,
            match_count=len(hits),
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
        )
        if outcome == "ok":
            retrieval_state["succeeded"] += 1
            retrieval_state["matches_found"] += len(hits)
            for item in hits:
                if item.get("path"):
                    retrieval_state["unique_paths"].add(str(item["path"]))
        payload = {
            "status": "ok" if outcome in {"ok", "empty_matches"} else outcome,
            "outcome": outcome,
            "from_cache": False,
            "reason": outcome_reason,
            "repository": ctx.repository_name,
            "commit_sha": ctx.commit_sha,
            "retrieval_source": "scoped_repository_index" if has_documents else None,
            "search_scope": f"indexed_documents({len(ctx.documents)})" if has_documents else "none",
            "match_count": len(hits),
            "coverage": coverage,
            "matches": [
                {
                    "path": item.get("path"),
                    "score": item.get("score"),
                    "excerpt": (item.get("excerpt") or "")[:350],
                    **({"full_text": whole[item["path"]]} if item.get("path") in whole else {}),
                }
                for item in hits
            ],
        }
        if outcome == "empty_matches":
            # Name what is indexed so the caller can ask for a real path instead of guessing.
            payload["indexed_paths"] = sorted(
                str(getattr(doc, "path", "") or "") for doc in ctx.documents if getattr(doc, "path", None)
            )[:20]
        if outcome == "ok" and norm_q:
            ctx.evidence_query_cache[norm_q] = {
                "repository": ctx.repository_name,
                "commit_sha": ctx.commit_sha,
                "matches": payload["matches"],
            }
        if outcome == "disconnected":
            payload["next_action"] = "discover_capabilities"
        ctx.record("mercurivops.repository.read", verdict, {"query": query[:120], "hits": len(hits), "outcome": outcome})
        ctx.add_receipt({
            "type": "repository_read",
            "tool": "retrieve_repository_evidence",
            "query": query[:200],
            "outcome": outcome,
            "paths": [item.get("path") for item in hits[:6]],
            "repository": ctx.repository_name,
            "commit_sha": ctx.commit_sha,
        })
        return json.dumps(payload)

    @tool
    def inspect_repository_stack() -> str:
        """Return a single bounded repository inventory: stack, indexed files, manifests, Docker/Compose/CI files, entrypoints, model/data artifacts, and coverage status."""
        ks = ctx.current_kill_switch()
        verdict = tools.invoke_tool(
            "mercurivops.repository.read",
            actor_role=ctx.actor_role,
            dry_run=False,
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        if not verdict["allowed"]:
            ctx.record("mercurivops.repository.read", verdict, {"op": "stack"})
            return json.dumps({"status": "blocked", "reason": verdict["reason"]})

        prior = getattr(ctx, "prior_stage_state", None)
        if isinstance(prior, dict):
            cached_inventory = prior.get("repository_inventory")
            cached_stack = prior.get("repository_stack")
            same_source = (
                prior.get("repository") == ctx.repository_name
                and prior.get("commit_sha") == ctx.commit_sha
                and isinstance(cached_inventory, dict)
                and isinstance(cached_stack, dict)
            )
            if same_source:
                ctx.record("mercurivops.repository.read", verdict, {"op": "stack", "from_cache": True})
                return json.dumps({
                    "status": "ok",
                    "from_cache": True,
                    "repository": ctx.repository_name,
                    "commit_sha": ctx.commit_sha,
                    "stack": cached_stack,
                    "inventory": cached_inventory,
                    "coverage_status": cached_inventory.get("coverage_status"),
                    "coverage_warning": cached_inventory.get("coverage_warning"),
                    "truncated": bool(cached_inventory.get("truncated")),
                    "note": "Reused checkpointed repository inventory; do not repeat discovery.",
                })

        stack = intelligence.detect_stack(ctx.documents)
        inventory = repository_inventory(ctx.documents, partial_index=ctx.partial_index)
        ctx.repository_stack_snapshot = stack
        ctx.record(
            "mercurivops.repository.read",
            verdict,
            {"op": "stack", "languages": stack.get("languages", []), "coverage_status": inventory["coverage_status"]},
        )
        ctx.add_receipt({
            "type": "repository_inventory",
            "tool": "inspect_repository_stack",
            "repository": ctx.repository_name,
            "commit_sha": ctx.commit_sha,
            "indexed_files": inventory["indexed_files"],
            "coverage_status": inventory["coverage_status"],
            "coverage_warning": inventory["coverage_warning"],
            "manifests": inventory["manifests"][:20],
            "dockerfiles": inventory["dockerfiles"][:20],
            "compose_files": inventory["compose_files"][:20],
            "workflows": inventory["workflows"][:20],
            "entrypoints": inventory["entrypoints"][:20],
            "model_artifacts": inventory["model_artifacts"][:20],
            "data_artifacts": inventory["data_artifacts"][:20],
        })
        return json.dumps({
            "status": "ok",
            "repository": ctx.repository_name,
            "commit_sha": ctx.commit_sha,
            "stack": stack,
            "inventory": inventory,
            "coverage_status": inventory["coverage_status"],
            "coverage_warning": inventory["coverage_warning"],
            "truncated": inventory["truncated"],
            "note": "Use this single inventory result; do not repeat per-filename searches.",
        })

    @tool
    def diagnose_ci_iac_k8s(focus: str = "all") -> str:
        """Run read-only security, workflow, IaC, and Kubernetes diagnostics on indexed repository files."""
        ks = ctx.current_kill_switch()
        verdict = tools.invoke_tool(
            "mercurivops.security.scan",
            actor_role=ctx.actor_role,
            dry_run=False,
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        if not verdict["allowed"]:
            ctx.record("mercurivops.security.scan", verdict, {"focus": focus})
            return json.dumps({"status": "blocked", "reason": verdict["reason"]})

        scan_res = security_scan.scan_documents(ctx.documents)
        findings_list = scan_res.get("findings", []) if isinstance(scan_res, dict) else []
        stack = intelligence.detect_stack(ctx.documents)
        ctx.record("mercurivops.security.scan", verdict, {"focus": focus, "findings": len(findings_list)})
        return json.dumps(
            {
                "status": "ok",
                "focus": focus,
                "stack": stack,
                "security_verdict": scan_res.get("verdict") if isinstance(scan_res, dict) else None,
                "security_findings": findings_list[:10],
            }
        )

    headings_rejected: list[bool] = []

    @tool
    def draft_governed_plan(
        objective: str,
        steps_summary: str,
        risk_level: str = "R1",
        acceptance_criteria: list[str] | None = None,
        source_files: list[str] | None = None,
        open_questions: list[str] | None = None,
    ) -> str:
        """Draft an execution plan for human approval before any mutation.

        steps_summary: one concrete change or operation per line, in order, naming the file or
        service it touches (for example "Set debug=False in app.py"). Steps are what happens AFTER
        approval: changes to the repository or infrastructure. Reviewing, comparing, estimating and
        writing this plan are already done, so they are not steps. acceptance_criteria: how to check the result. source_files: repository paths
        you read. open_questions: what you could not determine.
        """
        if drafting_blocked(ctx):
            refusal = drafting_refusal(ctx)
            ctx.record("draft_governed_plan", {"allowed": False, "reason": refusal["reason"], "risk_level": "R1"})
            return json.dumps(refusal)
        # One plan per request: a model that drafts again, often reworded, must not show two approve buttons.
        if ctx.drafted_plans:
            earlier = ctx.drafted_plans[0]
            return json.dumps({"status": "already_drafted", "plan_id": earlier["plan_id"], "digest": earlier["digest"],
                               "approval_required": True,
                               "next": "This plan is already shown to the user. Do not draft another; answer them."})
        ks = ctx.current_kill_switch()
        verdict = tools.invoke_tool(
            "mercurivops.gitops.plan",
            actor_role=ctx.actor_role,
            dry_run=True,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        if not verdict["allowed"]:
            ctx.record("mercurivops.gitops.plan", verdict, {"objective": objective[:120]})
            return json.dumps({"status": "blocked", "reason": verdict["reason"]})

        lines = [line for line in re.split(r"[\n;]+", steps_summary or "") if line.strip()]
        headings = [line for line in lines if _REPORT_HEADING_RE.search(line)]
        # Push back once on a pasted report outline; a second attempt is always recorded.
        if len(headings) * 2 > len(lines) and not headings_rejected:
            headings_rejected.append(True)
            return json.dumps({
                "status": "rejected",
                "reason": "These describe your analysis, not work to run after approval. Call again with one "
                          "concrete change or operation per line, naming the file or service it touches.",
                "rejected_lines": [line.strip()[:160] for line in headings[:5]],
            })

        plan_id = uuid.uuid4().hex
        repo_obj = SimpleNamespace(
            id=ctx.repository_record_id or ctx.repository_id or "workspace",
            name=ctx.repository_name or "workspace",
            commit=ctx.commit_sha or "HEAD",
            head_epoch=0,
        )
        combined_lower = f"{objective}\n{steps_summary}".lower()
        if any(k in combined_lower for k in ("terraform", "opentofu", "ansible", "kubernetes", "k8s", "docker", "container", "gitops", "deploy")):
            inferred_plan_type = "gitops_deploy"
        elif any(k in combined_lower for k in ("security", "vuln", "secret scan")):
            inferred_plan_type = "security_audit"
        elif any(k in combined_lower for k in ("create ci", "make ci", "generate ci", "ci/cd pipeline", "ci pipeline")):
            inferred_plan_type = "ci_generate"
        elif any(k in combined_lower for k in ("readiness", "production ready")):
            inferred_plan_type = "readiness"
        else:
            inferred_plan_type = "ci_autofix"

        effective_risk = risk_level
        if effective_risk == "R1" and any(
            k in combined_lower for k in ("terraform", "ansible", "kubernetes", "k8s", "iac.plan.apply", "deploy", "container.image.build")
        ):
            effective_risk = "R2"

        payload_json = plans.draft(
            plan_id, ctx.workspace_id, repo_obj, objective, plan_type=inferred_plan_type,
            project_id=ctx.project_id,
            evidence_revision=ctx.evidence_revision,
        )
        payload_obj = json.loads(payload_json)
        parsed_steps: list[dict[str, Any]] = []
        # One step per line. A semicolon separates steps only when everything arrived on one line,
        # and a leading "*" is a bullet only when a space follows it ("*.pyc" is a file pattern).
        parts = [part for part in (steps_summary or "").split("\n") if part.strip()]
        if len(parts) == 1:
            parts = re.split(r";\s+", parts[0])
        raw_lines = [re.sub(r"^\s*(?:\d+[.)]\s+|[-*•]\s+)", "", part).strip() for part in parts]
        clean_lines = [line for line in raw_lines if len(line) >= 4][:8]
        if clean_lines:
            prev_id: str | None = None
            for idx, title in enumerate(clean_lines, 1):
                sid = f"step_{idx}"
                parsed_steps.append({
                    "id": sid,
                    "title": title[:400],
                    "depends_on": [prev_id] if prev_id else [],
                })
                prev_id = sid
        steps_out = parsed_steps or payload_obj.get("steps", [])
        payload_obj["steps"] = steps_out
        payload_obj["plan_type"] = inferred_plan_type
        payload_obj["risk_level"] = effective_risk
        indexed = {str(getattr(doc, "path", "") or "") for doc in ctx.documents}
        details = {
            # Only paths this turn actually has count as sources.
            "source_references": [path for path in (source_files or []) if path in indexed][:12],
            "acceptance_criteria": [item.strip()[:200] for item in acceptance_criteria or [] if item.strip()][:8],
            "unknowns": [item.strip()[:200] for item in open_questions or [] if item.strip()][:8],
        }
        details = {key: value for key, value in details.items() if value}
        payload_obj.update(details)
        payload_json = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"))
        digest = plans.fingerprint(payload_json)
        draft = {
            "plan_id": plan_id,
            "digest": digest,
            "plan_type": inferred_plan_type,
            "steps": steps_out,
            "summary": f"{objective} ({effective_risk})",
            "agent_steps_summary": steps_summary[:1000],
            "requested_risk_level": effective_risk,
            # What the plan was written against; approval refuses if either has changed.
            "base_commit": ctx.commit_sha,
            "evidence_revision": ctx.evidence_revision,
            **details,
        }
        ctx.drafted_plans.append(draft)
        ctx.record("mercurivops.gitops.plan", verdict, {"plan_digest": digest, "plan_type": inferred_plan_type, "risk_level": effective_risk})
        if ctx.run_control:
            ctx.run_control.emit(
                "plan_created",
                {
                    "plan_id": plan_id,
                    "digest": digest,
                    "summary": draft["summary"],
                    "risk_level": effective_risk,
                    "steps": steps_out,
                    "steps_count": len(steps_out),
                    "approval_required": True,
                    "source": "draft_governed_plan",
                    "requested_risk_level": effective_risk,
                    "base_commit": ctx.commit_sha,
                    "evidence_revision": ctx.evidence_revision,
                    **details,
                },
            )
        return json.dumps(
            {
                "status": "drafted",
                "plan_id": plan_id,
                "digest": digest,
                "approval_required": True,
                "steps": draft["steps"],
                "summary": draft["summary"],
                "next": "Answer in two or three short sentences of plain words. Say that the plan is ready, not that the change "
                        "is prepared or done: no file is changed yet. Do not ask a question: decide small things yourself "
                        "the usual way and say in one sentence what you chose. The plan is shown in a card below; "
                        "do not repeat its steps, code, digests or commit ids.",
            }
        )

    @tool
    def generate_and_validate_flagship3(
        app_name: str,
        port: int = 8000,
        canonical_root: str = "",
        plan_id: str = "",
        plan_digest: str = "",
    ) -> str:
        """Generate non-root Dockerfile, Compose, Kubernetes, and CI manifests (read-only) and optionally validate a compose file with local Docker CLI."""
        if ctx.current_kill_switch() == "emergency_halt":
            ctx.record("mercurivops.flagship3.generate", {"allowed": False, "reason": "Emergency halt active."})
            return json.dumps({"status": "blocked", "reason": "Emergency halt active."})
        from foundation.execution.docker_flagship import (
            generate_flagship3_bundle,
            validate_compose_with_local_docker,
        )

        safe_port = max(1, min(int(port or 8000), 65535))
        manifests = generate_flagship3_bundle(app_name, port=safe_port)
        validation_receipt = None
        if canonical_root.strip() and plan_id.strip() and plan_digest.strip():
            try:
                validation_receipt = validate_compose_with_local_docker(
                    canonical_root.strip(),
                    plan_id=plan_id.strip(),
                    plan_digest=plan_digest.strip(),
                )
            except Exception as exc:
                validation_receipt = {"status": "error", "detail": type(exc).__name__}
        ctx.record(
            "mercurivops.flagship3.generate",
            {"allowed": True, "reason": "Generated non-root Flagship 3 manifests."},
            {"app_name": app_name[:80], "manifest_count": len(manifests)},
        )
        return json.dumps({
            "status": "ok",
            "read_only": True,
            "manifest_files": list(manifests.keys()),
            "manifests": manifests,
            "docker_validation": validation_receipt,
        })

    @tool
    def execute_governed_plan_step(plan_digest: str, step_summary: str, dry_run: bool = False) -> str:
        """Validate an approved plan digest and consume it atomically without performing provider writes."""
        ks = ctx.current_kill_switch()
        execution_flags = {
            "decision_only": True,
            "execution_permitted": False,
            "write_execution_enabled": False,
            "execution_performed": False,
            "provider_execution_completed": False,
            "provider_execution_independently_verified": False,
            "execution_not_performed": True,
        }

        def respond(status_value: str, reason_value: str = "", *, extra: dict[str, Any] | None = None) -> str:
            payload = {
                "status": status_value,
                "plan_digest": plan_digest,
                "step_summary": step_summary,
                "reason": reason_value,
                **execution_flags,
            }
            if extra:
                payload.update(extra)
            return json.dumps(payload)

        def emit_update(status_value: str, allowed_value: bool, reason_value: str) -> None:
            if not ctx.run_control:
                return
            ctx.run_control.emit(
                "plan_updated",
                {
                    "plan_digest": plan_digest,
                    "allowed": bool(allowed_value),
                    "status": status_value,
                    "reason": reason_value,
                    "step_summary": step_summary[:240],
                    "dry_run": bool(dry_run),
                    **execution_flags,
                },
            )

        def block(reason_value: str, verdict_obj: dict[str, Any], *, detail_extra: dict[str, Any] | None = None) -> str:
            detail = {"plan_digest": plan_digest, "step_summary": step_summary[:160], "dry_run": dry_run, **execution_flags}
            if detail_extra:
                detail.update(detail_extra)
            ctx.record("mercurivops.github.branch_pr", verdict_obj, detail)
            emit_update("blocked", False, reason_value)
            return respond(
                "blocked", reason_value,
                extra={
                    "approval_validated": bool(verdict_obj.get("approval_validated", False)),
                    "approval_consumed": False,
                    "replay": bool((detail_extra or {}).get("replay", False)),
                    "policy_authorized": bool(verdict_obj.get("policy_authorized", False)),
                },
            )

        if not ctx.allow_mutation and not dry_run:
            verdict = {
                "allowed": False,
                "reason": "Mutations are prohibited in read-only (ask/plan) mode or non-owner role.",
                "risk_level": "R2",
            }
            return block(verdict["reason"], verdict)

        if plan_digest in ctx.consumed_plan_digests and not dry_run:
            verdict = {
                "allowed": False,
                "reason": "Approval replay blocked: plan digest was already consumed.",
                "risk_level": "R2",
            }
            return block(verdict["reason"], verdict, detail_extra={"replay": True})

        digest_ok = bool(plan_digest) and plan_digest in ctx.approved_plan_digests
        if not dry_run and digest_ok and ctx.consume_plan_fn is None:
            reason_value = "Approval consumption callback is unavailable; plan execution blocked."
            verdict = {"allowed": False, "reason": reason_value, "risk_level": "R2", "approval_validated": True}
            return block(reason_value, verdict, detail_extra={"missing_consume_callback": True})

        verdict = tools.invoke_tool(
            "mercurivops.github.branch_pr",
            actor_role=ctx.actor_role,
            dry_run=dry_run,
            plan_approved=digest_ok,
            digest_matches=digest_ok,
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        approval_consumed = False
        if verdict["allowed"] and not dry_run and digest_ok:
            if ctx.consume_plan_fn is None:
                reason_value = "Approval consumption callback is unavailable; plan execution blocked."
                verdict = {
                    "allowed": False,
                    "reason": reason_value,
                    "risk_level": "R2",
                    "approval_validated": True,
                }
                return block(reason_value, verdict, detail_extra={"missing_consume_callback": True})
            if not ctx.consume_plan_fn(plan_digest):
                reason_value = "Approval replay blocked: plan digest was already atomically consumed."
                verdict = {
                    "allowed": False,
                    "reason": reason_value,
                    "risk_level": "R2",
                    "approval_validated": True,
                }
                return block(reason_value, verdict, detail_extra={"replay": True})
            approval_consumed = True
            ctx.consumed_plan_digests.add(plan_digest)
        if not verdict["allowed"]:
            return block(verdict.get("reason") or "Plan execution was denied by policy.", verdict)

        if dry_run:
            status_value = "dry_run_ok"
            final_reason = "Dry run validated without approval consumption or execution."
        else:
            status_value = "approval_consumed_execution_not_performed"
            final_reason = (
                "Approval validated and consumed; provider write execution is disabled and was not performed."
            )
        ctx.record(
            "mercurivops.github.branch_pr",
            verdict,
            {
                "plan_digest": plan_digest,
                "step_summary": step_summary[:160],
                "dry_run": dry_run,
                "approval_consumed": approval_consumed,
                **execution_flags,
            },
        )
        emit_update(status_value, True, final_reason)
        return respond(
            status_value,
            final_reason,
            extra={
                "approval_validated": bool(digest_ok),
                "approval_consumed": approval_consumed,
                "policy_authorized": True,
                "effective_autonomy": verdict.get("effective_autonomy"),
            },
        )

    @tool
    def assess_project_architecture() -> str:
        """Analyze indexed project languages, services, test commands, and existing CI/Docker/IaC artifact classifications."""
        ks = ctx.current_kill_switch()
        verdict = tools.invoke_tool(
            "mercurivops.repository.read",
            actor_role=ctx.actor_role,
            dry_run=False,
            repo_revoked=ctx.repo_revoked,
            needs_index=ctx.needs_index,
            kill_switch_state=ks,
            max_autonomy=ctx.max_autonomy,
        )
        if not verdict["allowed"]:
            ctx.record("mercurivops.repository.read", verdict, {"op": "assess_project_architecture"})
            return json.dumps({"status": "blocked", "reason": verdict["reason"]})
        assessment = build_engineering_assessment(
            ctx.documents,
            project_id=ctx.repository_id or ctx.workspace_id,
            revision=ctx.commit_sha or "HEAD",
        )
        ctx.record("mercurivops.repository.read", verdict, {"op": "assess_project_architecture", "languages": assessment["languages"]})
        return json.dumps(assessment)

    @tool
    def discover_capabilities(technology: str = "") -> str:
        """Discover the merged authorization-aware capability catalog (registry, connectors, managed Composio, P7 CI workflow, verification, readiness) with source attribution; execution revalidates."""
        items = build_runtime_catalog(ctx, technology=technology.strip().lower(), limit=20)
        return json.dumps({"status": "ok", "capabilities": items[:20]})

    @tool
    def invoke_managed_tool(
        toolkit: str,
        tool_slug: str,
        arguments: dict[str, Any] | None = None,
        connection_id: str | None = None,
        resource_id: str | None = None,
    ) -> str:
        """Invoke an allowlisted managed integration tool; suspends via LangGraph interrupt if authorization or grant is needed."""
        def emit_phase(kind: str, **payload: Any) -> None:
            emit_managed_phase(kind, toolkit=toolkit, tool_slug=tool_slug, **payload)

        if ctx.current_kill_switch() == "emergency_halt":
            ctx.record("managed.invoke", {"allowed": False, "reason": "Emergency halt active."})
            emit_phase("failed", reason="Emergency halt active.")
            return json.dumps({"status": "blocked", "reason": "Global emergency halt is active."})
        if ctx.managed_execute_fn is None:
            return json.dumps({"status": "unavailable", "reason": "Managed integration runtime is not configured."})

        if resume_is_cancel():
            ctx.record("managed.invoke", {"allowed": False, "reason": "Authorization cancelled by user."})
            ctx.add_receipt({"type": "managed_tool", "toolkit": toolkit, "tool_slug": tool_slug, "status": "cancelled"})
            emit_phase("cancelled")
            return json.dumps({"status": "cancelled", "reason": "Authorization was cancelled or denied."})

        args = arguments or {}
        active_resume = resume_payload()
        exec_connection_id = (active_resume.get("connection_id") if active_resume else None) or connection_id
        exec_resource_id = (active_resume.get("resource_id") if active_resume else None) or resource_id
        outcome = ctx.managed_execute_fn(toolkit, tool_slug, args, exec_connection_id, exec_resource_id)
        req_kind = outcome.get("requirement")
        if req_kind in {"AUTH_REQUIRED", "REAUTH_REQUIRED", "ACCOUNT_SELECTION_REQUIRED", "RESOURCE_GRANT_REQUIRED", "ACTION_APPROVAL_REQUIRED"}:
            if ctx.managed_auth_fn is None:
                ctx.record("managed.invoke", {"allowed": False, "reason": req_kind})
                emit_phase("failed", requirement=req_kind)
                return json.dumps({"status": "blocked", "requirement": req_kind})
            phase_map = {
                "AUTH_REQUIRED": "auth_required",
                "REAUTH_REQUIRED": "auth_required",
                "ACCOUNT_SELECTION_REQUIRED": "account_selection_required",
                "RESOURCE_GRANT_REQUIRED": "grant_required",
                "ACTION_APPROVAL_REQUIRED": "approval_required",
            }
            phase = phase_map.get(str(req_kind), "auth_required")
            emit_phase(phase, requirement=req_kind,
                       connection_id=exec_connection_id, resource_id=exec_resource_id)
            if phase == "auth_required":
                emit_phase("auth_pending", requirement=req_kind)
            if active_resume is not None:
                ctx.record("managed.invoke", {"allowed": False, "reason": "Authorization still missing after resume."})
                emit_phase("failed", requirement=req_kind, reason="Authorization is still required after resume.")
                return json.dumps({"status": "denied", "requirement": req_kind, "reason": "Authorization is still required after resume."})
            try:
                req_payload = ctx.managed_auth_fn(toolkit, req_kind, exec_resource_id)
            except Exception as exc:
                reason = getattr(exc, "detail", None) or str(exc) or "Managed authorization link is unavailable."
                ctx.record("managed.invoke", {"allowed": False, "reason": str(reason)})
                emit_phase("failed", reason=str(reason))
                return json.dumps({"status": "unavailable", "recoverable": True, "reason": str(reason)})
            safe_req = {
                key: req_payload.get(key)
                for key in (
                    "requirement", "type", "status", "expires_at", "auth_config_id",
                    "connected_account_id", "connection_id", "resource_id", "message", "toolkit",
                    "authorize_url", "attempt_id", "provider_id", "purpose", "workspace_id",
                    "run_id", "thread_id", "repository_name", "repository_id",
                )
                if isinstance(req_payload, dict) and key in req_payload
            }
            emit_phase("interrupt", requirement=req_kind, auth_requirement=safe_req)
            resume_val = interrupt(req_payload)
            if isinstance(resume_val, dict) and str(resume_val.get("type", "")).lower() in {"cancel", "cancelled", "reject", "denied"}:
                ctx.record("managed.invoke", {"allowed": False, "reason": "Authorization cancelled by user."})
                ctx.add_receipt({"type": "managed_tool", "toolkit": toolkit, "tool_slug": tool_slug,
                                 "status": "cancelled", "requirement": req_kind})
                emit_phase("cancelled")
                return json.dumps({"status": "cancelled", "reason": "Authorization was cancelled or denied."})
            resumed_conn = resume_val.get("connection_id") if isinstance(resume_val, dict) else connection_id
            resumed_res = resume_val.get("resource_id") if isinstance(resume_val, dict) else resource_id
            emit_resumed_phases(toolkit, connection_id=resumed_conn, resource_id=resumed_res)
            exec_connection_id = resumed_conn or connection_id
            exec_resource_id = resumed_res or resource_id
            outcome = ctx.managed_execute_fn(
                toolkit,
                tool_slug,
                args,
                exec_connection_id,
                exec_resource_id,
            )
            if outcome.get("requirement") or outcome.get("status") in {"denied", "blocked"}:
                ctx.record(f"managed.{tool_slug}", {"allowed": False, "reason": outcome.get("reason", "Authorization unavailable.")})
                ctx.add_receipt({"type": "managed_tool", "toolkit": toolkit, "tool_slug": tool_slug,
                                 "status": "denied", "requirement": outcome.get("requirement"),
                                 "reason": outcome.get("reason")})
                emit_phase("failed", reason=outcome.get("reason"))
                return json.dumps({"status": "denied", **{k: v for k, v in outcome.items() if k != "status"}})

        if outcome.get("status") in {"denied", "blocked", "unavailable"}:
            ctx.record(f"managed.{tool_slug}", {"allowed": False, "reason": outcome.get("reason", "Denied.")})
            ctx.add_receipt({"type": "managed_tool", "toolkit": toolkit, "tool_slug": tool_slug,
                             "status": "denied", "reason": outcome.get("reason")})
            emit_phase("failed", reason=outcome.get("reason"))
            return json.dumps(outcome)
        if active_resume is not None:
            emit_resumed_phases(toolkit, connection_id=exec_connection_id, resource_id=exec_resource_id)
        ctx.record(f"managed.{tool_slug}", {"allowed": True, "reason": "Managed tool executed under canonical grant."})
        ctx.add_receipt({
            "type": "managed_tool",
            "toolkit": toolkit,
            "tool_slug": tool_slug,
            "tool": outcome.get("tool"),
            "status": "completed",
            "connection_id": exec_connection_id,
            "resource_id": exec_resource_id,
            "repository": outcome.get("repository"),
            "repository_id": outcome.get("repository_id"),
            "execution_mode": outcome.get("execution_mode"),
            "truncated": outcome.get("truncated"),
            "redacted_secrets": outcome.get("redacted_secrets"),
        })
        emit_phase("completed")
        return json.dumps(outcome)

    @tool
    def synthesize_pipeline_options(require_kubernetes: bool = False, allow_self_hosted: bool = True) -> str:
        """Synthesize compatible CI/CD + deployment pipeline alternatives with illustrative Decimal cost comparisons."""
        snap = ctx.get_intelligence()
        has_docker = any(f.kind == "container" for f in snap.files.values())
        existing_ci = {f.metadata.get("ci_engine", "") for f in snap.files.values() if f.kind == "ci"}
        synth = PipelineSynthesizer().synthesize(
            constraints=ProjectConstraints(require_kubernetes=require_kubernetes, allow_self_hosted=allow_self_hosted),
            has_docker=has_docker,
            existing_ci_engines={e for e in existing_ci if e},
        )
        top = []
        for cand in synth.candidates[:3]:
            cost = estimate_for_pipeline(cand.ci, cand.runtime)
            top.append(
                {
                    "candidate_id": cand.candidate_id,
                    "complexity": cand.complexity,
                    "rationale": cand.rationale,
                    "monthly_estimate": f"{cost.monthly_total} {cost.currency}",
                    "unknown_costs": cost.unknown_costs,
                }
            )
        return json.dumps(
            {
                "raw_combinations": synth.raw_combinations,
                "feasible_count": synth.feasible_count,
                "rejected_count": synth.rejected_count,
                "top_candidates": top,
            }
        )

    @tool
    def discover_local_environment() -> str:
        """Inspect connected Local Agent devices and allowlisted installed developer tools (read-only)."""
        from foundation.v3 import local_agent_connector as _local_agent

        ks = ctx.current_kill_switch()
        if ks == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency halt is active."})
        devices = [
            device for device in ctx.local_devices
            if not ctx.is_excluded(
                tool_key=f"device:{device.get('id')}",
                capability_id=_local_agent.CAPABILITY_ID,
                connector_id=_local_agent.CONNECTOR_ID,
            )
        ]
        return json.dumps(
            {
                "status": "ok" if devices else "no_device_connected",
                "devices": devices,
            }
        )

    @tool
    def run_workspace_validation(executable: str, args_json: str = "[]") -> str:
        """Run an allowlisted validation command (e.g. pytest, ruff, node --check) in the isolated execution workspace."""
        ks = ctx.current_kill_switch()
        if ks == "emergency_halt" or not ctx.allow_mutation or not ctx.exec_workspace_root:
            return json.dumps({"status": "blocked", "reason": "Governed execution workspace and execute-mode authorization required."})
        from services.local_agent.terminal_exec import CommandRequest, TerminalExecutionError, execute_governed_command
        try:
            parsed_args = [str(a) for a in json.loads(args_json or "[]")]
            out = execute_governed_command(
                CommandRequest(executable=executable, args=parsed_args, cwd=ctx.exec_workspace_root),
                allowed_root=ctx.exec_workspace_root,
            )
            return json.dumps({"status": "ok" if out["exit_code"] == 0 else "failed", **out})
        except (ValueError, TerminalExecutionError) as exc:
            return json.dumps({"status": "blocked", "reason": str(exc)})

    @tool
    def query_project_graph(relation: str = "", target: str = "") -> str:
        """Query the project engineering knowledge graph (services, databases, pipelines, ports) and consistency findings."""
        snap = ctx.get_intelligence()
        edges = query_engineering_graph(snap, relation=relation.strip() or None, target=target.strip() or None)
        return json.dumps({
            "nodes_count": len(snap.graph_nodes),
            "edges": edges[:20],
            "consistency_findings": snap.consistency_findings[:10],
        })

    @tool
    def analyze_project_change_impact(target_paths_json: str = "[]", target_port: int | None = None) -> str:
        """Identify files, services, and configs affected by modifying target file paths or a service port."""
        snap = ctx.get_intelligence()
        try:
            paths = [str(p) for p in json.loads(target_paths_json or "[]")]
        except ValueError:
            paths = []
        return json.dumps(analyze_change_impact(snap, target_paths=paths, target_port=target_port))

    @tool
    def search_project_intelligence(query: str, limit: int = 5) -> str:
        """Hybrid search across file paths, parsed AST symbols, dependencies, and config kinds."""
        snap = ctx.get_intelligence()
        return json.dumps({"matches": hybrid_search(snap, query, limit=max(1, min(limit, 10)))})

    @tool
    def research_official_docs(technology: str, url: str = "") -> str:
        """Fetch bounded official documentation for a technology through the SSRF-hardened research gateway."""
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency halt is active."})
        svc, budget = ctx.get_research()
        try:
            res = svc.research_documentation(technology, url=url.strip() or None, budget=budget)
            ev = res.get("evidence") or {}
            return json.dumps({
                "cache_status": res.get("cache_status"),
                "stale_fallback": res.get("stale_fallback", False),
                "evidence_id": ev.get("evidence_id"),
                "source_url": ev.get("source_url"),
                "source_version": ev.get("source_version"),
                "title": ev.get("document_title"),
                "excerpt": (ev.get("excerpt") or "")[:600],
                "knowledge_state": ev.get("knowledge_state"),
                "error_code": res.get("error_code"),
                "reason": res.get("reason"),
            })
        except SafeFetchError as exc:
            return json.dumps({"status": "blocked", "error_code": exc.code, "reason": str(exc)})

    @tool
    def research_release_or_package(target: str, ecosystem: str = "pypi") -> str:
        """Query live public release, package, or OSV security advisory metadata (ecosystem: github|pypi|npm|osv)."""
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency halt is active."})
        svc, _ = ctx.get_research()
        eco = ecosystem.strip().lower()
        try:
            if eco == "github":
                return json.dumps(svc.github_provider.get_latest_release(target))
            if eco == "npm":
                return json.dumps(svc.npm_provider.get_package(target))
            if eco == "osv":
                return json.dumps(svc.osv_provider.query_advisories(target, "PyPI"))
            return json.dumps(svc.pypi_provider.get_package(target))
        except SafeFetchError as exc:
            return json.dumps({"status": "error", "error_code": exc.code, "reason": str(exc)})

    @tool
    def check_project_compatibility(package_name: str) -> str:
        """Compare a package's declared Python requirements against the project's Dockerfile and CI versions."""
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency halt is active."})
        svc, _ = ctx.get_research()
        snap = ctx.get_intelligence()
        try:
            return json.dumps(svc.check_python_compatibility(snap, package_name=package_name))
        except SafeFetchError as exc:
            return json.dumps({"status": "error", "error_code": exc.code, "reason": str(exc)})

    @tool
    def discover_unknown_technology(technology: str, docs_url: str = "") -> str:
        """Investigate an unregistered engineering technology (assigns T0/T1 maturity only; never installs)."""
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency halt is active."})
        svc, _ = ctx.get_research()
        return json.dumps(svc.discover_technology(technology, docs_url=docs_url.strip() or None))

    @tool
    def search_persisted_knowledge(query: str, freshness: str = "") -> str:
        """Search persisted technology knowledge and evidence chunks before triggering live network fetches."""
        if not knowledge_allowed():
            return knowledge_blocked("search_persisted_knowledge")
        svc, _ = ctx.get_research()
        hits = search_technology_knowledge(
            svc.store,
            query,
            workspace_id=ctx.workspace_id,
            freshness=freshness.strip() or None,
        )
        if not knowledge_allowed():
            return knowledge_blocked("search_persisted_knowledge")
        return json.dumps({"matches": hits})

    @tool
    def inspect_technology_taxonomy_and_graph(technology: str) -> str:
        """Resolve canonical technology identity, aliases, capability edges, and cached evidence."""
        if not knowledge_allowed():
            return knowledge_blocked("inspect_technology_taxonomy_and_graph")
        svc, _ = ctx.get_research()
        canon = resolve_canonical_technology(technology)
        lookup = svc.store.lookup(canon["canonical_id"], workspace_id=ctx.workspace_id)
        edges = svc.store.query_edges(technology=canon["canonical_id"], workspace_id=ctx.workspace_id)
        if not knowledge_allowed():
            return knowledge_blocked("inspect_technology_taxonomy_and_graph")
        return json.dumps({
            "taxonomy": canon,
            "status": lookup["status"],
            "versions_observed": lookup.get("versions_observed", []),
            "evidence_count": len(lookup.get("evidence", [])),
            "graph_edges": edges[:15],
        })

    @tool
    def discover_mcp_capabilities() -> str:
        """Discover reviewed MCP read and approval-required mutation capabilities without granting execution authority."""
        from foundation.v3.connector_contract import ConnectorRegistry
        from foundation.v3.mcp_manifest_connector import (
            CONNECTOR_ID,
            MUTATE_CAPABILITY_ID,
            register_mcp_manifest,
        )

        reg = ConnectorRegistry()
        register_mcp_manifest(reg)
        desc = reg.describe(CONNECTOR_ID, "1.0.0")
        ops = [
            {
                "capability_id": op["capability_id"],
                "mutates_state": op["mutates_state"],
                "risk": op["risk"],
                "approval": op["approval"],
                "availability": "REQUIRES_APPROVAL" if op["capability_id"] == MUTATE_CAPABILITY_ID else "AVAILABLE_READ",
            }
            for op in desc["operations"]
            if not ctx.is_excluded(capability_id=op["capability_id"], connector_id=CONNECTOR_ID)
        ]
        return json.dumps({"connector_id": CONNECTOR_ID, "server": desc["reviewed_mcp"]["server_identity"], "operations": ops})

    @tool
    def inspect_project_requirements() -> str:
        """Inspect the current project's extracted engineering requirements, conflicts, unknowns, and readiness."""
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None:
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id,
                ctx.repository_id or ctx.workspace_id,
                snap,
                raw_docs=ctx.documents,
                connected_capabilities=sorted(ctx.connector_reads.keys()),
            )
        p = ctx.requirements_profile
        return json.dumps({
            "profile_id": p.profile_id,
            "revision": p.revision,
            "readiness": p.readiness.model_dump(mode="json"),
            "required_technologies": p.required_technologies,
            "prohibited_technologies": p.prohibited_technologies,
            "conflicts": [c.model_dump(mode="json") for c in p.conflicts],
            "clarifications": [q.model_dump(mode="json") for q in p.clarifications],
        })

    @tool
    def extract_and_propose_requirements(user_message: str) -> str:
        """Extract structured constraints, preferences, and budget from a user engineering message (does not authorize mutations)."""
        snap = ctx.get_intelligence()
        ctx.requirements_profile = build_or_refine_requirements_profile(
            ctx.workspace_id,
            ctx.repository_id or ctx.workspace_id,
            snap,
            raw_docs=ctx.documents,
            message=user_message,
            prior_profile=ctx.requirements_profile,
            connected_capabilities=sorted(ctx.connector_reads.keys()),
        )
        p = ctx.requirements_profile
        return json.dumps({
            "profile_id": p.profile_id,
            "revision": p.revision,
            "readiness": p.readiness.status,
            "required_technologies": p.required_technologies,
            "preferred_technologies": p.preferred_technologies,
            "prohibited_technologies": p.prohibited_technologies,
            "normalized_budget": p.normalized_budget.model_dump(mode="json"),
            "conflicts": [c.model_dump(mode="json") for c in p.conflicts],
            "clarifications": [q.model_dump(mode="json") for q in p.clarifications],
        })

    @tool
    def export_m43_requirements_handoff() -> str:
        """Export the versioned M43 architecture-generation requirements contract."""
        if ctx.requirements_profile is None:
            snap = ctx.get_intelligence()
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id,
                ctx.repository_id or ctx.workspace_id,
                snap,
                raw_docs=ctx.documents,
            )
        return export_m43_handoff(ctx.requirements_profile).model_dump_json()

    @tool
    def generate_architecture_candidates(max_candidates: int = 10, include_rejected: bool = True) -> str:
        """Generate structured, constraint-evaluated M43 architecture candidates for the current project."""
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None:
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id,
                ctx.repository_id or ctx.workspace_id,
                snap,
                raw_docs=ctx.documents,
            )
        res = run_architecture_generation(
            ctx.requirements_profile,
            snap,
            knowledge_store=getattr(ctx, "knowledge_store", None),
            capability_registry=getattr(ctx, "capability_registry", None),
        )
        ctx.architecture_result = res
        return json.dumps({
            "generation_id": res.generation_id,
            "status": res.status,
            "requirements_revision": res.requirements_revision,
            "eligible": [{"candidate_id": c.candidate_id, "title": c.title, "family": c.family} for c in res.eligible_candidates[:max_candidates]],
            "conditional": [{"candidate_id": c.candidate_id, "title": c.title, "unknowns": c.unknowns} for c in res.conditional_candidates[:max_candidates]],
            "rejected": [{"candidate_id": c.candidate_id, "title": c.title, "reasons": c.rejection_reasons} for c in res.rejected_candidates] if include_rejected else [],
            "coverage": res.coverage.model_dump(mode="json"),
        })

    @tool
    def inspect_architecture_candidate(candidate_id: str) -> str:
        """Inspect components, relationships, constraint evaluations, and prerequisites for a generated candidate."""
        if ctx.architecture_result is None:
            return json.dumps({"error": "No architecture generation has been run yet. Call generate_architecture_candidates first."})
        all_cands = (
            ctx.architecture_result.eligible_candidates
            + ctx.architecture_result.conditional_candidates
            + ctx.architecture_result.rejected_candidates
        )
        cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
        if cand is None:
            return json.dumps({"error": f"Candidate '{candidate_id}' not found."})
        return cand.model_dump_json()

    @tool
    def export_m44_pipeline_handoff(candidate_id: str) -> str:
        """Export versioned M44 pipeline-generation handoff for an eligible non-stale architecture candidate."""
        if ctx.architecture_result is None or ctx.requirements_profile is None:
            return json.dumps({"error": "Generate architecture candidates before exporting an M44 handoff."})
        snap = ctx.get_intelligence()
        try:
            return export_m44_handoff(ctx.architecture_result, candidate_id, ctx.requirements_profile, snap).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def enumerate_pipeline_candidates(max_candidates: int = 8) -> str:
        """Enumerate bounded, constraint-aware M44 pipeline DAG candidates across M43 architectures."""
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None:
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id,
                ctx.repository_id or ctx.workspace_id,
                snap,
                raw_docs=ctx.documents,
            )
        if ctx.architecture_result is None:
            ctx.architecture_result = run_architecture_generation(ctx.requirements_profile, snap)
        res = run_pipeline_enumeration(ctx.architecture_result, ctx.requirements_profile, snap)
        ctx.pipeline_result = res
        return json.dumps({
            "generation_id": res.generation_id,
            "status": res.status,
            "eligible": [{"candidate_id": c.candidate_id, "ci_engine": c.ci_engine, "deployment_strategy": c.deployment_strategy} for c in res.eligible_candidates[:max_candidates]],
            "conditional": [{"candidate_id": c.candidate_id, "ci_engine": c.ci_engine, "deployment_strategy": c.deployment_strategy, "unknowns": c.unknowns} for c in res.conditional_candidates[:max_candidates]],
            "rejected_summaries": [r.model_dump(mode="json") for r in res.rejected_summaries],
            "coverage": res.coverage.model_dump(mode="json"),
        })

    @tool
    def inspect_pipeline_candidate(candidate_id: str) -> str:
        """Inspect stages, DAG dependencies, artifacts, and recovery plans for a pipeline candidate."""
        if ctx.pipeline_result is None:
            return json.dumps({"error": "Call enumerate_pipeline_candidates first."})
        cand = next(
            (c for c in (ctx.pipeline_result.eligible_candidates + ctx.pipeline_result.conditional_candidates) if c.candidate_id == candidate_id),
            None,
        )
        if cand is None:
            return json.dumps({"error": f"Pipeline candidate '{candidate_id}' not found."})
        return cand.model_dump_json()

    @tool
    def export_m45_compatibility_handoff(candidate_id: str) -> str:
        """Export versioned M45 compatibility and ranking handoff for an eligible non-stale pipeline candidate."""
        if ctx.pipeline_result is None:
            return json.dumps({"error": "Call enumerate_pipeline_candidates first."})
        try:
            return export_m45_handoff(ctx.pipeline_result, candidate_id).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def evaluate_and_rank_project(preference_profile_name: str = "balanced") -> str:
        """Evaluate compatibility, hard constraints, uncertainty intervals, Pareto frontier, and ranking."""
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None:
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id, ctx.repository_id or ctx.workspace_id, snap, raw_docs=ctx.documents
            )
        if ctx.architecture_result is None:
            ctx.architecture_result = run_architecture_generation(ctx.requirements_profile, snap)
        if ctx.pipeline_result is None:
            ctx.pipeline_result = run_pipeline_enumeration(ctx.architecture_result, ctx.requirements_profile, snap)
        from foundation.v3.compatibility_engine import CompatibilityEvaluationRequest
        req = CompatibilityEvaluationRequest(
            workspace_id=ctx.workspace_id,
            project_id=ctx.repository_id or ctx.workspace_id,
            preference_profile_name=preference_profile_name,
        )
        res = run_compat_evaluation(ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result, request=req)
        ctx.evaluation_result = res
        return json.dumps({
            "evaluation_id": res.evaluation_id,
            "status": res.status,
            "eligible_ranked": res.eligible_ranked,
            "conditional_opportunities": res.conditional_opportunities,
            "rejected_excluded": res.rejected_excluded,
            "pareto_frontier": res.pareto.frontier_candidate_ids,
            "sensitivity_robust": res.sensitivity.robust,
        })

    @tool
    def inspect_candidate_evaluation(candidate_id: str) -> str:
        """Inspect compatibility findings, constraint trace, score interval, and Pareto status for a candidate."""
        if ctx.evaluation_result is None:
            return json.dumps({"error": "Call evaluate_and_rank_project first."})
        ev = next((e for e in ctx.evaluation_result.evaluations if e.candidate_id == candidate_id), None)
        if ev is None:
            return json.dumps({"error": f"Evaluated candidate '{candidate_id}' not found."})
        return ev.model_dump_json()

    @tool
    def rerank_with_preferences(preference_profile_name: str = "minimize_cost") -> str:
        """Re-rank evaluated candidates under a different preference profile without regenerating architectures."""
        if ctx.evaluation_result is None:
            return json.dumps({"error": "Call evaluate_and_rank_project first."})
        updated = rerank_evaluation(ctx.evaluation_result, preference_profile_name=preference_profile_name)
        ctx.evaluation_result = updated
        return json.dumps({
            "preference_profile": updated.preference_profile.name,
            "eligible_ranked": updated.eligible_ranked,
            "conditional_opportunities": updated.conditional_opportunities,
            "pareto_frontier": updated.pareto.frontier_candidate_ids,
        })

    @tool
    def export_m46_artifact_handoff(candidate_id: str) -> str:
        """Export versioned M46 artifact compilation handoff for a non-stale, non-rejected candidate."""
        if ctx.evaluation_result is None or ctx.architecture_result is None or ctx.pipeline_result is None:
            return json.dumps({"error": "Run evaluate_and_rank_project before exporting M46 handoff."})
        try:
            return export_m46_handoff(
                ctx.evaluation_result, candidate_id, ctx.architecture_result, ctx.pipeline_result
            ).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def inspect_artifact_compiler_capabilities() -> str:
        """List reviewed M46 artifact compilers and their supported/unsupported status."""
        ctx.tool_log.append({"tool": "inspect_artifact_compiler_capabilities"})
        reg = build_default_compiler_registry()
        return json.dumps({
            "catalogue_version": reg.version,
            "compilers": [c.model_dump(mode="json") for c in reg.list_compilers()],
        })

    @tool
    def compile_engineering_artifacts(candidate_id: str | None = None) -> str:
        """Compile concrete preserve-first engineering artifacts and diffs for an evaluated candidate."""
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None:
            ctx.requirements_profile = build_or_refine_requirements_profile(
                ctx.workspace_id, ctx.repository_id or ctx.workspace_id, snap, raw_docs=ctx.documents
            )
        if ctx.architecture_result is None:
            ctx.architecture_result = run_architecture_generation(ctx.requirements_profile, snap)
        if ctx.pipeline_result is None:
            ctx.pipeline_result = run_pipeline_enumeration(ctx.architecture_result, ctx.requirements_profile, snap)
        if ctx.evaluation_result is None:
            ctx.evaluation_result = run_compat_evaluation(
                ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result
            )
        cid = candidate_id
        if not cid:
            avail = ctx.evaluation_result.eligible_ranked + ctx.evaluation_result.conditional_opportunities
            if not avail:
                return json.dumps({"error": "No eligible or conditional candidate available."})
            cid = avail[0]
        from foundation.v3.artifact_compiler import ArtifactCompilationRequest
        raw_texts = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in ctx.documents if getattr(d, "path", "")}
        bundle = run_artifact_compilation(
            ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            request=ArtifactCompilationRequest(
                workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id, candidate_id=cid
            ),
            raw_texts=raw_texts,
        )
        ctx.artifact_bundle = bundle
        ctx.tool_log.append({"tool": "compile_engineering_artifacts", "bundle_id": bundle.bundle_id})
        return json.dumps({
            "bundle_id": bundle.bundle_id,
            "bundle_fingerprint": bundle.bundle_fingerprint,
            "status": bundle.status,
            "overall_maturity": bundle.overall_maturity,
            "artifacts": [
                {"path": a.target_path, "action": a.action, "maturity": a.maturity, "sha256": a.proposed_sha256}
                for a in bundle.artifacts
            ],
            "placeholders": [p.key for p in bundle.placeholders],
        })

    @tool
    def inspect_generated_artifact(target_path: str) -> str:
        """Inspect generated content, unified diff, and validation diagnostics for one artifact path."""
        if ctx.artifact_bundle is None:
            return json.dumps({"error": "Call compile_engineering_artifacts first."})
        art = next((a for a in ctx.artifact_bundle.artifacts if a.target_path == target_path), None)
        if art is None:
            return json.dumps({"error": f"Artifact '{target_path}' not found."})
        ctx.tool_log.append({"tool": "inspect_generated_artifact", "target_path": target_path})
        return art.model_dump_json()

    @tool
    def export_m47_cost_handoff() -> str:
        """Export versioned M47 cost-intelligence handoff from the compiled artifact bundle."""
        if ctx.artifact_bundle is None or ctx.requirements_profile is None or ctx.pipeline_result is None:
            return json.dumps({"error": "Compile artifacts before exporting M47 handoff."})
        try:
            ctx.tool_log.append({"tool": "export_m47_cost_handoff", "bundle_id": ctx.artifact_bundle.bundle_id})
            return export_m47_handoff(ctx.artifact_bundle, ctx.requirements_profile, ctx.pipeline_result).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def inspect_pricing_sources() -> str:
        """Inspect reviewed M47 pricing source registry and supported billing units."""
        from foundation.v3.pricing_intelligence import build_default_pricing_registry
        ctx.tool_log.append({"tool": "inspect_pricing_sources"})
        reg = build_default_pricing_registry()
        return json.dumps({
            "catalogue_version": reg.version,
            "adapters": [
                {"adapter_id": a.adapter_id, "category": a.category, "provider": a.provider, "url": a.source.source_url, "units": a.supported_units}
                for a in reg.list_adapters()
            ],
        })

    @tool
    def inspect_bill_of_resources(candidate_id: str = "") -> str:
        """Build deduplicated Bill of Resources for the selected evaluated candidate."""
        from foundation.v3.pricing_intelligence import UsageScenario, build_bill_of_resources
        ctx.get_intelligence()
        if ctx.requirements_profile is None or ctx.architecture_result is None or ctx.pipeline_result is None or ctx.evaluation_result is None:
            return json.dumps({"error": "Run requirements, architecture, pipeline, and evaluation before inspecting Bill of Resources."})
        cid = candidate_id or (ctx.evaluation_result.eligible_ranked + ctx.evaluation_result.conditional_opportunities)[0]
        ev_item = next((e for e in ctx.evaluation_result.evaluations if e.candidate_id == cid), None)
        if ev_item is None:
            return json.dumps({"error": f"Candidate '{cid}' not found."})
        arch = next(a for a in (ctx.architecture_result.eligible_candidates + ctx.architecture_result.conditional_candidates) if a.candidate_id == ev_item.architecture_candidate_id)
        pipe = next(p for p in (ctx.pipeline_result.eligible_candidates + ctx.pipeline_result.conditional_candidates) if p.candidate_id == ev_item.pipeline_candidate_id)
        bor = build_bill_of_resources(ctx.requirements_profile, arch, pipe, scenario=UsageScenario(), bundle=ctx.artifact_bundle)
        ctx.tool_log.append({"tool": "inspect_bill_of_resources", "bor_id": bor.bor_id})
        return bor.model_dump_json()

    @tool
    def estimate_engineering_cost(
        candidate_id: str = "",
        monthly_builds: int = 120,
        existing_vps_monthly_usd: float | None = None,
        existing_vps_has_spare_capacity: bool | None = None,
    ) -> str:
        """Compute deterministic Decimal-safe M47 cost estimate preserving existing vs incremental and unknowns."""
        from decimal import Decimal

        from foundation.v3.pricing_intelligence import CostEstimationRequest, UsageScenario, estimate_candidate_cost
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None or ctx.architecture_result is None or ctx.pipeline_result is None or ctx.evaluation_result is None:
            return json.dumps({"error": "Upstream M42-M45 context missing."})
        avail = ctx.evaluation_result.eligible_ranked + ctx.evaluation_result.conditional_opportunities
        cid = candidate_id or (avail[0] if avail else "")
        if not cid:
            return json.dumps({"error": "No eligible or conditional candidate available."})
        scen = UsageScenario(
            monthly_builds=monthly_builds,
            existing_vps_monthly_usd=Decimal(str(existing_vps_monthly_usd)) if existing_vps_monthly_usd is not None else None,
            existing_vps_has_spare_capacity=existing_vps_has_spare_capacity,
        )
        est = estimate_candidate_cost(
            ctx.requirements_profile, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            request=CostEstimationRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id, candidate_id=cid, scenario=scen),
            bundle=ctx.artifact_bundle, source_revision=snap.revision,
        )
        ctx.cost_estimate = est
        ctx.tool_log.append({"tool": "estimate_engineering_cost", "estimate_id": est.estimate_id})
        return json.dumps({
            "estimate_id": est.estimate_id,
            "status": est.status,
            "known_existing_monthly_usd": str(est.known_existing_monthly_usd),
            "known_incremental_monthly_usd": str(est.known_incremental_monthly_usd),
            "known_monthly_subtotal_usd": str(est.known_monthly_subtotal_usd),
            "known_annual_estimate_usd": str(est.known_annual_estimate_usd),
            "budget_status": est.budget_assessment.status,
            "unknowns": [u.missing_field for u in est.unknowns],
        })

    @tool
    def update_usage_scenario(monthly_builds: int = 240, storage_gb: float = 20.0) -> str:
        """Recalculate M47 cost estimate deterministically from an updated usage scenario."""
        from decimal import Decimal

        from foundation.v3.pricing_intelligence import CostEstimationRequest, estimate_candidate_cost
        if ctx.cost_estimate is None:
            return json.dumps({"error": "Call estimate_engineering_cost first."})
        snap = ctx.get_intelligence()
        prior = ctx.cost_estimate
        cand_id = next(e.candidate_id for e in ctx.evaluation_result.evaluations if e.architecture_candidate_id == prior.architecture_candidate_id and e.pipeline_candidate_id == prior.pipeline_candidate_id)
        scen = prior.usage_scenario.model_copy(update={"monthly_builds": monthly_builds, "storage_gb": Decimal(str(storage_gb)), "revision": prior.usage_scenario.revision + 1})
        est = estimate_candidate_cost(
            ctx.requirements_profile, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            request=CostEstimationRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id, candidate_id=cand_id, scenario=scen),
            bundle=ctx.artifact_bundle, source_revision=snap.revision,
        )
        ctx.cost_estimate = est
        ctx.tool_log.append({"tool": "update_usage_scenario", "estimate_id": est.estimate_id})
        return json.dumps({
            "estimate_id": est.estimate_id,
            "scenario_revision": est.usage_scenario.revision,
            "known_incremental_monthly_usd": str(est.known_incremental_monthly_usd),
            "known_monthly_subtotal_usd": str(est.known_monthly_subtotal_usd),
            "budget_status": est.budget_assessment.status,
        })

    @tool
    def compare_candidate_costs(limit: int = 2) -> str:
        """Compare known and unknown costs across top evaluated candidates."""
        from foundation.v3.pricing_intelligence import CostEstimationRequest, UsageScenario, estimate_candidate_cost
        if ctx.evaluation_result is None:
            return json.dumps({"error": "Run evaluation first."})
        snap = ctx.get_intelligence()
        avail = (ctx.evaluation_result.eligible_ranked + ctx.evaluation_result.conditional_opportunities)[:max(1, min(limit, 5))]
        rows = []
        for cid in avail:
            est = estimate_candidate_cost(
                ctx.requirements_profile, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
                request=CostEstimationRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id, candidate_id=cid, scenario=UsageScenario()),
                source_revision=snap.revision,
            )
            rows.append({
                "candidate_id": cid,
                "known_incremental_monthly_usd": str(est.known_incremental_monthly_usd),
                "known_monthly_subtotal_usd": str(est.known_monthly_subtotal_usd),
                "unknowns": [u.missing_field for u in est.unknowns],
                "budget_status": est.budget_assessment.status,
            })
        ctx.tool_log.append({"tool": "compare_candidate_costs", "count": len(rows)})
        return json.dumps({"comparisons": rows})

    @tool
    def export_m48_comparative_handoff() -> str:
        """Export versioned M48 comparative explorer handoff from the current cost estimate."""
        from foundation.v3.pricing_intelligence import export_m48_handoff
        if ctx.cost_estimate is None:
            return json.dumps({"error": "Estimate engineering cost before exporting M48 handoff."})
        try:
            ctx.tool_log.append({"tool": "export_m48_comparative_handoff", "estimate_id": ctx.cost_estimate.estimate_id})
            return export_m48_handoff(ctx.cost_estimate).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def inspect_current_engineering_context() -> str:
        """Inspect current authorized M42-M48 engineering state without regenerating upstream models."""
        ctx.tool_log.append({"tool": "inspect_current_engineering_context"})
        return json.dumps({
            "workspace_id": ctx.workspace_id,
            "project_id": ctx.repository_id or ctx.workspace_id,
            "requirements_revision": ctx.requirements_profile.revision if ctx.requirements_profile else None,
            "architectures": len(ctx.architecture_result.eligible_candidates + ctx.architecture_result.conditional_candidates) if ctx.architecture_result else 0,
            "pipelines": len(ctx.pipeline_result.eligible_candidates + ctx.pipeline_result.conditional_candidates) if ctx.pipeline_result else 0,
            "evaluated": len(ctx.evaluation_result.evaluations) if ctx.evaluation_result else 0,
            "has_comparison": ctx.comparison_snapshot is not None,
            "has_decision": ctx.engineering_decision is not None,
        })

    @tool
    def create_engineering_comparison(max_alternatives: int = 8, include_rejected: bool = True) -> str:
        """Create a bounded, revision-bound M48 comparison snapshot from current M42-M47 records."""
        from foundation.v3.comparative_explorer import EngineeringComparisonRequest, build_comparison_snapshot
        snap = ctx.get_intelligence()
        if ctx.requirements_profile is None or ctx.architecture_result is None or ctx.pipeline_result is None or ctx.evaluation_result is None:
            return json.dumps({"error": "M42-M45 context required before building comparison."})
        bundles = [ctx.artifact_bundle] if ctx.artifact_bundle else []
        ests = [ctx.cost_estimate] if ctx.cost_estimate else []
        cmp_snap = build_comparison_snapshot(
            ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            request=EngineeringComparisonRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id, max_alternatives=max_alternatives, include_rejected=include_rejected),
            bundles=bundles, estimates=ests,
        )
        ctx.comparison_snapshot = cmp_snap
        ctx.tool_log.append({"tool": "create_engineering_comparison", "comparison_id": cmp_snap.comparison_id})
        return json.dumps({
            "comparison_id": cmp_snap.comparison_id,
            "coverage": cmp_snap.coverage.model_dump(mode="json"),
            "alternatives": [
                {"candidate_id": a.identity.candidate_id, "title": a.title, "group": a.ranking_group, "ci": a.ci_engine, "topology": a.deployment_topology, "cost_status": a.cost_summary.get("status")}
                for a in cmp_snap.alternatives
            ],
            "differences": [d.model_dump(mode="json") for d in cmp_snap.differences],
        })

    @tool
    def inspect_comparison_alternative(candidate_id: str) -> str:
        """Inspect topology, pipeline DAG, constraint trace, prerequisites, and evidence for one alternative."""
        if ctx.comparison_snapshot is None:
            return json.dumps({"error": "Call create_engineering_comparison first."})
        alt = next((a for a in ctx.comparison_snapshot.alternatives if a.identity.candidate_id == candidate_id), None)
        if alt is None:
            return json.dumps({"error": f"Alternative '{candidate_id}' not found."})
        ctx.tool_log.append({"tool": "inspect_comparison_alternative", "candidate_id": candidate_id})
        return alt.model_dump_json()

    @tool
    def compare_engineering_alternatives() -> str:
        """Return compact semantic differences and trade-offs across alternatives in the current comparison."""
        if ctx.comparison_snapshot is None:
            return json.dumps({"error": "Call create_engineering_comparison first."})
        ctx.tool_log.append({"tool": "compare_engineering_alternatives", "comparison_id": ctx.comparison_snapshot.comparison_id})
        return json.dumps({
            "comparison_id": ctx.comparison_snapshot.comparison_id,
            "differences": [d.model_dump(mode="json") for d in ctx.comparison_snapshot.differences],
            "coverage": ctx.comparison_snapshot.coverage.model_dump(mode="json"),
        })

    @tool
    def update_comparison_preferences(preference_profile_name: str = "minimize_cost") -> str:
        """Re-rank comparison alternatives by preference profile without regenerating architectures or pipelines."""
        from foundation.v3.comparative_explorer import EngineeringComparisonRequest, recompare_with_preferences
        if ctx.requirements_profile is None or ctx.architecture_result is None or ctx.pipeline_result is None or ctx.evaluation_result is None:
            return json.dumps({"error": "Upstream M42-M45 context missing."})
        snap = ctx.get_intelligence()
        updated_ev, cmp_snap = recompare_with_preferences(
            ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            preference_profile_name=preference_profile_name,
            request=EngineeringComparisonRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id),
            bundles=[ctx.artifact_bundle] if ctx.artifact_bundle else [],
            estimates=[ctx.cost_estimate] if ctx.cost_estimate else [],
        )
        ctx.evaluation_result = updated_ev
        ctx.comparison_snapshot = cmp_snap
        ctx.tool_log.append({"tool": "update_comparison_preferences", "preference": preference_profile_name})
        return json.dumps({"comparison_id": cmp_snap.comparison_id, "preference": preference_profile_name, "top": [a.identity.candidate_id for a in cmp_snap.alternatives[:3]]})

    @tool
    def update_comparison_scenario(monthly_builds: int = 240, storage_gb: float = 20.0, existing_vps_monthly_usd: float | None = None) -> str:
        """Recalculate active alternative costs under a shared scenario and update comparison & evaluation."""
        from decimal import Decimal

        from foundation.v3.comparative_explorer import EngineeringComparisonRequest, recompare_with_scenario
        from foundation.v3.pricing_intelligence import UsageScenario
        if ctx.requirements_profile is None or ctx.architecture_result is None or ctx.pipeline_result is None or ctx.evaluation_result is None:
            return json.dumps({"error": "Upstream M42-M45 context missing."})
        snap = ctx.get_intelligence()
        scen = UsageScenario(
            monthly_builds=monthly_builds,
            storage_gb=Decimal(str(storage_gb)),
            existing_vps_monthly_usd=Decimal(str(existing_vps_monthly_usd)) if existing_vps_monthly_usd is not None else None,
        )
        ests, updated_ev, cmp_snap = recompare_with_scenario(
            ctx.requirements_profile, snap, ctx.architecture_result, ctx.pipeline_result, ctx.evaluation_result,
            scenario=scen,
            request=EngineeringComparisonRequest(workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id),
            bundles=[ctx.artifact_bundle] if ctx.artifact_bundle else [],
        )
        ctx.evaluation_result = updated_ev
        ctx.comparison_snapshot = cmp_snap
        if ests:
            ctx.cost_estimate = ests[0]
        ctx.tool_log.append({"tool": "update_comparison_scenario", "comparison_id": cmp_snap.comparison_id})
        return json.dumps({"comparison_id": cmp_snap.comparison_id, "estimated_count": len(ests)})

    @tool
    def select_engineering_alternative(candidate_id: str, rationale: str = "") -> str:
        """Record explicit user selection of an eligible or conditional alternative (does not approve execution)."""
        from foundation.v3.comparative_explorer import select_engineering_alternative as _select_alt
        if ctx.comparison_snapshot is None:
            return json.dumps({"error": "Create comparison before selecting."})
        try:
            dec = _select_alt(
                ctx.comparison_snapshot, candidate_id=candidate_id, actor_id="agent_session_user",
                rationale=rationale, prior_decision=ctx.engineering_decision,
            )
        except ValueError as exc:
            return json.dumps({"error": str(exc)})
        ctx.engineering_decision = dec
        ctx.tool_log.append({"tool": "select_engineering_alternative", "decision_id": dec.decision_id})
        return dec.model_dump_json()

    @tool
    def inspect_selected_engineering_decision() -> str:
        """Inspect the current persisted engineering decision record and its unresolved prerequisites."""
        if ctx.engineering_decision is None:
            return json.dumps({"error": "No engineering decision selected yet."})
        ctx.tool_log.append({"tool": "inspect_selected_engineering_decision", "decision_id": ctx.engineering_decision.decision_id})
        return ctx.engineering_decision.model_dump_json()

    @tool
    def export_engineering_package() -> str:
        """Build a reviewable engineering package manifest for the selected decision (never deploys)."""
        from foundation.v3.comparative_explorer import export_engineering_package_zip
        if ctx.engineering_decision is None or ctx.comparison_snapshot is None:
            return json.dumps({"error": "Select an engineering alternative first."})
        try:
            zbytes = export_engineering_package_zip(ctx.engineering_decision, ctx.comparison_snapshot, bundle=ctx.artifact_bundle, estimate=ctx.cost_estimate)
        except ValueError as exc:
            return json.dumps({"error": str(exc)})
        ctx.tool_log.append({"tool": "export_engineering_package", "bytes": len(zbytes)})
        return json.dumps({"decision_id": ctx.engineering_decision.decision_id, "package_bytes": len(zbytes)})

    @tool
    def export_m49_verification_handoff() -> str:
        """Export versioned M49 recommendation verification handoff from the selected engineering decision."""
        from foundation.v3.comparative_explorer import export_m49_handoff
        if ctx.engineering_decision is None or ctx.comparison_snapshot is None:
            return json.dumps({"error": "Select an engineering alternative first."})
        try:
            ctx.tool_log.append({"tool": "export_m49_verification_handoff", "decision_id": ctx.engineering_decision.decision_id})
            return export_m49_handoff(ctx.engineering_decision, ctx.comparison_snapshot, bundle=ctx.artifact_bundle, estimate=ctx.cost_estimate).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def orchestrate_engineering_recommendation(intent: str = "full_recommendation", user_message: str = "") -> str:
        """Run adaptive M42-M48 engineering recommendation orchestration reusing valid upstream stages."""
        from foundation.v3.recommendation_workflow import (
            EngineeringRecommendationRequest,
            orchestrate_engineering_workflow,
        )
        snap = ctx.get_intelligence()
        raw_texts = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in ctx.documents if getattr(d, "path", "")}
        wf, arts = orchestrate_engineering_workflow(
            snap,
            request=EngineeringRecommendationRequest(
                workspace_id=ctx.workspace_id, project_id=ctx.repository_id or ctx.workspace_id,
                intent=intent, user_message=user_message,  # type: ignore[arg-type]
            ),
            profile=ctx.requirements_profile, arch_result=ctx.architecture_result, pipe_result=ctx.pipeline_result,
            eval_result=ctx.evaluation_result, bundle=ctx.artifact_bundle, estimate=ctx.cost_estimate,
            comparison=ctx.comparison_snapshot, decision=ctx.engineering_decision,
            raw_texts=raw_texts, prior_workflow=ctx.workflow_result,
        )
        ctx.requirements_profile = arts["profile"]
        ctx.architecture_result = arts["arch_result"]
        ctx.pipeline_result = arts["pipe_result"]
        ctx.evaluation_result = arts["eval_result"]
        ctx.artifact_bundle = arts["bundle"]
        ctx.cost_estimate = arts["estimate"]
        ctx.comparison_snapshot = arts["comparison"]
        ctx.engineering_decision = arts["decision"]
        ctx.workflow_result = wf
        ctx.tool_log.append({"tool": "orchestrate_engineering_recommendation", "workflow_id": wf.workflow_id})
        return json.dumps({
            "workflow_id": wf.workflow_id,
            "status": wf.status,
            "recommended_candidate_id": wf.recommended_candidate_id,
            "reused_stages": [r.stage for r in wf.stage_receipts if r.reused],
            "unresolved_prerequisites": wf.unresolved_prerequisites,
        })

    @tool
    def verify_recommendation_evidence(claims_json: str = "[]") -> str:
        """Deterministically verify structured recommendation claims against authoritative M42-M48 evidence."""
        from foundation.v3.recommendation_workflow import RecommendationClaim, verify_recommendation_claims
        if ctx.requirements_profile is None:
            return json.dumps({"error": "Requirements profile required."})
        raw = json.loads(claims_json)
        claims = [RecommendationClaim.model_validate(c) for c in raw]
        res = verify_recommendation_claims(
            claims, profile=ctx.requirements_profile, eval_result=ctx.evaluation_result,
            estimate=ctx.cost_estimate, bundle=ctx.artifact_bundle,
        )
        ctx.tool_log.append({"tool": "verify_recommendation_evidence", "verified": res.verified})
        return res.model_dump_json()

    @tool
    def export_m50_integration_handoff() -> str:
        """Export versioned M50 live GitHub & Actions integration handoff (planning only, never mutates)."""
        from foundation.v3.recommendation_workflow import export_m50_handoff
        if ctx.engineering_decision is None or ctx.comparison_snapshot is None:
            return json.dumps({"error": "Select an engineering alternative before exporting M50 handoff."})
        try:
            ctx.tool_log.append({"tool": "export_m50_integration_handoff", "decision_id": ctx.engineering_decision.decision_id})
            return export_m50_handoff(
                ctx.engineering_decision, ctx.comparison_snapshot,
                repository_source_id=ctx.repository_id or ctx.workspace_id,
                bundle=ctx.artifact_bundle, estimate=ctx.cost_estimate,
            ).model_dump_json()
        except ValueError as exc:
            return json.dumps({"error": str(exc)})

    @tool
    def inspect_github_repository() -> str:
        """Inspect authorized GitHub repository metadata, branches, and workflows."""
        with ctx.tool_lock:
            if ctx.github_engine is None or ctx.github_installation_id is None or ctx.github_repo_numeric_id is None:
                return json.dumps({"error": "No authorized GitHub connector engine is configured for this project."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Repository grant is revoked."})
            meta = ctx.github_engine.inspect_repo(ctx.github_installation_id, ctx.github_repo_numeric_id)
            branches = ctx.github_engine.list_branches(ctx.github_installation_id, ctx.github_repo_numeric_id)
            workflows = ctx.github_engine.list_workflows(ctx.github_installation_id, ctx.github_repo_numeric_id)
            ctx.tool_log.append({"tool": "inspect_github_repository", "repository_id": meta.repository_id})
            return json.dumps({"repo": meta.model_dump(mode="json"), "branches": branches.branches, "workflows": workflows.items})

    @tool
    def prepare_github_change_proposal_tool(target_branch: str = "mercurivops/ci-update") -> str:
        """Prepare an exact, digest-bound GitHub repository change proposal from the compiled artifact bundle."""
        from foundation.v3.github_engineering import prepare_github_change_proposal

        with ctx.tool_lock:
            if ctx.github_engine is None or ctx.github_installation_id is None or ctx.github_repo_numeric_id is None:
                return json.dumps({"error": "No authorized GitHub connector engine is configured."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Repository grant is revoked."})
            if ctx.artifact_bundle is None:
                return json.dumps({"error": "Prerequisite missing: compile engineering artifacts before preparing a GitHub proposal."})
            meta = ctx.github_engine.inspect_repo(ctx.github_installation_id, ctx.github_repo_numeric_id)
            files = {a.target_path: a.content for a in ctx.artifact_bundle.artifacts}
            prop = prepare_github_change_proposal(
                workspace_id=ctx.workspace_id,
                project_id=ctx.repository_id or ctx.workspace_id,
                repository_id=meta.repository_id,
                repository_name=meta.full_name,
                installation_id=ctx.github_installation_id,
                base_branch=meta.default_branch,
                base_commit=meta.head_commit,
                target_branch=target_branch,
                proposed_files=files,
                provider=ctx.github_engine.provider,
                bundle=ctx.artifact_bundle,
            )
            ctx.github_proposal = prop
            ctx.tool_log.append({"tool": "prepare_github_change_proposal_tool", "proposal_id": prop.proposal_id, "digest": prop.proposal_digest})
            return prop.model_dump_json()

    @tool
    def propose_plan_changes(plan_digest: str, title: str, summary: str, changes: ChangeList) -> str:
        """Save the exact file changes for an approved plan so the user can review them in chat.

        Existing files take edits whose find_lines match exactly once; new files take new_file_lines.
        Always give file text as a list with one string per line. Put every file of the plan in one call:
        each call replaces what was saved before.
        Writes nothing to GitHub: only the user can approve the changes and open the pull request.
        """
        def blocked(reason: str, **extra: Any) -> str:
            ctx.record("propose_plan_changes", {"allowed": False, "reason": reason, "risk_level": "R1"})
            return json.dumps({"status": "blocked", "reason": reason, "written_to_github": False, **extra})

        with ctx.tool_lock:
            if ctx.propose_changes_fn is None:
                return blocked("File changes cannot be proposed in this run.")
            if ctx.current_kill_switch() != "normal":
                return blocked("The workspace emergency stop is active.")
            if ctx.repo_revoked:
                return blocked("Repository access was revoked.")
            plan_digest = ctx.plan_digest_aliases.get(plan_digest, plan_digest)
            if plan_digest not in ctx.approved_plan_digests:
                logging.getLogger(__name__).warning("chat.propose_changes_unknown_plan sent=%.64r", plan_digest)
                # Say which codes are approved, so the model retries instead of drafting another plan.
                return blocked("That is not the code of an approved plan. Call this again with one of "
                               "approved_plan_digests. Do not draft a new plan.",
                               approved_plan_digests=sorted(ctx.approved_plan_digests))
            if not title.strip() or len(title) > 120 or len(summary) > 2000:
                return blocked("Give a title of at most 120 characters and a summary of at most 2000.")
            if not (github.safe_text(title) and github.safe_text(summary)):
                return blocked("The title or summary contains credential-like text.")
            key = json.dumps([plan_digest, [item.model_dump() for item in changes]], sort_keys=True)
            if key == ctx.saved_changes_key:
                return json.dumps({"status": "already_saved", "written_to_github": False,
                                   "next": "These exact changes are saved. Do not call this again; answer the user."})
            result = ctx.propose_changes_fn(plan_digest, " ".join(title.split()), summary.strip(), changes,
                                            review=ctx.review_changes_fn)
            if result.get("error"):
                return blocked(str(result.pop("error")), **result)
            ctx.changes_saved = True
            ctx.saved_changes_key = key
            ctx.record("propose_plan_changes", {"allowed": True, "reason": "Saved for review.", "risk_level": "R1"},
                       {"plan_digest": plan_digest, "files": [item["path"] for item in result["files"]]})
            return json.dumps({"status": "awaiting_user_approval", "written_to_github": False, **result,
                               "next": "Answer in two or three short sentences of plain words: what changes and that the user "
                                       "reviews it in the card below. Do not repeat code, file contents, digests or commit ids."})

    @tool
    def execute_approved_github_pr(
        operation_id: str,
        commit_message: str = "chore(mercurivops): apply approved engineering changes",
        pr_title: str = "MercurivOps: Apply governed engineering changes",
    ) -> str:
        """Direct agent GitHub mutations are disabled; use the canonical server-side approval gateway."""
        with ctx.tool_lock:
            detail = {
                "status": "unavailable",
                "code": "CANONICAL_GITHUB_GATEWAY_REQUIRED",
                "error": "Direct agent GitHub mutations are disabled; use the canonical server-side approval gateway.",
                "mutation_performed": False,
            }
            ctx.tool_log.append(
                {
                    "tool": "execute_approved_github_pr",
                    "status": "unavailable",
                    "code": "CANONICAL_GITHUB_GATEWAY_REQUIRED",
                    "mutation_performed": False,
                    "operation_id": operation_id,
                }
            )
            ctx.record(
                "execute_approved_github_pr",
                {
                    "allowed": False,
                    "reason": "CANONICAL_GITHUB_GATEWAY_REQUIRED",
                    "mutation_performed": False,
                    "operation_id": operation_id,
                },
            )
            return json.dumps(detail)

    @tool
    def inspect_github_actions_and_logs(run_id: int | None = None) -> str:
        """Inspect GitHub Actions runs, jobs, and bounded secret-redacted logs."""
        with ctx.tool_lock:
            engine = ctx.github_engine
            if engine is None or ctx.github_installation_id is None or ctx.github_repo_numeric_id is None:
                return json.dumps({"error": "No authorized GitHub connector engine is configured."})
            if not all(callable(getattr(engine, method, None)) for method in ("list_runs", "list_jobs", "read_logs")):
                ctx.record("inspect_github_actions_and_logs", {"allowed": False, "reason": "Authorized GitHub Actions read engine is unavailable."})
                return json.dumps({
                    "status": "unavailable",
                    "error": "Authorized GitHub Actions read engine is unavailable.",
                    "evidence_gap": {"code": "CAPABILITY_GAP_CI_JOB_LOGS", "reason": "No native read engine for Actions logs."},
                    "fallback_allowed": False,
                })
            if ctx.repo_revoked:
                return json.dumps({"error": "Repository grant is revoked."})
            runs = engine.list_runs(ctx.github_installation_id, ctx.github_repo_numeric_id).items
            target_id = run_id or (runs[-1]["id"] if runs else None)
            jobs = engine.list_jobs(ctx.github_installation_id, ctx.github_repo_numeric_id, int(target_id)).jobs if target_id else []
            logs = engine.read_logs(ctx.github_installation_id, ctx.github_repo_numeric_id, int(target_id)).model_dump(mode="json") if target_id else None
            ctx.tool_log.append({"tool": "inspect_github_actions_and_logs", "run_id": target_id})
            ctx.add_receipt({
                "type": "github_actions_read",
                "tool": "inspect_github_actions_and_logs",
                "run_id": target_id,
                "runs_count": len(runs),
                "jobs_count": len(jobs),
                "log_present": bool(logs),
            })
            return json.dumps({"runs": runs, "jobs": jobs, "logs": logs})

    @tool
    def inspect_jenkins_jobs(folder_path: str = "") -> str:
        """Inspect authorized Jenkins controller metadata, jobs, and build history."""
        with ctx.tool_lock:
            if ctx.jenkins_engine is None:
                return json.dumps({"error": "No authorized Jenkins connector engine is configured."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Jenkins connection is revoked."})
            ctrl = ctx.jenkins_engine.inspect_controller()
            jobs = ctx.jenkins_engine.list_jobs(folder_path=folder_path)
            ctx.tool_log.append({"tool": "inspect_jenkins_jobs", "jobs_count": len(jobs.jobs)})
            return json.dumps({"controller": ctrl.model_dump(mode="json"), "jobs": jobs.jobs})

    @tool
    def prepare_jenkins_build_proposal_tool(job_path: str = "example-api/CI", parameters_json: str = "{}") -> str:
        """Prepare an exact, digest-bound Jenkins build proposal after inspecting job configuration and parameters."""
        from foundation.v3.jenkins_engineering import prepare_jenkins_build_proposal

        with ctx.tool_lock:
            if ctx.jenkins_engine is None:
                return json.dumps({"error": "No authorized Jenkins connector engine is configured."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Jenkins connection is revoked."})
            params = json.loads(parameters_json) if parameters_json.strip() else {}
            prop = prepare_jenkins_build_proposal(
                workspace_id=ctx.workspace_id,
                project_id=ctx.repository_id or ctx.workspace_id,
                connector_instance_id="jk_agent",
                client=ctx.jenkins_engine.client,
                job_path=job_path,
                parameters=params,
                source_revision=ctx.commit_sha,
            )
            ctx.jenkins_proposal = prop
            ctx.tool_log.append({"tool": "prepare_jenkins_build_proposal_tool", "proposal_id": prop.proposal_id, "digest": prop.proposal_digest})
            return prop.model_dump_json()

    @tool
    def execute_approved_jenkins_build(operation_id: str) -> str:
        """Schedule an approved Jenkins build, correlate queue to build, and independently verify status."""
        with ctx.tool_lock:
            if ctx.jenkins_engine is None:
                return json.dumps({"error": "No authorized Jenkins connector engine is configured."})
            if ctx.jenkins_proposal is None:
                return json.dumps({"error": "Prerequisite missing: prepare_jenkins_build_proposal_tool must run first."})
            if ctx.jenkins_approval is None:
                return json.dumps({"error": "Approval required: an authorized owner must approve the exact proposal digest first."})
            res = ctx.jenkins_engine.schedule_build(
                proposal=ctx.jenkins_proposal,
                approval=ctx.jenkins_approval,
                operation_id=operation_id,
                kill_switch_state=ctx.current_kill_switch(),
                max_autonomy=ctx.max_autonomy,
                revoked=ctx.repo_revoked,
            )
            ctx.jenkins_last_build = res
            ctx.tool_log.append({"tool": "execute_approved_jenkins_build", "build_number": res.build_number, "state": res.state})
            return res.model_dump_json()

    @tool
    def inspect_jenkins_build_evidence(job_path: str = "example-api/CI", build_number: int | None = None) -> str:
        """Inspect Jenkins build status, bounded secret-redacted progressive logs, test results, and failure triage."""
        from foundation.v3.jenkins_engineering import triage_jenkins_failure

        with ctx.tool_lock:
            if ctx.jenkins_engine is None:
                return json.dumps({"error": "No authorized Jenkins connector engine is configured."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Jenkins connection is revoked."})
            bnum = build_number or (ctx.jenkins_last_build.build_number if ctx.jenkins_last_build else None)
            if bnum is None:
                return json.dumps({"error": "Prerequisite missing: specify build_number or execute an approved build first."})
            bld = ctx.jenkins_engine.inspect_build(job_path, int(bnum))
            logs = ctx.jenkins_engine.read_logs(job_path, int(bnum))
            tests = ctx.jenkins_engine.inspect_tests(job_path, int(bnum))
            triage = triage_jenkins_failure(job_path=job_path, build_number=int(bnum), log_excerpt=logs.excerpt, test_result=tests) if bld.normalized_state in {"FAILED", "UNSTABLE"} else None
            ctx.tool_log.append({"tool": "inspect_jenkins_build_evidence", "build_number": bnum, "state": bld.normalized_state})
            return json.dumps({"build": bld.model_dump(mode="json"), "logs": logs.model_dump(mode="json"), "tests": tests.model_dump(mode="json"), "triage": triage.model_dump(mode="json") if triage else None})

    @tool
    def manage_working_memory(
        action: str = "read",
        kind: str = "finding",
        content: str = "",
        note_id: str | None = None,
        evidence_ref: str | None = None,
    ) -> str:
        """Read or update non-authoritative agent working memory (cannot modify approvals, grants, or policies)."""
        from foundation.agent_runtime.adaptive_harness import AgentWorkingMemory

        with ctx.tool_lock:
            if ctx.working_memory is None:
                ctx.working_memory = AgentWorkingMemory(
                    memory_id=f"mem_{uuid.uuid4().hex[:10]}",
                    workspace_id=ctx.workspace_id,
                    project_id=ctx.repository_id or ctx.workspace_id,
                    thread_id=ctx.working_memory_thread_id or "active",
                )
            if action == "read":
                ctx.tool_log.append({"tool": "manage_working_memory", "action": "read"})
                return ctx.working_memory.model_dump_json()
            if action == "clear":
                ctx.working_memory.entries = []
                ctx.working_memory.revision += 1
                from datetime import UTC, datetime
                ctx.working_memory.updated_at = datetime.now(UTC).isoformat()
                persisted = True
                if ctx.working_memory_save_fn is not None:
                    try:
                        ctx.working_memory_save_fn(ctx.working_memory)
                    except Exception as exc:
                        persisted = False
                        ctx.tool_log.append({"tool": "manage_working_memory", "action": "clear", "persisted": False})
                        return json.dumps({"error": f"Working memory persistence failed: {type(exc).__name__}"})
                ctx.tool_log.append({"tool": "manage_working_memory", "action": "clear", "persisted": persisted})
                return json.dumps({"cleared": True, "revision": ctx.working_memory.revision, "persisted": persisted})
            if action == "remove" and note_id:
                removed = ctx.working_memory.remove(note_id)
                persisted = True
                if removed and ctx.working_memory_save_fn is not None:
                    try:
                        ctx.working_memory_save_fn(ctx.working_memory)
                    except Exception as exc:
                        persisted = False
                        return json.dumps({"error": f"Working memory persistence failed: {type(exc).__name__}"})
                ctx.tool_log.append({"tool": "manage_working_memory", "action": "remove", "removed": removed, "persisted": persisted})
                return json.dumps({"removed": removed, "revision": ctx.working_memory.revision, "persisted": persisted})
            try:
                entry = ctx.working_memory.add_or_update(
                    kind=kind, content=content, note_id=note_id, evidence_ref=evidence_ref,
                )
            except ValueError as exc:
                return json.dumps({"error": str(exc)})
            persisted = True
            if ctx.working_memory_save_fn is not None:
                try:
                    ctx.working_memory_save_fn(ctx.working_memory)
                except Exception as exc:
                    persisted = False
                    return json.dumps({"error": f"Working memory persistence failed: {type(exc).__name__}"})
            ctx.tool_log.append({"tool": "manage_working_memory", "action": "upsert", "note_id": entry.note_id, "persisted": persisted})
            return entry.model_dump_json()

    @tool
    def inspect_resource_meter() -> str:
        """Inspect remaining model calls, tool calls, delegations, turn time, and working memory usage."""
        from foundation.agent_runtime.adaptive_harness import capture_resource_meter

        snap = capture_resource_meter(ctx.turn_budget, working_memory=ctx.working_memory)
        ctx.tool_log.append({"tool": "inspect_resource_meter"})
        return json.dumps({**snap.model_dump(mode="json"), "whole_run_allowance": ctx.allowance.snapshot()
                           if ctx.allowance else {"state": "NOT_AVAILABLE"}})

    @tool
    def discover_compact_capabilities(query: str = "", technology: str | None = None, limit: int = 15) -> str:
        """Discover compact, authorization-aware capabilities from the merged catalog without loading full tool schemas upfront."""
        bounded = max(1, min(int(limit or 15), 50))
        items = build_runtime_catalog(
            ctx,
            technology=(technology or "").strip().lower(),
            query=query,
            limit=bounded,
        )
        ctx.tool_log.append({"tool": "discover_compact_capabilities", "count": len(items)})
        return json.dumps({"capabilities": items})

    @tool
    def prepare_mage_pipeline_run(pipeline_uuid: str, schedule_id: str, variables_json: str = "{}",
                                  connection_id: str = "", artifact_bundle_id: str = "") -> str:
        """Prepare an exact governed Mage run of a reviewed existing provider pipeline (owner approval still required)."""
        if ctx.mage_prepare_fn is None:
            return json.dumps({"status": "unavailable", "reason": "No Mage connection is configured for this workspace."})
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency Halt is active."})
        try:
            variables = json.loads(variables_json) if variables_json else {}
        except ValueError:
            return json.dumps({"status": "error", "reason": "variables_json is not valid JSON."})
        if not isinstance(variables, dict):
            return json.dumps({"status": "error", "reason": "variables must be an object."})
        return ctx.mage_prepare_fn(
            pipeline_uuid=pipeline_uuid, schedule_id=schedule_id, variables=variables,
            connection_id=connection_id or None, artifact_bundle_id=artifact_bundle_id or None,
        )

    @tool
    def get_mage_operation_receipt(operation_id: str) -> str:
        """Retrieve the durable receipt of a governed Mage operation in this project."""
        if ctx.mage_receipt_fn is None:
            return json.dumps({"status": "unavailable"})
        return ctx.mage_receipt_fn(operation_id)

    @tool
    def run_engineering_recommendation(user_message: str = "") -> str:
        """Run the M49 DataOps/MLOps engineering recommendation for this project and persist it."""
        if ctx.eng_recommendation_fn is None:
            return json.dumps({"status": "unavailable", "reason": "Engineering recommendation is not configured for this run."})
        if ctx.current_kill_switch() == "emergency_halt":
            return json.dumps({"status": "blocked", "reason": "Emergency Halt is active."})
        return ctx.eng_recommendation_fn(user_message=user_message)

    @tool
    def get_artifact_evidence() -> str:
        """Return the latest persisted artifact bundle identity, validation count and staleness for this project."""
        if ctx.artifact_evidence_fn is None:
            return json.dumps({"status": "unavailable"})
        return ctx.artifact_evidence_fn()

    @tool("run_ci_investigation_workflow", args_schema=CIInvestigationInput)
    def run_ci_investigation_workflow(
        objective: str = "Investigate the failing CI run and prepare a minimal verified fix.",
        run_id: str | None = None,
        base_branch: str = "",
        repository_id: str | None = None,
        evidence_paths: list[str] | None = None,
    ) -> str:
        """Investigate a failing GitHub Actions CI run through the governed P7 workflow and return provenance, validated diagnosis, proposed correction, isolated validation and decision-only plan metadata (never executes GitHub writes)."""
        def failed_result(status: str, reason: str, *, code: str | None = None, details: Any = None) -> str:
            payload = {
                "status": status,
                "workflow_id": None,
                "decision_only": True,
                "execution_permitted": False,
                "write_execution_enabled": False,
                "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
                "reason": reason,
                "code": code,
                "details": sanitize_payload(details),
            }
            ctx.record("run_ci_investigation_workflow", {"allowed": False, "reason": reason, "risk_level": "R0"}, {"code": code})
            if ctx.run_control:
                ctx.run_control.emit("workflow_failed", {"status": status, "code": code, "reason": reason})
            return json.dumps(payload)

        if ctx.current_kill_switch() != "normal":
            return failed_result("blocked", "Emergency halt or non-normal kill switch blocks CI investigation.", code="KILL_SWITCH_ACTIVE")
        if ctx.ci_investigation_fn is None:
            return failed_result("unavailable", "P7 CI investigation workflow is not configured for this context.", code="WORKFLOW_UNAVAILABLE")
        if resume_is_cancel():
            ctx.record("run_ci_investigation_workflow", {"allowed": False, "reason": "Authorization cancelled by user.", "risk_level": "R0"}, {"code": "AUTHORIZATION_CANCELLED"})
            ctx.add_receipt({
                "type": "workflow_investigation", "status": "cancelled", "write_execution_enabled": False,
            })
            emit_managed_phase("cancelled", toolkit="github", requirement="AUTHORIZATION_CANCELLED")
            return json.dumps({
                "status": "cancelled",
                "workflow_id": None,
                "decision_only": True,
                "execution_permitted": False,
                "write_execution_enabled": False,
                "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
                "reason": "Authorization was cancelled or denied.",
            })
        project_id = ctx.workflow_project_id or ctx.project_id
        if not project_id:
            return failed_result("blocked", "A project context is required to run the governed CI investigation workflow.", code="PROJECT_CONTEXT_REQUIRED")
        effective_repo = repository_id or ctx.workflow_repository_id or ctx.repository_id
        expected_repo = ctx.workflow_repository_id or ctx.repository_id
        if repository_id and expected_repo and str(repository_id) != str(expected_repo):
            return failed_result("blocked", "Requested repository does not match the pinned conversation repository context.", code="REPOSITORY_CONTEXT_MISMATCH")
        cleaned_objective = (objective or "").strip()
        if not cleaned_objective:
            return failed_result("blocked", "Investigation objective cannot be empty.", code="INVALID_OBJECTIVE")
        cleaned_paths = [p.strip().replace("\\", "/") for p in (evidence_paths or []) if isinstance(p, str) and p.strip()]
        idem_source = "|".join([
            str(ctx.workspace_id), str(ctx.conversation_id or ""), str(project_id), str(effective_repo or ""),
            cleaned_objective, str(run_id or ""), str(base_branch or ""), ",".join(cleaned_paths),
        ])
        idem_key = "chat-" + hashlib.sha256(idem_source.encode("utf-8")).hexdigest()[:48]
        callback_payload = {
            "objective": cleaned_objective,
            "run_id": run_id,
            "base_branch": base_branch.strip() if isinstance(base_branch, str) and base_branch.strip() else None,
            "evidence_paths": cleaned_paths or None,
            "repository_id": effective_repo,
            "idempotency_key": idem_key,
            "project_id": project_id,
        }

        def invoke_callback():
            try:
                return ctx.ci_investigation_fn(callback_payload), None
            except Exception as exc:
                code = getattr(exc, "code", None)
                status_code = getattr(exc, "status_code", 500)
                details = getattr(exc, "details", None)
                reason = safe_text(str(getattr(exc, "message", None) or exc), limit=500)
                return None, failed_result(
                    "failed" if int(status_code or 500) >= 500 else "blocked",
                    reason, code=code, details=details,
                )

        active_resume = resume_payload()
        raw, failure_payload = invoke_callback()
        if failure_payload is not None:
            return failure_payload
        if isinstance(raw, dict) and isinstance(raw.get("error"), dict):
            err = raw["error"]
            req_kind = str(err.get("requirement") or "")
            if req_kind not in {
                "AUTH_REQUIRED", "REAUTH_REQUIRED", "ACCOUNT_SELECTION_REQUIRED",
                "RESOURCE_GRANT_REQUIRED", "ACTION_APPROVAL_REQUIRED",
            }:
                return failed_result(
                    str(err.get("status") or "blocked"),
                    str(err.get("message") or "Workflow start was rejected."),
                    code=err.get("code"),
                    details=err.get("details"),
                )
            err_details = err.get("details") if isinstance(err.get("details"), dict) else {}
            if active_resume is not None:
                ctx.record("run_ci_investigation_workflow", {
                    "allowed": False, "reason": "Authorization is still required after resume.", "risk_level": "R0",
                }, {"code": req_kind})
                emit_managed_phase(
                    "failed", toolkit=str(err_details.get("toolkit") or "github"),
                    requirement=req_kind, reason="Authorization is still required after resume.",
                )
                return failed_result(
                    "blocked",
                    str(err.get("message") or "Authorization is still required after resume."),
                    code=err.get("code") or req_kind,
                    details=err_details,
                )
            toolkit = str(err_details.get("toolkit") or "github")
            resource_id = err_details.get("resource_id") or ctx.resource_grant_id
            connection_id = err_details.get("connection_id")
            repository_name = err_details.get("repository_name") or ctx.workflow_repository_name or ctx.repository_name
            repo_label = err_details.get("repository_id") or ctx.workflow_repository_id or ctx.repository_id
            phase_map = {
                "AUTH_REQUIRED": "auth_required",
                "REAUTH_REQUIRED": "auth_required",
                "ACCOUNT_SELECTION_REQUIRED": "account_selection_required",
                "RESOURCE_GRANT_REQUIRED": "grant_required",
                "ACTION_APPROVAL_REQUIRED": "approval_required",
            }
            phase = phase_map.get(req_kind, "auth_required")
            if ctx.managed_auth_fn is None:
                return failed_result(
                    "blocked",
                    str(err.get("message") or "Authorization is required to start this CI investigation."),
                    code=req_kind,
                    details=err_details,
                )
            emit_managed_phase(
                phase, toolkit=toolkit, requirement=req_kind, connection_id=connection_id,
                resource_id=resource_id, repository_name=repository_name,
            )
            if phase == "auth_required":
                emit_managed_phase("auth_pending", toolkit=toolkit, requirement=req_kind)
            try:
                req_payload = ctx.managed_auth_fn(toolkit, req_kind, resource_id)
            except Exception as exc:
                reason = str(getattr(exc, "detail", None) or getattr(exc, "message", None) or exc or "Authorization link is unavailable.")
                ctx.record("run_ci_investigation_workflow", {
                    "allowed": False, "reason": reason, "risk_level": "R0",
                }, {"code": "AUTHORIZATION_UNAVAILABLE"})
                emit_managed_phase("failed", toolkit=toolkit, requirement=req_kind, reason=safe_text(reason, limit=300))
                return json.dumps({
                    "status": "unavailable",
                    "recoverable": True,
                    "workflow_id": None,
                    "decision_only": True,
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                    "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
                    "reason": safe_text(reason, limit=500),
                    "code": "AUTHORIZATION_UNAVAILABLE",
                    "details": sanitize_payload(err_details),
                })
            safe_req = {
                key: req_payload.get(key)
                for key in (
                    "requirement", "type", "status", "expires_at", "auth_config_id",
                    "connected_account_id", "connection_id", "resource_id", "message", "toolkit",
                    "authorize_url", "attempt_id", "provider_id", "purpose", "workspace_id",
                    "run_id", "thread_id", "repository_name", "repository_id", "project_id",
                    "conversation_id",
                )
                if isinstance(req_payload, dict) and req_payload.get(key) is not None
            }
            safe_req["requirement"] = req_kind
            for key, value in (
                ("connection_id", connection_id), ("resource_id", resource_id),
                ("repository_name", repository_name), ("repository_id", repo_label),
                ("project_id", project_id), ("toolkit", toolkit), ("provider_id", toolkit),
            ):
                if value and not safe_req.get(key):
                    safe_req[key] = value
            emit_managed_phase(
                "interrupt", toolkit=toolkit, requirement=req_kind, auth_requirement=safe_req,
            )
            resume_val = interrupt(safe_req)
            if isinstance(resume_val, dict) and str(resume_val.get("type", "")).lower() in {"cancel", "cancelled", "reject", "denied"}:
                ctx.record("run_ci_investigation_workflow", {
                    "allowed": False, "reason": "Authorization cancelled by user.", "risk_level": "R0",
                }, {"code": "AUTHORIZATION_CANCELLED"})
                ctx.add_receipt({
                    "type": "workflow_investigation", "status": "cancelled",
                    "requirement": req_kind, "write_execution_enabled": False,
                })
                emit_managed_phase("cancelled", toolkit=toolkit, requirement=req_kind)
                return json.dumps({
                    "status": "cancelled",
                    "workflow_id": None,
                    "decision_only": True,
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                    "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
                    "reason": "Authorization was cancelled or denied.",
                })
            resumed_conn = resume_val.get("connection_id") if isinstance(resume_val, dict) else connection_id
            resumed_res = resume_val.get("resource_id") if isinstance(resume_val, dict) else resource_id
            emit_resumed_phases(toolkit, connection_id=resumed_conn, resource_id=resumed_res)
            raw, failure_payload = invoke_callback()
            if failure_payload is not None:
                return failure_payload
            if isinstance(raw, dict) and isinstance(raw.get("error"), dict):
                err = raw["error"]
                return failed_result(
                    str(err.get("status") or "blocked"),
                    str(err.get("message") or "Workflow start was rejected."),
                    code=err.get("code"),
                    details=err.get("details"),
                )
        status_code = int(raw.get("status_code", 200)) if isinstance(raw, dict) else 200
        view = raw.get("view") if isinstance(raw, dict) and "view" in raw else raw
        if not isinstance(view, dict):
            return failed_result("failed", "Workflow service returned a malformed result.", code="WORKFLOW_MALFORMED_RESULT")
        if active_resume is not None:
            emit_resumed_phases(
                "github",
                connection_id=active_resume.get("connection_id"),
                resource_id=active_resume.get("resource_id"),
            )
        if ctx.run_control:
            ctx.run_control.emit("workflow_started", {
                "objective": cleaned_objective,
                "workflow_project_id": project_id,
                "repository_id": effective_repo,
                "run_id": run_id,
                "base_branch": base_branch.strip() if isinstance(base_branch, str) and base_branch.strip() else None,
                "idempotency_key": idem_key,
                "workflow_id": view.get("workflow_id"),
                "write_execution_enabled": False,
            })
        evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
        proposed = view.get("proposed_changes") if isinstance(view.get("proposed_changes"), dict) else {}
        test_verification = view.get("test_verification") if isinstance(view.get("test_verification"), dict) else {}
        diagnosis = proposed.get("diagnosis") if isinstance(proposed.get("diagnosis"), dict) else {}
        diagnosis_validation = proposed.get("diagnosis_validation") or diagnosis.get("validation") or {}
        patch_validation = proposed.get("patch_validation") or test_verification.get("patch_validation") or {}
        execution_plan = view.get("execution_plan") if isinstance(view.get("execution_plan"), dict) else None
        plan_revision = view.get("latest_plan_revision") or (execution_plan or {}).get("revision")
        plan_digest = view.get("latest_plan_digest") or (execution_plan or {}).get("content_digest") or (execution_plan or {}).get("digest")
        plan_id = (execution_plan or {}).get("plan_id") or (execution_plan or {}).get("id")
        repository = dict(view.get("repository") or {})
        failing_run = evidence.get("failing_run") if isinstance(evidence.get("failing_run"), dict) else {}
        if isinstance(evidence.get("repository"), dict):
            for key, value in evidence["repository"].items():
                if key not in repository or repository.get(key) is None:
                    repository[key] = value
        if failing_run.get("head_sha") and not repository.get("base_commit"):
            repository["base_commit"] = failing_run.get("head_sha")
        proposed_correction = {
            "root_cause": proposed.get("root_cause") or diagnosis.get("likely_root_cause"),
            "explanation": proposed.get("explanation") or diagnosis.get("reasoning"),
            "confidence": proposed.get("confidence"),
            "failure_summary": proposed.get("failure_summary"),
            "proposed_edits": proposed.get("proposed_edits") or [],
            "patch": proposed.get("patch"),
            "unified_diff": proposed.get("unified_diff") or ((proposed.get("patch") or {}).get("unified_diff") if isinstance(proposed.get("patch"), dict) else None),
            "patch_validation": patch_validation,
            "patch_status": proposed.get("patch_status") or patch_validation.get("status"),
            "unexecuted": True,
            "write_execution_enabled": False,
        }
        validation = {
            "diagnosis": diagnosis_validation,
            "patch": patch_validation,
            "verification": test_verification.get("verification"),
            "baseline_command": test_verification.get("baseline_command"),
            "validation_command": test_verification.get("validation_command"),
            "workspace_mode": test_verification.get("workspace_mode"),
            "patch_status": patch_validation.get("status"),
        }
        uncertainties: list[str] = []
        for source in (
            diagnosis.get("limitations"), diagnosis.get("missing_evidence"),
            proposed.get("limitations"), proposed.get("missing_evidence"),
        ):
            if isinstance(source, list):
                uncertainties.extend(str(item) for item in source if item)
        if patch_validation.get("message") and patch_validation.get("status") != "validated":
            uncertainties.append(str(patch_validation["message"]))
        workflow_id = view.get("workflow_id")
        workflow_status = str(view.get("status") or "UNKNOWN")
        approval = view.get("approval")
        normalized = {
            "workflow_id": workflow_id,
            "status": workflow_status,
            "status_code": status_code,
            "project_id": view.get("project_id") or project_id,
            "objective": view.get("objective") or cleaned_objective,
            "repository": repository,
            "evidence": evidence,
            "evidence_provenance": {
                "source": evidence.get("source"),
                "retrieval_source": evidence.get("retrieval_source"),
                "provenance": evidence.get("provenance"),
                "log_retrieval_source": evidence.get("log_retrieval_source"),
                "log_available": evidence.get("log_available"),
            },
            "diagnosis": {
                **diagnosis,
                "root_cause": proposed.get("root_cause") or diagnosis.get("likely_root_cause"),
                "validation": diagnosis_validation,
            },
            "proposed_changes": proposed,
            "proposed_correction": proposed_correction,
            "validation": validation,
            "test_verification": test_verification,
            "execution_plan": execution_plan,
            "plan_revisions": view.get("plan_revisions") or [],
            "plan_id": plan_id,
            "plan_revision": plan_revision,
            "plan_digest": plan_digest,
            "latest_plan_revision": plan_revision,
            "latest_plan_digest": plan_digest,
            "approval": approval,
            "decision_only": True,
            "execution_permitted": False,
            "write_execution_enabled": False,
            "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
            "evidence_gaps": view.get("evidence_gaps") or evidence.get("evidence_gaps") or [],
            "capability_gaps": view.get("capability_gaps") or evidence.get("capability_gaps") or [],
            "uncertainties": uncertainties,
            "failure": view.get("failure"),
            "model_authorization": view.get("model_authorization"),
            "contract_version": view.get("contract_version"),
        }
        ctx.add_workflow_result(normalized)
        ctx.add_receipt({
            "type": "workflow_investigation",
            "workflow_id": workflow_id,
            "status": workflow_status,
            "workflow_run_id": failing_run.get("id"),
            "job_id": next((j.get("job_id") or j.get("id") for j in (evidence.get("jobs") or []) if isinstance(j, dict)), None),
            "commit_sha": repository.get("base_commit") or failing_run.get("head_sha"),
            "repository": repository.get("full_name"),
            "plan_digest": plan_digest,
            "plan_revision": plan_revision,
            "write_execution_enabled": False,
        })
        success = status_code < 400 and workflow_status.upper() != "FAILED"
        ctx.record("run_ci_investigation_workflow", {
            "allowed": True if workflow_id else False,
            "reason": "P7 CI investigation completed" if success else "P7 CI investigation returned a failed or incomplete result.",
            "risk_level": "R0",
        }, {"workflow_id": workflow_id, "status": workflow_status, "plan_digest": plan_digest})
        if ctx.run_control:
            if workflow_status.upper() == "FAILED":
                ctx.run_control.emit("workflow_failed", {"workflow_id": workflow_id, "status": workflow_status, "failure": view.get("failure")})
            else:
                ctx.run_control.emit("workflow_investigation_result", {
                    "workflow_id": workflow_id,
                    "status": workflow_status,
                    "repository": repository,
                    "evidence_provenance": normalized["evidence_provenance"],
                    "diagnosis": normalized["diagnosis"],
                    "proposed_correction": proposed_correction,
                    "validation": validation,
                    "plan_id": plan_id,
                    "plan_revision": plan_revision,
                    "plan_digest": plan_digest,
                    "decision_only": True,
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                    "uncertainties": uncertainties[:20],
                })
        if execution_plan is not None:
            plan_summary = (
                (execution_plan.get("summary") if isinstance(execution_plan, dict) else None)
                or proposed.get("root_cause") or cleaned_objective
            )
            draft = {
                "plan_id": plan_id,
                "revision": plan_revision,
                "digest": plan_digest,
                "summary": plan_summary,
                "status": workflow_status,
                "workflow_id": workflow_id,
                "project_id": normalized["project_id"],
                "steps": execution_plan.get("steps") if isinstance(execution_plan.get("steps"), list) else [],
                "validation": validation,
                "decision_only": True,
                "execution_permitted": False,
                "write_execution_enabled": False,
                "write_execution": normalized["write_execution"],
                "source": "run_ci_investigation_workflow",
            }
            ctx.drafted_plans.append(draft)
            if len(ctx.drafted_plans) > 8:
                del ctx.drafted_plans[:-8]
            if ctx.run_control:
                ctx.run_control.emit("plan_created", {
                    "plan_id": plan_id,
                    "revision": plan_revision,
                    "digest": plan_digest,
                    "workflow_id": workflow_id,
                    "status": workflow_status,
                    "summary": plan_summary,
                    "validation": validation,
                    "decision_only": True,
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                })
                ctx.run_control.emit("plan_approval_required", {
                    "plan_id": plan_id,
                    "revision": plan_revision,
                    "digest": plan_digest,
                    "workflow_id": workflow_id,
                    "project_id": normalized["project_id"],
                    "summary": plan_summary,
                    "validation": validation,
                    "scope": "decision_only_plan_review",
                    "decision_only": True,
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                    "write_execution": normalized["write_execution"],
                    "approval": approval,
                    "approval_state": "approved" if approval else "pending_owner_decision",
                    "reason": "P7_1_WRITE_EXECUTION_DISABLED",
                })
        if ctx.run_control and success:
            ctx.run_control.emit("completed", {
                "workflow_id": workflow_id,
                "status": workflow_status,
                "decision_only": True,
                "execution_permitted": False,
                "write_execution_enabled": False,
                "write_execution": normalized["write_execution"],
            })
        return json.dumps(normalized)

    @tool
    def verify_task_evidence(claimed_summary: str = "") -> str:
        """Independently verify claims against persisted tool/workflow receipts and return verified, partial, failed or insufficient_evidence with checks and unverified claims."""
        claimed = safe_text(claimed_summary.strip(), limit=8000) if claimed_summary else ""
        budget = getattr(ctx, "turn_budget", None)
        if budget is not None and hasattr(budget, "verification_budget_available"):
            available, budget_reason = budget.verification_budget_available()
            if not available:
                skipped = {
                    "status": "verification_skipped_insufficient_budget",
                    "legacy_status": "PARTIAL_COMPLETION",
                    "verified": False,
                    "checks": [
                        {
                            "name": "verification_budget",
                            "status": "gap",
                            "detail": budget_reason,
                            "evidence_ref": None,
                        },
                        {
                            "name": "independent_verification",
                            "status": "gap",
                            "detail": "Independent verification did not run because remaining budget is insufficient.",
                            "evidence_ref": None,
                        },
                    ],
                    "reasons": [budget_reason],
                    "unverified_claims": ["Independent verification did not complete; claims remain unverified."],
                    "evidence_count": len(ctx.evidence_receipts),
                    "workflow_results_count": len(ctx.workflow_results),
                    "task_contract": sanitize_payload(ctx.task_contract),
                }
                ctx.record(
                    "verify_task_evidence",
                    {"allowed": True, "reason": f"Verification skipped: {budget_reason}"},
                    {"status": "skipped_insufficient_budget"},
                )
                ctx.add_receipt({
                    "type": "verification",
                    "status": "skipped_insufficient_budget",
                    "reasons": [budget_reason],
                })
                return json.dumps(sanitize_payload(skipped))
        delegations = (
            sorted({
                str(record.get("specialist"))
                for record in ctx.delegation_records
                if isinstance(record, dict) and record.get("specialist")
            })
            if claimed else []
        )
        detailed = verify_orchestrator_results_detailed(
            delegations=delegations,
            tool_calls=list(ctx.tool_log),
            answer=claimed or "(no claimed summary provided)",
            interrupted=False,
            interrupt_payload=None,
            state_messages=[],
            task_contract=ctx.task_contract,
            workflow_results=ctx.workflow_results,
            evidence_receipts=ctx.evidence_receipts,
            delegation_records=ctx.delegation_records,
        )
        payload = {
            **detailed,
            "verified": detailed.get("status") == "verified",
            "evidence_count": len(ctx.evidence_receipts),
            "workflow_results_count": len(ctx.workflow_results),
            "task_contract": sanitize_payload(ctx.task_contract),
        }
        ctx.record("verify_task_evidence", {"allowed": True, "reason": f"Verification status: {detailed.get('status')}"},
                   {"status": detailed.get("status"), "checks": len(detailed.get("checks") or []),
                    "workflow_results": len(ctx.workflow_results)})
        ctx.add_receipt({"type": "verification", "status": detailed.get("status"), "reasons": detailed.get("reasons")})
        return json.dumps(sanitize_payload(payload))

    available = {
        "verify_task_evidence": verify_task_evidence,
        "retrieve_repository_evidence": retrieve_repository_evidence,
        "inspect_repository_stack": inspect_repository_stack,
        "diagnose_ci_iac_k8s": diagnose_ci_iac_k8s,
        "assess_project_architecture": assess_project_architecture,
        "discover_capabilities": discover_capabilities,
        "discover_local_environment": discover_local_environment,
        "query_project_graph": query_project_graph,
        "analyze_project_change_impact": analyze_project_change_impact,
        "search_project_intelligence": search_project_intelligence,
        "research_official_docs": research_official_docs,
        "research_release_or_package": research_release_or_package,
        "check_project_compatibility": check_project_compatibility,
        "discover_unknown_technology": discover_unknown_technology,
        "search_persisted_knowledge": search_persisted_knowledge,
        "inspect_technology_taxonomy_and_graph": inspect_technology_taxonomy_and_graph,
        "discover_mcp_capabilities": discover_mcp_capabilities,
        "inspect_project_requirements": inspect_project_requirements,
        "extract_and_propose_requirements": extract_and_propose_requirements,
        "export_m43_requirements_handoff": export_m43_requirements_handoff,
        "generate_architecture_candidates": generate_architecture_candidates,
        "inspect_architecture_candidate": inspect_architecture_candidate,
        "export_m44_pipeline_handoff": export_m44_pipeline_handoff,
        "enumerate_pipeline_candidates": enumerate_pipeline_candidates,
        "inspect_pipeline_candidate": inspect_pipeline_candidate,
        "export_m45_compatibility_handoff": export_m45_compatibility_handoff,
        "evaluate_and_rank_project": evaluate_and_rank_project,
        "inspect_candidate_evaluation": inspect_candidate_evaluation,
        "rerank_with_preferences": rerank_with_preferences,
        "export_m46_artifact_handoff": export_m46_artifact_handoff,
        "inspect_artifact_compiler_capabilities": inspect_artifact_compiler_capabilities,
        "compile_engineering_artifacts": compile_engineering_artifacts,
        "inspect_generated_artifact": inspect_generated_artifact,
        "export_m47_cost_handoff": export_m47_cost_handoff,
        "inspect_pricing_sources": inspect_pricing_sources,
        "inspect_bill_of_resources": inspect_bill_of_resources,
        "estimate_engineering_cost": estimate_engineering_cost,
        "update_usage_scenario": update_usage_scenario,
        "compare_candidate_costs": compare_candidate_costs,
        "export_m48_comparative_handoff": export_m48_comparative_handoff,
        "inspect_current_engineering_context": inspect_current_engineering_context,
        "create_engineering_comparison": create_engineering_comparison,
        "inspect_comparison_alternative": inspect_comparison_alternative,
        "compare_engineering_alternatives": compare_engineering_alternatives,
        "update_comparison_preferences": update_comparison_preferences,
        "update_comparison_scenario": update_comparison_scenario,
        "select_engineering_alternative": select_engineering_alternative,
        "inspect_selected_engineering_decision": inspect_selected_engineering_decision,
        "export_engineering_package": export_engineering_package,
        "export_m49_verification_handoff": export_m49_verification_handoff,
        "orchestrate_engineering_recommendation": orchestrate_engineering_recommendation,
        "verify_recommendation_evidence": verify_recommendation_evidence,
        "export_m50_integration_handoff": export_m50_integration_handoff,
        "synthesize_pipeline_options": synthesize_pipeline_options,
        "run_workspace_validation": run_workspace_validation,
        "manage_working_memory": manage_working_memory,
        "inspect_resource_meter": inspect_resource_meter,
        "discover_compact_capabilities": discover_compact_capabilities,
    }
    if not managed_read_only:
        available["draft_governed_plan"] = draft_governed_plan
        available["generate_and_validate_flagship3"] = generate_and_validate_flagship3
        available["execute_governed_plan_step"] = execute_governed_plan_step
    if ctx.github_engine is not None and not managed_read_only:
        available["inspect_github_repository"] = inspect_github_repository
        available["prepare_github_change_proposal_tool"] = prepare_github_change_proposal_tool
        available["execute_approved_github_pr"] = execute_approved_github_pr
        available["inspect_github_actions_and_logs"] = inspect_github_actions_and_logs
    if ctx.jenkins_engine is not None and not managed_read_only:
        available["inspect_jenkins_jobs"] = inspect_jenkins_jobs
        available["prepare_jenkins_build_proposal_tool"] = prepare_jenkins_build_proposal_tool
        available["execute_approved_jenkins_build"] = execute_approved_jenkins_build
        available["inspect_jenkins_build_evidence"] = inspect_jenkins_build_evidence
    if ctx.connector_reads:
        available["discover_connector_reads"] = discover_connector_reads
        available["inspect_connector_read"] = inspect_connector_read
        available["invoke_connector_read"] = invoke_connector_read
        if not managed_read_only and any(offer.operation.contract.mutates_state for offer in ctx.connector_reads.values()):
            available["propose_connector_mutation"] = propose_connector_mutation
    if ctx.mage_prepare_fn is not None and not managed_read_only:
        available["prepare_mage_pipeline_run"] = prepare_mage_pipeline_run
    if ctx.mage_receipt_fn is not None:
        available["get_mage_operation_receipt"] = get_mage_operation_receipt
    if ctx.eng_recommendation_fn is not None:
        available["run_engineering_recommendation"] = run_engineering_recommendation
    if ctx.artifact_evidence_fn is not None:
        available["get_artifact_evidence"] = get_artifact_evidence
    if ctx.managed_execute_fn is not None:
        available["invoke_managed_tool"] = invoke_managed_tool
    if ctx.propose_changes_fn is not None:
        propose_plan_changes.handle_validation_error = shape_problems
        available["propose_plan_changes"] = propose_plan_changes
    if ctx.ci_investigation_fn is not None:
        available["run_ci_investigation_workflow"] = run_ci_investigation_workflow
    if ctx.authority_fn is not None:
        def authorize_tool(function):
            @wraps(function)
            def guarded(*args, **kwargs):
                if not ctx.authority_fn():
                    return json.dumps({"error": "Access is no longer authorized. Sign in or check your workspace access."})
                result = function(*args, **kwargs)
                if not ctx.authority_fn():
                    return json.dumps({"error": "Access changed while the request was running. Review its recorded outcome."})
                return result
            return guarded
        for offered in available.values():
            if offered.func is not None:
                offered.func = authorize_tool(offered.func)
    return available
