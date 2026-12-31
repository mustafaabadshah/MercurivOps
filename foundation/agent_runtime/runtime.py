from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command

try:
    from deepagents import create_deep_agent
    from deepagents.middleware.filesystem import FilesystemPermission

    DEEPAGENTS_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback when deepagents is absent
    create_deep_agent = None  # type: ignore[assignment]
    FilesystemPermission = None  # type: ignore[assignment]
    DEEPAGENTS_AVAILABLE = False

from foundation import models
from foundation.agent_runtime.adaptive_harness import (
    HarnessProfile,
    build_system_prompt_for_profile,
    select_harness_profile,
)
from foundation.agent_runtime.allowance import AllowanceExceeded
from foundation.agent_runtime.chat_contract import CHAT_EVENT_CONTRACT_VERSION
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver, TenantCheckpointError
from foundation.agent_runtime.context import native_summarization, trusted_skill_files
from foundation.agent_runtime.discovery import _PLAN_REQUEST, ProgressiveTools, invocation_scope
from foundation.agent_runtime.events import CancellationCallback, RunCancelled
from foundation.agent_runtime.model_adapter import LocalEvidenceChatModel, build_chat_model
from foundation.agent_runtime.persistence import coordinated_turn
from foundation.agent_runtime.reliability import (
    ProviderCooldownError,
    ProviderReliabilityController,
)
from foundation.agent_runtime.repository_intent import typed_plan_call, written_plan_call
from foundation.agent_runtime.specialists import (
    SPECIALIST_CONTRACTS,
    UNTRUSTED_DATA_RULE,
    build_specialist_subagents,
)
from foundation.agent_runtime.tool_adapter import (
    ToolRuntimeContext,
    build_governed_tools,
    drafting_blocked,
    repository_inventory,
)
from foundation.agent_runtime.turn_budget import ANSWER_SECONDS, CHANGE_SECONDS, TurnBudget, TurnBudgetExceeded
from foundation.agent_runtime.verification import verify_orchestrator_results_detailed
from foundation.github import CREDENTIAL, _is_illustrative_credential_match, is_safe_model_answer
from foundation.persistence import PersistenceUnavailable, persistence_mode
from foundation.v3.change_review import review_changes

logger = logging.getLogger(__name__)

def _credential_match_category(match_text: str) -> str:
    lower = match_text.lower()
    if lower.startswith("github_pat_"):
        return "github_pat"
    if lower.startswith(("ghp_", "gho_", "ghu_", "ghs_", "ghr_")):
        return "github_token_prefix"
    if lower.startswith("sk-"):
        return "sk_api_key"
    if lower.startswith("akia"):
        return "aws_access_key"
    if lower.startswith("-----begin "):
        return "private_key_block"
    if lower.startswith("bearer "):
        return "bearer_token"
    return "quoted_secret_assignment"

SUPERVISOR_CORE_RULES = (
    "Operating rules:\n"
    "1. Educational Q&A: answer directly using ONLY bracketed placeholders like [EXAMPLE_ACCESS_TOKEN], [EXAMPLE_CLIENT_SECRET], [EXAMPLE_AUTH_CODE]. Never answer MercurivOps platform/GitHub connection or capability questions from pretraining—use the [Runtime capability & integration preflight] context and/or discover_capabilities.\n"
    "2. Never suggest manual GitHub.com login, PAT (Personal Access Token), GITHUB_TOKEN, SSH, or `gh` CLI for MercurivOps' managed integration flow. On integration_connection, integration_status, or platform_status turns, do NOT delegate to repository_intelligence. Report the active broker from `active_broker` (Open Connector Cloud, or self-hosted per `self_hosted`). Distinguish provider configuration from active user account connection.\n"
    "3. Repo/codebase/deployment tasks: run discover_capabilities if unknown, delegate evidence gathering to repository_intelligence AT MOST ONCE per turn (do NOT re-delegate to it after it returns—use its result and call draft_governed_plan directly), verify real files/commit SHA BEFORE stating stack or workflow facts, then register plans via draft_governed_plan (never prose-only when execution is requested). Label outcome honestly: PLAN_CREATED | PLAN_VERIFIED | IMPLEMENTATION_COMPLETED | DEPLOYMENT_VERIFIED. Prefer simplest viable topology (managed container or single-host Docker Compose before K8s/Argo/Terraform unless justified), GITHUB_TOKEN + OIDC (no long-lived KUBECONFIG secrets), and Prometheus ratio `sum(rate(5xx))/clamp_min(sum(rate(all)),1e-9)`. For deployment requests separate Stage A - repository assessment, Stage B - deployment options comparison, Stage C - deployment design (including rollback), Stage D - cost estimation (state assumptions and uncertainty; never invent provider prices or claim live quotes), Stage E - dependency-ordered execution plan with verification and approval requirements. Planning is approval-gated only: never execute deployment, cloud apply, branch/commit/PR or production mutation. Never output ASCII/Unicode progress bars.\n"
    "4. Distinguish retrieve_repository_evidence states: disconnected (guide to connect), inaccessible (denied/revoked), missing_index, empty_matches. Never default to ZIP/clone.\n"
    "5. Failing GitHub Actions CI: delegate to cicd_engineer or run_ci_investigation_workflow; verify with verify_task_evidence.\n"
    "6. Never fabricate paths, SHAs, run IDs, test outputs, or cluster/connection states.\n"
    "7. State mutations require draft_governed_plan + human approval before execute_governed_plan_step. P7 approvals never authorize GitHub writes. When propose_plan_changes is offered, an approved plan is waiting: do this yourself, even if an earlier turn said it could not. Get each file's full text with retrieve_repository_evidence, putting its path in the query, then call propose_plan_changes with that plan's digest and the exact edits instead of only showing code or calling execute_governed_plan_step. It writes nothing to GitHub; only the user can approve the changes and open the pull request, so never say a branch or pull request exists.\n"
    "8. Obey emergency halt / kill-switch blocks immediately.\n"
    "9. Local directory paths pasted in chat (e.g. E:\\app or /home/dev/app) require an explicit workspace LocalDirectoryGrant before inspection; do NOT delegate to repository_intelligence and never claim to read it directly until the grant is attached.\n"
    "10. The user may not be technical. If a request is unclear or could mean two different things, ask one short question in simple English before planning or changing anything. A question about the project is different: answer its most likely meaning, which is this project's app, and say what you took it to mean.\n"
    "11. Write the answer for a person, not for a log. Answer the question itself in the first sentence. When the user asks "
    "how, why, what was used, what happened or for an explanation, give the full story: numbered steps in order, each naming "
    "the tool, what it does in plain words, and what really happened in this project (pull request number, version, result, "
    "link), then what they can do next. Take these facts from the authoritative records in this prompt, never from an older "
    "chat message that says something else. A small question gets a small answer. Explain a technical word the first time. "
    "End when the answer is complete. Offer something more only when it is the obvious next step, in one short sentence, "
    "and never offer what you cannot do yourself. "
    "Do not mention indexes, evidence, digests, receipts, grants, brokers or your own rules unless asked. If the records and "
    "files do not hold the answer, say so plainly and say what would tell.\n"
    "12. What MercurivOps really does today, for questions about it, its limits or its cost: it reads a GitHub project and "
    "explains it; prepares a change, tests it, and opens and merges the pull request after the user's approvals; runs the app in "
    "Docker, with Terraform or on a small Kubernetes; watches it, tells the user in chat and Slack when it stops, and goes "
    "back to the version before; makes a chatbot from one sentence; keeps data versions and trains with DVC; records models "
    "in MLflow; draws charts with Prometheus and Grafana; looks for secrets and known security holes. All of it runs on the "
    "user's own computer: an app is reachable only there, unless the user opens a temporary web link for chosen email addresses "
    "('Share with teammates'), and stops when the computer is off or restarted. These tools are "
    "free. Only the AI model can cost money, through the user's own provider key; MercurivOps cannot see that balance. "
    "No real cloud account has been used yet."
)

SUPERVISOR_SYSTEM_PROMPT = (
    "You are MercurivOps, an autonomous DevOps engineering platform.\n"
    + SUPERVISOR_CORE_RULES
    + "\n"
    + UNTRUSTED_DATA_RULE
)


@dataclass
class AgentTurnResult:
    answer: str
    thread_id: str
    runtime_engine: str
    interrupted: bool = False
    interrupt_payload: Any = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    delegations: list[str] = field(default_factory=list)
    drafted_plans: list[dict[str, Any]] = field(default_factory=list)
    status_events: list[str] = field(default_factory=list)
    usage_summary: dict[str, int] = field(default_factory=dict)
    rate_limited: bool = False
    run_id: str | None = None
    cancelled: bool = False
    verification_status: str = "VERIFIED_SUCCESS"
    verification_reasons: list[str] = field(default_factory=list)
    verification_checks: list[dict[str, Any]] = field(default_factory=list)
    unverified_claims: list[str] = field(default_factory=list)
    delegation_records: list[dict[str, Any]] = field(default_factory=list)
    workflow_results: list[dict[str, Any]] = field(default_factory=list)
    model_mode: str = "unknown"
    task_contract: dict[str, Any] | None = None
    contract_version: str = CHAT_EVENT_CONTRACT_VERSION


def verify_orchestrator_results(
    *,
    delegations: list[str],
    tool_calls: list[dict[str, Any]],
    answer: str,
    interrupted: bool,
    interrupt_payload: Any,
    state_messages: list[Any],
) -> tuple[str, list[str]]:
    """Deterministically verify delegated and tool-backed run outcomes without trusting model prose alone."""
    if interrupted:
        if isinstance(interrupt_payload, dict) and interrupt_payload.get("reason") == "reconciliation_required":
            return "REQUIRES_RECONCILIATION", ["Execution paused requiring manual reconciliation."]
        return "PARTIAL_COMPLETION", ["Execution paused awaiting human approval or authorization."]

    allowed_calls = [tc for tc in tool_calls if tc.get("allowed") is True]
    denied_calls = [tc for tc in tool_calls if tc.get("allowed") is False]
    failed_tool_messages = 0
    for msg in state_messages:
        if isinstance(msg, ToolMessage):
            raw_content = str(getattr(msg, "content", "") or "").lower()
            if '"status": "blocked"' in raw_content or '"status": "error"' in raw_content or '"status": "denied"' in raw_content:
                failed_tool_messages += 1

    if delegations:
        if (denied_calls or failed_tool_messages > 0) and not allowed_calls:
            return "VERIFIED_FAILURE", ["Delegated execution failed or was denied; model prose cannot mark task successful."]
        if denied_calls or failed_tool_messages > 0:
            return "PARTIAL_COMPLETION", ["Delegated run had both verified tool calls and denied/failed tool calls."]
        if not allowed_calls:
            return "INSUFFICIENT_EVIDENCE", ["Delegation occurred without any verified allowed tool execution record."]
        if not answer.strip():
            return "REJECTED_INVALID", ["Delegated run produced an empty final response."]
        return "VERIFIED_SUCCESS", ["Delegated execution backed by verified allowed tool evidence."]

    if (denied_calls or failed_tool_messages > 0) and not allowed_calls:
        return "VERIFIED_FAILURE", ["Tool execution failed or was denied."]
    if denied_calls or failed_tool_messages > 0:
        return "PARTIAL_COMPLETION", ["Run had both allowed and denied/failed tool calls."]
    return "VERIFIED_SUCCESS", []


def _persist_working_memory(ctx: ToolRuntimeContext) -> None:
    memory = getattr(ctx, "working_memory", None)
    save_fn = getattr(ctx, "working_memory_save_fn", None)
    if memory is not None and save_fn is not None:
        try:
            save_fn(memory)
        except Exception as hidden:
            logger.warning("chat.memory_not_saved error=%s", type(hidden).__name__)


def _stage_source_matches(ctx: ToolRuntimeContext, prior: Any) -> bool:
    """Saved evidence applies only to the exact same pinned source."""
    if not isinstance(prior, dict):
        return False
    return (
        prior.get("repository") == ctx.repository_name
        and prior.get("commit_sha") == ctx.commit_sha
        and prior.get("evidence_revision", ctx.evidence_revision) == ctx.evidence_revision
    )


_RESUME_REQUEST = re.compile(r"^\s*(?:please\s+)?(?:resume|continue)\b", re.IGNORECASE)


def _stage_task_matches(ctx: ToolRuntimeContext, prior: Any) -> bool:
    """Saved specialist answers apply only to a resume or repeat of the same objective."""
    if not _stage_source_matches(ctx, prior):
        return False
    question = " ".join(str(ctx.turn_question or "").split())
    if not question or _RESUME_REQUEST.match(question):
        return True
    return question.casefold() == str(prior.get("objective") or "").casefold()


def _prior_stage_handoffs(ctx: ToolRuntimeContext) -> dict[str, Any]:
    prior = getattr(ctx, "prior_stage_state", None)
    if not _stage_task_matches(ctx, prior):
        return {}
    handoffs = prior.get("completed_handoffs")
    return dict(handoffs) if isinstance(handoffs, dict) else {}


def _prior_stage_note(ctx: ToolRuntimeContext) -> str:
    prior = getattr(ctx, "prior_stage_state", None)
    if not _stage_task_matches(ctx, prior):
        return ""
    completed = [str(name) for name in (prior.get("completed_stages") or []) if name]
    incomplete = [str(name) for name in (prior.get("incomplete_stages") or []) if name]
    interrupted = prior.get("interrupted_stage")
    reason = prior.get("interrupted_reason")
    if not (completed or incomplete or interrupted):
        return ""
    lines = [
        "[Checkpointed stage state — resume context]",
        f"Completed stages (reuse their saved handoffs, do NOT re-run or re-delegate): {', '.join(completed) or 'none'}",
        f"Incomplete stages: {', '.join(incomplete) or 'none'}",
        f"Interrupted stage: {interrupted or 'none'}",
        f"Interrupted reason: {reason or 'none'}",
        "Resume only the interrupted/incomplete stage using saved evidence. "
        "Do not repeat completed specialist work or repeated evidence retrieval.",
    ]
    return "\n".join(lines)


def _evidence_paths(ctx: ToolRuntimeContext, limit: int = 20) -> list[str]:
    paths: list[str] = []
    for receipt in ctx.evidence_receipts:
        if not isinstance(receipt, dict):
            continue
        for key in ("path", "paths", "files_examined"):
            value = receipt.get(key)
            if isinstance(value, str) and value:
                candidates = [value]
            elif isinstance(value, list):
                candidates = [str(item) for item in value if item]
            else:
                continue
            for candidate in candidates:
                if candidate not in paths:
                    paths.append(candidate)
                    if len(paths) >= limit:
                        return paths
    return paths


def _build_stage_state(
    ctx: ToolRuntimeContext,
    budget: TurnBudget | None,
    *,
    interrupted: bool,
    reason: str | None,
    verification_status: str,
) -> dict[str, Any]:
    prior = getattr(ctx, "prior_stage_state", None)
    source_matches = _stage_task_matches(ctx, prior)
    question = " ".join(str(ctx.turn_question or "").split())
    continuing = source_matches and (not question or _RESUME_REQUEST.match(question))
    objective = str(prior.get("objective") or "") if continuing else question
    prior_handoffs = (
        dict(prior.get("completed_handoffs") or {})
        if source_matches and isinstance(prior.get("completed_handoffs"), dict)
        else {}
    )
    current_handoffs = dict(budget.completed_stage_handoffs) if budget is not None else {}
    completed_handoffs = {**prior_handoffs, **current_handoffs}
    stages = budget.snapshot_stages() if budget is not None else []
    completed_stages: list[str] = []
    for name in [
        *completed_handoffs.keys(),
        *[stage.get("name") for stage in stages if stage.get("status") == "completed"],
    ]:
        if name and name not in completed_stages:
            completed_stages.append(str(name))
    completed_stages.sort()
    prior_incomplete = (
        list(prior.get("incomplete_stages") or [])
        if source_matches and isinstance(prior.get("incomplete_stages"), list)
        else []
    )
    incomplete_stages: list[str] = []
    for name in [
        *prior_incomplete,
        *[stage.get("name") for stage in stages if stage.get("status") in {"failed", "running"}],
    ]:
        if name and name not in completed_stages and name not in incomplete_stages:
            incomplete_stages.append(str(name))
    interrupted_stage = budget.interrupted_stage_name if budget is not None else None
    if not interrupted_stage and source_matches:
        interrupted_stage = prior.get("interrupted_stage")
    if not interrupted_stage and incomplete_stages:
        interrupted_stage = incomplete_stages[0]
    repository_stack = ctx.repository_stack_snapshot
    if not isinstance(repository_stack, dict) and source_matches and isinstance(prior.get("repository_stack"), dict):
        repository_stack = prior.get("repository_stack")
    return {
        "version": 1,
        "repository": ctx.repository_name,
        "commit_sha": ctx.commit_sha,
        "evidence_revision": ctx.evidence_revision,
        "objective": objective[:2000],
        "interrupted": bool(interrupted),
        "interrupted_stage": interrupted_stage,
        "interrupted_reason": reason,
        "verification_status": verification_status,
        "completed_stages": completed_stages,
        "incomplete_stages": incomplete_stages,
        "completed_handoffs": completed_handoffs,
        "stages": stages,
        "repository_inventory": repository_inventory(ctx.documents, partial_index=ctx.partial_index),
        "repository_stack": repository_stack,
        "query_cache": dict(ctx.evidence_query_cache),
        "evidence_receipts": list(ctx.evidence_receipts)[-64:],
        "delegation_records": list(ctx.delegation_records)[-32:],
    }


def _format_resource_exhaustion_summary(
    ctx: ToolRuntimeContext,
    state: dict[str, Any],
    *,
    reason_label: str,
    reason_detail: str,
) -> str:
    completed = state.get("completed_stages") or []
    incomplete = state.get("incomplete_stages") or []
    interrupted_stage = state.get("interrupted_stage")
    paths = _evidence_paths(ctx)
    inventory = state.get("repository_inventory") if isinstance(state.get("repository_inventory"), dict) else {}
    coverage = inventory.get("coverage_status") or "unknown"
    indexed = inventory.get("indexed_files", len(ctx.documents))
    lines = [f"Run paused — resource limit reached ({reason_label})."]
    if reason_detail:
        lines.append(f"Reason: {reason_detail}")
    lines.append(f"Completed stages: {', '.join(completed) if completed else 'none'}")
    lines.append(f"Incomplete stages: {', '.join(incomplete) if incomplete else 'none'}")
    if interrupted_stage:
        lines.append(f"Interrupted stage: {interrupted_stage}")
    lines.append(f"Repository coverage: {coverage} ({indexed} indexed file(s)).")
    lines.append(f"Evidence collected: {len(paths)} file(s)" + (f" ({', '.join(paths[:6])})" if paths else ""))
    if not completed:
        lines.append("No deployment plan was produced because required repository/architecture evidence is incomplete.")
    lines.append("Remaining work: resume from the interrupted stage using saved evidence.")
    lines.append("Resume is safe: completed stages and retrieved evidence are checkpointed and will not be repeated.")
    lines.append("No deployment, write, branch, commit, or pull request was executed.")
    return "\n".join(lines)


def _budget_interrupt_payload(
    ctx: ToolRuntimeContext,
    budget: TurnBudget | None,
    *,
    stage_state: dict[str, Any],
    reason_key: str,
    reason_detail: str,
) -> tuple[dict[str, Any], str]:
    reason_label = (
        "whole-run allowance exhausted"
        if reason_key == "whole_run_allowance_exhausted"
        else "agent turn budget exhausted"
    )
    summary = _format_resource_exhaustion_summary(
        ctx, stage_state, reason_label=reason_label, reason_detail=reason_detail,
    )
    incomplete = list(stage_state.get("incomplete_stages") or [])
    inventory = stage_state.get("repository_inventory")
    payload = {
        "reason": reason_key,
        "kind": "budget_exhausted",
        "message": summary,
        "detail": reason_detail,
        "resumable": True,
        "resume_from": stage_state.get("interrupted_stage") or (incomplete[0] if incomplete else None),
        "completed_stages": list(stage_state.get("completed_stages") or []),
        "incomplete_stages": incomplete,
        "stages": list(stage_state.get("stages") or []),
        "remaining": budget.remaining_summary() if budget is not None else None,
        "evidence_available": {
            "receipt_count": len(stage_state.get("evidence_receipts") or []),
            "paths": _evidence_paths(ctx),
            "delegation_records": len(stage_state.get("delegation_records") or []),
            "repository_coverage": inventory.get("coverage_status") if isinstance(inventory, dict) else None,
        },
        "verification_status": "PARTIAL_COMPLETION",
    }
    return payload, summary


def _stage_verification_checks(stage_state: dict[str, Any], reason_detail: str) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for stage in stage_state.get("stages") or []:
        if not isinstance(stage, dict):
            continue
        status = stage.get("status")
        checks.append({
            "name": f"stage:{stage.get('name')}",
            "status": "pass" if status == "completed" else "gap",
            "detail": stage.get("failure_reason") or f"status={status}",
            "evidence_ref": None,
        })
    checks.append({
        "name": "execution_state",
        "status": "gap",
        "detail": reason_detail or "Turn budget exhausted.",
        "evidence_ref": None,
    })
    checks.append({
        "name": "independent_verification",
        "status": "gap",
        "detail": "Independent verification did not complete before the resource limit was reached.",
        "evidence_ref": None,
    })
    return checks


_STAGE_STATE_TERMINAL_VERIFICATION = {
    "PARTIAL_COMPLETION",
    "INSUFFICIENT_EVIDENCE",
    "VERIFIED_FAILURE",
    "REJECTED_INVALID",
}


def _should_retain_stage_state(result: AgentTurnResult, budget: TurnBudget | None) -> bool:
    if result.interrupted:
        return True
    if result.verification_status in _STAGE_STATE_TERMINAL_VERIFICATION:
        return True
    if budget is None:
        return False
    return any(stage.status != "completed" for stage in budget.stages)


def _empty_stage_state(ctx: ToolRuntimeContext) -> dict[str, Any]:
    return {
        "version": 1,
        "repository": ctx.repository_name,
        "commit_sha": ctx.commit_sha,
        "interrupted": False,
        "interrupted_stage": None,
        "interrupted_reason": None,
        "verification_status": "VERIFIED_SUCCESS",
        "completed_stages": [],
        "incomplete_stages": [],
        "completed_handoffs": {},
        "stages": [],
        "repository_inventory": repository_inventory(ctx.documents, partial_index=ctx.partial_index),
        "repository_stack": ctx.repository_stack_snapshot,
        "query_cache": {},
        "evidence_receipts": [],
        "delegation_records": [],
    }


class MercurivOpsAgentRuntime:
    """Cognitive orchestration runtime powered by Deep Agents + LangGraph checkpointing."""

    def __init__(
        self,
        *,
        checkpoint_db_path: str | Path | None = None,
        checkpointer: SqliteCheckpointSaver | None = None,
        reliability: ProviderReliabilityController | None = None,
        execution_store=None,
    ) -> None:
        if persistence_mode() == "production" and execution_store is None:
            raise PersistenceUnavailable("Production agent execution requires durable storage.")
        self.execution_store = execution_store
        self._checkpointer = None if execution_store else checkpointer or SqliteCheckpointSaver(checkpoint_db_path)
        self.reliability = reliability or ProviderReliabilityController()

    @property
    def checkpointer(self):
        return self.execution_store.checkpointer if self.execution_store else self._checkpointer

    def _safe_load_stage_state(self, thread_id: str, workspace_id: str) -> dict[str, Any] | None:
        loader = getattr(self.checkpointer, "load_stage_state", None)
        if loader is None:
            return None
        try:
            return loader(thread_id, workspace_id)
        except TenantCheckpointError:
            raise
        except Exception as hidden:
            logger.warning("chat.stage_unreadable error=%s", type(hidden).__name__)
            return None

    def _safe_save_stage_state(self, thread_id: str, workspace_id: str, payload: dict[str, Any]) -> None:
        saver = getattr(self.checkpointer, "save_stage_state", None)
        if saver is None:
            return
        try:
            saver(thread_id, workspace_id, payload)
        except TenantCheckpointError:
            raise
        except Exception as hidden:
            logger.warning("chat.stage_not_saved error=%s", type(hidden).__name__)

    def _hydrate_prior_stage_state(self, thread_id: str, ctx: ToolRuntimeContext) -> None:
        prior = self._safe_load_stage_state(thread_id, ctx.workspace_id)
        if not prior:
            return
        ctx.prior_stage_state = prior
        if not _stage_source_matches(ctx, prior):
            return
        if not ctx.evidence_query_cache and isinstance(prior.get("query_cache"), dict):
            ctx.evidence_query_cache.update(prior["query_cache"])
        if ctx.repository_stack_snapshot is None and isinstance(prior.get("repository_stack"), dict):
            ctx.repository_stack_snapshot = prior["repository_stack"]

    def _record_stage_state_after_result(
        self,
        *,
        thread_id: str,
        ctx: ToolRuntimeContext,
        budget: TurnBudget | None,
        result: AgentTurnResult,
    ) -> dict[str, Any]:
        reason = result.verification_reasons[0] if result.verification_reasons else None
        summary_state = _build_stage_state(
            ctx, budget, interrupted=result.interrupted, reason=reason,
            verification_status=result.verification_status,
        )
        stage_state = (
            summary_state
            if _should_retain_stage_state(result, budget)
            else _empty_stage_state(ctx)
        )
        self._safe_save_stage_state(thread_id, ctx.workspace_id, stage_state)
        usage = {
            **dict((ctx.turn_budget.reported_usage if ctx.turn_budget is not None else {}) or {}),
            "stages": list(summary_state.get("stages") or []),
            "completed_stages": list(summary_state.get("completed_stages") or []),
            "incomplete_stages": list(summary_state.get("incomplete_stages") or []),
        }
        result.usage_summary = {**(result.usage_summary or {}), **usage}
        return stage_state

    def _budget_exhausted_result(
        self,
        *,
        thread_id: str,
        ctx: ToolRuntimeContext,
        budget: TurnBudget | None,
        exc: BaseException,
        status_events: list[str],
    ) -> AgentTurnResult:
        reason_key = (
            "whole_run_allowance_exhausted" if isinstance(exc, AllowanceExceeded) else "turn_budget_exhausted"
        )
        reason_detail = str(exc)
        stage_state = _build_stage_state(
            ctx, budget, interrupted=True, reason=reason_detail, verification_status="PARTIAL_COMPLETION",
        )
        self._safe_save_stage_state(thread_id, ctx.workspace_id, stage_state)
        interrupt_payload, summary = _budget_interrupt_payload(
            ctx, budget, stage_state=stage_state, reason_key=reason_key, reason_detail=reason_detail,
        )
        usage = {
            **dict((budget.reported_usage if budget is not None else {}) or {}),
            "stages": list(stage_state.get("stages") or []),
            "completed_stages": list(stage_state.get("completed_stages") or []),
            "incomplete_stages": list(stage_state.get("incomplete_stages") or []),
        }
        stage_name = stage_state.get("interrupted_stage") or "unknown"
        completed = stage_state.get("completed_stages") or []
        incomplete = stage_state.get("incomplete_stages") or []
        return AgentTurnResult(
            answer=summary,
            thread_id=thread_id,
            runtime_engine="deepagents",
            run_id=ctx.run_control.run_id if ctx.run_control else None,
            interrupted=True,
            interrupt_payload=interrupt_payload,
            tool_calls=list(ctx.tool_log),
            status_events=[*status_events, "Turn budget exhausted", f"Interrupted stage: {stage_name}"],
            usage_summary=usage,
            verification_status="PARTIAL_COMPLETION",
            verification_reasons=[
                f"Turn paused before verification completed: {reason_detail or reason_key}.",
                f"Completed stages: {', '.join(completed) or 'none'}; "
                f"incomplete stages: {', '.join(incomplete) or 'none'}.",
            ],
            verification_checks=_stage_verification_checks(stage_state, reason_detail),
            unverified_claims=[],
            delegation_records=list(ctx.delegation_records),
            workflow_results=list(ctx.workflow_results),
            model_mode=ctx.model_mode,
            task_contract=ctx.task_contract,
        )

    def _compile_agent(
        self,
        ctx: ToolRuntimeContext,
        *,
        chat_model: BaseChatModel | None = None,
        provider: str = "local",
        model: str | None = None,
        api_key: str | None = None,
        budget: TurnBudget | None = None,
        harness_profile: HarnessProfile | None = None,
        thread_id: str = "thread-direct",
        turn_preflight_note: str | None = None,
        fallback_provider: str | None = None,
        fallback_model: str | None = None,
        fallback_api_key: str | None = None,
        adapter=None,
        fallback_adapter=None,
        fallback_resolution: dict[str, Any] | None = None,
        fallback_authority_fn=None,
    ):
        if not DEEPAGENTS_AVAILABLE or create_deep_agent is None:
            raise RuntimeError("deepagents SDK is not installed in the active Python environment.")

        llm = chat_model or build_chat_model(provider=provider, model=model, api_key=api_key,
                                             **({"adapter": adapter} if adapter else {}))
        fallback_llm = None
        fallback_identity = None
        if fallback_provider and chat_model is None:
            fallback_llm = build_chat_model(
                provider=fallback_provider, model=fallback_model, api_key=fallback_api_key,
                **({"adapter": fallback_adapter} if fallback_adapter else {}),
            )
            if isinstance(fallback_resolution, dict):
                fallback_identity = {
                    **fallback_resolution,
                    "requested_provider": provider,
                    "requested_model": model,
                }
            else:
                fallback_identity = {
                    "requested_provider": provider,
                    "requested_model": model,
                    "effective_provider": fallback_provider,
                    "effective_model": fallback_model,
                }
        ctx.model_mode = "local_evidence" if (isinstance(llm, LocalEvidenceChatModel) or provider == "local") else "live_model"
        if not isinstance(llm, LocalEvidenceChatModel):
            ctx.review_changes_fn = lambda plan, files: review_changes(
                llm, request=ctx.turn_question or "", plan=plan, files=files, project=ctx.documents or ())
        if ctx.run_control and ctx.authority_fn:
            ctx.run_control.authority_check = ctx.authority_fn
        if ctx.run_control and budget:
            ctx.run_control.deadline_check = budget.check_deadline
        if budget:
            budget.identity.setdefault("requested_provider", provider)
            budget.identity.setdefault("requested_model", model)
            budget.identity = {**budget.identity, "effective_provider": provider,
                "effective_model": getattr(llm, "model_name", None) or getattr(llm, "model", None) or llm._llm_type}
        ctx.turn_budget = budget
        if budget is not None:
            budget.fallback_llm = fallback_llm
            budget.fallback_provider = fallback_provider or provider
            budget.fallback_identity = fallback_identity or budget.identity
            budget.fallback_authority_fn = fallback_authority_fn
            budget.fallback_used_callback = lambda: setattr(ctx, "fallback_used", True)
            if fallback_identity is not None:
                ctx.fallback_resolution = fallback_identity
        governed = build_governed_tools(ctx)
        disclosure = ProgressiveTools(ctx, governed, broad=harness_profile == "BASELINE_LEGACY")
        governed[disclosure.tool.name] = disclosure.tool
        ctx.schema_measurements = disclosure.measurements
        parent_run_id = ctx.run_control.run_id if ctx.run_control else thread_id
        if harness_profile is not None:
            cfg = select_harness_profile(requested_profile=harness_profile)
            extra = SUPERVISOR_CORE_RULES
            if turn_preflight_note:
                extra = f"{extra}\n\n{turn_preflight_note.strip()}"
            prompt = build_system_prompt_for_profile(
                cfg.profile,
                extra_context=extra,
            )
            subagents = (
                build_specialist_subagents(governed, ctx=ctx, parent_run_id=parent_run_id, thread_id=thread_id)
                if cfg.enable_specialists
                else []
            )
        else:
            prompt = (
                f"{SUPERVISOR_SYSTEM_PROMPT}\n\n{turn_preflight_note.strip()}"
                if turn_preflight_note
                else SUPERVISOR_SYSTEM_PROMPT
            )
            subagents = build_specialist_subagents(governed, ctx=ctx, parent_run_id=parent_run_id, thread_id=thread_id)
        from foundation.agent_runtime.document_handoff import DOCUMENT_HANDOFF_INSTRUCTION
        prompt = f"{prompt}\n\n{DOCUMENT_HANDOFF_INSTRUCTION}"
        prior_note = _prior_stage_note(ctx)
        if prior_note:
            prompt = f"{prompt}\n\n{prior_note}"
        from deepagents.backends import StateBackend
        backend = StateBackend()
        summary = native_summarization(llm, backend, budget, disclosure) if budget else None
        shared_middleware = ([summary] if summary else []) + ([budget] if budget else []) + [disclosure]
        for specialist in subagents:
            specialist["middleware"] = [*specialist.get("middleware", []), *shared_middleware]
        permissions = (
            [FilesystemPermission(operations=["read"], paths=["/skills/*/SKILL.md"], mode="allow"),
             FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")]
            if FilesystemPermission is not None
            else None
        )
        if harness_profile in {"STRUCTURED", "ADAPTIVE", "WORKFLOW"} and subagents:
            orchestrator_allow = {
                "discover_capabilities",
                "draft_governed_plan",
                "generate_and_validate_flagship3",
                "verify_task_evidence",
                "execute_governed_plan_step",
                # Read-only and decision-only; the supervisor prompt allows using both directly.
                "retrieve_repository_evidence",
                "run_ci_investigation_workflow",
                disclosure.tool.name,
            }
            # Deeper repository and CI analysis is delegated to the specialist that owns it. A tool no
            # specialist owns (connector, MCP, pipeline, cloud, project intelligence) must stay
            # here or nothing in the turn could call it.
            delegated_only = {
                name for contract in SPECIALIST_CONTRACTS.values() for name in contract["permitted_tools"]
            } - orchestrator_allow
            supervisor_tools = [t for name, t in governed.items() if name not in delegated_only]
        else:
            supervisor_tools = list(governed.values())
        return create_deep_agent(
            model=llm,
            tools=supervisor_tools,
            system_prompt=prompt,
            middleware=shared_middleware,
            subagents=subagents,
            backend=backend,
            skills=["/skills/"],
            permissions=permissions,
            interrupt_on={"execute_governed_plan_step": True} if "execute_governed_plan_step" in governed else {},
            checkpointer=self.checkpointer,
            name="mercurivops_supervisor",
        )

    def _extract_result(
        self,
        state: dict[str, Any],
        *,
        thread_id: str,
        ctx: ToolRuntimeContext,
        status_events: list[str],
    ) -> AgentTurnResult:
        messages = state.get("messages", []) if isinstance(state, dict) else []
        delegations: list[str] = []
        answer = ""
        for msg in messages:
            if isinstance(msg, HumanMessage):
                answer = ""  # an empty reply must not repeat what was said in an earlier turn
            elif isinstance(msg, AIMessage):
                for tc in getattr(msg, "tool_calls", []) or []:
                    if tc.get("name") == "task":
                        target = (tc.get("args") or {}).get("subagent_type")
                        if target and target not in delegations:
                            delegations.append(str(target))
                if msg.content:
                    if isinstance(msg.content, str):
                        answer = msg.content
                    elif isinstance(msg.content, list):
                        public = "".join(block if isinstance(block, str) else block.get("text", "")
                            if isinstance(block, dict) and block.get("type") == "text" else "" for block in msg.content)
                        if public:
                            answer = public
            elif isinstance(msg, ToolMessage) and not answer:
                # Fallback only if model ended on tool output
                answer = ""

        interrupts = state.get("__interrupt__", []) if isinstance(state, dict) else []
        if not is_safe_model_answer(answer):
            import logging as _logging

            cats = sorted({
                _credential_match_category(m.group(0))
                for m in CREDENTIAL.finditer(answer)
                if not _is_illustrative_credential_match(m.group(0))
            })
            _logging.getLogger(__name__).warning(
                "m41.output_withheld categories=%s", ",".join(cats) or "unknown"
            )
            answer = "Sensitive model output was withheld."
        interrupted = bool(interrupts)
        # A plan request whose model typed the tool call as text: draft it through the same governed tool.
        if not interrupted and not ctx.drafted_plans and _PLAN_REQUEST.search(ctx.turn_question or ""):
            typed = typed_plan_call(answer)
            plan_tool = build_governed_tools(ctx).get("draft_governed_plan") if typed else None
            if plan_tool is not None:
                plan_tool.invoke(typed[0])
                if ctx.drafted_plans:
                    answer = typed[1]
        # The model wrote the plan out but never saved it, which leaves the user with nothing to approve.
        if (not interrupted and not ctx.drafted_plans and not ctx.changes_saved and not drafting_blocked(ctx)
                and _PLAN_REQUEST.search(ctx.turn_question or "")):
            written = written_plan_call(answer, ctx.turn_question or "")
            plan_tool = build_governed_tools(ctx).get("draft_governed_plan") if written else None
            if plan_tool is not None:
                plan_tool.invoke(written)
                if ctx.drafted_plans:
                    answer += "\n\n_Saved as a draft plan below. Nothing runs until you approve it._"
        # The card shows the exact edits; models repeat whole files however they are asked not to.
        if ctx.changes_saved and not interrupted:
            answer = ("The changes are saved for you to review in the card below. "
                      "Nothing has been written to GitHub.")
        if not answer and not interrupted:
            answer = ("The AI model stopped before it wrote an answer. " + (
                "The plan is saved below." if ctx.drafted_plans else "Nothing was changed. Please send it again."))
        interrupt_payload = None
        if interrupted:
            first = interrupts[0]
            interrupt_payload = getattr(first, "value", first)
            if isinstance(interrupt_payload, dict) and interrupt_payload.get("requirement"):
                msg_text = str(interrupt_payload.get("message") or "Authorization required to continue.")
                status_events.append(msg_text)
                if not answer:
                    answer = msg_text
            else:
                status_events.append("Awaiting human approval for governed mutation")
                if not answer:
                    answer = "Execution paused for human approval of the governed plan step."

        usage_summary: dict[str, Any] = {}
        if ctx.turn_budget is not None:
            usage_summary.update(ctx.turn_budget.reported_usage)
            if ctx.turn_budget.reported_usage.get("uncertain_calls", 0) > 0:
                usage_summary["usage_known"] = False
            try:
                usage_summary["stages"] = ctx.turn_budget.snapshot_stages()
            except Exception:
                pass
        if ctx.schema_measurements is not None:
            usage_summary["schema_measurements"] = list(ctx.schema_measurements)

        for record in ctx.delegation_records:
            specialist = record.get("specialist") if isinstance(record, dict) else None
            if specialist and specialist not in delegations:
                delegations.append(str(specialist))

        emit_verification = bool(
            ctx.task_contract or ctx.workflow_results or ctx.delegation_records or delegations
        )
        if emit_verification and ctx.run_control:
            ctx.run_control.emit(
                "verification_started",
                {
                    "task_contract": ctx.task_contract,
                    "workflow_results_count": len(ctx.workflow_results),
                    "delegations": delegations,
                },
            )
        detailed = verify_orchestrator_results_detailed(
            delegations=delegations,
            tool_calls=list(ctx.tool_log),
            answer=answer,
            interrupted=interrupted,
            interrupt_payload=interrupt_payload,
            state_messages=messages,
            task_contract=ctx.task_contract,
            workflow_results=ctx.workflow_results,
            evidence_receipts=ctx.evidence_receipts,
            delegation_records=ctx.delegation_records,
        )
        verification_status = detailed.get("legacy_status", "VERIFIED_FAILURE")
        verification_reasons = list(detailed.get("reasons") or [])
        verification_checks = list(detailed.get("checks") or [])
        unverified_claims = list(detailed.get("unverified_claims") or [])
        if not emit_verification and not interrupted:
            # Plain conversational answers carry no evidence contract; never label them VERIFIED_SUCCESS.
            verification_status = "NOT_APPLICABLE"
            verification_checks = []
            verification_reasons = []
        if emit_verification and ctx.run_control:
            ctx.run_control.emit(
                "verification_completed",
                {
                    "status": detailed.get("status"),
                    "legacy_status": verification_status,
                    "checks": verification_checks,
                    "reasons": verification_reasons,
                    "unverified_claims": unverified_claims,
                },
            )
        if ctx.audit_fn is not None:
            ctx.audit_fn(
                "orchestrator.result.verified",
                {
                    "thread_id": thread_id,
                    "verification_status": verification_status,
                    "verification_reasons": verification_reasons,
                    "verification_checks": verification_checks,
                    "unverified_claims": unverified_claims,
                    "delegations": delegations,
                },
            )

        return AgentTurnResult(
            answer=answer,
            thread_id=thread_id,
            runtime_engine="deepagents",
            interrupted=interrupted,
            interrupt_payload=interrupt_payload,
            tool_calls=list(ctx.tool_log),
            delegations=delegations,
            drafted_plans=list(ctx.drafted_plans),
            status_events=status_events,
            usage_summary=usage_summary,
            verification_status=verification_status,
            verification_reasons=verification_reasons,
            verification_checks=verification_checks,
            unverified_claims=unverified_claims,
            delegation_records=list(ctx.delegation_records),
            workflow_results=list(ctx.workflow_results),
            model_mode=ctx.model_mode,
            task_contract=ctx.task_contract,
            contract_version=CHAT_EVENT_CONTRACT_VERSION,
        )

    def _invoke_graph(self, graph, payload, config, ctx, *, resume=False):
        with invocation_scope():
            control = ctx.run_control
            if control is None:
                return graph.invoke(payload, config=config)
            control.check()
            control.emit("run_resumed" if resume else "run_started", {})
            config = {**config, "callbacks": [*(config.get("callbacks") or []), CancellationCallback(control)]}
            state = {}
            for mode, value in graph.stream(payload, config=config, stream_mode=["values", "messages"]):
                control.check()
                if mode == "values":
                    state = value
                elif mode == "messages":
                    chunk, metadata = value
                    # Only public text from the root model, never private reasoning,
                    # tool output, nested specialist messages or provider metadata.
                    namespace = str(metadata.get("langgraph_checkpoint_ns", ""))
                    if isinstance(chunk, AIMessageChunk) and "|" not in namespace:
                        content = chunk.content
                        if isinstance(content, str):
                            control.delta(content)
                        elif isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    control.delta(block.get("text", ""))
            control.flush_text()
            return state

    @coordinated_turn
    def run_turn(
        self,
        *,
        question: str,
        thread_id: str,
        ctx: ToolRuntimeContext,
        chat_model: BaseChatModel | None = None,
        provider: str = "local",
        model: str | None = None,
        api_key: str | None = None,
        history: list[dict[str, str]] | None = None,
        task_type: str = "auto",
        harness_profile: HarnessProfile | None = None,
        turn_preflight_note: str | None = None,
        fallback_provider: str | None = None,
        fallback_model: str | None = None,
        fallback_api_key: str | None = None,
        adapter=None,
        fallback_adapter=None,
        fallback_resolution: dict[str, Any] | None = None,
        fallback_authority_fn=None,
    ) -> AgentTurnResult:
        status_events = ["Agent invocation started; detailed activity is available after completion"]
        if ctx.current_kill_switch() == "emergency_halt":
            _persist_working_memory(ctx)
            return AgentTurnResult(
                answer="Blocked: Global emergency halt is active; all agent actions are suspended.",
                thread_id=thread_id,
                runtime_engine="deepagents",
                run_id=ctx.run_control.run_id if ctx.run_control else None,
                status_events=["Emergency halt active"],
                verification_status="VERIFIED_FAILURE",
                verification_reasons=["Emergency halt active"],
                verification_checks=[{"name": "kill_switch", "status": "fail", "detail": "Emergency halt active", "evidence_ref": None}],
                model_mode=ctx.model_mode,
                task_contract=ctx.task_contract,
            )

        self.checkpointer.bind_thread_owner(thread_id, ctx.workspace_id)
        if ctx.consume_plan_fn is None:
            ctx.consume_plan_fn = lambda d: self.checkpointer.try_consume_plan_digest(ctx.workspace_id, d, thread_id)
        try:
            existing_tuple = self.checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
        except TenantCheckpointError:
            existing_tuple = None
        if existing_tuple is not None and getattr(existing_tuple, "checkpoint", None) is not None:
            # Existing graph state already contains the prior conversation; replaying
            # history messages would duplicate them in the messages reducer.
            history = None

        ctx.turn_question = question
        self._hydrate_prior_stage_state(thread_id, ctx)
        budget = TurnBudget(
            provider,
            self.reliability,
            duration=CHANGE_SECONDS if ctx.plan_awaiting_changes else ANSWER_SECONDS,
            durable=ctx.allowance,
            identity=ctx.model_identity,
            control=ctx.run_control,
            authority_fn=ctx.authority_fn,
            completed_stage_handoffs=_prior_stage_handoffs(ctx),
        )
        graph = self._compile_agent(
            ctx,
            chat_model=chat_model,
            provider=provider,
            model=model,
            api_key=api_key,
            budget=budget,
            harness_profile=harness_profile,
            thread_id=thread_id,
            turn_preflight_note=turn_preflight_note,
            fallback_provider=fallback_provider,
            fallback_model=fallback_model,
            fallback_api_key=fallback_api_key,
            adapter=adapter,
            fallback_adapter=fallback_adapter,
            fallback_resolution=fallback_resolution,
            fallback_authority_fn=fallback_authority_fn,
        )
        prior_messages = []
        for item in (history or [])[-6:]:
            role = item.get("role", "user")
            content = item.get("content", "")
            if not content:
                continue
            if role == "assistant":
                prior_messages.append(AIMessage(content=content))
            else:
                prior_messages.append(HumanMessage(content=content))
        prior_messages.append(HumanMessage(content=question))

        config = {"configurable": {"thread_id": thread_id}}
        try:
            state = self._invoke_graph(graph, {"messages": prior_messages, "files": trusted_skill_files()}, config, ctx)
        except Exception as exc:
            if isinstance(exc, RunCancelled):
                if ctx.run_control and not self.execution_store:
                    ctx.run_control.emit("run_cancelled", {})
                _persist_working_memory(ctx)
                return AgentTurnResult(
                    answer=str(exc), thread_id=thread_id, runtime_engine="deepagents",
                    run_id=ctx.run_control.run_id if ctx.run_control else None, cancelled=True,
                    verification_status="PARTIAL_COMPLETION",
                    verification_reasons=["Run cancelled."],
                    verification_checks=[{"name": "execution_state", "status": "gap", "detail": "Run cancelled.", "evidence_ref": None}],
                    model_mode=ctx.model_mode, task_contract=ctx.task_contract,
                )
            if isinstance(exc, (TurnBudgetExceeded, AllowanceExceeded)):
                _persist_working_memory(ctx)
                return self._budget_exhausted_result(
                    thread_id=thread_id, ctx=ctx, budget=budget, exc=exc, status_events=status_events,
                )
            if isinstance(exc, ProviderCooldownError) or self.reliability._is_rate_limit_or_transient(exc):
                from foundation.agent_runtime.reliability import classify_provider_error

                _persist_working_memory(ctx)
                err_class = classify_provider_error(exc) if not isinstance(exc, ProviderCooldownError) else "TRANSIENT_RATE_LIMIT"
                is_timeout = err_class == "NETWORK_FAILURE"
                if is_timeout:
                    used = adapter or models.available_providers().get(provider)
                    address = models.unreachable_local_address(used.endpoint if used else "")
                    return AgentTurnResult(
                        answer=(
                            f"Paused: nothing is answering at {address}, where the `{provider}` model app should be. "
                            "Open the model app, then send your message again."
                        ) if address else (
                            f"Paused: Provider `{provider}` timed out or encountered a network error ({type(exc).__name__}). "
                            "This is a timeout, not a rate/quota limit. Retry or switch models."
                        ),
                        thread_id=thread_id,
                        runtime_engine="deepagents",
                        run_id=ctx.run_control.run_id if ctx.run_control else None,
                        interrupted=True,
                        interrupt_payload={"reason": "provider_timeout", "provider": provider, "error_type": type(exc).__name__},
                        tool_calls=list(ctx.tool_log),
                        status_events=[*status_events, "Provider timeout paused"],
                        usage_summary=dict(budget.reported_usage),
                        rate_limited=False,
                        verification_status="PARTIAL_COMPLETION",
                        verification_reasons=[f"Provider timeout or network failure ({type(exc).__name__}) paused execution."],
                        verification_checks=[{"name": "execution_state", "status": "gap", "detail": f"Provider timeout ({type(exc).__name__}).", "evidence_ref": None}],
                        model_mode=ctx.model_mode, task_contract=ctx.task_contract,
                    )
                return AgentTurnResult(
                    answer=(
                        f"Paused: Provider `{provider}` rate/quota limit reached ({type(exc).__name__}). "
                        "Retry when the provider is available."
                    ),
                    thread_id=thread_id,
                    runtime_engine="deepagents",
                    run_id=ctx.run_control.run_id if ctx.run_control else None,
                    interrupted=True,
                    interrupt_payload={"reason": "provider_rate_limit", "provider": provider},
                    tool_calls=list(ctx.tool_log),
                    status_events=[*status_events, "Provider quota paused"],
                    usage_summary=dict(budget.reported_usage),
                    rate_limited=True,
                    verification_status="PARTIAL_COMPLETION",
                    verification_reasons=["Provider rate/quota limit paused execution."],
                    verification_checks=[{"name": "execution_state", "status": "gap", "detail": "Provider rate/quota limit.", "evidence_ref": None}],
                    model_mode=ctx.model_mode, task_contract=ctx.task_contract,
                )
            if ctx.run_control:
                ctx.run_control.emit("run_failed", {"error_type": type(exc).__name__})
            _persist_working_memory(ctx)
            raise
        status_events.append("Agent invocation finished; inspect recorded tool outcomes")
        result = self._extract_result(state, thread_id=thread_id, ctx=ctx, status_events=status_events)
        result.run_id = ctx.run_control.run_id if ctx.run_control else result.run_id
        _persist_working_memory(ctx)
        self._record_stage_state_after_result(thread_id=thread_id, ctx=ctx, budget=budget, result=result)
        if ctx.run_control and not self.execution_store:
            reason = result.interrupt_payload.get("reason") if isinstance(result.interrupt_payload, dict) else None
            kind = (
                "run_cancelled" if result.cancelled
                else "run_interrupted" if result.interrupted and reason
                else "approval_required" if result.interrupted
                else "run_completed"
            )
            payload = {"verification_status": result.verification_status}
            if reason:
                payload["reason"] = reason
            if isinstance(result.interrupt_payload, dict):
                if result.interrupt_payload.get("kind"):
                    payload["kind"] = result.interrupt_payload.get("kind")
                if result.interrupt_payload.get("resumable"):
                    payload["resumable"] = True
                for key in ("completed_stages", "incomplete_stages"):
                    if isinstance(result.interrupt_payload.get(key), list):
                        payload[key] = result.interrupt_payload[key]
            ctx.run_control.emit(kind, payload)
        return result

    @coordinated_turn
    def resume_turn(
        self,
        *,
        thread_id: str,
        ctx: ToolRuntimeContext,
        decision: str = "approve",
        resume_value: Any = None,
        chat_model: BaseChatModel | None = None,
        provider: str = "local",
        model: str | None = None,
        api_key: str | None = None,
        harness_profile: HarnessProfile | None = None,
        fallback_provider: str | None = None,
        fallback_model: str | None = None,
        fallback_api_key: str | None = None,
        adapter=None,
        fallback_adapter=None,
        fallback_resolution: dict[str, Any] | None = None,
        fallback_authority_fn=None,
    ) -> AgentTurnResult:
        status_events = ["Resuming approved plan"]
        if ctx.current_kill_switch() == "emergency_halt":
            _persist_working_memory(ctx)
            return AgentTurnResult(
                answer="Blocked: Global emergency halt is active; resume denied.",
                thread_id=thread_id,
                runtime_engine="deepagents",
                run_id=ctx.run_control.run_id if ctx.run_control else None,
                status_events=["Emergency halt active"],
                verification_status="VERIFIED_FAILURE",
                verification_reasons=["Emergency halt active"],
                verification_checks=[{"name": "kill_switch", "status": "fail", "detail": "Emergency halt active", "evidence_ref": None}],
                model_mode=ctx.model_mode, task_contract=ctx.task_contract,
            )

        self.checkpointer.assert_thread_owner(thread_id, ctx.workspace_id)
        if ctx.consume_plan_fn is None:
            ctx.consume_plan_fn = lambda d: self.checkpointer.try_consume_plan_digest(ctx.workspace_id, d, thread_id)

        self._hydrate_prior_stage_state(thread_id, ctx)
        budget = TurnBudget(
            provider,
            self.reliability,
            duration=CHANGE_SECONDS if ctx.plan_awaiting_changes else ANSWER_SECONDS,
            durable=ctx.allowance,
            identity=ctx.model_identity,
            control=ctx.run_control,
            authority_fn=ctx.authority_fn,
            completed_stage_handoffs=_prior_stage_handoffs(ctx),
        )
        graph = self._compile_agent(
            ctx,
            chat_model=chat_model,
            provider=provider,
            model=model,
            api_key=api_key,
            budget=budget,
            harness_profile=harness_profile,
            thread_id=thread_id,
            fallback_provider=fallback_provider,
            fallback_model=fallback_model,
            fallback_api_key=fallback_api_key,
            adapter=adapter,
            fallback_adapter=fallback_adapter,
            fallback_resolution=fallback_resolution,
            fallback_authority_fn=fallback_authority_fn,
        )
        config = {"configurable": {"thread_id": thread_id}}
        resume_payload = resume_value if resume_value is not None else {"decisions": [{"type": decision}]}
        try:
            state = self._invoke_graph(graph, Command(resume=resume_payload, update={"files": trusted_skill_files()}), config, ctx, resume=True)
        except RunCancelled as exc:
            if ctx.run_control and not self.execution_store:
                ctx.run_control.emit("run_cancelled", {})
            _persist_working_memory(ctx)
            return AgentTurnResult(
                answer=str(exc), thread_id=thread_id, runtime_engine="deepagents",
                run_id=ctx.run_control.run_id if ctx.run_control else None, cancelled=True,
                verification_status="PARTIAL_COMPLETION",
                verification_reasons=["Run cancelled."],
                verification_checks=[{"name": "execution_state", "status": "gap", "detail": "Run cancelled.", "evidence_ref": None}],
                model_mode=ctx.model_mode, task_contract=ctx.task_contract,
            )
        except (AllowanceExceeded, TurnBudgetExceeded) as exc:
            _persist_working_memory(ctx)
            return self._budget_exhausted_result(
                thread_id=thread_id, ctx=ctx, budget=budget, exc=exc, status_events=status_events,
            )
        except Exception as exc:
            if ctx.run_control:
                ctx.run_control.emit("run_failed", {"error_type": type(exc).__name__})
            _persist_working_memory(ctx)
            raise
        status_events.append("Agent invocation finished; inspect recorded tool outcomes")
        result = self._extract_result(state, thread_id=thread_id, ctx=ctx, status_events=status_events)
        result.run_id = ctx.run_control.run_id if ctx.run_control else result.run_id
        _persist_working_memory(ctx)
        self._record_stage_state_after_result(thread_id=thread_id, ctx=ctx, budget=budget, result=result)
        if ctx.run_control and not self.execution_store:
            reason = result.interrupt_payload.get("reason") if isinstance(result.interrupt_payload, dict) else None
            kind = (
                "run_cancelled" if result.cancelled
                else "run_interrupted" if result.interrupted and reason
                else "approval_required" if result.interrupted
                else "run_completed"
            )
            payload = {"verification_status": result.verification_status}
            if reason:
                payload["reason"] = reason
            if isinstance(result.interrupt_payload, dict):
                if result.interrupt_payload.get("kind"):
                    payload["kind"] = result.interrupt_payload.get("kind")
                if result.interrupt_payload.get("resumable"):
                    payload["resumable"] = True
                for key in ("completed_stages", "incomplete_stages"):
                    if isinstance(result.interrupt_payload.get(key), list):
                        payload[key] = result.interrupt_payload[key]
            ctx.run_control.emit(kind, payload)
        return result
