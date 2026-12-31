from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage, ToolMessage

from foundation.agent_runtime.allowance import DEFAULT_LIMITS, LONG_OUTPUT_LIMIT, OUTPUT_LIMIT, request_capacity
from foundation.agent_runtime.reliability import ProviderReliabilityController


class TurnBudgetExceeded(RuntimeError):
    """The next operation cannot start within the run's remaining limits."""


class StageBudgetExceeded(TurnBudgetExceeded):
    """A single orchestration stage exhausted its allocated slice of the run budget."""


DEFAULT_STAGE_LIMITS: dict[str, dict[str, float]] = {
    "repository_intelligence": {"model_calls": 6, "tool_calls": 8, "wall_seconds": 60.0},
    "solution_architect": {"model_calls": 5, "tool_calls": 8, "wall_seconds": 60.0},
    "cicd_engineer": {"model_calls": 6, "tool_calls": 10, "wall_seconds": 75.0},
    "github_ops": {"model_calls": 4, "tool_calls": 6, "wall_seconds": 45.0},
    "independent_verifier": {"model_calls": 5, "tool_calls": 8, "wall_seconds": 60.0},
}
FALLBACK_STAGE_LIMITS = {"model_calls": 5, "tool_calls": 8, "wall_seconds": 60.0}
# A verdict only holds for the work it inspected, so it is always recomputed.
NEVER_REUSED_STAGES = frozenset({"independent_verifier"})


@dataclass
class _DelegationScope:
    """Stage bookkeeping private to one ``task`` call.

    LangGraph copies the context into the threads that run a subagent, so parallel
    specialists each see their own scope instead of sharing one stack.
    """

    task: str
    stack: list[StageReport] = field(default_factory=list)


_DELEGATION: ContextVar[_DelegationScope | None] = ContextVar("mercurivops_delegation", default=None)


def current_stage_report() -> StageReport | None:
    scope = _DELEGATION.get()
    return scope.stack[-1] if scope and scope.stack else None


def _task_key(args: dict[str, Any]) -> str:
    return " ".join(str(args.get("description") or "").split()).casefold()


@dataclass
class StageReport:
    """Resource accounting for one bounded orchestration stage (e.g. a specialist)."""

    name: str
    status: str = "running"
    model_calls_limit: int = 0
    tool_calls_limit: int = 0
    wall_seconds_limit: float = 0.0
    model_calls_used: int = 0
    tool_calls_used: int = 0
    started_at: float | None = None
    ended_at: float | None = None
    wall_deadline: float | None = None
    failure_reason: str | None = None
    handoff: str | None = None
    evidence_refs: list[dict[str, Any]] = field(default_factory=list)
    task: str = ""
    # Receipts recorded while this stage ran; None outside a delegated call.
    receipts: list[dict[str, Any]] | None = None

    @property
    def duration_seconds(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.ended_at if self.ended_at is not None else self.started_at
        return round(max(0.0, end - self.started_at), 2)

    def remaining(self) -> dict[str, Any]:
        return {
            "model_calls": max(0, self.model_calls_limit - self.model_calls_used),
            "tool_calls": max(0, self.tool_calls_limit - self.tool_calls_used),
            "wall_seconds": round(
                max(0.0, (self.wall_deadline - time.monotonic())) if self.wall_deadline else 0.0, 2
            ),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "model_calls_limit": self.model_calls_limit,
            "model_calls_used": self.model_calls_used,
            "tool_calls_limit": self.tool_calls_limit,
            "tool_calls_used": self.tool_calls_used,
            "wall_seconds_limit": round(self.wall_seconds_limit, 2),
            "duration_seconds": self.duration_seconds,
            "failure_reason": self.failure_reason,
            "has_handoff": bool(self.handoff),
            "evidence_ref_count": len(self.evidence_refs),
            "evidence_refs": self.evidence_refs[:20],
        }


ANSWER_SECONDS = 150
CHANGE_SECONDS = 590  # the files of an approved plan, their second look and one correction are several long answers


def _ran_out(messages) -> bool:
    """The model reached its limit before it wrote an answer, or in the middle of a tool call."""
    last = messages[-1] if messages else None
    ended = (getattr(last, "response_metadata", None) or {}).get("finish_reason")
    return ended == "length" and bool(last.tool_calls or last.invalid_tool_calls or not last.text.strip())


class TurnBudget(AgentMiddleware):
    """Share a deadline and operation counters across the supervisor and specialists.

    The global counters are shared by every agent in one turn. In addition, each
    bounded stage (a specialist subagent) receives its own slice plus a reserved
    headroom that stages may not consume, so no single specialist can starve
    final synthesis and durable checkpoint/verification work.
    """

    def __init__(
        self,
        provider: str,
        reliability: ProviderReliabilityController | None,
        *,
        duration: float = ANSWER_SECONDS,
        model_calls: int = DEFAULT_LIMITS["model_calls"],
        tool_calls: int = DEFAULT_LIMITS["tool_calls"],
        delegations: int = DEFAULT_LIMITS["delegations"],
        retry_seconds: float = 15,
        clock: Callable[[], float] = time.monotonic,
        durable=None,
        identity=None,
        control=None,
        authority_fn=None,
        fallback_llm=None,
        fallback_provider: str | None = None,
        fallback_identity=None,
        fallback_authority_fn=None,
        fallback_used_callback=None,
        reserved_model_calls: int = 4,
        reserved_tool_calls: int = 4,
        reserved_wall_seconds: float = 30.0,
        stage_limits: dict[str, dict[str, Any]] | None = None,
        completed_stage_handoffs: dict[str, Any] | None = None,
    ) -> None:
        self.provider = provider
        self.reliability = reliability
        self.clock = clock
        self.deadline = clock() + duration
        self.model_calls = model_calls
        self.tool_calls = tool_calls
        self.delegations = delegations
        self.retry_seconds = retry_seconds
        self.reserved_model_calls = max(0, int(reserved_model_calls))
        self.reserved_tool_calls = max(0, int(reserved_tool_calls))
        self.reserved_wall_seconds = max(0.0, float(reserved_wall_seconds))
        self.stage_limits: dict[str, dict[str, Any]] = {
            name: dict(limits) for name, limits in DEFAULT_STAGE_LIMITS.items()
        }
        for name, limits in (stage_limits or {}).items():
            self.stage_limits[name] = {**self.stage_limits.get(name, FALLBACK_STAGE_LIMITS), **limits}
        self.stages: list[StageReport] = []
        self._active_stack: list[StageReport] = []
        self.last_failure_stage: str | None = None
        self.last_failure_reason: str | None = None
        self.completed_stage_handoffs: dict[str, Any] = dict(completed_stage_handoffs or {})
        # Handoffs carried over from an interrupted run of the same objective, and
        # this turn's results keyed by (specialist, task).
        self._carried_stages = set(self.completed_stage_handoffs)
        self._turn_results: dict[tuple[str, str], Any] = {}
        self.lock = threading.Lock()
        self.durable, self.identity = durable, identity or {"effective_provider": provider}
        self.control, self.authority_fn = control, authority_fn
        self.fallback_llm = fallback_llm
        self.fallback_provider = fallback_provider or provider
        self.fallback_identity = fallback_identity or self.identity
        self.fallback_authority_fn = fallback_authority_fn
        self.fallback_used_callback = fallback_used_callback
        self.fallback_active = False
        self.fallback_used = False
        self.reported_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "model_calls_used": 0,
            "tool_calls_used": 0,
            "delegations_used": 0,
            "reused_delegations": 0,
            "uncertain_calls": 0,
            "usage_known": False,
        }

    # ------------------------------------------------------------------
    # Global budget primitives
    # ------------------------------------------------------------------
    def remaining_time(self) -> float:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise TurnBudgetExceeded("Agent turn deadline reached.")
        return remaining

    def remaining_summary(self) -> dict[str, Any]:
        return {
            "model_calls": max(0, int(self.model_calls)),
            "tool_calls": max(0, int(self.tool_calls)),
            "delegations": max(0, int(self.delegations)),
            "reserved_model_calls": self.reserved_model_calls,
            "reserved_tool_calls": self.reserved_tool_calls,
            "remaining_seconds": round(max(0.0, self.deadline - self.clock()), 2),
        }

    def verification_budget_available(self) -> tuple[bool, str]:
        """Report whether independent verification can still run within the remaining budget."""
        with self.lock:
            if self.deadline - self.clock() <= 0:
                return False, "Agent turn deadline reached before independent verification."
            if self.model_calls <= 0 and self.tool_calls <= 0:
                return False, "No remaining model or tool budget for independent verification."
            return True, ""

    def charge_retry(self, delay: float) -> None:
        with self.lock:
            if delay >= self.remaining_time() or delay > self.retry_seconds:
                raise TurnBudgetExceeded("Agent turn retry budget exhausted.")
            self.retry_seconds -= delay

    def check_deadline(self):
        self.remaining_time()
        if self.durable:
            self.durable.check_deadline()

    # ------------------------------------------------------------------
    # Stage budget primitives
    # ------------------------------------------------------------------
    def _stack(self) -> list[StageReport]:
        scope = _DELEGATION.get()
        return scope.stack if scope is not None else self._active_stack

    def _active_stage(self) -> StageReport | None:
        stack = self._stack()
        return stack[-1] if stack else None

    def begin_stage(self, name: str) -> StageReport:
        """Allocate a bounded stage slice within the remaining global budget."""
        with self.lock:
            limits = {**FALLBACK_STAGE_LIMITS, **self.stage_limits.get(name, {})}
            available_models = max(0, self.model_calls - self.reserved_model_calls)
            available_tools = max(0, self.tool_calls - self.reserved_tool_calls)
            remaining_wall = max(1.0, self.deadline - self.clock() - self.reserved_wall_seconds)
            now = self.clock()
            stage_wall = max(1.0, min(float(limits.get("wall_seconds", FALLBACK_STAGE_LIMITS["wall_seconds"])), remaining_wall))
            report = StageReport(
                name=name,
                status="running",
                model_calls_limit=min(int(limits.get("model_calls", FALLBACK_STAGE_LIMITS["model_calls"])), available_models),
                tool_calls_limit=min(int(limits.get("tool_calls", FALLBACK_STAGE_LIMITS["tool_calls"])), available_tools),
                wall_seconds_limit=stage_wall,
                started_at=now,
                wall_deadline=now + stage_wall,
            )
            scope = _DELEGATION.get()
            if scope is not None:
                report.task = scope.task
                report.receipts = []
            self.stages.append(report)
            self._stack().append(report)
            return report

    def complete_stage(
        self,
        *,
        handoff: str | None = None,
        evidence_refs: list[dict[str, Any]] | None = None,
    ) -> StageReport | None:
        with self.lock:
            if not self._stack():
                return None
            report = self._stack().pop()
            report.status = "completed"
            report.ended_at = self.clock()
            report.handoff = (handoff or "").strip()[:4000]
            report.evidence_refs = list(evidence_refs or [])
            entry = {"handoff": report.handoff, "evidence_refs": report.evidence_refs[:20]}
            self.completed_stage_handoffs[report.name] = entry
            self._turn_results[(report.name, report.task)] = entry
            return report

    def fail_stage(self, reason: str) -> StageReport | None:
        with self.lock:
            report = self._active_stage()
            if report is None:
                return None
            if report.status != "failed":
                report.status = "failed"
                report.ended_at = self.clock()
                report.failure_reason = reason[:300]
            self.last_failure_stage = report.name
            self.last_failure_reason = report.failure_reason
            return report

    def snapshot_stages(self) -> list[dict[str, Any]]:
        with self.lock:
            return [report.as_dict() for report in self.stages]

    @property
    def active_stage_name(self) -> str | None:
        with self.lock:
            report = self._active_stage()
            return report.name if report is not None else None

    @property
    def interrupted_stage_name(self) -> str | None:
        with self.lock:
            failed = next((r.name for r in reversed(self.stages) if r.status == "failed"), None)
            if failed:
                return failed
            active = self._active_stage()
            if active is not None:
                return active.name
            return self.last_failure_stage

    # ------------------------------------------------------------------
    # Charging
    # ------------------------------------------------------------------
    def _mark_stage_failure_locked(self, report: StageReport, reason: str) -> None:
        if report.status != "failed":
            report.status = "failed"
            report.ended_at = self.clock()
            report.failure_reason = reason[:300]
        self.last_failure_stage = report.name
        self.last_failure_reason = report.failure_reason

    def _charge_model_call(self) -> None:
        with self.lock:
            self.remaining_time()
            active = self._active_stage()
            if active is not None:
                now = self.clock()
                if active.wall_deadline is not None and now > active.wall_deadline:
                    reason = f"Stage '{active.name}' deadline reached."
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
                if active.model_calls_used >= active.model_calls_limit:
                    reason = f"Stage '{active.name}' model-call limit reached."
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
                if self.model_calls - 1 < self.reserved_model_calls:
                    reason = (
                        f"Agent turn model-call limit reached; {self.reserved_model_calls} call(s) "
                        f"reserved for synthesis and verification (stage '{active.name}')."
                    )
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
            if self.model_calls <= 0:
                raise TurnBudgetExceeded("Agent turn model-call limit reached.")
            self.model_calls -= 1
            self.reported_usage["model_calls_used"] += 1
            if active is not None:
                active.model_calls_used += 1

    @staticmethod
    def _fallback_eligible(exc: BaseException) -> bool:
        if isinstance(exc, (PermissionError, TurnBudgetExceeded)):
            return False
        if type(exc).__name__ in {"RunCancelled", "AllowanceExceeded", "TenantCheckpointError"}:
            return False
        try:
            from foundation import models
            if isinstance(exc, models.ProviderError):
                return True
        except Exception:
            pass
        try:
            from foundation.agent_runtime.reliability import classify_provider_error
            return classify_provider_error(exc) in {
                "AUTH_FAILURE", "QUOTA_EXHAUSTED", "TRANSIENT_RATE_LIMIT", "NETWORK_FAILURE",
            }
        except Exception:
            return False

    def _invoke_model(self, request, handler, *, identity, provider: str, model_override=None, output_limit=OUTPUT_LIMIT):
        reservation = self.durable.reserve(request_capacity(request), identity, output_limit) if self.durable else None
        settings = {**request.model_settings, "max_tokens": output_limit}
        if output_limit == LONG_OUTPUT_LIMIT and provider == "custom":
            # Seen live: thinking used up the longer limit too, so the second try is asked to think only a little.
            settings["reasoning_effort"] = "low"
        bounded = request.override(model_settings=settings)
        if model_override is not None:
            bounded = bounded.override(model=model_override)
        try:
            response = handler(bounded)
        except BaseException:
            with self.lock:
                self.reported_usage["uncertain_calls"] += 1
            if reservation:
                self.durable.settle(reservation)
            raise
        measured_response = getattr(response, "model_response", response)
        messages = getattr(measured_response, "result", [measured_response])
        usages = [getattr(message, "usage_metadata", None) for message in messages]
        usage = {key: sum(item[key] for item in usages) for key in ("input_tokens", "output_tokens")} if usages and all(
            isinstance(item, dict) and all(isinstance(item.get(key), int) and not isinstance(item[key], bool) and item[key] >= 0
            for key in ("input_tokens", "output_tokens")) for item in usages) else None
        with self.lock:
            if usage is None:
                self.reported_usage["uncertain_calls"] += 1
            else:
                cache_read = 0
                cache_write = 0
                reasoning = 0
                for item in usages:
                    in_det = item.get("input_token_details") if isinstance(item.get("input_token_details"), dict) else {}
                    out_det = item.get("output_token_details") if isinstance(item.get("output_token_details"), dict) else {}
                    cache_read += int(in_det.get("cache_read") or 0)
                    cache_write += int(in_det.get("cache_creation") or 0)
                    reasoning += int(out_det.get("reasoning") or 0)
                self.reported_usage["input_tokens"] += usage["input_tokens"]
                self.reported_usage["output_tokens"] += usage["output_tokens"]
                self.reported_usage["total_tokens"] += usage["input_tokens"] + usage["output_tokens"]
                self.reported_usage["cache_read_tokens"] += cache_read
                self.reported_usage["cache_write_tokens"] += cache_write
                self.reported_usage["reasoning_tokens"] += reasoning
                self.reported_usage["usage_known"] = self.reported_usage["uncertain_calls"] == 0
                if self.reliability is not None:
                    self.reliability.record_usage(provider, messages)
        if reservation:
            self.durable.settle(reservation, usage)
        if output_limit == OUTPUT_LIMIT and _ran_out(messages):
            # Seen live: a model that thinks first used up the limit, and the change it was writing was lost.
            self._charge_model_call()
            return self._invoke_model(request, handler, identity=identity, provider=provider, model_override=model_override,
                                      output_limit=LONG_OUTPUT_LIMIT)
        return response

    def _fallback_allowed(self) -> bool:
        if self.authority_fn is not None and not self.authority_fn():
            return False
        if self.fallback_authority_fn is not None and not self.fallback_authority_fn():
            return False
        return True

    def wrap_model_call(self, request, handler):
        def call():
            if self.control:
                self.control.check(force=True)
            if self.authority_fn is not None and not self.authority_fn():
                raise PermissionError("Current run access is unavailable.")
            if self.fallback_active and self.fallback_llm is not None:
                if not self._fallback_allowed():
                    raise PermissionError("Fallback model access is unavailable.")
                self._charge_model_call()
                return self.reliability.execute_with_guard(
                    self.fallback_provider,
                    lambda: self._invoke_model(
                        request, handler, identity=self.fallback_identity,
                        provider=self.fallback_provider, model_override=self.fallback_llm,
                    ),
                    before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
                )
            self._charge_model_call()
            try:
                return self._invoke_model(request, handler, identity=self.identity, provider=self.provider)
            except BaseException as exc:
                if self.fallback_llm is None or not self._fallback_eligible(exc) or not self._fallback_allowed():
                    raise
                if self.control:
                    self.control.check(force=True)
                self._charge_model_call()
                self.fallback_active = True
                self.fallback_used = True
                if self.fallback_used_callback is not None:
                    self.fallback_used_callback()
                return self.reliability.execute_with_guard(
                    self.fallback_provider,
                    lambda: self._invoke_model(
                        request, handler, identity=self.fallback_identity,
                        provider=self.fallback_provider, model_override=self.fallback_llm,
                    ),
                    before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
                )

        return self.reliability.execute_with_guard(
            self.provider, call, before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
        )

    def _cached_delegation_response(self, tool_call: dict[str, Any]) -> ToolMessage | None:
        """Return persisted specialist findings instead of re-running a completed stage."""
        if tool_call.get("name") != "task":
            return None
        args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
        subagent = str(args.get("subagent_type") or "").strip()
        if not subagent or subagent in NEVER_REUSED_STAGES:
            return None
        key = (subagent, _task_key(args))
        with self.lock:
            if key not in self._turn_results:
                if subagent not in self._carried_stages:
                    return None
                self._carried_stages.discard(subagent)
                self._turn_results[key] = self.completed_stage_handoffs[subagent]
            cached = self._turn_results[key]
            self.reported_usage["reused_delegations"] += 1
        handoff = ""
        evidence_refs: list[Any] = []
        if isinstance(cached, dict):
            handoff = str(cached.get("handoff") or "")
            evidence_refs = list(cached.get("evidence_refs") or [])
        elif isinstance(cached, str):
            handoff = cached
        return ToolMessage(
            content=json.dumps({
                "status": "reused_prior_evidence",
                "outcome": "reused_completed_stage",
                "specialist": subagent,
                "handoff": handoff,
                "evidence_refs": evidence_refs[:20],
                "reason": (
                    f"Specialist '{subagent}' already completed this task. "
                    "Reuse this handoff and do not repeat completed work."
                ),
            }),
            tool_call_id=str(tool_call.get("id") or f"cached-{subagent}"),
        )

    def wrap_tool_call(self, request, handler):
        if self.control:
            self.control.check(force=True)
        if self.authority_fn is not None and not self.authority_fn():
            raise PermissionError("Current run access is unavailable.")
        tool_call = request.tool_call or {}
        cached_response = self._cached_delegation_response(tool_call)
        if cached_response is not None:
            return cached_response
        delegate = tool_call.get("name") == "task"
        with self.lock:
            self.remaining_time()
            active = self._active_stage()
            if active is not None:
                now = self.clock()
                if active.wall_deadline is not None and now > active.wall_deadline:
                    reason = f"Stage '{active.name}' deadline reached."
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
                if active.tool_calls_used >= active.tool_calls_limit:
                    reason = f"Stage '{active.name}' tool-call limit reached."
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
                if self.tool_calls - 1 < self.reserved_tool_calls:
                    reason = (
                        f"Agent turn tool limit reached; {self.reserved_tool_calls} call(s) "
                        f"reserved for final reporting and verification (stage '{active.name}')."
                    )
                    self._mark_stage_failure_locked(active, reason)
                    raise StageBudgetExceeded(reason)
            if self.tool_calls <= 0 or (delegate and self.delegations <= 0):
                raise TurnBudgetExceeded("Agent turn tool or delegation limit reached.")
            self.tool_calls -= 1
            self.reported_usage["tool_calls_used"] += 1
            if delegate:
                self.delegations -= 1
                self.reported_usage["delegations_used"] += 1
            if active is not None:
                active.tool_calls_used += 1
        if self.durable:
            self.durable.charge_tool(delegate=delegate)
        if not delegate:
            return handler(request)
        args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
        token = _DELEGATION.set(_DelegationScope(task=_task_key(args)))
        try:
            return handler(request)
        finally:
            _DELEGATION.reset(token)


class StageBudgetMiddleware(AgentMiddleware):
    """Binds a specialist subagent execution to its own bounded stage budget."""

    def __init__(self, specialist_name: str, budget: TurnBudget, ctx: Any = None) -> None:
        self.specialist_name = specialist_name
        self.budget = budget
        self.ctx = ctx
        self._receipt_start = 0

    def _extract_handoff(self, state: Any) -> str:
        messages = state.get("messages", []) if isinstance(state, dict) else []
        for message in reversed(messages or []):
            if type(message).__name__ != "AIMessage" and getattr(message, "type", "") != "ai":
                continue
            content = getattr(message, "content", "")
            if isinstance(content, str) and content.strip():
                return content.strip()[:4000]
            if isinstance(content, list):
                text = "".join(
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                )
                if text.strip():
                    return text.strip()[:4000]
        return ""

    def before_agent(self, state, runtime):
        receipts = getattr(self.ctx, "evidence_receipts", None) if self.ctx is not None else None
        self._receipt_start = len(receipts) if isinstance(receipts, list) else 0
        self.budget.begin_stage(self.specialist_name)
        return None

    async def abefore_agent(self, state, runtime):
        self.before_agent(state, runtime)
        return None

    def after_agent(self, state, runtime):
        handoff = self._extract_handoff(state)
        receipts: list[dict[str, Any]] = []
        report = current_stage_report()
        if report is not None and report.receipts is not None:
            receipts = list(report.receipts)
        elif self.ctx is not None:
            all_receipts = getattr(self.ctx, "evidence_receipts", None)
            if isinstance(all_receipts, list):
                receipts = list(all_receipts[self._receipt_start:])
        self.budget.complete_stage(handoff=handoff, evidence_refs=receipts)
        return None

    async def aafter_agent(self, state, runtime):
        self.after_agent(state, runtime)
        return None

    def _wrap_up_when_spent(self, request):
        """On the last affordable call, withhold tools so the stage reports instead of looping."""
        report = self.budget._active_stage()
        if report is None:
            return request
        calls_left = min(report.model_calls_limit - report.model_calls_used,
                         self.budget.model_calls - self.budget.reserved_model_calls)
        if calls_left > 1 and report.tool_calls_used < report.tool_calls_limit:
            return request
        base = request.system_message.text if request.system_message else ""
        return request.override(tools=[], system_message=SystemMessage(content=base + (
            "\n\nThis is your final step and no tools are available. Write your findings now from the "
            "evidence already collected, and list what you could not check."
        )))

    def wrap_model_call(self, request, handler):
        request = self._wrap_up_when_spent(request)
        try:
            return handler(request)
        except TurnBudgetExceeded as exc:
            self.budget.fail_stage(str(exc))
            raise

    async def awrap_model_call(self, request, handler):
        request = self._wrap_up_when_spent(request)
        try:
            return await handler(request)
        except TurnBudgetExceeded as exc:
            self.budget.fail_stage(str(exc))
            raise

    def wrap_tool_call(self, request, handler):
        try:
            return handler(request)
        except TurnBudgetExceeded as exc:
            self.budget.fail_stage(str(exc))
            raise

    async def awrap_tool_call(self, request, handler):
        try:
            return await handler(request)
        except TurnBudgetExceeded as exc:
            self.budget.fail_stage(str(exc))
            raise
