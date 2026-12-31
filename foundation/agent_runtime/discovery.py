"""Progressive schema disclosure through maintained LangChain middleware.

All executable tools remain typed and registered with the framework. Disclosure
is relevance, never authority: existing wrappers still revalidate every call.
"""
import asyncio
import contextvars
import hashlib
import itertools
import json
import re
import threading
import time
import weakref
from contextlib import contextmanager
from typing import Annotated, Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.types import Command
from pydantic import Field

from foundation.agent_runtime.chat_contract import safe_text
from foundation.agent_runtime.specialists import (
    SPECIALIST_CONTRACTS,
    clear_invocation_delegated_identities,
    current_delegated_identity,
)
from foundation.agent_runtime.tool_adapter import drafting_blocked, drafting_refusal

CORE = {
    "retrieve_repository_evidence",
    "inspect_repository_stack",
    "diagnose_ci_iac_k8s",
    "run_ci_investigation_workflow",
}
ALWAYS_CORE = {"verify_task_evidence"}
DISCOVERY = "discover_agent_tools"
# The message that the chat sends when the user, or Auto-approve, has approved a plan.
_PREPARE_CHANGES = re.compile(r"\bprepare the exact changes\b", re.IGNORECASE)
FRAMEWORK = {"task", "read_file"}
# The framework describes read_file as opening any file, but policy limits it to skill files.
_READ_FILE_SCOPE = (
    "Read a skill file under /skills/ only. It cannot open repository files: "
    "retrieve_repository_evidence already returns their text."
)
# A request for a plan must be able to save one; other turns keep the smaller tool set.
_PLAN_REQUEST = re.compile(
    r"\b(?:save|register|draft|create|make|prepare|write)\b[^.?!]{0,40}\bplan\b|\b(?:execution|deployment)\s+plan\b", re.IGNORECASE
)

class _InvocationState:
    __slots__ = ("disclosure", "lock", "scope_id")

    def __init__(self, scope_id: int):
        self.scope_id = scope_id
        self.disclosure: dict[tuple[Any, ...], tuple[str, ...]] = {}
        self.lock = threading.RLock()


_INVOCATION_SCOPE: contextvars.ContextVar[_InvocationState | None] = contextvars.ContextVar(
    "_PROGRESSIVE_INVOCATION_SCOPE", default=None
)
_SCOPE_SEQUENCE = itertools.count(1)
_TASK_TOKENS: "weakref.WeakKeyDictionary[Any, int]" = weakref.WeakKeyDictionary()
_TASK_TOKENS_LOCK = threading.Lock()
_FALLBACK_THREAD_LOCAL = threading.local()


def _task_token(task: Any) -> int:
    try:
        with _TASK_TOKENS_LOCK:
            token = _TASK_TOKENS.get(task)
            if token is None:
                token = next(_SCOPE_SEQUENCE)
                _TASK_TOKENS[task] = token
            return token
    except TypeError:
        return id(task)


def _thread_token() -> int:
    token = getattr(_FALLBACK_THREAD_LOCAL, "token", None)
    if token is None:
        token = next(_SCOPE_SEQUENCE)
        _FALLBACK_THREAD_LOCAL.token = token
    return token


@contextmanager
def invocation_scope():
    """Bind an isolated disclosure scope for one runtime invocation.

    Each invocation owns a fresh mutable holder referenced through the context
    variable. LangChain executes tools inside a copied context, so disclosure
    updates mutate the shared per-invocation holder rather than rebinding a
    ContextVar inside the tool call. Concurrent and sequential invocations
    never share a holder.
    """
    state = _InvocationState(next(_SCOPE_SEQUENCE))
    token = _INVOCATION_SCOPE.set(state)
    try:
        yield
    finally:
        try:
            with state.lock:
                state.disclosure.clear()
        finally:
            clear_invocation_delegated_identities(state.scope_id)
            _INVOCATION_SCOPE.reset(token)


def clear_delegated_disclosure(delegation_id: str) -> int:
    """Clear disclosure entries belonging to a completed/exited delegated task."""
    invocation = _INVOCATION_SCOPE.get()
    if invocation is None or not delegation_id:
        return 0
    removed = 0
    with invocation.lock:
        for key in [
            k for k in invocation.disclosure
            if len(k) >= 2 and k[-2] == delegation_id
        ]:
            invocation.disclosure.pop(key, None)
            removed += 1
    return removed


_SYNONYM_GROUPS = {
    "ci": ("ci", "pipeline", "workflow", "actions", "github", "build", "check", "jenkins"),
    "investigate": ("investigate", "investigation", "why", "failing", "failure", "fail", "debug", "diagnose", "triage", "root", "cause"),
    "workflow": ("workflow", "run_ci_investigation_workflow", "plan", "remediation", "correction", "patch"),
    "verify": ("verify", "verification", "evidence", "claim", "claims", "check", "checks", "independent", "validate"),
    "github": ("github", "repository", "repo", "pull", "request", "branch", "commit"),
}


def _expand_query_tokens(query: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
    expanded = set(tokens)
    for canonical, group in _SYNONYM_GROUPS.items():
        if tokens & set(group):
            expanded.add(canonical)
            expanded.update(group)
    return expanded


def _tool_kind(name: str) -> str:
    if name == "task":
        return "delegation"
    if name == "run_ci_investigation_workflow":
        return "workflow"
    if name == "verify_task_evidence":
        return "verification"
    if name in {"retrieve_repository_evidence", "inspect_repository_stack", "diagnose_ci_iac_k8s", "discover_agent_tools"}:
        return "repository_read"
    if name in {"draft_governed_plan", "execute_governed_plan_step", "propose_plan_changes"}:
        return "plan"
    if name in {"execute_approved_github_pr", "prepare_github_change_proposal_tool"}:
        return "github_write"
    if name.startswith("inspect_github") or name.startswith("inspect_jenkins"):
        return "ci_read"
    if "connector" in name or "knowledge" in name:
        return "connector"
    return "tool"


def _message_status(result: object) -> tuple[str, str]:
    content = str(result.content or "") if isinstance(result, ToolMessage) else str(result or "")
    parsed: object = None
    try:
        parsed = json.loads(content)
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        status = str(parsed.get("status") or "").lower()
        if status in {"blocked", "denied", "failed", "error", "unavailable", "cancelled"}:
            return ("cancelled" if status == "cancelled" else "failed"), content
        if parsed.get("error"):
            return "failed", content
    lowered = content.lower()
    if '"status": "blocked"' in lowered or '"status": "error"' in lowered or '"status": "denied"' in lowered:
        return "failed", content
    return "completed", content


def _document_handoff_from_result(result: object, content: str, call_id: str) -> dict | None:
    from foundation.agent_runtime.document_handoff import parse_document_handoff

    handoff_content: object = content
    if isinstance(result, Command) and isinstance(result.update, dict):
        messages = result.update.get("messages", [])
        if isinstance(messages, list):
            message = next((item for item in reversed(messages)
                            if isinstance(item, ToolMessage) and item.tool_call_id == call_id), None)
            if message is not None:
                handoff_content = message.content
    return parse_document_handoff(handoff_content)


SEARCHES = 6  # the most any useful answer needed; one that found nothing went through every tool until its limit


class ProgressiveTools(AgentMiddleware):
    def __init__(self, ctx, registered, *, broad=False):
        self.ctx, self.registered, self.broad = ctx, registered, broad
        self._instance_id = next(_SCOPE_SEQUENCE)
        self._fallback_disclosed: dict[tuple[Any, ...], tuple[str, ...]] = {}
        self.lock = threading.RLock()
        self._searches: dict[tuple[Any, ...], int] = {}
        self.measurements = []
        self.filtered_by_context = False
        self.asked_again = False

        @tool
        def discover_agent_tools(query: Annotated[str, Field(max_length=200)] = "",
                                 names: Annotated[list[str], Field(max_length=4)] | None = None,
                                 offset: Annotated[int, Field(ge=0, le=1000)] = 0) -> str:
            """Find scoped typed engineering tools by objective or exact name; page with offset. Returns at most four tools, then their schemas become callable."""
            self.check_authority()
            tokens = _expand_query_tokens(query)
            available = self.available()
            candidates = [name for name in available if not names or name in names]
            candidates.sort(key=lambda name: (-len(tokens & set(re.findall(
                r"[a-z0-9]+", name.lower() + " " + available[name].description.lower()))), name))
            selected = candidates[offset:offset + 4]
            scope_key = self._scope_key()
            state_map, state_lock = self._disclosure_store()
            with state_lock:
                self._searches[scope_key] = self._searches.get(scope_key, 0) + 1
                accumulated = list(state_map.get(scope_key, ()))
                for name in selected:
                    if name not in accumulated:
                        accumulated.append(name)
                state_map[scope_key] = tuple(accumulated)
            # The framework supplies exact schemas on the next request, avoiding
            # duplicate full schemas in both tool output and request.tools.
            return json.dumps({"tools": [{"name": name, "description": available[name].description[:240]}
                                         for name in selected], "next_offset": offset + 4 if offset + 4 < len(candidates) else None})

        self.tool = discover_agent_tools

    def _disclosure_store(self) -> tuple[dict[tuple[Any, ...], tuple[str, ...]], Any]:
        invocation = _INVOCATION_SCOPE.get()
        if invocation is not None:
            return invocation.disclosure, invocation.lock
        return self._fallback_disclosed, self.lock

    def _scope_key(self) -> tuple[Any, ...]:
        invocation = _INVOCATION_SCOPE.get()
        if invocation is not None:
            base: tuple[Any, ...] = ("invocation", invocation.scope_id, self._instance_id)
        else:
            thread_token = _thread_token()
            try:
                task = asyncio.current_task()
            except Exception:
                task = None
            if task is not None:
                base = ("task", _task_token(task), thread_token, self._instance_id)
            else:
                base = ("thread", thread_token, self._instance_id)
        delegated = current_delegated_identity()
        if delegated is not None:
            return (*base, "delegated", delegated.delegation_id, delegated.specialist_name)
        return (*base, "root")

    @property
    def disclosed(self) -> list[str]:
        """Compatibility view of disclosure state for the current invocation scope."""
        state_map, state_lock = self._disclosure_store()
        with state_lock:
            return list(state_map.get(self._scope_key(), ()))

    def check_authority(self):
        if self.ctx.run_control:
            self.ctx.run_control.check(force=True)
        if self.ctx.current_kill_switch() == "emergency_halt" or (
            self.ctx.authority_fn is not None and not self.ctx.authority_fn()
        ):
            raise PermissionError("Current run access is unavailable.")

    def available(self):
        result = dict(self.registered)
        if drafting_blocked(self.ctx):
            result.pop("draft_governed_plan", None)
        if self.ctx.repo_revoked:
            for name in CORE:
                result.pop(name, None)
        # Scoped connector descriptors disappear when every captured offer has
        # been revoked. Invocation still applies its exact current grant policy.
        if self.ctx.connector_reads and not any(offer.available() for offer in self.ctx.connector_reads.values()):
            for name in ("discover_connector_reads", "inspect_connector_read", "invoke_connector_read", "propose_connector_mutation"):
                result.pop(name, None)
        return result

    def prepare_model_request(self, request):
        self.check_authority()
        available = self.available()
        scope_key = self._scope_key()
        state_map, state_lock = self._disclosure_store()
        with state_lock:
            selected = set(available) if self.broad else CORE | ALWAYS_CORE | set(state_map.get(scope_key, ()))
        selected &= set(available)
        selected |= {DISCOVERY} | FRAMEWORK
        if self._searches.get(scope_key, 0) >= SEARCHES:
            selected.discard(DISCOVERY)
        if "draft_governed_plan" in available and self.ctx.plan_wanted:
            selected.add("draft_governed_plan")
        if "draft_governed_plan" in available and _PLAN_REQUEST.search(str(getattr(self.ctx, "turn_question", "") or "")):
            selected.add("draft_governed_plan")
        if "propose_plan_changes" in available:  # registered only while an approved plan is waiting
            selected.add("propose_plan_changes")
        # Intersect with each agent's registered tools, preserving specialist
        # scope even when sharing a parent discovery/allowance context.
        offered = list(request.tools) if self.broad else [item for item in request.tools if getattr(item, "name", None) in selected]
        if "propose_plan_changes" in available:
            # Helpers cannot save changes, so delegating this work only loses it.
            offered = [item for item in offered if getattr(item, "name", None) != "task"]
        offered = [item.model_copy(update={"description": _READ_FILE_SCOPE})
                   if isinstance(item, BaseTool) and item.name == "read_file" else item for item in offered]
        schemas = [convert_to_openai_tool(item) for item in offered]
        self.measurements.append({"names": [item["function"]["name"] for item in schemas],
                                  "schema_bytes": len(json.dumps(schemas, ensure_ascii=False).encode("utf-8"))})
        return request.override(tools=offered)

    def wrap_model_call(self, request, handler):
        self.check_authority()
        request = request if self.filtered_by_context else self.prepare_model_request(request)
        response = handler(request)
        # Some models repeat their earlier answer after the approval, so nothing is saved. They are asked once more.
        said = response.result[-1] if getattr(response, "result", None) else None
        offered, reminder = {getattr(item, "name", None) for item in request.tools or []}, ""
        if self.ctx.plan_awaiting_changes:
            if ("propose_plan_changes" in offered and not self.ctx.changes_saved
                    and _PREPARE_CHANGES.search(self.ctx.turn_question or "")):
                reminder = ("No file changes are saved yet, so the user has nothing to review. The plan is already "
                            "approved. Call propose_plan_changes now with every file of the plan.")
        elif self.ctx.plan_wanted and "draft_governed_plan" in offered and not self.ctx.drafted_plans:
            # Without the request in it, the model took this text for the user's message and asked what to change.
            reminder = (f"The user asked for this change to the project's files: \"{self.ctx.turn_question}\"\nThere is no "
                        "plan to approve yet. Call draft_governed_plan for exactly this change now. Ask a question instead "
                        "only if the request can be read in two very different ways.")
        if reminder and isinstance(said, AIMessage) and not said.tool_calls and not self.asked_again:
            self.asked_again = True
            return handler(request.override(messages=[*request.messages, said, HumanMessage(f"[MercurivOps] {reminder}")]))
        return response

    def wrap_tool_call(self, request, handler):
        self.check_authority()
        name = request.tool_call["name"]
        raw_call_id = str(request.tool_call.get("id", ""))
        call_id = hashlib.sha256(raw_call_id.encode()).hexdigest()[:16]
        args = request.tool_call.get("args") or {}
        delegated = current_delegated_identity()
        specialist = delegated.specialist_name if delegated is not None else (args.get("subagent_type") if name == "task" else None)
        delegation_id = delegated.delegation_id if delegated is not None else None
        parent_run_id = delegated.parent_run_id if delegated is not None else (getattr(self.ctx.run_control, "run_id", None) or self.ctx.workspace_id)
        child_task_id = delegated.child_task_id if delegated is not None else raw_call_id
        if name == "task" and not delegation_id and specialist:
            delegation_id = "del_" + hashlib.sha256(f"{parent_run_id}:{child_task_id}:{specialist}".encode()).hexdigest()[:16]
        control = self.ctx.run_control
        base_payload = {
            "name": name,
            "call_id": call_id,
            "kind": _tool_kind(name),
            "specialist": specialist,
            "delegation_id": delegation_id,
            "child_task_id": child_task_id,
            "parent_run_id": parent_run_id,
        }
        if name == "task":
            base_payload["child_task"] = safe_text(str(args.get("description") or ""), limit=240)
        if delegated is not None:
            base_payload["permitted_tools"] = sorted(delegated.permitted_tools)

        def emit_event(kind: str, extra: dict[str, Any]) -> None:
            if control:
                control.emit(kind, {**base_payload, **extra})

        if delegated is not None:
            if delegated.workspace_id != str(self.ctx.workspace_id) or name not in delegated.permitted_tools:
                reason = (
                    "Delegated identity workspace mismatch."
                    if delegated.workspace_id != str(self.ctx.workspace_id)
                    else f"Tool '{name}' is outside delegated authority."
                )
                self.ctx.record(
                    name,
                    {"allowed": False, "reason": reason},
                    {
                        "parent_run_id": delegated.parent_run_id,
                        "child_task_id": delegated.child_task_id,
                        "delegation_id": delegated.delegation_id,
                        "specialist": delegated.specialist_name,
                    },
                )
                emit_event("tool_failed", {
                    "status": "blocked", "policy_decision": "denied", "summary": reason,
                    "duration_ms": 0, "evidence_ref": f"tool:{call_id}",
                })
                return ToolMessage(
                    content=json.dumps({"status": "blocked", "reason": reason}),
                    tool_call_id=request.tool_call["id"],
                )
        if name in self.registered and name not in self.available():
            capability = args.get("capability_id")
            audit_name = (capability if isinstance(capability, str) and capability in self.ctx.connector_reads
                          else "connector.invoke_read") if name == "invoke_connector_read" else name
            self.ctx.record(audit_name, {"allowed": False, "reason": "Current capability unavailable."})
            denial = {"status": "blocked", "reason": "Current capability unavailable"}
            if name == "draft_governed_plan" and drafting_blocked(self.ctx):
                denial = drafting_refusal(self.ctx)  # says what to do instead
            if name == "discover_connector_reads":
                denial["capabilities"] = []
            emit_event("tool_failed", {
                "status": "blocked", "policy_decision": "denied", "summary": "Current capability unavailable",
                "duration_ms": 0, "evidence_ref": f"tool:{call_id}",
            })
            return ToolMessage(content=json.dumps(denial), tool_call_id=request.tool_call["id"])
        start = time.monotonic()
        if name == "task":
            emit_event("delegation_started", {"status": "started", "policy_decision": "allowed"})
        emit_event("tool_started", {"status": "started", "policy_decision": "allowed"})
        try:
            result = handler(request)
        except BaseException as exc:
            duration = int((time.monotonic() - start) * 1000)
            if name == "task":
                record = {
                    "delegation_id": delegation_id,
                    "parent_run_id": parent_run_id,
                    "child_task_id": child_task_id,
                    "specialist": specialist,
                    "status": "failed",
                    "duration_ms": duration,
                    "child_task": base_payload.get("child_task"),
                    "error_type": type(exc).__name__,
                    "permitted_tools": list(SPECIALIST_CONTRACTS.get(specialist or "", {}).get("permitted_tools", ())),
                    "evidence_refs": [f"tool:{call_id}"],
                }
                self.ctx.add_delegation_record(record)
                emit_event("delegation_failed", {
                    "status": "failed", "duration_ms": duration, "reason": type(exc).__name__,
                    "summary": f"Delegation failed: {type(exc).__name__}", "evidence_ref": f"tool:{call_id}",
                })
            emit_event("tool_failed", {
                "status": "failed", "duration_ms": duration, "reason": type(exc).__name__,
                "summary": f"Tool failed: {type(exc).__name__}", "evidence_ref": f"tool:{call_id}",
            })
            raise
        duration = int((time.monotonic() - start) * 1000)
        if name == "read_file" and isinstance(result, ToolMessage) and str(result.content).startswith("Error: permission denied"):
            result = result.model_copy(update={"content": json.dumps({"status": "blocked", "reason": _READ_FILE_SCOPE})})
        outcome_status, content = _message_status(result)
        record_entry = next(
            (entry for entry in reversed(self.ctx.tool_log)
             if entry.get("tool_name") == name or entry.get("tool") == name),
            None,
        )
        explicitly_denied = record_entry is not None and record_entry.get("allowed") is False
        if explicitly_denied:
            outcome_status = "failed"
        policy_decision = "denied" if explicitly_denied else ("blocked" if outcome_status in {"failed", "cancelled"} else "allowed")
        summary = safe_text(content, limit=240)
        evidence_ref = f"tool:{call_id}"
        if name == "task":
            delegation_status = "completed" if outcome_status == "completed" else "failed"
            record = {
                "delegation_id": delegation_id,
                "parent_run_id": parent_run_id,
                "child_task_id": child_task_id,
                "specialist": specialist,
                "status": delegation_status,
                "duration_ms": duration,
                "child_task": base_payload.get("child_task"),
                "result_summary": summary,
                "permitted_tools": list(SPECIALIST_CONTRACTS.get(specialist or "", {}).get("permitted_tools", ())),
                "policy_constraints": ["no_credential_inheritance", "scoped_tools_only"],
                "evidence_refs": [evidence_ref],
            }
            document_handoff = _document_handoff_from_result(result, content, call_id)
            if document_handoff:
                record["document_handoff"] = document_handoff
            self.ctx.add_delegation_record(record)
            emit_event(
                "delegation_completed" if delegation_status == "completed" else "delegation_failed",
                {
                    "status": delegation_status, "duration_ms": duration, "summary": summary,
                    "evidence_ref": evidence_ref,
                },
            )
        else:
            self.ctx.add_receipt({
                "type": "tool",
                "name": name,
                "call_id": call_id,
                "kind": base_payload["kind"],
                "status": outcome_status,
                "policy_decision": policy_decision,
                "specialist": specialist,
                "delegation_id": delegation_id,
                "duration_ms": duration,
                "evidence_ref": evidence_ref,
            })
        emit_event(
            "tool_completed" if outcome_status == "completed" else "tool_failed",
            {
                "status": outcome_status,
                "policy_decision": policy_decision,
                "duration_ms": duration,
                "summary": summary,
                "evidence_ref": evidence_ref,
            },
        )
        if control:
            # Completion means the handler returned, not independent verification
            # or approval of a consequential external operation.
            control.check()
        return result
