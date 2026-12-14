from __future__ import annotations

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

from foundation.agent_runtime.adaptive_harness import (
    HarnessProfile,
    build_system_prompt_for_profile,
    select_harness_profile,
)
from foundation.agent_runtime.allowance import AllowanceExceeded
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.context import native_summarization, trusted_skill_files
from foundation.agent_runtime.discovery import ProgressiveTools
from foundation.agent_runtime.events import CancellationCallback, RunCancelled
from foundation.agent_runtime.model_adapter import build_chat_model
from foundation.agent_runtime.persistence import coordinated_turn
from foundation.agent_runtime.reliability import (
    ProviderCooldownError,
    ProviderReliabilityController,
)
from foundation.agent_runtime.specialists import (
    UNTRUSTED_DATA_RULE,
    build_specialist_subagents,
)
from foundation.agent_runtime.tool_adapter import (
    ToolRuntimeContext,
    build_governed_tools,
)
from foundation.agent_runtime.turn_budget import TurnBudget, TurnBudgetExceeded
from foundation.github import safe_text
from foundation.persistence import PersistenceUnavailable, persistence_mode

SUPERVISOR_SYSTEM_PROMPT = (
    "You are MercurivOps, an autonomous DevOps engineering platform.\n"
    "Operating rules:\n"
    "1. Choose only useful actions; answer simple questions directly without compulsory tools or delegation. Use discover_agent_tools to find additional scoped typed capabilities.\n"
    "2. Delegate specialized work to subagents (repository_intelligence, solution_architect, cicd_engineer, github_ops, independent_verifier) when appropriate.\n"
    "3. Never fabricate file paths, commit SHAs, test results, or external cluster state.\n"
    "4. Any state-mutating action MUST first go through draft_governed_plan and await human approval before execute_governed_plan_step.\n"
    "5. Respect emergency halt / kill-switch blocks immediately.\n"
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
    ):
        if not DEEPAGENTS_AVAILABLE or create_deep_agent is None:
            raise RuntimeError("deepagents SDK is not installed in the active Python environment.")

        llm = chat_model or build_chat_model(provider=provider, model=model, api_key=api_key)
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
        governed = build_governed_tools(ctx)
        disclosure = ProgressiveTools(ctx, governed, broad=harness_profile == "BASELINE_LEGACY")
        governed[disclosure.tool.name] = disclosure.tool
        ctx.schema_measurements = disclosure.measurements
        if harness_profile is not None:
            cfg = select_harness_profile(requested_profile=harness_profile)
            prompt = build_system_prompt_for_profile(cfg.profile)
            subagents = build_specialist_subagents(governed) if cfg.enable_specialists else []
        else:
            prompt = SUPERVISOR_SYSTEM_PROMPT
            subagents = build_specialist_subagents(governed)
        from deepagents.backends import StateBackend
        backend = StateBackend()
        summary = native_summarization(llm, backend, budget, disclosure) if budget else None
        shared_middleware = ([summary] if summary else []) + ([budget] if budget else []) + [disclosure]
        if budget:
            for specialist in subagents:
                specialist["middleware"] = shared_middleware
        permissions = (
            [FilesystemPermission(operations=["read"], paths=["/skills/*/SKILL.md"], mode="allow"),
             FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")]
            if FilesystemPermission is not None
            else None
        )
        return create_deep_agent(
            model=llm,
            tools=list(governed.values()),
            system_prompt=prompt,
            middleware=shared_middleware,
            subagents=subagents,
            backend=backend,
            skills=["/skills/"],
            permissions=permissions,
            interrupt_on={"execute_governed_plan_step": True},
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
            if isinstance(msg, AIMessage):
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
        if not safe_text(answer):
            answer = "Sensitive model output was withheld."
        interrupted = bool(interrupts)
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
        if ctx.schema_measurements is not None:
            usage_summary["schema_measurements"] = list(ctx.schema_measurements)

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
        )

    def _invoke_graph(self, graph, payload, config, ctx, *, resume=False):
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
    ) -> AgentTurnResult:
        status_events = ["Agent invocation started; detailed activity is available after completion"]
        if ctx.current_kill_switch() == "emergency_halt":
            return AgentTurnResult(
                answer="Blocked: Global emergency halt is active; all agent actions are suspended.",
                thread_id=thread_id,
                runtime_engine="deepagents",
                status_events=["Emergency halt active"],
            )

        self.checkpointer.bind_thread_owner(thread_id, ctx.workspace_id)
        if ctx.consume_plan_fn is None:
            ctx.consume_plan_fn = lambda d: self.checkpointer.try_consume_plan_digest(ctx.workspace_id, d, thread_id)
        if self.execution_store and self.checkpointer.get_tuple({"configurable": {"thread_id": thread_id}}):
            # Durable graph state already contains the prior conversation.
            history = None

        budget = TurnBudget(provider, self.reliability, durable=ctx.allowance, identity=ctx.model_identity,
                            control=ctx.run_control, authority_fn=ctx.authority_fn)
        graph = self._compile_agent(
            ctx,
            chat_model=chat_model,
            provider=provider,
            model=model,
            api_key=api_key,
            budget=budget,
            harness_profile=harness_profile,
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
                if not self.execution_store:
                    ctx.run_control.emit("run_cancelled", {})
                return AgentTurnResult(answer=str(exc), thread_id=thread_id, runtime_engine="deepagents", cancelled=True)
            if isinstance(exc, (TurnBudgetExceeded, AllowanceExceeded)):
                return AgentTurnResult(
                    answer=str(exc), thread_id=thread_id, runtime_engine="deepagents",
                    interrupted=True, interrupt_payload={"reason": "whole_run_allowance_exhausted" if isinstance(exc, AllowanceExceeded) else "turn_budget_exhausted"},
                    tool_calls=list(ctx.tool_log), status_events=[*status_events, "Turn budget exhausted"],
                    usage_summary=dict(budget.reported_usage),
                )
            if isinstance(exc, ProviderCooldownError) or self.reliability._is_rate_limit_or_transient(exc):
                return AgentTurnResult(
                    answer=(
                        f"Paused: Provider `{provider}` rate/quota limit reached ({type(exc).__name__}). "
                        "Retry when the provider is available."
                    ),
                    thread_id=thread_id,
                    runtime_engine="deepagents",
                    interrupted=True,
                    interrupt_payload={"reason": "provider_rate_limit", "provider": provider},
                    tool_calls=list(ctx.tool_log),
                    status_events=[*status_events, "Provider quota paused"],
                    usage_summary=dict(budget.reported_usage),
                    rate_limited=True,
                )
            raise
        status_events.append("Agent invocation finished; inspect recorded tool outcomes")
        result = self._extract_result(state, thread_id=thread_id, ctx=ctx, status_events=status_events)
        if ctx.run_control and not self.execution_store:
            ctx.run_control.emit("approval_required" if result.interrupted else "run_completed", {})
        result.usage_summary = dict(ctx.turn_budget.reported_usage)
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
    ) -> AgentTurnResult:
        status_events = ["Resuming approved plan"]
        if ctx.current_kill_switch() == "emergency_halt":
            return AgentTurnResult(
                answer="Blocked: Global emergency halt is active; resume denied.",
                thread_id=thread_id,
                runtime_engine="deepagents",
                status_events=["Emergency halt active"],
            )

        self.checkpointer.assert_thread_owner(thread_id, ctx.workspace_id)
        if ctx.consume_plan_fn is None:
            ctx.consume_plan_fn = lambda d: self.checkpointer.try_consume_plan_digest(ctx.workspace_id, d, thread_id)

        graph = self._compile_agent(
            ctx,
            chat_model=chat_model,
            provider=provider,
            model=model,
            api_key=api_key,
            budget=TurnBudget(provider, self.reliability, durable=ctx.allowance, identity=ctx.model_identity,
                              control=ctx.run_control, authority_fn=ctx.authority_fn),
        )
        config = {"configurable": {"thread_id": thread_id}}
        resume_payload = resume_value if resume_value is not None else {"decisions": [{"type": decision}]}
        try:
            state = self._invoke_graph(graph, Command(resume=resume_payload, update={"files": trusted_skill_files()}), config, ctx, resume=True)
        except RunCancelled as exc:
            if not self.execution_store:
                ctx.run_control.emit("run_cancelled", {})
            return AgentTurnResult(answer=str(exc), thread_id=thread_id, runtime_engine="deepagents", cancelled=True)
        except (AllowanceExceeded, TurnBudgetExceeded) as exc:
            return AgentTurnResult(answer=str(exc), thread_id=thread_id, runtime_engine="deepagents", interrupted=True,
                interrupt_payload={"reason": "whole_run_allowance_exhausted"}, tool_calls=list(ctx.tool_log))
        status_events.append("Agent invocation finished; inspect recorded tool outcomes")
        result = self._extract_result(state, thread_id=thread_id, ctx=ctx, status_events=status_events)
        result.usage_summary = dict(ctx.turn_budget.reported_usage)
        if ctx.run_control and not self.execution_store:
            ctx.run_control.emit("approval_required" if result.interrupted else "run_completed", {})
        return result
