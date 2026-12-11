"""Governed Mage pipeline-run execution.

Proposal -> trusted approval -> authoritative dispatch-time revalidation -> controlled
trigger -> independent observation -> durable receipt. The trigger token is treated as a
credential and is never persisted in proposals or receipts.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from foundation.v3.mage_engineering import MageAdapter, MageIdentity

MAGE_EXECUTE_OP = "mage.pipeline.run"
MAGE_TRIGGER_PROVIDER = "mage_trigger"
MAGE_POLICY_REVISION = "mage.exec.policy.v1"
MAGE_READ_OPS = frozenset({"mage.pipeline.list", "mage.pipeline.inspect", "mage.pipeline.runs.list"})

_ID = r"^[0-9A-Za-z_-]{1,64}$"
_SCHED = r"^[0-9]{1,20}$"


class StrictExecModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MageRuntimeVariable(StrictExecModel):
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
    value: str = Field(max_length=120)


class MageRunVariables(StrictExecModel):
    variables: list[MageRuntimeVariable] = Field(default_factory=list, max_length=10)

    def as_dict(self) -> dict[str, str]:
        return {v.name: v.value for v in self.variables}


class MageExecutionProposal(StrictExecModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    actor_id: str
    connection_id: str
    connection_revision: int
    pipeline_uuid: str = Field(pattern=_ID)
    schedule_id: str = Field(pattern=_SCHED)
    pipeline_content_digest: str
    requirements_revision: int
    artifact_bundle_id: str | None = None
    artifact_applicable: bool = False
    requires_artifact: bool = False
    execution_target: Literal["reviewed_provider_pipeline", "generated_artifact"] = "reviewed_provider_pipeline"
    runtime_variables: MageRunVariables = Field(default_factory=MageRunVariables)
    grant_id: str
    connection_owner_id: str | None = None
    connection_credential_version: int | None = None
    policy_revision: str = MAGE_POLICY_REVISION
    digest: str = ""
    created_at: int = Field(default_factory=lambda: int(time.time()))

    def compute_digest(self) -> str:
        payload = self.model_dump(mode="json", exclude={"digest", "created_at"})
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class MageApprovalEnvelope(StrictExecModel):
    approval_digest: str
    approved_by: str
    approver_role: str
    approved_at: int
    expires_at: int


class MageRunReceipt(StrictExecModel):
    operation_id: str
    workspace_id: str
    project_id: str
    proposal_digest: str
    pipeline_uuid: str
    schedule_id: str
    provider_run_id: str | None = None
    accepted: bool = False
    state: Literal["EXECUTED", "FAILED", "BLOCKED", "RECONCILIATION_REQUIRED", "DUPLICATE_SUPPRESSED"]
    observed_state: str | None = None
    verified: bool = False
    unreconciled: bool = False
    failure_reason: str | None = None
    created_at: int = Field(default_factory=lambda: int(time.time()))


def prepare_mage_execution_proposal(
    *,
    workspace_id: str,
    project_id: str,
    actor_id: str,
    connection_id: str,
    connection_revision: int,
    pipeline_uuid: str,
    schedule_id: str,
    pipeline_content_digest: str,
    requirements_revision: int,
    grant_id: str,
    variables: dict[str, str] | None = None,
    artifact_bundle_id: str | None = None,
    artifact_applicable: bool = False,
    requires_artifact: bool = False,
    execution_target: str = "reviewed_provider_pipeline",
    connection_owner_id: str | None = None,
    connection_credential_version: int | None = None,
) -> MageExecutionProposal:
    if not re.fullmatch(_ID, pipeline_uuid):
        raise ValueError("Invalid Mage pipeline identifier.")
    if not re.fullmatch(_SCHED, schedule_id):
        raise ValueError("Invalid Mage schedule identifier.")
    resolved_vars = [
        MageRuntimeVariable(name=k, value=v) for k, v in sorted((variables or {}).items())
    ]
    proposal = MageExecutionProposal(
        proposal_id=f"mageprop_{hashlib.sha256(f'{connection_id}:{pipeline_uuid}:{schedule_id}:{time.time_ns()}'.encode()).hexdigest()[:12]}",
        workspace_id=workspace_id, project_id=project_id, actor_id=actor_id,
        connection_id=connection_id, connection_revision=connection_revision,
        pipeline_uuid=pipeline_uuid, schedule_id=schedule_id,
        pipeline_content_digest=pipeline_content_digest, requirements_revision=requirements_revision,
        artifact_bundle_id=artifact_bundle_id, artifact_applicable=artifact_applicable,
        requires_artifact=requires_artifact, execution_target=execution_target,
        runtime_variables=MageRunVariables(variables=resolved_vars),
        grant_id=grant_id,
        connection_owner_id=connection_owner_id,
        connection_credential_version=connection_credential_version,
    )
    proposal.digest = proposal.compute_digest()
    return proposal


def issue_mage_approval(
    proposal: MageExecutionProposal,
    *,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str,
    max_autonomy: str,
    now: int | None = None,
    ttl_seconds: int = 900,
    approver_authorized: bool = False,
) -> MageApprovalEnvelope:
    if kill_switch_state != "normal":
        raise PermissionError("Emergency Halt blocks Mage execution approval.")
    if approver_role not in {"owner", "admin"} and not approver_authorized:
        raise PermissionError("Only an owner/admin or the connection owner may approve a Mage execution.")
    if max_autonomy == "L0":
        raise PermissionError("Workspace autonomy L0 disallows consequential Mage execution.")
    ts = now if now is not None else int(time.time())
    return MageApprovalEnvelope(
        approval_digest=proposal.digest, approved_by=approved_by, approver_role=approver_role,
        approved_at=ts, expires_at=ts + ttl_seconds,
    )


def authorize_mage_approver(
    proposal: MageExecutionProposal,
    *,
    approver_id: str,
    approver_role: str | None,
    connection_owner_id: str,
) -> None:
    """Authorize a trusted approver: connection owner or an owner/admin workspace member.

    A member may not approve their own non-owner proposal; the connection owner may
    approve their own owner proposal (existing owner journey).
    """
    if approver_role is None:
        raise PermissionError("Approver is not a workspace member.")
    if approver_id == proposal.actor_id and approver_id != connection_owner_id:
        raise PermissionError("A member cannot approve their own Mage proposal; the connection owner must approve.")
    if approver_role not in {"owner", "admin"} and approver_id != connection_owner_id:
        raise PermissionError("Only the connection owner or a workspace owner may approve a Mage execution.")


def authorize_mage_dispatch(
    proposal: MageExecutionProposal,
    approval: MageApprovalEnvelope,
    *,
    now: int,
    kill_switch_state: str,
    current_connection_revision: int,
    current_content_digest: str,
    current_schedule_pipeline: str,
    grant_allowed: bool,
    artifact_applicable: bool,
    current_policy_revision: str = MAGE_POLICY_REVISION,
) -> None:
    """Deterministic authoritative revalidation immediately before dispatch.

    Raises PermissionError (denied) or ValueError (reconciliation/review required).
    """
    if kill_switch_state != "normal":
        raise PermissionError("Emergency Halt blocks Mage dispatch.")
    if approval.approval_digest != proposal.digest or proposal.digest != proposal.compute_digest():
        raise PermissionError("Approval does not match the reviewed proposal digest.")
    if now > approval.expires_at:
        raise PermissionError("Mage execution approval has expired; fresh review required.")
    if not grant_allowed:
        raise PermissionError("No active Mage execution grant covers this pipeline.")
    if proposal.policy_revision != current_policy_revision:
        raise PermissionError("Execution policy revision changed since review; re-proposal required.")
    if current_connection_revision != proposal.connection_revision:
        raise PermissionError("Connection revision changed since review; re-proposal required.")
    if current_schedule_pipeline != proposal.pipeline_uuid:
        raise PermissionError("Schedule no longer maps to the authorized pipeline.")
    if current_content_digest != proposal.pipeline_content_digest:
        raise PermissionError("Provider pipeline content changed since review; re-proposal required.")
    if proposal.requires_artifact and not artifact_applicable:
        raise PermissionError("Reviewed artifact bundle is not applicable to current requirements (STALE).")


class MageExecutionEngine:
    """Controlled Mage execution transport + independent observation, on the verified adapter."""

    def __init__(self, adapter: MageAdapter):
        self.adapter = adapter

    def pipeline_content_digest(self, connection_id: str, identity: MageIdentity, pipeline_uuid: str) -> str:
        evidence = self.adapter.inspect_pipeline(connection_id, identity, pipeline_uuid)
        if evidence.content_digest:
            return evidence.content_digest
        raw = json.dumps(evidence.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def schedule_pipeline(self, connection_id: str, identity: MageIdentity, schedule_id: str) -> str:
        return self.adapter.inspect_schedule(connection_id, identity, schedule_id)

    def trigger(self, connection_id: str, identity: MageIdentity, schedule_id: str, token: str, variables: dict[str, str]):
        return self.adapter.trigger_pipeline_run(connection_id, identity, schedule_id, token, variables=variables)

    def observe_run(self, connection_id: str, identity: MageIdentity, pipeline_uuid: str, run_id: str):
        for run in self.adapter.pipeline_runs(connection_id, identity, pipeline_uuid):
            if run.pipeline_run_id == run_id:
                return run
        return None
