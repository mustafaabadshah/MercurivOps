"""Optional Temporal worker adapter bound to MercurivOps deterministic workflow contracts.

No `temporalio` dependency is required at import time so lightweight local dev environments
(8 GB RAM, SQLite) incur zero overhead until Temporal is explicitly enabled.
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any

from foundation.orchestration.workflow_contract import (
    WorkflowState,
    WorkflowTransitionRecord,
    transition_workflow,
)


def temporalio_available() -> bool:
    """Return True when the optional `temporalio` SDK is installed in this environment."""
    return importlib.util.find_spec("temporalio") is not None


@dataclass(frozen=True)
class TemporalWorkerConfig:
    target_host: str = "127.0.0.1:7233"
    namespace: str = "default"
    task_queue: str = "mercurivops-flagship"


class LocalContractWorkflowExecutor:
    """In-memory deterministic executor matching the Temporal activity/signal contract."""

    def __init__(self, *, workflow_id: str, initial: WorkflowState = WorkflowState.CREATED) -> None:
        self.workflow_id = workflow_id
        self.state = initial
        self.history: list[WorkflowTransitionRecord] = []

    def advance(
        self,
        target: WorkflowState,
        *,
        reason: str,
        actor: str,
        approval_digest: str | None = None,
    ) -> WorkflowTransitionRecord:
        record = transition_workflow(
            workflow_id=self.workflow_id,
            current=self.state,
            target=target,
            reason=reason,
            actor=actor,
            approval_digest=approval_digest,
        )
        self.state = target
        self.history.append(record)
        return record

    def snapshot(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "state": self.state.value,
            "engine": "temporal" if temporalio_available() else "local_contract_fallback",
            "transitions": [
                {
                    "from": r.from_state.value,
                    "to": r.to_state.value,
                    "actor": r.actor,
                    "reason": r.reason,
                    "approval_digest": r.approval_digest,
                }
                for r in self.history
            ],
        }
