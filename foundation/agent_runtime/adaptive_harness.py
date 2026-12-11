"""Architecture v3.1 Adaptive Agent Harness, Working Memory, Resource Meter & External Backend Contract."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from foundation import github
from foundation.agent_runtime.specialists import UNTRUSTED_DATA_RULE
from foundation.agent_runtime.turn_budget import TurnBudget

HarnessProfile = Literal["ADAPTIVE", "STRUCTURED", "WORKFLOW", "BASELINE_LEGACY"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class HarnessProfileConfig(BaseModel):
    profile: HarnessProfile
    enable_specialists: bool = False
    require_explicit_plan: bool = False
    compact_discovery_default: bool = True
    strategy_note: str = ""


def select_harness_profile(
    *,
    requested_profile: HarnessProfile | None = None,
    task_type: str = "general",
    model_tier: Literal["frontier", "standard", "compact", "unknown"] = "unknown",
) -> HarnessProfileConfig:
    """Select an internal cognitive harness profile without altering authorization boundaries."""
    if requested_profile is not None:
        prof = requested_profile
    elif task_type in {"runbook", "workflow", "compliance", "scheduled"}:
        prof = "WORKFLOW"
    elif model_tier == "frontier":
        prof = "ADAPTIVE"
    else:
        # Conservative default for unknown or compact models (ADR-03)
        prof = "STRUCTURED"

    if prof == "ADAPTIVE":
        return HarnessProfileConfig(
            profile="ADAPTIVE",
            enable_specialists=False,
            require_explicit_plan=False,
            compact_discovery_default=True,
            strategy_note="Model-driven tool & strategy selection within deterministic governance.",
        )
    if prof == "WORKFLOW":
        return HarnessProfileConfig(
            profile="WORKFLOW",
            enable_specialists=True,
            require_explicit_plan=True,
            compact_discovery_default=True,
            strategy_note="Deterministic stage dependencies enforced for repeatable engineering workflows.",
        )
    if prof == "BASELINE_LEGACY":
        return HarnessProfileConfig(
            profile="BASELINE_LEGACY",
            enable_specialists=True,
            require_explicit_plan=True,
            compact_discovery_default=False,
            strategy_note="Legacy v3.0 baseline profile for comparative evaluation.",
        )
    return HarnessProfileConfig(
        profile="STRUCTURED",
        enable_specialists=True,
        require_explicit_plan=False,
        compact_discovery_default=True,
        strategy_note="Structured checklist & verification reminders for reliable execution.",
    )


def build_system_prompt_for_profile(profile: HarnessProfile, *, extra_context: str = "") -> str:
    """Build compact, security-preserving system prompt tailored to the selected harness profile."""
    core_security = (
        "You are MercurivOps, an engineering and DevOps assistant.\n"
        "Deterministic invariants:\n"
        "- Never fabricate file paths, commits, test outputs, or external effects.\n"
        "- External mutations require explicit human approval through platform gateways.\n"
        "- Respect Emergency Halt and revoked grants immediately.\n"
        + UNTRUSTED_DATA_RULE
    )
    if profile == "ADAPTIVE":
        guidance = "Choose only relevant capabilities and tools for the user's request; skip unrelated stages."
    elif profile == "WORKFLOW":
        guidance = "Follow the required workflow stages and verify each prerequisite before proceeding."
    elif profile == "BASELINE_LEGACY":
        guidance = (
            "1. Investigate first using retrieve_repository_evidence, inspect_repository_stack, or diagnose_ci_iac_k8s.\n"
            "2. Delegate specialized work to subagents when appropriate.\n"
            "3. State-mutating actions MUST go through draft_governed_plan and await human approval."
        )
    else:
        guidance = (
            "Checklist: (1) Inspect authorized evidence first, (2) Use working memory for multi-step notes, "
            "(3) Propose exact changes for human approval before mutations."
        )
    prompt = f"{core_security}\n{guidance}"
    if extra_context.strip():
        prompt = f"{prompt}\n{extra_context.strip()}"
    return prompt


class WorkingMemoryEntry(BaseModel):
    note_id: str
    kind: Literal["objective", "finding", "hypothesis", "next_action", "evidence_ref"]
    content: str
    evidence_ref: str | None = None
    updated_at: str = Field(default_factory=_now_iso)


class AgentWorkingMemory(BaseModel):
    """Agent-managed task context (Category 1) separated from authoritative governance (Category 5)."""

    memory_id: str
    workspace_id: str
    project_id: str
    conversation_id: str | None = None
    thread_id: str
    revision: int = 1
    authoritative: Literal[False] = False
    untrusted_note_warning: str = "Working memory is non-authoritative agent scratchpad; verify claims against receipts."
    entries: list[WorkingMemoryEntry] = Field(default_factory=list)
    updated_at: str = Field(default_factory=_now_iso)

    MAX_ENTRIES: int = 32
    MAX_BYTES: int = 16_384

    def add_or_update(
        self,
        *,
        kind: Literal["objective", "finding", "hypothesis", "next_action", "evidence_ref"],
        content: str,
        note_id: str | None = None,
        evidence_ref: str | None = None,
    ) -> WorkingMemoryEntry:
        clean = content.strip()
        if not clean:
            raise ValueError("Working memory content cannot be empty.")
        if not github.safe_text(clean):
            raise ValueError("Credential pattern rejected from working memory.")
        if len(clean.encode("utf-8")) > 2048:
            raise ValueError("Single working memory note exceeds 2048 bytes.")
        if note_id:
            for idx, existing in enumerate(self.entries):
                if existing.note_id == note_id:
                    updated = WorkingMemoryEntry(note_id=note_id, kind=kind, content=clean, evidence_ref=evidence_ref)
                    self.entries[idx] = updated
                    self._check_bounds()
                    self.revision += 1
                    self.updated_at = _now_iso()
                    return updated
        if len(self.entries) >= self.MAX_ENTRIES:
            raise ValueError(f"Working memory entry limit ({self.MAX_ENTRIES}) reached.")
        entry = WorkingMemoryEntry(note_id=note_id or f"wm_{uuid.uuid4().hex[:8]}", kind=kind, content=clean, evidence_ref=evidence_ref)
        self.entries.append(entry)
        self._check_bounds()
        self.revision += 1
        self.updated_at = _now_iso()
        return entry

    def remove(self, note_id: str) -> bool:
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.note_id != note_id]
        if len(self.entries) != before:
            self.revision += 1
            self.updated_at = _now_iso()
            return True
        return False

    def _check_bounds(self) -> None:
        total = len(json.dumps([e.model_dump(mode="json") for e in self.entries]).encode("utf-8"))
        if total > self.MAX_BYTES:
            raise ValueError(f"Working memory total size exceeds {self.MAX_BYTES} bytes.")


class ResourceMeterSnapshot(BaseModel):
    remaining_model_calls: int
    remaining_tool_calls: int
    remaining_delegations: int
    remaining_turn_seconds: float
    working_memory_entries: int = 0
    observed_tokens: int | None = None
    estimated_cost_usd: str | None = None
    cost_classification: Literal["observed", "estimated", "unknown"] = "unknown"


def capture_resource_meter(
    budget: TurnBudget | None,
    *,
    working_memory: AgentWorkingMemory | None = None,
    observed_tokens: int | None = None,
) -> ResourceMeterSnapshot:
    if budget is None:
        return ResourceMeterSnapshot(
            remaining_model_calls=0,
            remaining_tool_calls=0,
            remaining_delegations=0,
            remaining_turn_seconds=0.0,
            working_memory_entries=len(working_memory.entries) if working_memory else 0,
            observed_tokens=observed_tokens,
        )
    return ResourceMeterSnapshot(
        remaining_model_calls=budget.model_calls,
        remaining_tool_calls=budget.tool_calls,
        remaining_delegations=budget.delegations,
        remaining_turn_seconds=round(budget.remaining_time(), 2),
        working_memory_entries=len(working_memory.entries) if working_memory else 0,
        observed_tokens=observed_tokens,
        cost_classification="observed" if observed_tokens is not None else "unknown",
    )


class DelegationRequest(BaseModel):
    delegation_id: str
    parent_run_id: str
    workspace_id: str
    project_id: str
    objective: str
    allowed_capabilities: list[str] = Field(default_factory=list)
    max_tool_calls: int = 6
    deadline_seconds: float = 30.0


class ExternalAgentBackendContract(BaseModel):
    """Provider-neutral contract for optional isolated external agent backends (ADR-12)."""

    backend_id: Literal["deep_agents", "freehand_isolated", "codex", "opencode", "openhands"]
    workspace_id: str
    project_id: str
    allowed_capabilities: list[str] = Field(default_factory=list)
    isolation_mode: Literal["in_process_governed", "isolated_container", "local_agent_sandbox"] = "in_process_governed"
    credentials_exposed_to_backend: Literal[False] = False
    requires_external_verification: Literal[True] = True
    max_tool_calls: int = 16
    deadline_seconds: float = 60.0
    contract_digest: str = ""

    def compute_digest(self) -> str:
        payload = self.model_dump(exclude={"contract_digest"})
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
