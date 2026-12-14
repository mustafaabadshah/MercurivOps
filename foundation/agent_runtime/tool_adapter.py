from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from types import SimpleNamespace
from typing import Any

from langchain_core.tools import tool
from langgraph.types import interrupt

from foundation import intelligence, models, plans, security_scan, tools
from foundation.v3 import (
    IncrementalProjectIndexer,
    PipelineSynthesizer,
    ProjectConstraints,
    ResearchBudget,
    ResearchService,
    SafeFetchError,
    analyze_change_impact,
    build_default_capability_registry,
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


@dataclass
class ToolRuntimeContext:
    """Scoped execution context passed into every Deep Agent tool wrapper."""

    workspace_id: str
    actor_role: str = "operator"
    repository_id: str | None = None
    repository_name: str | None = None
    commit_sha: str | None = None
    documents: list[Any] = field(default_factory=list)
    kill_switch_state: str = "normal"
    max_autonomy: str = "L2"
    allow_mutation: bool = False
    repo_revoked: bool = False
    needs_index: bool = False
    approved_plan_digests: set[str] = field(default_factory=set)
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
        entry = {
            "tool_name": tool_name,
            "allowed": bool(verdict.get("allowed")),
            "reason": verdict.get("reason", ""),
            "risk_level": verdict.get("risk_level", "R0"),
            "detail": detail or {},
        }
        self.tool_log.append(entry)
        if self.audit_fn is not None:
            self.audit_fn(tool_name, entry)


def build_governed_tools(ctx: ToolRuntimeContext) -> dict[str, Any]:
    """Create policy-enforced LangChain @tool wrappers bound to a workspace context."""

    def knowledge_allowed():
        if ctx.is_excluded(capability_id=KNOWLEDGE_SEARCH, connector_id="knowledge", tool_key="knowledge"):
            return False
        offer = ctx.connector_reads.get(KNOWLEDGE_SEARCH)
        return ctx.current_kill_switch() != "emergency_halt" and (offer is None or offer.available())

    def knowledge_blocked(tool_name):
        ctx.record(tool_name, {"allowed": False, "reason": "Stored knowledge access unavailable."})
        return json.dumps({"status": "blocked", "reason": "Stored knowledge access is unavailable."})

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

    @tool
    def retrieve_repository_evidence(query: str, limit: int = 5) -> str:
        """Search indexed repository documents for evidence matching a technical query."""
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
            ctx.record("mercurivops.repository.read", verdict, {"query": query[:120]})
            return json.dumps({"status": "blocked", "reason": verdict["reason"]})

        bounded_limit = max(1, min(int(limit), 6))
        hits = models.retrieve(query, ctx.documents, limit=bounded_limit) if ctx.documents else []
        payload = {
            "status": "ok",
            "repository": ctx.repository_name,
            "commit_sha": ctx.commit_sha,
            "match_count": len(hits),
            "matches": [
                {
                    "path": item.get("path"),
                    "score": item.get("score"),
                    "excerpt": (item.get("excerpt") or "")[:350],
                }
                for item in hits
            ],
        }
        ctx.record("mercurivops.repository.read", verdict, {"query": query[:120], "hits": len(hits)})
        return json.dumps(payload)

    @tool
    def inspect_repository_stack() -> str:
        """Detect language, framework, CI workflows, IaC, and Kubernetes presence in the indexed repository."""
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

        stack = intelligence.detect_stack(ctx.documents)
        ctx.record("mercurivops.repository.read", verdict, {"op": "stack", "languages": stack.get("languages", [])})
        return json.dumps({"status": "ok", "repository": ctx.repository_name, "commit_sha": ctx.commit_sha, "stack": stack})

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

    @tool
    def draft_governed_plan(objective: str, steps_summary: str, risk_level: str = "R1") -> str:
        """Draft a structured, digest-hashed execution plan for human approval before any mutation."""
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

        plan_id = uuid.uuid4().hex
        repo_obj = SimpleNamespace(
            id=ctx.repository_id or "workspace",
            name=ctx.repository_name or "workspace",
            commit=ctx.commit_sha or "HEAD",
            head_epoch=0,
        )
        payload_json = plans.draft(plan_id, ctx.workspace_id, repo_obj, objective, plan_type="ci_autofix")
        payload_obj = json.loads(payload_json)
        digest = plans.fingerprint(payload_json)
        draft = {
            "plan_id": plan_id,
            "digest": digest,
            "steps": payload_obj.get("steps", []),
            "summary": f"{objective} ({risk_level})",
            "agent_steps_summary": steps_summary[:1000],
            "requested_risk_level": risk_level,
        }
        ctx.drafted_plans.append(draft)
        ctx.record("mercurivops.gitops.plan", verdict, {"plan_digest": digest})
        return json.dumps(
            {
                "status": "drafted",
                "plan_id": plan_id,
                "digest": digest,
                "approval_required": True,
                "steps": draft["steps"],
                "summary": draft["summary"],
            }
        )

    @tool
    def execute_governed_plan_step(plan_digest: str, step_summary: str, dry_run: bool = False) -> str:
        """Execute a state-mutating repository/GitHub step; requires human approval and matching plan digest."""
        ks = ctx.current_kill_switch()
        if not ctx.allow_mutation and not dry_run:
            verdict = {
                "allowed": False,
                "reason": "Mutations are prohibited in read-only (ask/plan) mode or non-owner role.",
                "risk_level": "R2",
            }
            ctx.record("mercurivops.github.branch_pr", verdict, {"plan_digest": plan_digest, "dry_run": dry_run})
            return json.dumps({"status": "blocked", "reason": verdict["reason"], "plan_digest": plan_digest})

        if plan_digest in ctx.consumed_plan_digests and not dry_run:
            verdict = {
                "allowed": False,
                "reason": "Approval replay blocked: plan digest was already executed.",
                "risk_level": "R2",
            }
            ctx.record("mercurivops.github.branch_pr", verdict, {"plan_digest": plan_digest, "replay": True})
            return json.dumps({"status": "blocked", "reason": verdict["reason"], "plan_digest": plan_digest})

        digest_ok = bool(plan_digest) and plan_digest in ctx.approved_plan_digests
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
        if verdict["allowed"] and not dry_run and ctx.consume_plan_fn is not None:
            if not ctx.consume_plan_fn(plan_digest):
                verdict = {
                    "allowed": False,
                    "reason": "Approval replay blocked: plan digest was already atomically consumed.",
                    "risk_level": "R2",
                }
        ctx.record(
            "mercurivops.github.branch_pr",
            verdict,
            {"plan_digest": plan_digest, "step_summary": step_summary[:160], "dry_run": dry_run},
        )
        if not verdict["allowed"]:
            return json.dumps({"status": "blocked", "reason": verdict["reason"], "plan_digest": plan_digest})
        if not dry_run and plan_digest:
            ctx.consumed_plan_digests.add(plan_digest)
        return json.dumps(
            {
                "status": "executed" if not dry_run else "dry_run_ok",
                "plan_digest": plan_digest,
                "step_summary": step_summary,
                "effective_autonomy": verdict["effective_autonomy"],
            }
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
        """Discover registered MercurivOps capabilities and their T0-T6 maturity levels (never confuse T0-T2 with live execution)."""
        reg = build_default_capability_registry()
        items = [
            c for c in reg.list_all(technology=technology.strip().lower() or None)
            if not ctx.is_excluded(
                capability_id=c.capability_id,
                connector_id=c.capability_id.split(".", 1)[0],
            )
        ]
        payload_caps = [
            {
                "capability_id": c.capability_id,
                "technology": c.technology,
                "mechanism": c.mechanism,
                "maturity": c.maturity,
                "mutates_state": c.mutates_state,
            }
            for c in items[:15]
        ]
        if ctx.managed_discovery_fn is not None:
            for item in ctx.managed_discovery_fn(technology.strip().lower()):
                cap_id = str(item.get("capability_id") or "")
                if cap_id and not ctx.is_excluded(capability_id=cap_id, connector_id=cap_id.split(".", 1)[0]):
                    payload_caps.append(item)
        return json.dumps({"status": "ok", "capabilities": payload_caps[:20]})

    @tool
    def invoke_managed_tool(
        toolkit: str,
        tool_slug: str,
        arguments: dict[str, Any] | None = None,
        connection_id: str | None = None,
        resource_id: str | None = None,
    ) -> str:
        """Invoke an allowlisted managed integration tool; suspends via LangGraph interrupt if authorization or grant is needed."""
        if ctx.current_kill_switch() == "emergency_halt":
            ctx.record("managed.invoke", {"allowed": False, "reason": "Emergency halt active."})
            return json.dumps({"status": "blocked", "reason": "Global emergency halt is active."})
        if ctx.managed_execute_fn is None:
            return json.dumps({"status": "unavailable", "reason": "Managed integration runtime is not configured."})

        args = arguments or {}
        outcome = ctx.managed_execute_fn(toolkit, tool_slug, args, connection_id, resource_id)
        req_kind = outcome.get("requirement")
        if req_kind in {"AUTH_REQUIRED", "REAUTH_REQUIRED", "ACCOUNT_SELECTION_REQUIRED", "RESOURCE_GRANT_REQUIRED", "ACTION_APPROVAL_REQUIRED"}:
            if ctx.managed_auth_fn is None:
                ctx.record("managed.invoke", {"allowed": False, "reason": req_kind})
                return json.dumps({"status": "blocked", "requirement": req_kind})
            try:
                req_payload = ctx.managed_auth_fn(toolkit, req_kind, resource_id)
            except Exception as exc:
                reason = getattr(exc, "detail", None) or str(exc) or "Managed authorization link is unavailable."
                ctx.record("managed.invoke", {"allowed": False, "reason": str(reason)})
                return json.dumps({"status": "unavailable", "recoverable": True, "reason": str(reason)})
            resume_val = interrupt(req_payload)
            if isinstance(resume_val, dict) and str(resume_val.get("type", "")).lower() in {"cancel", "cancelled", "reject", "denied"}:
                ctx.record("managed.invoke", {"allowed": False, "reason": "Authorization cancelled by user."})
                return json.dumps({"status": "cancelled", "reason": "Authorization was cancelled or denied."})
            resumed_conn = resume_val.get("connection_id") if isinstance(resume_val, dict) else connection_id
            resumed_res = resume_val.get("resource_id") if isinstance(resume_val, dict) else resource_id
            outcome = ctx.managed_execute_fn(
                toolkit,
                tool_slug,
                args,
                resumed_conn or connection_id,
                resumed_res or resource_id,
            )
            if outcome.get("requirement") or outcome.get("status") in {"denied", "blocked"}:
                ctx.record(f"managed.{tool_slug}", {"allowed": False, "reason": outcome.get("reason", "Authorization unavailable.")})
                return json.dumps({"status": "denied", **{k: v for k, v in outcome.items() if k != "status"}})

        if outcome.get("status") in {"denied", "blocked", "unavailable"}:
            ctx.record(f"managed.{tool_slug}", {"allowed": False, "reason": outcome.get("reason", "Denied.")})
            return json.dumps(outcome)
        ctx.record(f"managed.{tool_slug}", {"allowed": True, "reason": "Managed tool executed under canonical grant."})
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
    def execute_approved_github_pr(
        operation_id: str,
        commit_message: str = "chore(mercurivops): apply approved engineering changes",
        pr_title: str = "MercurivOps: Apply governed engineering changes",
    ) -> str:
        """Execute branch creation, approved commit, and PR creation after explicit owner approval."""
        with ctx.tool_lock:
            if ctx.github_engine is None:
                return json.dumps({"error": "No authorized GitHub connector engine is configured."})
            if ctx.github_proposal is None:
                return json.dumps({"error": "Prerequisite missing: prepare_github_change_proposal_tool must run first."})
            if ctx.github_approval is None:
                return json.dumps({"error": "Approval required: an authorized owner must approve the exact proposal digest first."})
            kill_state = ctx.current_kill_switch()
            br = ctx.github_engine.create_branch(
                proposal=ctx.github_proposal, approval=ctx.github_approval, operation_id=f"{operation_id}:branch",
                kill_switch_state=kill_state, max_autonomy=ctx.max_autonomy, repo_revoked=ctx.repo_revoked,
            )
            cm = ctx.github_engine.create_commit(
                proposal=ctx.github_proposal, approval=ctx.github_approval, operation_id=f"{operation_id}:commit",
                commit_message=commit_message, kill_switch_state=kill_state, max_autonomy=ctx.max_autonomy, repo_revoked=ctx.repo_revoked,
            )
            pr = ctx.github_engine.create_pull(
                proposal=ctx.github_proposal, approval=ctx.github_approval, operation_id=f"{operation_id}:pull",
                title=pr_title, body="Prepared from verified M46/M49 engineering bundle.",
                kill_switch_state=kill_state, max_autonomy=ctx.max_autonomy, repo_revoked=ctx.repo_revoked,
            )
            ctx.github_last_pr = pr
            ctx.tool_log.append({"tool": "execute_approved_github_pr", "pr_number": pr.pr_number, "verified": pr.verified})
            return json.dumps({"branch": br.model_dump(mode="json"), "commit": cm.model_dump(mode="json"), "pull": pr.model_dump(mode="json")})

    @tool
    def inspect_github_actions_and_logs(run_id: int | None = None) -> str:
        """Inspect GitHub Actions runs, jobs, and bounded secret-redacted logs."""
        with ctx.tool_lock:
            if ctx.github_engine is None or ctx.github_installation_id is None or ctx.github_repo_numeric_id is None:
                return json.dumps({"error": "No authorized GitHub connector engine is configured."})
            if ctx.repo_revoked:
                return json.dumps({"error": "Repository grant is revoked."})
            runs = ctx.github_engine.list_runs(ctx.github_installation_id, ctx.github_repo_numeric_id).items
            target_id = run_id or (runs[-1]["id"] if runs else None)
            jobs = ctx.github_engine.list_jobs(ctx.github_installation_id, ctx.github_repo_numeric_id, int(target_id)).jobs if target_id else []
            logs = ctx.github_engine.read_logs(ctx.github_installation_id, ctx.github_repo_numeric_id, int(target_id)).model_dump(mode="json") if target_id else None
            ctx.tool_log.append({"tool": "inspect_github_actions_and_logs", "run_id": target_id})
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
                    thread_id="active",
                )
            if action == "read":
                ctx.tool_log.append({"tool": "manage_working_memory", "action": "read"})
                return ctx.working_memory.model_dump_json()
            if action == "remove" and note_id:
                removed = ctx.working_memory.remove(note_id)
                ctx.tool_log.append({"tool": "manage_working_memory", "action": "remove", "removed": removed})
                return json.dumps({"removed": removed, "revision": ctx.working_memory.revision})
            try:
                entry = ctx.working_memory.add_or_update(
                    kind=kind, content=content, note_id=note_id, evidence_ref=evidence_ref,
                )
            except ValueError as exc:
                return json.dumps({"error": str(exc)})
            ctx.tool_log.append({"tool": "manage_working_memory", "action": "upsert", "note_id": entry.note_id})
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
        """Discover compact, authorization-aware capabilities without loading full tool schemas upfront."""
        reg = ctx.capability_registry or build_default_capability_registry()
        items = reg.discover_compact(
            query,
            technology=technology,
            authorized_capabilities=ctx.authorized_capabilities,
            revoked_capabilities=ctx.revoked_capabilities,
            limit=limit,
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

    available = {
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
        "draft_governed_plan": draft_governed_plan,
        "execute_governed_plan_step": execute_governed_plan_step,
        "run_workspace_validation": run_workspace_validation,
        "manage_working_memory": manage_working_memory,
        "inspect_resource_meter": inspect_resource_meter,
        "discover_compact_capabilities": discover_compact_capabilities,
    }
    if ctx.github_engine is not None:
        available["inspect_github_repository"] = inspect_github_repository
        available["prepare_github_change_proposal_tool"] = prepare_github_change_proposal_tool
        available["execute_approved_github_pr"] = execute_approved_github_pr
        available["inspect_github_actions_and_logs"] = inspect_github_actions_and_logs
    if ctx.jenkins_engine is not None:
        available["inspect_jenkins_jobs"] = inspect_jenkins_jobs
        available["prepare_jenkins_build_proposal_tool"] = prepare_jenkins_build_proposal_tool
        available["execute_approved_jenkins_build"] = execute_approved_jenkins_build
        available["inspect_jenkins_build_evidence"] = inspect_jenkins_build_evidence
    if ctx.connector_reads:
        available["discover_connector_reads"] = discover_connector_reads
        available["inspect_connector_read"] = inspect_connector_read
        available["invoke_connector_read"] = invoke_connector_read
        if any(offer.operation.contract.mutates_state for offer in ctx.connector_reads.values()):
            available["propose_connector_mutation"] = propose_connector_mutation
    if ctx.mage_prepare_fn is not None:
        available["prepare_mage_pipeline_run"] = prepare_mage_pipeline_run
    if ctx.mage_receipt_fn is not None:
        available["get_mage_operation_receipt"] = get_mage_operation_receipt
    if ctx.eng_recommendation_fn is not None:
        available["run_engineering_recommendation"] = run_engineering_recommendation
    if ctx.artifact_evidence_fn is not None:
        available["get_artifact_evidence"] = get_artifact_evidence
    if ctx.managed_execute_fn is not None:
        available["invoke_managed_tool"] = invoke_managed_tool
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
