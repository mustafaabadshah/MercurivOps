"""Deterministic, Temporal-ready durable workflow state machine contract."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum


class WorkflowState(StrEnum):
    CREATED = "CREATED"
    CONTEXT_RESOLVED = "CONTEXT_RESOLVED"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    REQUIRES_INPUT = "REQUIRES_INPUT"
    RECOVERING = "RECOVERING"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"


ALLOWED_TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    WorkflowState.CREATED: frozenset({
        WorkflowState.CONTEXT_RESOLVED, WorkflowState.BLOCKED, WorkflowState.CANCELLED, WorkflowState.FAILED,
    }),
    WorkflowState.CONTEXT_RESOLVED: frozenset({
        WorkflowState.PLANNING, WorkflowState.REQUIRES_INPUT, WorkflowState.BLOCKED, WorkflowState.CANCELLED, WorkflowState.FAILED,
    }),
    WorkflowState.PLANNING: frozenset({
        WorkflowState.AWAITING_APPROVAL, WorkflowState.REQUIRES_INPUT, WorkflowState.BLOCKED, WorkflowState.CANCELLED, WorkflowState.FAILED,
    }),
    WorkflowState.AWAITING_APPROVAL: frozenset({
        WorkflowState.EXECUTING, WorkflowState.CANCELLED, WorkflowState.BLOCKED, WorkflowState.REQUIRES_INPUT,
    }),
    WorkflowState.EXECUTING: frozenset({
        WorkflowState.VERIFYING, WorkflowState.RECOVERING, WorkflowState.PARTIALLY_COMPLETED, WorkflowState.FAILED, WorkflowState.CANCELLED,
    }),
    WorkflowState.RECOVERING: frozenset({
        WorkflowState.EXECUTING, WorkflowState.VERIFYING, WorkflowState.PARTIALLY_COMPLETED, WorkflowState.FAILED, WorkflowState.CANCELLED,
    }),
    WorkflowState.VERIFYING: frozenset({
        WorkflowState.COMPLETED, WorkflowState.PARTIALLY_COMPLETED, WorkflowState.FAILED, WorkflowState.RECOVERING, WorkflowState.CANCELLED,
    }),
    WorkflowState.REQUIRES_INPUT: frozenset({
        WorkflowState.CONTEXT_RESOLVED, WorkflowState.PLANNING, WorkflowState.AWAITING_APPROVAL, WorkflowState.CANCELLED,
    }),
    WorkflowState.BLOCKED: frozenset({
        WorkflowState.CONTEXT_RESOLVED, WorkflowState.PLANNING, WorkflowState.CANCELLED,
    }),
    WorkflowState.PARTIALLY_COMPLETED: frozenset({
        WorkflowState.RECOVERING, WorkflowState.PLANNING, WorkflowState.CANCELLED,
    }),
    WorkflowState.FAILED: frozenset({WorkflowState.RECOVERING, WorkflowState.CANCELLED}),
    WorkflowState.COMPLETED: frozenset(),
    WorkflowState.CANCELLED: frozenset(),
}


class InvalidWorkflowTransition(ValueError):
    """Raised when a workflow attempts an unauthorized or out-of-order state transition."""


@dataclass(frozen=True)
class WorkflowTransitionRecord:
    workflow_id: str
    from_state: WorkflowState
    to_state: WorkflowState
    reason: str
    actor: str
    approval_digest: str | None = None
    timestamp: int = field(default_factory=lambda: int(time.time()))


def transition_workflow(
    *,
    workflow_id: str,
    current: WorkflowState,
    target: WorkflowState,
    reason: str,
    actor: str,
    approval_digest: str | None = None,
) -> WorkflowTransitionRecord:
    """Validate and record a deterministic workflow state transition."""
    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise InvalidWorkflowTransition(
            f"Illegal workflow transition {current.value} -> {target.value} for {workflow_id}."
        )
    if current == WorkflowState.AWAITING_APPROVAL and target == WorkflowState.EXECUTING:
        if not (approval_digest or "").strip():
            raise InvalidWorkflowTransition(
                "Transition AWAITING_APPROVAL -> EXECUTING requires a non-empty approval_digest."
            )
    return WorkflowTransitionRecord(
        workflow_id=workflow_id,
        from_state=current,
        to_state=target,
        reason=reason,
        actor=actor,
        approval_digest=approval_digest,
    )
