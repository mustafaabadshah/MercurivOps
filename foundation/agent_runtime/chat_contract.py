"""Versioned Chat Execution Event Contract shared by backend traces and frontend parser.

The contract is additive over the existing SSE/runtime event format. Every
persisted and streamed runtime event carries ``contract_version`` while legacy
delta/evidence/meta/plan/interrupt/done events remain supported.
"""
from __future__ import annotations

from typing import Any

from foundation import github

CHAT_EVENT_CONTRACT_VERSION = "m41.chat.v1"

# Run lifecycle
RUN_EVENTS = {
    "run_started",
    "run_resumed",
    "run_completed",
    "run_failed",
    "run_cancelled",
}
# Planning
PLAN_EVENTS = {"plan_created", "plan_updated", "plan_approval_required"}
# Delegation
DELEGATION_EVENTS = {
    "delegation_started",
    "delegation_completed",
    "delegation_failed",
}
# Tool lifecycle & discovery
TOOL_EVENTS = {
    "tool_started",
    "tool_completed",
    "tool_failed",
    "discover_capabilities",
    "discover_agent_tools",
}
# Verification
VERIFICATION_EVENTS = {"verification_started", "verification_completed"}
# Interrupts / managed authentication phases
INTERRUPT_EVENTS = {
    "interrupt",
    "approval_required",
    "auth_required",
    "auth_pending",
    "connected",
    "grant_required",
    "granted",
    "account_selection_required",
    "resumed",
    "completed",
    "cancelled",
    "failed",
    "managed_phase",
}
# Workflow / P7 investigation results
WORKFLOW_EVENTS = {
    "workflow_started",
    "workflow_investigation_result",
    "workflow_completed",
    "workflow_failed",
}
# Assistant text (persisted stream deltas are intentionally excluded)
ASSISTANT_EVENTS = {"assistant_snapshot", "assistant_delta", "assistant_final"}

CONTRACT_EVENT_TYPES = (
    RUN_EVENTS
    | PLAN_EVENTS
    | DELEGATION_EVENTS
    | TOOL_EVENTS
    | VERIFICATION_EVENTS
    | INTERRUPT_EVENTS
    | WORKFLOW_EVENTS
    | ASSISTANT_EVENTS
)

# Existing runtime streaming events stay valid.
LEGACY_RUNTIME_EVENTS = {
    "response_delta",
    "response_snapshot",
    "cancellation_requested",
    "model_selected",
    "run_interrupted",
}

UNPERSISTED_RUNTIME_EVENTS = {"response_delta", "response_snapshot"}


def safe_text(value: str, *, limit: int = 4000) -> str:
    text = str(value)
    if not github.is_safe_model_answer(text):
        return "[Sensitive content withheld]"
    return text[:limit]


def sanitize_payload(value: Any, *, depth: int = 0, limit: int = 4000) -> Any:
    """Recursively bound and sanitize event payloads without dropping structure."""
    if depth > 8:
        return "[Truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return safe_text(value, limit=limit)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:80]:
            key_s = safe_text(str(key), limit=120)
            # Never propagate raw credential-shaped keys/values.
            lowered = key_s.lower()
            if any(token in lowered for token in ("password", "secret", "api_key", "apikey", "authorization", "access_token", "refresh_token", "credential")):
                out[key_s] = "[Redacted]"
            else:
                out[key_s] = sanitize_payload(item, depth=depth + 1, limit=limit)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, depth=depth + 1, limit=limit) for item in list(value)[:80]]
    if hasattr(value, "model_dump"):
        try:
            return sanitize_payload(value.model_dump(mode="json"), depth=depth + 1, limit=limit)
        except Exception:  # pragma: no cover - defensive
            return safe_text(str(value), limit=limit)
    return safe_text(str(value), limit=limit)


def build_event(
    *,
    run_id: str,
    sequence: int,
    kind: str,
    payload: Any,
    timestamp_ms: int,
) -> dict[str, Any]:
    return {
        "contract_version": CHAT_EVENT_CONTRACT_VERSION,
        "run_id": run_id,
        "sequence": sequence,
        "type": kind,
        "timestamp_ms": timestamp_ms,
        "payload": sanitize_payload(payload if payload is not None else {}),
    }


def serialize_turn_result(result: Any, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Serialize the complete AgentTurnResult for durable AgentRun.result_json."""
    data: dict[str, Any] = {
        "contract_version": CHAT_EVENT_CONTRACT_VERSION,
        "answer": safe_text(getattr(result, "answer", "") or "", limit=20000),
        "thread_id": getattr(result, "thread_id", None),
        "runtime_engine": getattr(result, "runtime_engine", None),
        "interrupted": bool(getattr(result, "interrupted", False)),
        "interrupt_payload": sanitize_payload(getattr(result, "interrupt_payload", None)),
        "tool_calls": sanitize_payload(list(getattr(result, "tool_calls", []) or [])),
        "delegations": list(getattr(result, "delegations", []) or []),
        "delegation_records": sanitize_payload(list(getattr(result, "delegation_records", []) or [])),
        "drafted_plans": sanitize_payload(list(getattr(result, "drafted_plans", []) or [])),
        "status_events": [safe_text(str(item), limit=500) for item in (getattr(result, "status_events", []) or [])],
        "usage_summary": sanitize_payload(getattr(result, "usage_summary", {}) or {}),
        "rate_limited": bool(getattr(result, "rate_limited", False)),
        "run_id": getattr(result, "run_id", None),
        "cancelled": bool(getattr(result, "cancelled", False)),
        "verification_status": getattr(result, "verification_status", None),
        "verification_reasons": list(getattr(result, "verification_reasons", []) or []),
        "verification_checks": sanitize_payload(list(getattr(result, "verification_checks", []) or [])),
        "unverified_claims": list(getattr(result, "unverified_claims", []) or []),
        "workflow_results": sanitize_payload(list(getattr(result, "workflow_results", []) or [])),
        "model_mode": getattr(result, "model_mode", None),
        "task_contract": sanitize_payload(getattr(result, "task_contract", None)),
    }
    if extra:
        data.update(sanitize_payload(extra))
    return data


def parse_event_type(raw: str) -> str:
    """Map legacy runtime/SDK events onto the M41 contract vocabulary."""
    aliases = {
        "approval_required": "approval_required",
        "run_interrupted": "run_interrupted",
        "response_snapshot": "assistant_snapshot",
    }
    return aliases.get(raw, raw)
