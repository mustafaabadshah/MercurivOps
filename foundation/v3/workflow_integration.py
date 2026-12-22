"""P7.1 engineering workflow integration service (persistence, authz propagation, offline bridge).

This module deliberately contains no GitHub write execution path. Approval records a
digest-bound human decision only; no branch, commit, or pull request is created here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Protocol

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from foundation.approval_binding import (
    ApprovalBindingError,
    validate_approval_actor,
)
from foundation.trusted_principal import (
    PrincipalTrustError,
    VerifiedHumanPrincipal,
    require_verified_human_principal,
    verify_human_principal,
)
from foundation.store import (
    AgentRun,
    AuditEvent,
    ChatMessage,
    Conversation,
    ConversationWorkflowLink,
    EngineeringWorkflowAuditEventRecord,
    EngineeringWorkflowRunRecord,
    Project,
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    WorkspaceControl,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    MANAGED_GITHUB_TOOL_SCHEMAS,
    ComposioDenied,
)
from foundation.v3.engineering_workflow import (
    DEFAULT_APPROVAL_OPERATIONS,
    EngineeringWorkflowError,
    FirstEngineeringWorkflowResult,
    WorkflowAuditEvent,
    issue_workflow_approval,
    run_first_engineering_workflow,
    verify_workflow_audit_chain,
)
from foundation.v3.github_engineering import (
    GitHubChangeProposal,
    redact_ci_logs,
    validate_safe_repo_path,
)
from foundation.v3.ci_investigation import (
    CIInvestigationError,
    COMPOSIO_SOURCE,
    M50_SOURCE,
    MANAGED_EVIDENCE_MODE,
    P73_CONTRACT_VERSION,
    compute_investigation_digest,
    derive_p73_view_fields,
    discover_candidate_workflow_runs,
    resolve_managed_investigation_binding,
    run_ci_investigation,
    serialize_investigation_result_ids,
)
from foundation.v3.composio_routes import READ_OP
from foundation.v3.execution_plan import (
    PlanIntegrityError,
    assert_transition,
    persist_plan_revision,
    plans_for_workflow_view,
    verify_approval_plan_binding,
)

logger = logging.getLogger(__name__)

WRITE_EXECUTION_DISABLED: dict[str, Any] = {
    "enabled": False,
    "reason": "P7_1_WRITE_EXECUTION_DISABLED",
}
DEFAULT_OBJECTIVE = "Investigate the failing CI run and prepare a minimal verified fix."
DEFAULT_LEASE_SECONDS = 300
CAPABILITY_GAP_CI_JOB_LOGS = "CAPABILITY_GAP_CI_JOB_LOGS"
MANAGED_REPO_PREFIX = "github-repository:managed:"
_MANAGED_REPO_RE = re.compile(r"^github-repository:managed:([1-9][0-9]*)$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,256}$")
# JSON clients lose precision above 2^53 - 1; 64-bit GitHub run IDs must remain decimal strings.
MAX_SAFE_JSON_INTEGER = 9_007_199_254_740_991
MAX_RUN_ID_LENGTH = 64
_DECIMAL_RUN_ID_RE = re.compile(r"^[1-9][0-9]*$")


def normalize_workflow_run_id(raw: Any) -> str | None:
    """Validate a GitHub workflow run ID and return its canonical decimal string.

    Decimal strings are preserved exactly with no numeric coercion. Legacy positive
    integers are accepted only within the JS safe-integer range; unsafe integers are
    rejected instead of being silently rounded. Booleans, floats, zero, negative values,
    and non-decimal text are rejected.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise WorkflowIntegrationError(
            "run_id must be a positive decimal integer string.",
            status_code=422,
            code="INVALID_RUN_ID",
        )
    if isinstance(raw, int):
        if raw <= 0 or raw > MAX_SAFE_JSON_INTEGER:
            raise WorkflowIntegrationError(
                "run_id must be a positive decimal integer string; unsafe numeric run IDs are rejected.",
                status_code=422,
                code="INVALID_RUN_ID",
            )
        return str(raw)
    if isinstance(raw, str):
        if len(raw) > MAX_RUN_ID_LENGTH or not _DECIMAL_RUN_ID_RE.fullmatch(raw):
            raise WorkflowIntegrationError(
                "run_id must be a positive decimal integer string (no leading zeros, signs, or separators).",
                status_code=422,
                code="INVALID_RUN_ID",
            )
        return raw
    raise WorkflowIntegrationError(
        "run_id must be a positive decimal integer string.",
        status_code=422,
        code="INVALID_RUN_ID",
    )


class WorkflowIntegrationError(RuntimeError):
    """Structured, fail-closed workflow integration error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 409,
        code: str = "WORKFLOW_ERROR",
        workflow_id: str | None = None,
        failure_stage: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)
        self.code = code
        self.workflow_id = workflow_id
        self.failure_stage = failure_stage
        self.details = dict(details or {})


def _from_ci_error(
    exc: CIInvestigationError, *, workflow_id: str | None = None
) -> WorkflowIntegrationError:
    return WorkflowIntegrationError(
        exc.message,
        status_code=exc.status_code,
        code=exc.code,
        workflow_id=workflow_id,
        failure_stage=exc.failure_stage,
        details=dict(exc.details),
    )



def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _now_ts() -> int:
    return int(time.time())


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _redact(value: str, max_bytes: int = 500) -> str:
    cleaned, _count, _truncated = redact_ci_logs(value, max_bytes=max_bytes)
    return cleaned


def _sanitize_detail(detail: Any) -> Any:
    if isinstance(detail, str):
        return _redact(detail)
    if isinstance(detail, bool) or detail is None or isinstance(detail, (int, float)):
        return detail
    if isinstance(detail, (list, tuple)):
        return [_sanitize_detail(item) for item in detail[:100]]
    if isinstance(detail, dict):
        out: dict[str, Any] = {}
        for key, value in list(detail.items())[:100]:
            out[_redact(str(key))[:120]] = _sanitize_detail(value)
        return out
    return _redact(str(detail))


class WorkflowManagedEvidenceBridge:
    """Narrow bridge between the P7.1 workflow and Composio managed read-only tools.

    Capabilities are derived from the existing allowlist/schema constants. No raw HTTP,
    meta-tool, or direct API fallback exists in this bridge.
    """

    CAPABILITY_NEEDS: tuple[tuple[str, str], ...] = (
        ("repository_metadata", "GITHUB_GET_A_REPOSITORY"),
        ("workflow_runs", "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"),
        ("workflow_jobs", "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN"),
        ("commit_read", "GITHUB_GET_A_COMMIT"),
        ("repository_content", "GITHUB_GET_REPOSITORY_CONTENT"),
        ("pull_requests", "GITHUB_LIST_PULL_REQUESTS"),
    )

    def capability_report(self) -> dict[str, Any]:
        capabilities: list[dict[str, Any]] = []
        for need, slug in self.CAPABILITY_NEEDS:
            capabilities.append(
                {
                    "need": need,
                    "tool_slug": slug,
                    "available": bool(
                        slug in ALLOWED_GITHUB_READ_TOOLS and slug in MANAGED_GITHUB_TOOL_SCHEMAS
                    ),
                    "managed_capability_available": bool(
                        slug in ALLOWED_GITHUB_READ_TOOLS and slug in MANAGED_GITHUB_TOOL_SCHEMAS
                    ),
                    "fallback_allowed": False,
                    "bypass_allowed": False,
                }
            )
        gaps = [
            {
                "need": "ci_job_logs",
                "code": CAPABILITY_GAP_CI_JOB_LOGS,
                "available": False,
                "managed_capability_available": False,
                "tool_slug": None,
                "fallback_allowed": False,
                "bypass_allowed": False,
                "message": (
                    "Composio managed read-only GitHub tools do not provide CI job logs. "
                    "Raw HTTP, meta-tools, and direct API fallback are forbidden."
                ),
            }
        ]
        return {
            "source": "composio_managed_github_read_only",
            "evidence_retrieval_source": "m50_github_engine",
            "managed_execution_used": False,
            "allowlist": sorted(ALLOWED_GITHUB_READ_TOOLS),
            "schema_tools": sorted(MANAGED_GITHUB_TOOL_SCHEMAS.keys()),
            "excluded_meta_tools": sorted(EXCLUDED_META_TOOLS),
            "policy_aligned": bool(
                set(ALLOWED_GITHUB_READ_TOOLS) == set(MANAGED_GITHUB_TOOL_SCHEMAS.keys())
                and not (set(ALLOWED_GITHUB_READ_TOOLS) & set(EXCLUDED_META_TOOLS))
            ),
            "capabilities": capabilities,
            "capability_gaps": gaps,
        }

    def authorize_tool(self, tool_slug: Any) -> str:
        if (
            not isinstance(tool_slug, str)
            or tool_slug in EXCLUDED_META_TOOLS
            or tool_slug not in ALLOWED_GITHUB_READ_TOOLS
            or tool_slug not in MANAGED_GITHUB_TOOL_SCHEMAS
        ):
            raise WorkflowIntegrationError(
                f"Managed tool '{tool_slug}' is blocked by MercurivOps governance.",
                status_code=403,
                code="COMPOSIO_TOOL_DENIED",
                details={"fallback_allowed": False, "bypass_allowed": False},
            )
        return tool_slug

    def execute_managed_read(
        self,
        adapter: Any,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        tool_slug: str,
        arguments: dict[str, Any],
        authorized_repository_full_name: str,
        expected_repository_id: int,
        bound_identity: Any = None,
        repo_revoked: bool = False,
        kill_switch_state: str = "normal",
        authorization_epoch_valid: bool = True,
    ) -> dict[str, Any]:
        self.authorize_tool(tool_slug)
        if repo_revoked:
            raise WorkflowIntegrationError(
                "Repository grant is revoked.",
                status_code=403,
                code="REPOSITORY_REVOKED",
            )
        if kill_switch_state == "emergency_halt":
            raise WorkflowIntegrationError(
                "Global emergency halt is active; managed reads are blocked.",
                status_code=403,
                code="WORKSPACE_EMERGENCY_HALT",
            )
        if not authorization_epoch_valid:
            raise WorkflowIntegrationError(
                "Authorization state epoch is stale; cached session use is denied.",
                status_code=409,
                code="AUTHORIZATION_STATE_EPOCH_MISMATCH",
            )
        try:
            return adapter.execute_governed_tool(
                workspace_id=workspace_id,
                user_id=user_id,
                connected_account_id=connected_account_id,
                tool_slug=tool_slug,
                arguments=arguments,
                authorized_repository_full_name=authorized_repository_full_name,
                expected_repository_id=expected_repository_id,
                bound_identity=bound_identity,
            )
        except ComposioDenied as exc:
            raise WorkflowIntegrationError(
                _redact(str(exc), max_bytes=300),
                status_code=403,
                code="COMPOSIO_TOOL_DENIED",
            ) from None


@dataclass
class WorkflowDependencies:
    github_engine_for: Callable[..., tuple[Any, int, int, str, str | None]]
    audit_recorder: Callable[..., Any] | None = None
    verify_workspace_chain: Callable[[Any, str], dict[str, Any]] | None = None
    app_state: Any = None


@dataclass
class ResolvedWorkflowContext:
    repository_row: Repository
    source_row: ProjectSourceRecord | None
    engine: Any
    installation_id: int
    github_repository_id: int
    repository_full_name: str
    base_commit: str | None
    source_root: Path
    proposer: Any
    managed: Any = None
    evidence_mode: str = "m50"


def _workspace_control(db, workspace_id: str) -> dict[str, str]:
    ctrl = db.get(WorkspaceControl, workspace_id)
    if ctrl is None:
        return {"kill_switch_state": "normal", "max_autonomy": "L2"}
    return {"kill_switch_state": ctrl.kill_switch_state, "max_autonomy": ctrl.max_autonomy}


def _fallback_audit(
    db,
    workspace_id: str,
    actor_id: str,
    action: str,
    target: str,
    decision: str,
    detail: str,
    *,
    receipt_json: str | None = None,
) -> None:
    ts = _now_ts()
    last = db.scalar(
        select(AuditEvent)
        .where(AuditEvent.workspace_id == workspace_id)
        .order_by(AuditEvent.id.desc())
        .limit(1)
    )
    prev_hash = last.event_hash if last else ("0" * 64)
    safe_detail = _redact(detail, max_bytes=500)
    payload = f"{prev_hash}|{workspace_id}|{actor_id}|{action}|{target}|{decision}|{safe_detail}|{ts}"
    event_hash = hashlib.sha256(payload.encode()).hexdigest()
    db.add(
        AuditEvent(
            workspace_id=workspace_id,
            actor_id=actor_id,
            action=action,
            conversation_id=None,
            receipt_json=receipt_json,
            target=target,
            decision=decision,
            detail=safe_detail,
            recorded_at=ts,
            prev_hash=prev_hash,
            event_hash=event_hash,
        )
    )


def _record_audit(
    deps: WorkflowDependencies,
    db,
    workspace_id: str,
    actor_id: str,
    action: str,
    target: str,
    decision: str,
    detail: str,
    *,
    receipt_json: str | None = None,
) -> None:
    recorder = deps.audit_recorder or _fallback_audit
    recorder(
        db,
        workspace_id,
        actor_id,
        action,
        target,
        decision,
        _redact(detail, max_bytes=500),
        receipt_json=receipt_json,
    )


def _record_denial(
    deps: WorkflowDependencies,
    db,
    workspace_id: str,
    actor_id: str,
    action: str,
    target: str,
    detail: str,
) -> None:
    try:
        _record_audit(deps, db, workspace_id, actor_id, action, target, "denied", detail)
        db.commit()
    except Exception:  # noqa: BLE001 - denial audit must not mask the primary failure
        db.rollback()


def _load_events(db, workflow_id: str) -> list[EngineeringWorkflowAuditEventRecord]:
    return list(
        db.scalars(
            select(EngineeringWorkflowAuditEventRecord)
            .where(EngineeringWorkflowAuditEventRecord.workflow_id == workflow_id)
            .order_by(EngineeringWorkflowAuditEventRecord.sequence.asc())
        ).all()
    )


def _event_model(row: EngineeringWorkflowAuditEventRecord) -> WorkflowAuditEvent:
    try:
        detail = json.loads(row.detail_json or "{}")
    except ValueError:
        detail = {}
    return WorkflowAuditEvent(
        sequence=row.sequence,
        stage=row.stage,
        status=row.status,
        recorded_at=row.recorded_at,
        detail=detail if isinstance(detail, dict) else {},
        prev_digest=row.prev_digest,
        event_digest=row.event_digest,
    )


def _append_event_row(
    db,
    row: EngineeringWorkflowRunRecord,
    events: list[EngineeringWorkflowAuditEventRecord],
    *,
    stage: str,
    status: str,
    detail: dict[str, Any],
    recorded_at: str | None = None,
    sanitize: bool = True,
) -> EngineeringWorkflowAuditEventRecord:
    safe_detail = _sanitize_detail(detail) if sanitize else detail
    sequence = (events[-1].sequence + 1) if events else 1
    prev_digest = events[-1].event_digest if events else ("0" * 64)
    recorded_at = recorded_at or _now_iso()
    payload = {
        "sequence": sequence,
        "stage": stage,
        "status": status,
        "recorded_at": recorded_at,
        "detail": safe_detail,
        "prev_digest": prev_digest,
    }
    event_digest = _sha256_text(_canonical_json(payload))
    rec = EngineeringWorkflowAuditEventRecord(
        id=f"wfe_{uuid.uuid4().hex[:16]}",
        workspace_id=row.workspace_id,
        workflow_id=row.id,
        sequence=sequence,
        stage=stage,
        status=status,
        recorded_at=recorded_at,
        detail_json=_canonical_json(safe_detail),
        prev_digest=prev_digest,
        event_digest=event_digest,
    )
    db.add(rec)
    events.append(rec)
    return rec


def _append_orchestrator_events(
    db,
    row: EngineeringWorkflowRunRecord,
    events: list[EngineeringWorkflowAuditEventRecord],
    fresh_events: list[WorkflowAuditEvent] | list[dict[str, Any]],
) -> None:
    for item in fresh_events or []:
        event = item if isinstance(item, WorkflowAuditEvent) else WorkflowAuditEvent.model_validate(item)
        _append_event_row(
            db,
            row,
            events,
            stage=event.stage,
            status=event.status,
            detail=dict(event.detail),
            recorded_at=event.recorded_at,
            sanitize=False,
        )


def _audit_history(events: list[EngineeringWorkflowAuditEventRecord]) -> list[dict[str, Any]]:
    return [
        {
            "id": item.id,
            "sequence": item.sequence,
            "stage": item.stage,
            "status": item.status,
            "recorded_at": item.recorded_at,
            "detail": json.loads(item.detail_json or "{}"),
            "prev_digest": item.prev_digest,
            "event_digest": item.event_digest,
        }
        for item in events
    ]


def _workspace_chain_valid(deps: WorkflowDependencies, db, workspace_id: str) -> bool:
    if deps.verify_workspace_chain is None:
        return True
    try:
        return bool(deps.verify_workspace_chain(db, workspace_id).get("valid"))
    except Exception:  # noqa: BLE001 - verification failure fails closed
        return False


def build_workflow_view(
    row: EngineeringWorkflowRunRecord,
    events: list[EngineeringWorkflowAuditEventRecord],
    *,
    deps: WorkflowDependencies | None = None,
    db: Any = None,
    path: Path | None = None,
) -> dict[str, Any]:
    capability = WorkflowManagedEvidenceBridge().capability_report()
    result: dict[str, Any] = {}
    if row.result_json:
        try:
            parsed = json.loads(row.result_json)
            if isinstance(parsed, dict):
                result = parsed
        except ValueError:
            result = {}
    approval: dict[str, Any] | None = None
    if row.approval_json:
        try:
            parsed = json.loads(row.approval_json)
            if isinstance(parsed, dict):
                approval = parsed
        except ValueError:
            approval = None
    failure: dict[str, Any] | None = None
    if row.failure_json:
        try:
            parsed = json.loads(row.failure_json)
            if isinstance(parsed, dict):
                failure = parsed
        except ValueError:
            failure = None

    evidence_files = []
    for item in result.get("evidence_files", []) or []:
        if isinstance(item, dict):
            evidence_files.append(
                {
                    **item,
                    "retrieved_via": "m50_github_engine",
                    "managed_capability_available": False,
                }
            )
    jobs = []
    for item in result.get("jobs", []) or []:
        if isinstance(item, dict):
            jobs.append({**item, "retrieved_via": "m50_github_engine"})

    evidence = {
        "source": "m50_github_engine",
        "retrieval_source": "m50_github_engine",
        "provenance": {
            "evidence_retrieved_via": "m50_github_engine",
            "evidence_retrieval_source": "m50_github_engine",
            "managed_execution_used": False,
            "managed_capability_used": False,
            "managed_execute_called": False,
            "provenance_status": "available",
        },
        "repository": result.get("repository"),
        "failing_run": result.get("failing_run"),
        "jobs": jobs,
        "log_excerpt": result.get("log_excerpt"),
        "log_redacted_count": result.get("log_redacted_count"),
        "log_truncated": result.get("log_truncated"),
        "triage": result.get("triage"),
        "files": evidence_files,
        "managed_capabilities": capability["capabilities"],
        "capability_gaps": capability["capability_gaps"],
    }
    proposal = result.get("github_proposal") if isinstance(result.get("github_proposal"), dict) else None
    proposed_changes = None
    if result:
        proposed_changes = {
            "root_cause": result.get("root_cause"),
            "explanation": result.get("explanation"),
            "confidence": result.get("confidence"),
            "proposed_edits": result.get("proposed_edits", []),
            "patch": result.get("patch"),
            "unified_diff": (result.get("patch") or {}).get("unified_diff"),
            "proposal": proposal,
            "proposal_id": row.proposal_id,
            "proposal_digest": row.proposal_digest,
            "base_branch": (proposal or {}).get("base_branch"),
            "base_commit": (proposal or {}).get("base_commit"),
            "target_branch": (proposal or {}).get("target_branch"),
            "approval_operations": result.get("approval_operations")
            or list(DEFAULT_APPROVAL_OPERATIONS),
        }
    test_verification = {
        "baseline_command": result.get("baseline_command"),
        "validation_command": result.get("validation_command"),
        "verification": result.get("verification"),
        "workspace_mode": result.get("workspace_mode"),
        "workspace_base_revision": result.get("workspace_base_revision"),
    }
    event_models = [_event_model(item) for item in events]
    chain_valid = verify_workflow_audit_chain(event_models) if event_models else True
    workspace_valid = (
        _workspace_chain_valid(deps, db, row.workspace_id)
        if deps is not None and db is not None
        else None
    )
    audit_history = _audit_history(events)
    plan_fields: dict[str, Any] = {
        "execution_plan": None,
        "plan_revisions": [],
        "latest_plan_revision": 0,
        "latest_plan_digest": None,
    }
    if db is not None:
        try:
            plan_fields.update(plans_for_workflow_view(db, row))
        except PlanIntegrityError as exc:
            raise WorkflowIntegrationError(
                exc.message,
                status_code=409,
                code=exc.code,
                workflow_id=row.id,
            ) from None
        plan_fields.setdefault("latest_plan_digest", None)
    raw_model_metadata = result.get("model_metadata") if isinstance(result.get("model_metadata"), dict) else {}
    raw_proposer_meta = raw_model_metadata.get("proposer") if isinstance(raw_model_metadata.get("proposer"), dict) else {}
    model_authorization = {
        key: raw_proposer_meta.get(key)
        for key in (
            "offline",
            "offline_quality_label",
            "live_calls",
            "authorization_mode",
            "proposal_permission",
            "live_provider_authorization",
        )
        if key in raw_proposer_meta
    } or None
    repository = {
        "repository_record_id": row.repository_record_id,
        "github_repository_id": row.github_repository_id,
        "installation_id": row.installation_id,
        "full_name": row.repository_full_name,
    }
    if result.get("contract_version") == P73_CONTRACT_VERSION:
        base_p73_fields = derive_p73_view_fields(result, row=row, capability=capability)
        p73_provenance = base_p73_fields["evidence"]["provenance"]
        m50_block = p73_provenance.get("m50_github_engine")
        log_source = None
        if isinstance(m50_block, dict) and m50_block.get("used") is True:
            log_source = m50_block.get("source") or M50_SOURCE
        else:
            evidence_log_source = base_p73_fields["evidence"].get("log_retrieval_source")
            if isinstance(evidence_log_source, str) and evidence_log_source in {M50_SOURCE, COMPOSIO_SOURCE, "unavailable"}:
                log_source = evidence_log_source
        p73_capability = {
            **capability,
            "evidence_retrieval_source": p73_provenance.get("evidence_retrieved_via"),
            "log_retrieval_source": log_source,
            "managed_execution_used": p73_provenance.get("managed_execution_used"),
            "provenance_status": p73_provenance.get("provenance_status"),
            "p7_3_investigation": True,
        }
        p73_fields = derive_p73_view_fields(result, row=row, capability=p73_capability)
        return {
            "workflow_id": row.id,
            "workspace_id": row.workspace_id,
            "project_id": row.project_id,
            "status": row.status,
            "objective": row.objective,
            "repository": {
                **repository,
                "base_commit": result.get("commit_sha"),
                "base_branch": result.get("base_branch"),
            },
            "created_by": row.created_by,
            "created_by_role": row.created_by_role,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "attempt": row.attempt,
            "state_revision": int(getattr(row, "state_revision", 1) or 1),
            "resumed_at": row.resumed_at,
            "lease_expires_at": row.lease_expires_at,
            "write_execution": dict(WRITE_EXECUTION_DISABLED),
            "write_execution_enabled": False,
            "proposal_id": row.proposal_id,
            "proposal_digest": row.proposal_digest,
            "approval_digest": row.approval_digest,
            "approval": approval,
            "evidence": p73_fields["evidence"],
            "proposed_changes": p73_fields["proposed_changes"],
            "test_verification": p73_fields["test_verification"],
            "capability_report": p73_capability,
            "capability_gaps": p73_capability["capability_gaps"],
            "managed_capabilities": p73_capability["capabilities"],
            "failure": failure,
            "audit_history": audit_history,
            "audit": {
                "events": audit_history,
                "chain_valid": chain_valid,
                "workspace_chain_valid": workspace_valid,
            },
            "result": serialize_investigation_result_ids(result),
            "contract_version": P73_CONTRACT_VERSION,
            "investigation": p73_fields["investigation"],
            "evidence_gaps": p73_fields["evidence_gaps"],
            "model_authorization": model_authorization,
            **plan_fields,
        }
    return {
        "workflow_id": row.id,
        "workspace_id": row.workspace_id,
        "project_id": row.project_id,
        "status": row.status,
        "objective": row.objective,
        "repository": repository,
        "created_by": row.created_by,
        "created_by_role": row.created_by_role,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "attempt": row.attempt,
        "state_revision": int(getattr(row, "state_revision", 1) or 1),
        "resumed_at": row.resumed_at,
        "lease_expires_at": row.lease_expires_at,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "write_execution_enabled": False,
        "proposal_id": row.proposal_id,
        "proposal_digest": row.proposal_digest,
        "approval_digest": row.approval_digest,
        "approval": approval,
        "evidence": evidence,
        "proposed_changes": proposed_changes,
        "test_verification": test_verification,
        "capability_report": capability,
        "capability_gaps": capability["capability_gaps"],
        "managed_capabilities": capability["capabilities"],
        "failure": failure,
        "audit_history": audit_history,
        "audit": {
            "events": audit_history,
            "chain_valid": chain_valid,
            "workspace_chain_valid": workspace_valid,
        },
        "result": result or None,
        "model_authorization": model_authorization,
        **plan_fields,
    }


def _summary_view(row: EngineeringWorkflowRunRecord) -> dict[str, Any]:
    capability = WorkflowManagedEvidenceBridge().capability_report()
    return {
        "workflow_id": row.id,
        "workspace_id": row.workspace_id,
        "project_id": row.project_id,
        "status": row.status,
        "objective": row.objective,
        "repository": {
            "repository_record_id": row.repository_record_id,
            "github_repository_id": row.github_repository_id,
            "installation_id": row.installation_id,
            "full_name": row.repository_full_name,
        },
        "created_by": row.created_by,
        "created_by_role": row.created_by_role,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "attempt": row.attempt,
        "state_revision": int(getattr(row, "state_revision", 1) or 1),
        "proposal_id": row.proposal_id,
        "proposal_digest": row.proposal_digest,
        "approval_digest": row.approval_digest,
        "failure": json.loads(row.failure_json) if row.failure_json else None,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "write_execution_enabled": False,
        "capability_gaps": capability["capability_gaps"],
    }


def normalize_start_payload(payload: dict[str, Any]) -> dict[str, Any]:
    objective_raw = payload.get("objective")
    if objective_raw is None:
        objective = DEFAULT_OBJECTIVE
    else:
        if not isinstance(objective_raw, str):
            raise WorkflowIntegrationError(
                "objective must be a string.", status_code=422, code="INVALID_OBJECTIVE"
            )
        objective = objective_raw.strip()
        if not objective or len(objective) > 2000:
            raise WorkflowIntegrationError(
                "objective must be 1..2000 characters.",
                status_code=422,
                code="INVALID_OBJECTIVE",
            )
    run_id = normalize_workflow_run_id(payload.get("run_id"))
    base_branch = payload.get("base_branch")
    if base_branch is not None:
        if not isinstance(base_branch, str) or not _BRANCH_RE.match(base_branch) or ".." in base_branch:
            raise WorkflowIntegrationError(
                "base_branch is not a safe branch name.",
                status_code=422,
                code="INVALID_BASE_BRANCH",
            )
    evidence_paths = payload.get("evidence_paths")
    normalized_paths: list[str] | None = None
    if evidence_paths is not None:
        if not isinstance(evidence_paths, list) or len(evidence_paths) > 12:
            raise WorkflowIntegrationError(
                "evidence_paths must contain at most 12 paths.",
                status_code=422,
                code="INVALID_EVIDENCE_PATHS",
            )
        normalized_paths = []
        for raw_path in evidence_paths:
            if not isinstance(raw_path, str):
                raise WorkflowIntegrationError(
                    "evidence_paths entries must be strings.",
                    status_code=422,
                    code="INVALID_EVIDENCE_PATHS",
                )
            try:
                normalized_paths.append(validate_safe_repo_path(raw_path))
            except ValueError as exc:
                raise WorkflowIntegrationError(
                    str(exc), status_code=422, code="INVALID_EVIDENCE_PATHS"
                ) from None
    repository_id = payload.get("repository_id")
    if repository_id is not None:
        if not isinstance(repository_id, str) or not repository_id.strip() or len(repository_id) > 64:
            raise WorkflowIntegrationError(
                "repository_id must be a bounded internal repository identifier.",
                status_code=422,
                code="INVALID_REPOSITORY_ID",
            )
        repository_id = repository_id.strip()
    return {
        "objective": objective,
        "run_id": run_id,
        "base_branch": base_branch,
        "evidence_paths": normalized_paths,
        "repository_id": repository_id,
    }


def _repository_sources(db, workspace_id: str, project_id: str) -> list[ProjectSourceRecord]:
    return list(
        db.scalars(
            select(ProjectSourceRecord).where(
                ProjectSourceRecord.workspace_id == workspace_id,
                ProjectSourceRecord.project_id == project_id,
            )
        ).all()
    )


def _source_matches_repo(source: ProjectSourceRecord, repo: Repository) -> bool:
    if source.stale:
        return False
    if source.source_type == "github_account_repository":
        match = _MANAGED_REPO_RE.match(source.resource_id or "")
        if match:
            return int(match.group(1)) == int(repo.github_id)
        return False
    if source.source_type == "git_repository":
        label = (source.label or "").strip().lower()
        return bool(label and label == repo.name.strip().lower())
    return False


def _project_repo_candidates(
    db, workspace_id: str, project_id: str
) -> tuple[list[Repository], ProjectSourceRecord | None, list[ProjectSourceRecord]]:
    project = db.get(Project, project_id)
    if project is None or project.workspace_id != workspace_id:
        raise WorkflowIntegrationError(
            "Project not found.", status_code=404, code="PROJECT_NOT_FOUND"
        )
    sources = _repository_sources(db, workspace_id, project_id)
    active = next((item for item in sources if item.id == project.active_source_id), None)
    repos = list(
        db.scalars(select(Repository).where(Repository.workspace_id == workspace_id)).all()
    )
    candidate_map: dict[str, Repository] = {}

    def collect(from_sources: list[ProjectSourceRecord]) -> None:
        for source in from_sources:
            for repo in repos:
                if _source_matches_repo(source, repo):
                    candidate_map[repo.id] = repo

    if active is not None:
        collect([active])
    if not candidate_map:
        collect(sources)
    if not candidate_map and project.name:
        label = project.name.strip().lower()
        for repo in repos:
            if repo.name.strip().lower() == label:
                candidate_map[repo.id] = repo
    return list(candidate_map.values()), active, sources


def _validate_source_grant(
    db, workspace_id: str, source: ProjectSourceRecord | None, repo: Repository
) -> None:
    if source is None or source.source_type != "github_account_repository":
        return
    if source.stale:
        raise WorkflowIntegrationError(
            "Project repository source is stale.",
            status_code=409,
            code="PROJECT_SOURCE_STALE",
        )
    match = _MANAGED_REPO_RE.match(source.resource_id or "")
    if match is None or int(match.group(1)) != int(repo.github_id):
        raise WorkflowIntegrationError(
            "Managed repository source does not match the selected repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    connection = (
        db.get(SelfServiceConnectionRecord, source.connection_id, populate_existing=True)
        if source.connection_id
        else None
    )
    if (
        connection is None
        or connection.workspace_id != workspace_id
        or connection.status != "CONNECTED"
    ):
        raise WorkflowIntegrationError(
            "Managed connection is revoked or unavailable.",
            status_code=403,
            code="MANAGED_CONNECTION_REVOKED",
        )
    grant = db.scalar(
        select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.connection_id == source.connection_id,
            ResourceGrantRecord.resource_id == source.resource_id,
            ResourceGrantRecord.status == "ACTIVE",
        )
    )
    if grant is None:
        raise WorkflowIntegrationError(
            "Managed repository grant is revoked or unavailable.",
            status_code=403,
            code="MANAGED_GRANT_REVOKED",
        )


def _git_identity_check(source_root: Path, full_name: str, base_commit: str | None) -> None:
    try:
        head_proc = subprocess.run(
            ["git", "-C", str(source_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if head_proc.returncode != 0:
        return
    head = head_proc.stdout.strip()
    if base_commit and head and head.lower() != base_commit.strip().lower():
        raise WorkflowIntegrationError(
            "Resolved source checkout commit does not match the authorized repository base commit.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    try:
        remote_proc = subprocess.run(
            ["git", "-C", str(source_root), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if remote_proc.returncode != 0:
        return
    remote = remote_proc.stdout.strip()
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", remote)
    if match and match.group(1).lower() != full_name.lower():
        raise WorkflowIntegrationError(
            "Resolved source checkout remote does not match the authorized repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )


def _resolve_source_root(
    db, app_state: Any, *, workspace_id: str, project_id: str, repo: Repository
) -> Path:
    resolver = getattr(app_state, "workflow_source_resolver", None)
    if resolver is None or not callable(resolver):
        raise WorkflowIntegrationError(
            "No authorized local source checkout resolver is configured.",
            status_code=409,
            code="SOURCE_UNAVAILABLE",
        )
    try:
        resolved = resolver(
            db=db,
            workspace_id=workspace_id,
            project_id=project_id,
            repository=repo,
            repository_record_id=repo.id,
            github_repository_id=repo.github_id,
        )
    except WorkflowIntegrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - resolver failure fails closed
        raise WorkflowIntegrationError(
            f"Source resolver failed: {type(exc).__name__}.",
            status_code=409,
            code="SOURCE_UNAVAILABLE",
        ) from None
    if resolved is None or not str(resolved).strip():
        raise WorkflowIntegrationError(
            "No authorized local source checkout is available.",
            status_code=409,
            code="SOURCE_UNAVAILABLE",
        )
    path = Path(str(resolved)).resolve()
    if not path.exists() or not path.is_dir():
        raise WorkflowIntegrationError(
            "Authorized source checkout is not an accessible directory.",
            status_code=409,
            code="SOURCE_UNAVAILABLE",
        )
    return path


def _resolve_proposer(
    app_state: Any,
    *,
    db,
    workspace_id: str,
    project_id: str,
    repo: Repository,
    actor_id: str,
    actor_role: str,
) -> Any:
    factory = getattr(app_state, "workflow_proposer_factory", None)
    if factory is None or not callable(factory):
        raise WorkflowIntegrationError(
            "No authorized workflow model proposer is configured.",
            status_code=409,
            code="MODEL_PROVIDER_NOT_CONFIGURED",
        )
    try:
        proposer = factory(
            db=db,
            workspace_id=workspace_id,
            project_id=project_id,
            repository=repo,
            repository_record_id=repo.id,
            github_repository_id=repo.github_id,
            actor_id=actor_id,
            actor_role=actor_role,
        )
    except WorkflowIntegrationError:
        raise
    except PermissionError as exc:
        decision = getattr(exc, "decision", None)
        raise WorkflowIntegrationError(
            _redact(str(exc), max_bytes=300),
            status_code=403,
            code=str(getattr(exc, "code", None) or "MODEL_NOT_AUTHORIZED"),
            details={"authorization_decision": decision} if isinstance(decision, dict) else None,
        ) from None
    except Exception as exc:  # noqa: BLE001 - proposer setup fails closed without live calls
        raise WorkflowIntegrationError(
            f"Model proposer is unavailable: {type(exc).__name__}.",
            status_code=409,
            code="MODEL_PROVIDER_NOT_CONFIGURED",
        ) from None
    if proposer is None:
        raise WorkflowIntegrationError(
            "No authorized workflow model proposer is available.",
            status_code=409,
            code="MODEL_NOT_AUTHORIZED",
        )
    return proposer


def resolve_workflow_context(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    actor_id: str,
    actor_role: str,
    repository_id: str | None = None,
) -> ResolvedWorkflowContext:
    ctrl = _workspace_control(db, workspace_id)
    if ctrl["kill_switch_state"] == "emergency_halt":
        raise WorkflowIntegrationError(
            "Workspace emergency halt is active; workflows are blocked.",
            status_code=403,
            code="WORKSPACE_EMERGENCY_HALT",
        )
    evidence_mode = str(getattr(app_state, "workflow_evidence_mode", "m50") or "m50").lower()
    if evidence_mode not in {"m50", "managed_only", MANAGED_EVIDENCE_MODE}:
        raise WorkflowIntegrationError(
            "Configured workflow evidence mode is invalid.",
            status_code=409,
            code="EVIDENCE_MODE_INVALID",
        )
    if evidence_mode == "managed_only":
        report = WorkflowManagedEvidenceBridge().capability_report()
        gap = report["capability_gaps"][0]
        raise WorkflowIntegrationError(
            "CI job logs are required but unavailable through Composio managed read-only tools.",
            status_code=409,
            code=CAPABILITY_GAP_CI_JOB_LOGS,
            details={"capability_gap": gap, "fallback_allowed": False, "bypass_allowed": False},
        )

    candidates, active_source, sources = _project_repo_candidates(db, workspace_id, project_id)
    if repository_id:
        repo = db.get(Repository, repository_id)
        if repo is None or repo.workspace_id != workspace_id:
            raise WorkflowIntegrationError(
                "Repository not found.", status_code=404, code="REPOSITORY_NOT_FOUND"
            )
        if repo.revoked:
            raise WorkflowIntegrationError(
                "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
            )
        if candidates and repo.id not in {item.id for item in candidates}:
            raise WorkflowIntegrationError(
                "Selected repository is not bound to this project.",
                status_code=409,
                code="REPOSITORY_NOT_BOUND_TO_PROJECT",
            )
        source_row = next((item for item in sources if _source_matches_repo(item, repo)), active_source if active_source and _source_matches_repo(active_source, repo) else None)
    else:
        if not candidates:
            raise WorkflowIntegrationError(
                "No unambiguous repository is bound to this project.",
                status_code=409,
                code="REPOSITORY_UNAVAILABLE",
            )
        if len(candidates) > 1:
            raise WorkflowIntegrationError(
                "Multiple repositories are bound to this project; select one explicitly.",
                status_code=409,
                code="REPOSITORY_AMBIGUOUS",
            )
        repo = candidates[0]
        if repo.revoked:
            raise WorkflowIntegrationError(
                "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
            )
        source_row = next((item for item in sources if _source_matches_repo(item, repo)), None)
    if evidence_mode == MANAGED_EVIDENCE_MODE:
        managed_sources = [
            item
            for item in sources
            if item.source_type == "github_account_repository" and _source_matches_repo(item, repo)
        ]
        if len(managed_sources) > 1:
            raise WorkflowIntegrationError(
                "Multiple managed repository sources match this repository; explicit resolution required.",
                status_code=409,
                code="REPOSITORY_AMBIGUOUS",
            )
        source_row = managed_sources[0] if managed_sources else None
    _validate_source_grant(db, workspace_id, source_row, repo)

    harness = getattr(app_state, "github_harness", None)
    if harness is not None and getattr(harness, "revoked", False):
        raise WorkflowIntegrationError(
            "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
        )
    try:
        # The controlled in-process GitHub harness is an explicit offline provider used by
        # local/test validation. Resolve it directly without routing through v31 brokered
        # provider credentials (Composio-managed connections store an account reference,
        # not a vaulted GitHub token). Production paths without the harness still require
        # explicit project/account authorization through the existing dependency.
        if harness is not None:
            engine, inst_id, rid, full_name, base_commit = deps.github_engine_for(repo)
        else:
            engine, inst_id, rid, full_name, base_commit = deps.github_engine_for(
                repo,
                db=db,
                workspace_id=workspace_id,
                project_id=project_id,
                actor_id=actor_id,
                actor_role=actor_role,
                operation_id=READ_OP,
            )
    except HTTPException as exc:
        logger.warning(
            "workflow.github_provider_resolution_failed workspace_id=%s project_id=%s status_code=%s error_class=HTTPException",
            workspace_id,
            project_id,
            int(exc.status_code),
        )
        raise WorkflowIntegrationError(
            _redact(str(exc.detail), max_bytes=300),
            status_code=int(exc.status_code),
            code="GITHUB_AUTHORITY_DENIED" if exc.status_code == 403 else "GITHUB_PROVIDER_UNAVAILABLE",
        ) from None
    except WorkflowIntegrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - programming errors are distinct from provider unavailability
        logger.error(
            "workflow.github_provider_resolution_internal_error workspace_id=%s project_id=%s error_class=%s",
            workspace_id,
            project_id,
            type(exc).__name__,
        )
        raise WorkflowIntegrationError(
            "GitHub provider resolution failed due to an internal error.",
            status_code=500,
            code="GITHUB_PROVIDER_INTERNAL_ERROR",
        ) from None
    if int(rid) != int(repo.github_id):
        raise WorkflowIntegrationError(
            "Resolved GitHub repository id does not match the internal repository record.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if int(inst_id) != int(repo.installation_id):
        raise WorkflowIntegrationError(
            "Resolved installation does not match the internal repository record.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if str(full_name).lower() != repo.name.lower():
        raise WorkflowIntegrationError(
            "Resolved repository full name does not match the internal repository record.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if repo.commit and base_commit and repo.commit.lower() != str(base_commit).lower():
        raise WorkflowIntegrationError(
            "Resolved repository base commit does not match the internal repository record.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    source_root = _resolve_source_root(
        db, app_state, workspace_id=workspace_id, project_id=project_id, repo=repo
    )
    _git_identity_check(source_root, str(full_name), str(base_commit) if base_commit else None)
    managed_binding = None
    if evidence_mode == MANAGED_EVIDENCE_MODE:
        try:
            managed_binding = resolve_managed_investigation_binding(
                db,
                app_state,
                workspace_id=workspace_id,
                project_id=project_id,
                source=source_row,
                repo=repo,
                actor_id=actor_id,
                actor_role=actor_role,
                require_adapter=True,
            )
        except CIInvestigationError as exc:
            raise _from_ci_error(exc) from None
    proposer = _resolve_proposer(
        app_state,
        db=db,
        workspace_id=workspace_id,
        project_id=project_id,
        repo=repo,
        actor_id=actor_id,
        actor_role=actor_role,
    )
    return ResolvedWorkflowContext(
        repository_row=repo,
        source_row=source_row,
        engine=engine,
        installation_id=int(inst_id),
        github_repository_id=int(rid),
        repository_full_name=str(full_name),
        base_commit=str(base_commit) if base_commit else None,
        source_root=source_root,
        proposer=proposer,
        managed=managed_binding,
        evidence_mode=evidence_mode,
    )


def _recheck_persisted_repository(
    db, app_state: Any, row: EngineeringWorkflowRunRecord
) -> Repository:
    ctrl = _workspace_control(db, row.workspace_id)
    if ctrl["kill_switch_state"] == "emergency_halt":
        raise WorkflowIntegrationError(
            "Workspace emergency halt is active; workflow actions are blocked.",
            status_code=403,
            code="WORKSPACE_EMERGENCY_HALT",
        )
    repo = db.get(Repository, row.repository_record_id)
    if (
        repo is None
        or repo.workspace_id != row.workspace_id
        or int(repo.github_id) != int(row.github_repository_id)
        or int(repo.installation_id) != int(row.installation_id)
        or repo.name.lower() != row.repository_full_name.lower()
    ):
        raise WorkflowIntegrationError(
            "Persisted repository identity no longer matches the internal repository record.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if repo.revoked:
        raise WorkflowIntegrationError(
            "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
        )
    harness = getattr(app_state, "github_harness", None)
    if harness is not None and getattr(harness, "revoked", False):
        raise WorkflowIntegrationError(
            "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
        )
    candidates, active_source, sources = _project_repo_candidates(
        db, row.workspace_id, row.project_id
    )
    if candidates and repo.id not in {item.id for item in candidates}:
        raise WorkflowIntegrationError(
            "Project repository binding changed since workflow creation.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    source_row = next((item for item in sources if _source_matches_repo(item, repo)), None)
    _validate_source_grant(db, row.workspace_id, source_row, repo)
    return repo


def _proposal_digest(proposal: GitHubChangeProposal) -> str:
    payload = {
        "workspace_id": proposal.workspace_id,
        "project_id": proposal.project_id,
        "repository_id": proposal.repository_id,
        "installation_id": proposal.installation_id,
        "grant_revision": proposal.grant_revision,
        "base_branch": proposal.base_branch,
        "base_commit": proposal.base_commit,
        "target_branch": proposal.target_branch,
        "files": [
            {
                "path": item.path,
                "base": item.expected_base_sha256,
                "proposed": item.proposed_sha256,
            }
            for item in proposal.files
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verify_persisted_proposal(
    row: EngineeringWorkflowRunRecord, result: dict[str, Any]
) -> GitHubChangeProposal:
    raw = result.get("github_proposal")
    if not isinstance(raw, dict) or not row.proposal_id:
        raise WorkflowIntegrationError(
            "Workflow has no persisted proposal.", status_code=409, code="PROPOSAL_MISSING"
        )
    try:
        proposal = GitHubChangeProposal.model_validate(raw)
    except Exception:  # noqa: BLE001 - malformed persisted proposal fails closed
        raise WorkflowIntegrationError(
            "Persisted proposal is malformed.", status_code=409, code="PROPOSAL_INTEGRITY_FAILED"
        ) from None
    if (
        proposal.proposal_id != row.proposal_id
        or proposal.workspace_id != row.workspace_id
        or proposal.project_id != row.project_id
        or int(proposal.repository_id) != int(row.github_repository_id)
        or int(proposal.installation_id) != int(row.installation_id)
        or proposal.repository_name.lower() != row.repository_full_name.lower()
    ):
        raise WorkflowIntegrationError(
            "Persisted proposal scope does not match workflow identity.",
            status_code=409,
            code="PROPOSAL_INTEGRITY_FAILED",
        )
    for item in proposal.files:
        if _sha256_text(item.content) != item.proposed_sha256:
            raise WorkflowIntegrationError(
                "Persisted proposal file hash does not match its content.",
                status_code=409,
                code="PROPOSAL_INTEGRITY_FAILED",
            )
    computed = _proposal_digest(proposal)
    if computed != proposal.proposal_digest or computed != row.proposal_digest:
        raise WorkflowIntegrationError(
            "Persisted proposal digest does not match its contents.",
            status_code=409,
            code="PROPOSAL_DIGEST_MISMATCH",
        )
    return proposal


def _orchestrate(
    app_state: Any,
    row: EngineeringWorkflowRunRecord,
    context: ResolvedWorkflowContext,
    request_data: dict[str, Any],
) -> Any:
    validation_contract = getattr(app_state, "workflow_validation_contract", None)
    if validation_contract is None:
        raise WorkflowIntegrationError(
            "Workflow validation capability contract is not configured.",
            status_code=409,
            code="VALIDATION_CONTRACT_UNAVAILABLE",
            workflow_id=row.id,
        )
    validation_isolation_backend = getattr(app_state, "workflow_validation_isolation_backend", None)
    if context.evidence_mode == MANAGED_EVIDENCE_MODE:
        if context.managed is None:
            raise WorkflowIntegrationError(
                "Managed investigation binding is unavailable; no fallback is permitted.",
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                workflow_id=row.id,
                details={"fallback_allowed": False, "bypass_allowed": False},
            )
        orchestrator = (
            getattr(app_state, "workflow_investigation_orchestrator", None)
            or run_ci_investigation
        )
        kwargs = {
            "workspace_id": row.workspace_id,
            "project_id": row.project_id,
            "engine": context.engine,
            "installation_id": context.installation_id,
            "repository_id": context.github_repository_id,
            "repository_full_name": context.repository_full_name,
            "source_root": context.source_root,
            "proposer": context.proposer,
            "binding": context.managed,
            "objective": request_data.get("objective") or row.objective,
            "base_branch": request_data.get("base_branch"),
            "run_id": request_data.get("run_id"),
            "evidence_paths": request_data.get("evidence_paths"),
            "target_branch": None,
            "validation_contract": validation_contract,
            "validation_isolation_backend": validation_isolation_backend,
            "context_base_commit": context.base_commit,
        }
        workspace_base = getattr(app_state, "workflow_workspace_base_dir", None)
        if workspace_base:
            kwargs["workspace_base_dir"] = workspace_base
        return orchestrator(**kwargs)
    orchestrator = getattr(app_state, "workflow_orchestrator", None) or run_first_engineering_workflow
    kwargs = {
        "workspace_id": row.workspace_id,
        "project_id": row.project_id,
        "engine": context.engine,
        "installation_id": context.installation_id,
        "repository_id": context.github_repository_id,
        "source_root": context.source_root,
        "proposer": context.proposer,
        "objective": request_data.get("objective") or row.objective,
        "base_branch": request_data.get("base_branch"),
        "run_id": request_data.get("run_id"),
        "evidence_paths": request_data.get("evidence_paths"),
        "target_branch": None,
        "validation_contract": validation_contract,
        "validation_isolation_backend": validation_isolation_backend,
    }
    workspace_base = getattr(app_state, "workflow_workspace_base_dir", None)
    if workspace_base:
        kwargs["workspace_base_dir"] = workspace_base
    return orchestrator(**kwargs)


def _failure_code(stage: str, reason: str) -> str:
    if CAPABILITY_GAP_CI_JOB_LOGS in reason or "job logs" in reason.lower():
        return CAPABILITY_GAP_CI_JOB_LOGS
    if "REPOSITORY_IDENTITY_MISMATCH" in reason:
        return "REPOSITORY_IDENTITY_MISMATCH"
    leading_code = re.match(r"^([A-Z][A-Z0-9_]{2,})\s*:", str(reason).strip())
    if leading_code:
        return leading_code.group(1)
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", stage).strip("_").upper() or "ORCHESTRATION"
    return f"WORKFLOW_{normalized}_FAILED"


def _extract_proposer_metadata(result_data: dict[str, Any]) -> dict[str, Any]:
    raw = result_data.get("model_metadata")
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("proposer"), dict):
        return raw["proposer"]
    return raw


def _record_model_authorization(
    db, deps: WorkflowDependencies, row: EngineeringWorkflowRunRecord, result_data: dict[str, Any]
) -> None:
    meta = _extract_proposer_metadata(result_data)
    if not ("proposal_permission" in meta or "live_provider_authorization" in meta):
        return
    permission = meta.get("proposal_permission") if isinstance(meta.get("proposal_permission"), dict) else {}
    live = meta.get("live_provider_authorization") if isinstance(meta.get("live_provider_authorization"), dict) else {}
    receipt = {
        "workflow_id": row.id,
        "proposal_permission": permission,
        "live_provider_authorization": live,
        "offline": bool(meta.get("offline")),
        "offline_quality_label": meta.get("offline_quality_label"),
        "live_calls": bool(meta.get("live_calls")),
    }
    _record_audit(
        deps,
        db,
        row.workspace_id,
        row.created_by,
        "workflow.model_authorization",
        row.id,
        "allowed",
        f"offline={bool(meta.get('offline'))},live_calls={bool(meta.get('live_calls'))},"
        f"proposal_allowed={permission.get('allowed')},live_allowed={live.get('allowed')}",
        receipt_json=json.dumps(receipt, sort_keys=True),
    )


def _persist_plan_and_record(
    db,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    events: list[EngineeringWorkflowAuditEventRecord],
    result_data: dict[str, Any],
    now_ts: int,
) -> dict[str, Any]:
    try:
        record, created, _document = persist_plan_revision(
            db, row, result_data, created_at=now_ts
        )
    except PlanIntegrityError as exc:
        raise WorkflowIntegrationError(
            exc.message,
            status_code=409,
            code=exc.code,
            workflow_id=row.id,
        ) from None
    binding = {
        "plan_id": record.id,
        "plan_revision": record.revision,
        "plan_digest": record.content_digest,
        "parent_plan_id": record.parent_revision_id,
        "plan_revision_created": bool(created),
    }
    _append_event_row(
        db,
        row,
        events,
        stage="plan_revision_created",
        status="OK",
        detail={
            **binding,
            "evidence_digest": record.evidence_digest,
            "diagnosis_digest": record.diagnosis_digest,
            "patch_digest": record.patch_digest,
            "validation_contract_revision": record.validation_contract_revision,
            "immutable": True,
        },
    )
    _record_audit(
        deps,
        db,
        row.workspace_id,
        row.created_by,
        "workflow.plan_revision",
        row.id,
        "allowed",
        f"plan_revision={record.revision},plan_digest={record.content_digest[:16]},immutable=true",
        receipt_json=json.dumps(
            {
                "workflow_id": row.id,
                **binding,
                "evidence_digest": record.evidence_digest,
                "diagnosis_digest": record.diagnosis_digest,
                "patch_digest": record.patch_digest,
                "validation_contract_revision": record.validation_contract_revision,
            },
            sort_keys=True,
        ),
    )
    return binding


def _persist_p73_success(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    context: ResolvedWorkflowContext,
    result: Any,
    lease_token: str,
) -> dict[str, Any]:
    try:
        result_data = result.model_dump(mode="json")
        result_data["workflow_id"] = row.id
        result_data["audit_events"] = []
        result_data["write_execution_enabled"] = False
        investigation_digest = compute_investigation_digest(result_data)
        result_data["investigation_digest"] = investigation_digest
        proposal = getattr(result, "github_proposal", None)
        if proposal is not None:
            if (
                proposal.workspace_id != row.workspace_id
                or proposal.project_id != row.project_id
                or int(proposal.repository_id) != int(row.github_repository_id)
                or int(proposal.installation_id) != int(row.installation_id)
                or proposal.repository_name.lower() != row.repository_full_name.lower()
            ):
                raise WorkflowIntegrationError(
                    "Orchestrator proposal identity does not match workflow repository identity.",
                    status_code=409,
                    code="REPOSITORY_IDENTITY_MISMATCH",
                    workflow_id=row.id,
                    failure_stage="proposal_identity",
                )
            proposal_id: str | None = proposal.proposal_id
            proposal_digest: str | None = proposal.proposal_digest
        else:
            proposal_id = None
            proposal_digest = None
            if list(getattr(result, "approval_operations", []) or []):
                raise WorkflowIntegrationError(
                    "Diagnosis-only investigation must not carry approval operations.",
                    status_code=409,
                    code="INVESTIGATION_INTEGRITY_FAILED",
                    workflow_id=row.id,
                    failure_stage="persistence",
                )
            if list(getattr(result, "proposed_edits", []) or []):
                raise WorkflowIntegrationError(
                    "Unvalidated proposed edits must not be surfaced without a validated proposal.",
                    status_code=409,
                    code="INVESTIGATION_INTEGRITY_FAILED",
                    workflow_id=row.id,
                    failure_stage="persistence",
                )
        fresh_events = list(result.audit_events)
        if not fresh_events or not verify_workflow_audit_chain(fresh_events):
            raise EngineeringWorkflowError(
                "proposal_prepare",
                "Orchestrator returned an invalid workflow audit chain.",
                audit_events=fresh_events,
            )
        now_ts = _now_ts()
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == row.id,
                EngineeringWorkflowRunRecord.workspace_id == row.workspace_id,
                EngineeringWorkflowRunRecord.project_id == row.project_id,
                EngineeringWorkflowRunRecord.status == "RUNNING",
                EngineeringWorkflowRunRecord.lease_token == lease_token,
            )
            .values(
                status="AWAITING_APPROVAL",
                result_json=json.dumps(result_data, ensure_ascii=False, separators=(",", ":")),
                failure_json=None,
                proposal_id=proposal_id,
                proposal_digest=proposal_digest,
                approval_digest=None,
                approval_json=None,
                lease_token=None,
                lease_owner=None,
                lease_expires_at=None,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow lease was lost before result persistence.",
                status_code=409,
                code="WORKFLOW_LEASE_LOST",
                workflow_id=row.id,
            )
        patch_validation = dict(getattr(result, "patch_validation", {}) or {})
        approval_scope = "proposal_review_only" if proposal is not None else "diagnosis_decision_only"
        events = _load_events(db, row.id)
        _append_orchestrator_events(db, row, events, fresh_events)
        _record_model_authorization(db, deps, row, result_data)
        plan_binding = _persist_plan_and_record(db, deps, row, events, result_data, now_ts)
        raw_provenance = result_data.get("provenance")
        provenance = raw_provenance if isinstance(raw_provenance, dict) else {}
        composio_block = provenance.get("composio_managed")
        composio_block = composio_block if isinstance(composio_block, dict) else {}
        m50_block = provenance.get("m50_github_engine")
        m50_block = m50_block if isinstance(m50_block, dict) else {}
        actual_managed_used = provenance.get("managed_execution_used")
        if not isinstance(actual_managed_used, bool):
            actual_managed_used = provenance.get("managed_capability_used")
        if not isinstance(actual_managed_used, bool):
            actual_managed_used = provenance.get("managed_execute_called")
        if not isinstance(actual_managed_used, bool):
            actual_managed_used = composio_block.get("used") if isinstance(composio_block.get("used"), bool) else None
        actual_evidence_source = provenance.get("evidence_retrieved_via")
        if not isinstance(actual_evidence_source, str) or not actual_evidence_source:
            actual_evidence_source = provenance.get("evidence_retrieval_source")
        if not isinstance(actual_evidence_source, str) or not actual_evidence_source:
            actual_evidence_source = None
        actual_log_source = None
        if m50_block.get("used") is True:
            actual_log_source = m50_block.get("source") or M50_SOURCE
        if actual_log_source is None:
            for raw_item in result_data.get("evidence_items") or []:
                if isinstance(raw_item, dict) and raw_item.get("evidence_type") == "ci_log":
                    candidate_source = raw_item.get("retrieval_source")
                    if isinstance(candidate_source, str) and candidate_source:
                        actual_log_source = candidate_source
                    break
        raw_gap_codes = provenance.get("capability_gap_codes")
        actual_gap_codes = (
            [str(code) for code in raw_gap_codes if isinstance(code, str)]
            if isinstance(raw_gap_codes, list)
            else ([CAPABILITY_GAP_CI_JOB_LOGS] if actual_log_source == M50_SOURCE else [])
        )
        _append_event_row(
            db,
            row,
            events,
            stage="workflow_persisted",
            status="AWAITING_APPROVAL",
            detail={
                "contract_version": P73_CONTRACT_VERSION,
                "investigation_digest": investigation_digest,
                "diagnosis_digest": getattr(result, "diagnosis_digest", None),
                "proposal_id": proposal_id,
                "proposal_digest": proposal_digest,
                "approval_scope": approval_scope,
                "patch_status": patch_validation.get("status"),
                "unexecuted": True,
                "write_execution_enabled": False,
                "evidence_retrieval_source": actual_evidence_source,
                "log_retrieval_source": actual_log_source,
                "managed_execution_used": actual_managed_used,
                "provenance_status": provenance.get("provenance_status"),
                "capability_gap_codes": actual_gap_codes,
                **plan_binding,
            },
        )
        receipt = {
            "workflow_id": row.id,
            "contract_version": P73_CONTRACT_VERSION,
            "investigation_digest": investigation_digest,
            "diagnosis_digest": getattr(result, "diagnosis_digest", None),
            "proposal_id": proposal_id,
            "proposal_digest": proposal_digest,
            "approval_scope": approval_scope,
            "write_execution_enabled": False,
            **plan_binding,
        }
        _record_audit(
            deps,
            db,
            row.workspace_id,
            row.created_by,
            "workflow.awaiting_approval",
            row.id,
            "allowed",
            f"investigation_digest={investigation_digest[:16]},proposal={proposal_id or 'none'},write_execution=disabled",
            receipt_json=json.dumps(receipt, sort_keys=True),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except EngineeringWorkflowError as exc:
        db.rollback()
        return _persist_failure(
            db,
            app_state,
            deps,
            row,
            context,
            lease_token,
            exc.stage,
            _failure_code(exc.stage, exc.reason),
            exc.reason,
            list(exc.audit_events),
        )
    except Exception:  # noqa: BLE001 - fail closed on persistence/audit failure
        db.rollback()
        raise WorkflowIntegrationError(
            "Workflow result or audit persistence failed; no approvable result was exposed.",
            status_code=503,
            code="WORKFLOW_PERSISTENCE_FAILED",
            workflow_id=row.id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, row.id)
    if refreshed is None:  # pragma: no cover - defensive
        raise WorkflowIntegrationError(
            "Workflow disappeared after persistence.",
            status_code=503,
            code="WORKFLOW_PERSISTENCE_FAILED",
            workflow_id=row.id,
        )
    events = _load_events(db, row.id)
    return build_workflow_view(refreshed, events, deps=deps, db=db)


def _persist_success(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    context: ResolvedWorkflowContext,
    result: FirstEngineeringWorkflowResult,
    lease_token: str,
) -> dict[str, Any]:
    if getattr(result, "contract_version", None) == P73_CONTRACT_VERSION:
        return _persist_p73_success(db, app_state, deps, row, context, result, lease_token)
    try:
        result_data = result.model_dump(mode="json")
        result_data["workflow_id"] = row.id
        result_data["audit_events"] = []
        proposal = result.github_proposal
        if (
            proposal.workspace_id != row.workspace_id
            or proposal.project_id != row.project_id
            or int(proposal.repository_id) != int(row.github_repository_id)
            or int(proposal.installation_id) != int(row.installation_id)
            or proposal.repository_name.lower() != row.repository_full_name.lower()
        ):
            raise WorkflowIntegrationError(
                "Orchestrator proposal identity does not match workflow repository identity.",
                status_code=409,
                code="REPOSITORY_IDENTITY_MISMATCH",
                workflow_id=row.id,
                failure_stage="proposal_identity",
            )
        fresh_events = list(result.audit_events)
        if not fresh_events or not verify_workflow_audit_chain(fresh_events):
            raise EngineeringWorkflowError(
                "proposal_prepare",
                "Orchestrator returned an invalid workflow audit chain.",
                audit_events=fresh_events,
            )
        now_ts = _now_ts()
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == row.id,
                EngineeringWorkflowRunRecord.workspace_id == row.workspace_id,
                EngineeringWorkflowRunRecord.project_id == row.project_id,
                EngineeringWorkflowRunRecord.status == "RUNNING",
                EngineeringWorkflowRunRecord.lease_token == lease_token,
            )
            .values(
                status="AWAITING_APPROVAL",
                result_json=json.dumps(result_data, ensure_ascii=False, separators=(",", ":")),
                failure_json=None,
                proposal_id=proposal.proposal_id,
                proposal_digest=proposal.proposal_digest,
                approval_digest=None,
                approval_json=None,
                lease_token=None,
                lease_owner=None,
                lease_expires_at=None,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow lease was lost before result persistence.",
                status_code=409,
                code="WORKFLOW_LEASE_LOST",
                workflow_id=row.id,
            )
        events = _load_events(db, row.id)
        _append_orchestrator_events(db, row, events, fresh_events)
        _record_model_authorization(db, deps, row, result_data)
        plan_binding = _persist_plan_and_record(db, deps, row, events, result_data, now_ts)
        _append_event_row(
            db,
            row,
            events,
            stage="workflow_persisted",
            status="AWAITING_APPROVAL",
            detail={
                "proposal_id": proposal.proposal_id,
                "proposal_digest": proposal.proposal_digest,
                "write_execution_enabled": False,
                "evidence_retrieval_source": "m50_github_engine",
                "managed_execution_used": False,
                "capability_gap_codes": [CAPABILITY_GAP_CI_JOB_LOGS],
                **plan_binding,
            },
        )
        _record_audit(
            deps,
            db,
            row.workspace_id,
            row.created_by,
            "workflow.awaiting_approval",
            row.id,
            "allowed",
            f"proposal={proposal.proposal_id},digest={proposal.proposal_digest[:16]},write_execution=disabled",
            receipt_json=json.dumps(
                {
                    "workflow_id": row.id,
                    "proposal_id": proposal.proposal_id,
                    "proposal_digest": proposal.proposal_digest,
                    "write_execution_enabled": False,
                    **plan_binding,
                },
                sort_keys=True,
            ),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except EngineeringWorkflowError as exc:
        db.rollback()
        return _persist_failure(
            db,
            app_state,
            deps,
            row,
            context,
            lease_token,
            exc.stage,
            _failure_code(exc.stage, exc.reason),
            exc.reason,
            list(exc.audit_events),
        )
    except Exception as exc:  # noqa: BLE001 - fail closed on persistence/audit failure
        db.rollback()
        if isinstance(exc, WorkflowIntegrationError):
            raise
        raise WorkflowIntegrationError(
            "Workflow result or audit persistence failed; no approvable result was exposed.",
            status_code=503,
            code="WORKFLOW_PERSISTENCE_FAILED",
            workflow_id=row.id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, row.id)
    if refreshed is None:  # pragma: no cover - defensive
        raise WorkflowIntegrationError("Workflow disappeared after persistence.", status_code=503, code="WORKFLOW_PERSISTENCE_FAILED", workflow_id=row.id)
    events = _load_events(db, row.id)
    return build_workflow_view(refreshed, events, deps=deps, db=db)


def _persist_failure(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    context: ResolvedWorkflowContext | None,
    lease_token: str,
    stage: str,
    code: str,
    reason: str,
    fresh_events: list[WorkflowAuditEvent] | None,
) -> dict[str, Any]:
    safe_reason = _redact(str(reason), max_bytes=1000)
    failure = {"stage": stage, "code": code, "reason": safe_reason}
    now_ts = _now_ts()
    try:
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == row.id,
                EngineeringWorkflowRunRecord.workspace_id == row.workspace_id,
                EngineeringWorkflowRunRecord.project_id == row.project_id,
                EngineeringWorkflowRunRecord.status == "RUNNING",
                EngineeringWorkflowRunRecord.lease_token == lease_token,
            )
            .values(
                status="FAILED",
                result_json=None,
                failure_json=json.dumps(failure, ensure_ascii=False, separators=(",", ":")),
                proposal_id=None,
                proposal_digest=None,
                approval_digest=None,
                approval_json=None,
                lease_token=None,
                lease_owner=None,
                lease_expires_at=None,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow lease was lost before failure persistence.",
                status_code=409,
                code="WORKFLOW_LEASE_LOST",
                workflow_id=row.id,
            )
        events = _load_events(db, row.id)
        if fresh_events:
            _append_orchestrator_events(db, row, events, fresh_events)
        if context is not None and getattr(context, "proposer", None) is not None:
            try:
                describe = context.proposer.describe()
            except Exception:  # noqa: BLE001 - metadata best-effort only
                describe = None
            if isinstance(describe, dict) and (
                "proposal_permission" in describe or "live_provider_authorization" in describe
            ):
                _record_model_authorization(
                    db, deps, row, {"model_metadata": {"proposer": describe}}
                )
        _append_event_row(
            db,
            row,
            events,
            stage="workflow_state_persisted",
            status="FAILED",
            detail={"stage": stage, "code": code, "write_execution_enabled": False},
        )
        _record_audit(
            deps,
            db,
            row.workspace_id,
            row.created_by,
            "workflow.failed" if code != CAPABILITY_GAP_CI_JOB_LOGS else "workflow.capability_gap",
            row.id,
            "blocked",
            f"stage={stage},code={code}",
            receipt_json=json.dumps({"workflow_id": row.id, "failure": failure}, sort_keys=True),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except Exception:  # noqa: BLE001 - audit/db failure after orchestration fails closed with 503
        db.rollback()
        raise WorkflowIntegrationError(
            "Workflow failure or audit persistence failed; state was not committed.",
            status_code=503,
            code="WORKFLOW_PERSISTENCE_FAILED",
            workflow_id=row.id,
            failure_stage=stage,
        ) from None
    raise WorkflowIntegrationError(
        f"Workflow failed at {stage}: {safe_reason}",
        status_code=409,
        code=code,
        workflow_id=row.id,
        failure_stage=stage,
        details={"failure": failure},
    )


def get_workflow_row(
    db, *, workspace_id: str, project_id: str, workflow_id: str
) -> EngineeringWorkflowRunRecord:
    row = db.scalar(
        select(EngineeringWorkflowRunRecord).where(
            EngineeringWorkflowRunRecord.id == workflow_id,
            EngineeringWorkflowRunRecord.workspace_id == workspace_id,
            EngineeringWorkflowRunRecord.project_id == project_id,
        )
    )
    if row is None:
        raise WorkflowIntegrationError(
            "Workflow not found.", status_code=404, code="WORKFLOW_NOT_FOUND"
        )
    return row


def start_workflow(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    actor_id: str,
    actor_role: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
) -> tuple[dict[str, Any], int]:
    normalized = normalize_start_payload(payload)
    request_hash = _sha256_text(_canonical_json(normalized))
    if idempotency_key:
        existing = db.scalar(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.created_by == actor_id,
                EngineeringWorkflowRunRecord.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            if existing.request_hash != request_hash:
                raise WorkflowIntegrationError(
                    "Idempotency key was already used with a different request.",
                    status_code=409,
                    code="IDEMPOTENCY_CONFLICT",
                    workflow_id=existing.id,
                )
            return (
                build_workflow_view(existing, _load_events(db, existing.id), deps=deps, db=db),
                200,
            )
    try:
        context = resolve_workflow_context(
            db,
            app_state,
            deps,
            workspace_id=workspace_id,
            project_id=project_id,
            actor_id=actor_id,
            actor_role=actor_role,
            repository_id=normalized.get("repository_id"),
        )
    except WorkflowIntegrationError as exc:
        auth_decision = exc.details.get("authorization_decision") if isinstance(exc.details, dict) else None
        if isinstance(auth_decision, dict):
            try:
                proposal_permission = auth_decision.get("proposal_permission") or {}
                live_authorization = auth_decision.get("live_provider_authorization") or {}
                _record_audit(
                    deps,
                    db,
                    workspace_id,
                    actor_id,
                    "workflow.model_authorization",
                    project_id,
                    "blocked",
                    f"proposal_allowed={bool(proposal_permission.get('allowed'))},"
                    f"live_allowed={bool(live_authorization.get('allowed'))},code={exc.code}",
                    receipt_json=json.dumps(auth_decision, sort_keys=True),
                )
                db.commit()
            except Exception:  # noqa: BLE001 - denial audit must not mask the primary failure
                db.rollback()
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.start",
            project_id,
            f"code={exc.code}",
        )
        raise
    now_ts = _now_ts()
    lease_seconds = max(1, int(getattr(app_state, "workflow_lease_seconds", DEFAULT_LEASE_SECONDS)))
    lease_token = uuid.uuid4().hex
    worker_id = f"worker:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    workflow_id = f"wfp_{uuid.uuid4().hex[:12]}"
    safe_request = {
        "objective": normalized["objective"],
        "run_id": normalized["run_id"],
        "base_branch": normalized["base_branch"],
        "evidence_paths": normalized["evidence_paths"],
    }
    row = EngineeringWorkflowRunRecord(
        id=workflow_id,
        workspace_id=workspace_id,
        project_id=project_id,
        repository_record_id=context.repository_row.id,
        github_repository_id=context.github_repository_id,
        installation_id=context.installation_id,
        repository_full_name=context.repository_full_name,
        created_by=actor_id,
        created_by_role=actor_role,
        status="RUNNING",
        objective=normalized["objective"],
        request_json=json.dumps(safe_request, ensure_ascii=False, separators=(",", ":")),
        result_json=None,
        failure_json=None,
        proposal_id=None,
        proposal_digest=None,
        approval_digest=None,
        approval_json=None,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        attempt=1,
        lease_token=lease_token,
        lease_owner=worker_id,
        lease_expires_at=now_ts + lease_seconds,
        created_at=now_ts,
        updated_at=now_ts,
        resumed_at=None,
    )
    try:
        db.add(row)
        _record_audit(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.start",
            workflow_id,
            "allowed",
            f"project={project_id},repository={context.repository_row.id},write_execution=disabled",
            receipt_json=json.dumps(
                {
                    "workflow_id": workflow_id,
                    "status": "RUNNING",
                    "write_execution_enabled": False,
                },
                sort_keys=True,
            ),
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(
                select(EngineeringWorkflowRunRecord).where(
                    EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                    EngineeringWorkflowRunRecord.created_by == actor_id,
                    EngineeringWorkflowRunRecord.idempotency_key == idempotency_key,
                )
            )
            if existing is not None and existing.request_hash == request_hash:
                return (
                    build_workflow_view(
                        existing, _load_events(db, existing.id), deps=deps, db=db
                    ),
                    200,
                )
            raise WorkflowIntegrationError(
                "Idempotency key conflict.",
                status_code=409,
                code="IDEMPOTENCY_CONFLICT",
                workflow_id=existing.id if existing is not None else None,
            ) from None
        raise WorkflowIntegrationError(
            "Workflow could not be persisted.", status_code=503, code="WORKFLOW_PERSISTENCE_FAILED"
        ) from None
    except Exception:  # noqa: BLE001 - DB/audit unavailable at start
        db.rollback()
        raise WorkflowIntegrationError(
            "Workflow persistence is unavailable; no orchestration was started.",
            status_code=503,
            code="WORKFLOW_PERSISTENCE_UNAVAILABLE",
        ) from None

    try:
        result = _orchestrate(app_state, row, context, safe_request)
    except EngineeringWorkflowError as exc:
        view = _persist_failure(
            db,
            app_state,
            deps,
            row,
            context,
            lease_token,
            exc.stage,
            _failure_code(exc.stage, exc.reason),
            exc.reason,
            list(exc.audit_events),
        )
        return view, 200  # pragma: no cover - _persist_failure always raises
    except WorkflowIntegrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - map unexpected orchestrator errors to FAILED
        _persist_failure(
            db,
            app_state,
            deps,
            row,
            context,
            lease_token,
            "orchestration",
            "WORKFLOW_ORCHESTRATION_FAILED",
            f"{type(exc).__name__}: {exc}",
            [],
        )
        raise RuntimeError("unreachable")  # pragma: no cover
    view = _persist_success(db, app_state, deps, row, context, result, lease_token)
    return view, 201


def list_workflows(
    db,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    limit: int = 50,
) -> dict[str, Any]:
    bounded = max(1, min(int(limit), 100))
    rows = list(
        db.scalars(
            select(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.project_id == project_id,
            )
            .order_by(
                EngineeringWorkflowRunRecord.created_at.desc(),
                EngineeringWorkflowRunRecord.id.desc(),
            )
            .limit(bounded)
        ).all()
    )
    workflows: list[dict[str, Any]] = []
    for row in rows:
        summary = _summary_view(row)
        try:
            plan_fields = plans_for_workflow_view(db, row)
        except PlanIntegrityError as exc:
            raise WorkflowIntegrationError(
                exc.message,
                status_code=409,
                code=exc.code,
                workflow_id=row.id,
            ) from None
        summary["latest_plan_revision"] = plan_fields.get("latest_plan_revision", 0)
        summary["latest_plan_digest"] = plan_fields.get("latest_plan_digest")
        workflows.append(summary)
    return {
        "workflows": workflows,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "capability_report": WorkflowManagedEvidenceBridge().capability_report(),
    }


def get_workflow_detail(
    db,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    workflow_id: str,
) -> dict[str, Any]:
    row = get_workflow_row(
        db, workspace_id=workspace_id, project_id=project_id, workflow_id=workflow_id
    )
    events = _load_events(db, row.id)
    return build_workflow_view(row, events, deps=deps, db=db)


def _verify_approval_plan_or_deny(
    db,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    result_data: dict[str, Any],
    *,
    actor_id: str,
    actor_role: str | None = None,
    action: str,
    plan_id: str | None = None,
    plan_revision: int | None = None,
    plan_digest: str | None = None,
) -> dict[str, Any]:
    try:
        return verify_approval_plan_binding(
            db,
            row,
            result_data,
            requested_plan_id=plan_id,
            requested_revision=plan_revision,
            requested_digest=plan_digest,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_workspace_id=row.workspace_id,
            expected_project_id=row.project_id,
        )
    except PlanIntegrityError as exc:
        _record_denial(
            deps, db, row.workspace_id, actor_id, action, row.id, f"code={exc.code}"
        )
        raise WorkflowIntegrationError(
            exc.message,
            status_code=409,
            code=exc.code,
            workflow_id=row.id,
        ) from None
    except ApprovalBindingError as exc:
        denial_code = "APPROVAL_DENIED" if exc.code == "APPROVAL_ACTOR_FORBIDDEN" else exc.code
        _record_denial(
            deps, db, row.workspace_id, actor_id, action, row.id, f"code={denial_code}"
        )
        raise WorkflowIntegrationError(
            exc.message,
            status_code=exc.status_code,
            code=denial_code,
            workflow_id=row.id,
        ) from None


def _approve_p73_diagnosis_only(
    db,
    deps: WorkflowDependencies,
    row: EngineeringWorkflowRunRecord,
    *,
    result_data: dict[str, Any],
    actor_id: str,
    actor_role: str,
    reason: str | None,
    approved_operations: list[str] | None,
    investigation_digest: str,
    plan_id: str | None = None,
    plan_revision: int | None = None,
    plan_digest: str | None = None,
) -> dict[str, Any]:
    workspace_id = row.workspace_id
    project_id = row.project_id
    workflow_id = row.id
    try:
        validate_approval_actor(
            actor_id,
            actor_role,
            human_required_message=(
                "Only a human workspace owner or admin may record an approval decision; "
                "model/agent identities are denied."
            ),
        )
    except ApprovalBindingError:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            "code=APPROVAL_DENIED,reason=diagnosis_decision_only",
        )
        raise WorkflowIntegrationError(
            "Only a human workspace owner or admin may record an approval decision; model/agent identities are denied.",
            status_code=403,
            code="APPROVAL_DENIED",
            workflow_id=workflow_id,
        ) from None
    stored_ops = list(result_data.get("approval_operations") or [])
    if stored_ops:
        raise WorkflowIntegrationError(
            "Diagnosis-only investigation carries unexpected approval operations.",
            status_code=409,
            code="INVESTIGATION_INTEGRITY_FAILED",
            workflow_id=workflow_id,
        )
    operations = list(approved_operations) if approved_operations is not None else []
    if operations:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            "code=APPROVAL_SCOPE_MISMATCH",
        )
        raise WorkflowIntegrationError(
            "Diagnosis-only approval has no execution operation scope; approved_operations must be empty.",
            status_code=409,
            code="APPROVAL_SCOPE_MISMATCH",
            workflow_id=workflow_id,
        )
    plan_binding = _verify_approval_plan_or_deny(
        db,
        deps,
        row,
        result_data,
        actor_id=actor_id,
        actor_role=actor_role,
        action="workflow.approve",
        plan_id=plan_id,
        plan_revision=plan_revision,
        plan_digest=plan_digest,
    )
    safe_reason = _redact(reason, max_bytes=1000) if reason else None
    decision_payload = {
        "decision_id": f"wfd_{uuid.uuid4().hex[:16]}",
        "decision": "APPROVED",
        "decision_scope": "diagnosis_decision_only",
        "contract_version": P73_CONTRACT_VERSION,
        "workflow_id": workflow_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "repository_id": int(row.github_repository_id),
        "actor_id": actor_id,
        "actor_role": actor_role,
        "reason": safe_reason,
        "recorded_at": _now_iso(),
        "investigation_digest": investigation_digest,
        "diagnosis_digest": result_data.get("diagnosis_digest"),
        "plan_id": plan_binding["plan_id"],
        "plan_revision": plan_binding["plan_revision"],
        "plan_digest": plan_binding["plan_digest"],
        "evidence_digest": plan_binding["evidence_digest"],
        "patch_digest": plan_binding["patch_digest"],
        "validation_contract_revision": plan_binding["validation_contract_revision"],
        "approval_binds_plan": True,
        "proposal_id": None,
        "proposal_digest": None,
        "approved_operations": [],
        "execution_permitted": False,
        "write_execution_enabled": False,
    }
    approval_digest = _sha256_text(_canonical_json(decision_payload))
    decision_record = {**decision_payload, "approval_digest": approval_digest}
    approval_json = json.dumps(decision_record, ensure_ascii=False, separators=(",", ":"))
    now_ts = _now_ts()
    try:
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == workflow_id,
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.project_id == project_id,
                EngineeringWorkflowRunRecord.status == "AWAITING_APPROVAL",
            )
            .values(
                status="APPROVED",
                approval_json=approval_json,
                approval_digest=approval_digest,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow state changed before approval could be recorded.",
                status_code=409,
                code="WORKFLOW_NOT_APPROVABLE",
                workflow_id=workflow_id,
            )
        events = _load_events(db, workflow_id)
        _append_event_row(
            db,
            row,
            events,
            stage="human_approval_recorded",
            status="APPROVED",
            detail={
                "actor_id": actor_id,
                "actor_role": actor_role,
                "contract_version": P73_CONTRACT_VERSION,
                "decision_scope": "diagnosis_decision_only",
                "investigation_digest": investigation_digest,
                "diagnosis_digest": result_data.get("diagnosis_digest"),
                "plan_id": plan_binding["plan_id"],
                "plan_revision": plan_binding["plan_revision"],
                "plan_digest": plan_binding["plan_digest"],
                "evidence_digest": plan_binding["evidence_digest"],
                "patch_digest": plan_binding["patch_digest"],
                "validation_contract_revision": plan_binding["validation_contract_revision"],
                "approval_binds_plan": True,
                "proposal_digest": None,
                "approval_digest": approval_digest,
                "approved_operations": [],
                "execution_permitted": False,
                "write_execution_enabled": False,
                "reason_sha256": _sha256_text(safe_reason) if safe_reason else None,
            },
        )
        _record_audit(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            "allowed",
            f"scope=diagnosis_decision_only,investigation_digest={investigation_digest[:16]},"
            f"plan_revision={plan_binding['plan_revision']},plan_digest={plan_binding['plan_digest'][:16]},"
            f"approval_digest={approval_digest[:16]},write_execution=disabled",
            receipt_json=json.dumps(
                {
                    "workflow_id": workflow_id,
                    "contract_version": P73_CONTRACT_VERSION,
                    "decision_scope": "diagnosis_decision_only",
                    "approval_digest": approval_digest,
                    "investigation_digest": investigation_digest,
                    "diagnosis_digest": result_data.get("diagnosis_digest"),
                    "plan_id": plan_binding["plan_id"],
                    "plan_revision": plan_binding["plan_revision"],
                    "plan_digest": plan_binding["plan_digest"],
                    "evidence_digest": plan_binding["evidence_digest"],
                    "patch_digest": plan_binding["patch_digest"],
                    "validation_contract_revision": plan_binding["validation_contract_revision"],
                    "approval_binds_plan": True,
                    "approved_operations": [],
                    "execution_permitted": False,
                    "write_execution_enabled": False,
                },
                sort_keys=True,
            ),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except Exception:  # noqa: BLE001 - audit/db failure rolls back approval transition
        db.rollback()
        raise WorkflowIntegrationError(
            "Approval or audit persistence failed; decision was not recorded.",
            status_code=503,
            code="APPROVAL_PERSISTENCE_FAILED",
            workflow_id=workflow_id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, workflow_id)
    return build_workflow_view(refreshed, _load_events(db, workflow_id), deps=deps, db=db)


def _authorize_workflow_decision_actor(
    db,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    workflow_id: str,
    actor_id: str,
    actor_role: str,
    action: str,
    principal: Any = None,
    verified_principal: VerifiedHumanPrincipal | None = None,
    human_required_message: str | None = None,
    role_required_message: str | None = None,
) -> VerifiedHumanPrincipal | None:
    """Validate human approver identity and role before inspecting protected workflow/repo state."""
    if verified_principal is not None or principal is not None:
        try:
            verified = (
                require_verified_human_principal(
                    verified_principal,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    allowed_roles=("owner", "admin"),
                    actor_id=actor_id,
                    actor_role=actor_role,
                    action=action,
                )
                if verified_principal is not None
                else verify_human_principal(
                    db,
                    principal,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    allowed_roles=("owner", "admin"),
                    action=action,
                )
            )
            if actor_id and verified.user_id != actor_id:
                raise PrincipalTrustError("Approver identity does not match authenticated principal.")
            if actor_role and verified.role != actor_role:
                raise PrincipalTrustError("Approver role does not match verified workspace role.")
            return verified
        except (PrincipalTrustError, ApprovalBindingError) as exc:
            _record_denial(
                deps,
                db,
                workspace_id,
                actor_id,
                action,
                workflow_id,
                f"code=APPROVAL_DENIED,reason={_redact(str(exc), max_bytes=160)}",
            )
            msg = role_required_message or _redact(str(exc), max_bytes=300)
            raise WorkflowIntegrationError(
                msg,
                status_code=403,
                code="APPROVAL_DENIED",
                workflow_id=workflow_id,
            ) from None
    try:
        validate_approval_actor(
            actor_id,
            actor_role,
            human_required_message=human_required_message,
            role_required_message=role_required_message,
        )
    except ApprovalBindingError as exc:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            action,
            workflow_id,
            f"code=APPROVAL_DENIED,reason={_redact(str(exc), max_bytes=160)}",
        )
        msg = role_required_message or _redact(str(exc), max_bytes=300)
        raise WorkflowIntegrationError(
            msg,
            status_code=403,
            code="APPROVAL_DENIED",
            workflow_id=workflow_id,
        ) from None
    return None


def approve_workflow(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    workflow_id: str,
    actor_id: str,
    actor_role: str,
    reason: str | None = None,
    approved_operations: list[str] | None = None,
    plan_id: str | None = None,
    plan_revision: int | None = None,
    plan_digest: str | None = None,
    principal: Any = None,
    verified_principal: VerifiedHumanPrincipal | None = None,
) -> dict[str, Any]:
    verified = _authorize_workflow_decision_actor(
        db,
        deps,
        workspace_id=workspace_id,
        project_id=project_id,
        workflow_id=workflow_id,
        actor_id=actor_id,
        actor_role=actor_role,
        action="workflow.approve",
        principal=principal,
        verified_principal=verified_principal,
    )
    row = get_workflow_row(
        db, workspace_id=workspace_id, project_id=project_id, workflow_id=workflow_id
    )
    if row.status != "AWAITING_APPROVAL":
        raise WorkflowIntegrationError(
            f"Workflow '{workflow_id}' cannot be approved from state '{row.status}'.",
            status_code=409,
            code="WORKFLOW_NOT_APPROVABLE",
            workflow_id=workflow_id,
            details={"status": row.status},
        )
    try:
        assert_transition(row.status, "APPROVED")
    except PlanIntegrityError as exc:  # pragma: no cover - guarded above
        raise WorkflowIntegrationError(
            exc.message,
            status_code=409,
            code="WORKFLOW_NOT_APPROVABLE",
            workflow_id=workflow_id,
        ) from None
    try:
        repository = _recheck_persisted_repository(db, app_state, row)
    except WorkflowIntegrationError as exc:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            f"code={exc.code}",
        )
        raise
    events = _load_events(db, workflow_id)
    event_models = [_event_model(item) for item in events]
    if event_models and not verify_workflow_audit_chain(event_models):
        _record_denial(
            deps, db, workspace_id, actor_id, "workflow.approve", workflow_id, "code=AUDIT_CHAIN_INVALID"
        )
        raise WorkflowIntegrationError(
            "Workflow audit chain verification failed; approval is blocked.",
            status_code=409,
            code="AUDIT_CHAIN_INVALID",
            workflow_id=workflow_id,
        )
    try:
        result_data = json.loads(row.result_json or "{}")
    except ValueError:
        result_data = {}
    is_p73 = result_data.get("contract_version") == P73_CONTRACT_VERSION
    p73_investigation_digest: str | None = None
    if is_p73:
        p73_investigation_digest = str(result_data.get("investigation_digest") or "")
        if not p73_investigation_digest or compute_investigation_digest(result_data) != p73_investigation_digest:
            _record_denial(
                deps,
                db,
                workspace_id,
                actor_id,
                "workflow.approve",
                workflow_id,
                "code=INVESTIGATION_INTEGRITY_FAILED",
            )
            raise WorkflowIntegrationError(
                "Persisted investigation digest does not match its contents; approval is blocked.",
                status_code=409,
                code="INVESTIGATION_INTEGRITY_FAILED",
                workflow_id=workflow_id,
            )
        try:
            managed_sources = [
                item
                for item in _repository_sources(db, workspace_id, project_id)
                if item.source_type == "github_account_repository" and _source_matches_repo(item, repository)
            ]
            if len(managed_sources) != 1:
                raise CIInvestigationError(
                    "Managed repository source binding is missing or ambiguous.",
                    status_code=409,
                    code="REPOSITORY_IDENTITY_MISMATCH" if not managed_sources else "REPOSITORY_AMBIGUOUS",
                )
            resolve_managed_investigation_binding(
                db,
                app_state,
                workspace_id=workspace_id,
                project_id=project_id,
                source=managed_sources[0],
                repo=repository,
                actor_id=row.created_by,
                actor_role=row.created_by_role,
                require_adapter=False,
            )
        except CIInvestigationError as exc:
            _record_denial(
                deps,
                db,
                workspace_id,
                actor_id,
                "workflow.approve",
                workflow_id,
                f"code={exc.code}",
            )
            raise _from_ci_error(exc, workflow_id=workflow_id) from None
        if not (row.proposal_id or isinstance(result_data.get("github_proposal"), dict)):
            return _approve_p73_diagnosis_only(
                db,
                deps,
                row,
                result_data=result_data,
                actor_id=actor_id,
                actor_role=actor_role,
                reason=reason,
                approved_operations=approved_operations,
                investigation_digest=p73_investigation_digest,
                plan_id=plan_id,
                plan_revision=plan_revision,
                plan_digest=plan_digest,
            )
    try:
        proposal = _verify_persisted_proposal(row, result_data)
    except WorkflowIntegrationError as exc:
        _record_denial(
            deps, db, workspace_id, actor_id, "workflow.approve", workflow_id, f"code={exc.code}"
        )
        raise
    stored_ops = list(result_data.get("approval_operations") or DEFAULT_APPROVAL_OPERATIONS)
    operations = list(approved_operations) if approved_operations is not None else stored_ops
    if sorted(set(operations)) != sorted(set(stored_ops)):
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            "code=APPROVAL_SCOPE_MISMATCH",
        )
        raise WorkflowIntegrationError(
            "Approved operations must match the persisted proposal scope.",
            status_code=409,
            code="APPROVAL_SCOPE_MISMATCH",
            workflow_id=workflow_id,
        )
    try:
        envelope = issue_workflow_approval(
            proposal,
            actor_id=actor_id,
            actor_role=actor_role,
            approved_operations=operations,
            verified_principal=verified,
        )
    except PermissionError as exc:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            f"code=APPROVAL_DENIED,reason={_redact(str(exc), max_bytes=160)}",
        )
        raise WorkflowIntegrationError(
            _redact(str(exc), max_bytes=300),
            status_code=403,
            code="APPROVAL_DENIED",
            workflow_id=workflow_id,
        ) from None
    plan_binding = _verify_approval_plan_or_deny(
        db,
        deps,
        row,
        result_data,
        actor_id=actor_id,
        actor_role=actor_role,
        action="workflow.approve",
        plan_id=plan_id,
        plan_revision=plan_revision,
        plan_digest=plan_digest,
    )
    plan_binding_digest = _sha256_text(
        _canonical_json({"approval_digest": envelope.approval_digest, **plan_binding})
    )
    safe_reason = _redact(reason, max_bytes=1000) if reason else None
    decision_record = {
        **envelope.model_dump(mode="json"),
        "decision": "APPROVED",
        "reason": safe_reason,
        "write_execution_enabled": False,
        "plan_id": plan_binding["plan_id"],
        "plan_revision": plan_binding["plan_revision"],
        "plan_digest": plan_binding["plan_digest"],
        "evidence_digest": plan_binding["evidence_digest"],
        "patch_digest": plan_binding["patch_digest"],
        "validation_contract_revision": plan_binding["validation_contract_revision"],
        "plan_binding_digest": plan_binding_digest,
        "approval_binds_plan": True,
    }
    if is_p73:
        decision_record.update(
            {
                "contract_version": P73_CONTRACT_VERSION,
                "decision_scope": "proposal_review_only",
                "investigation_digest": p73_investigation_digest,
                "diagnosis_digest": result_data.get("diagnosis_digest"),
                "execution_permitted": False,
            }
        )
    approval_json = json.dumps(decision_record, ensure_ascii=False, separators=(",", ":"))
    now_ts = _now_ts()
    try:
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == workflow_id,
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.project_id == project_id,
                EngineeringWorkflowRunRecord.status == "AWAITING_APPROVAL",
            )
            .values(
                status="APPROVED",
                approval_json=approval_json,
                approval_digest=envelope.approval_digest,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow state changed before approval could be recorded.",
                status_code=409,
                code="WORKFLOW_NOT_APPROVABLE",
                workflow_id=workflow_id,
            )
        events = _load_events(db, workflow_id)
        approval_event_detail = {
            "actor_id": actor_id,
            "actor_role": actor_role,
            "proposal_digest": proposal.proposal_digest,
            "approval_digest": envelope.approval_digest,
            "approved_operations": operations,
            "write_execution_enabled": False,
            "plan_id": plan_binding["plan_id"],
            "plan_revision": plan_binding["plan_revision"],
            "plan_digest": plan_binding["plan_digest"],
            "evidence_digest": plan_binding["evidence_digest"],
            "patch_digest": plan_binding["patch_digest"],
            "validation_contract_revision": plan_binding["validation_contract_revision"],
            "plan_binding_digest": plan_binding_digest,
            "approval_binds_plan": True,
            "reason_sha256": _sha256_text(safe_reason) if safe_reason else None,
        }
        approval_receipt = {
            "workflow_id": workflow_id,
            "approval_digest": envelope.approval_digest,
            "proposal_digest": proposal.proposal_digest,
            "write_execution_enabled": False,
            "plan_id": plan_binding["plan_id"],
            "plan_revision": plan_binding["plan_revision"],
            "plan_digest": plan_binding["plan_digest"],
            "evidence_digest": plan_binding["evidence_digest"],
            "patch_digest": plan_binding["patch_digest"],
            "validation_contract_revision": plan_binding["validation_contract_revision"],
            "plan_binding_digest": plan_binding_digest,
            "approval_binds_plan": True,
        }
        approval_detail_message = f"proposal_digest={proposal.proposal_digest[:16]},approval_digest={envelope.approval_digest[:16]},plan_revision={plan_binding['plan_revision']},plan_digest={plan_binding['plan_digest'][:16]},write_execution=disabled"
        if is_p73:
            approval_event_detail.update(
                {
                    "contract_version": P73_CONTRACT_VERSION,
                    "decision_scope": "proposal_review_only",
                    "investigation_digest": p73_investigation_digest,
                    "diagnosis_digest": result_data.get("diagnosis_digest"),
                    "execution_permitted": False,
                }
            )
            approval_receipt.update(
                {
                    "contract_version": P73_CONTRACT_VERSION,
                    "decision_scope": "proposal_review_only",
                    "investigation_digest": p73_investigation_digest,
                    "diagnosis_digest": result_data.get("diagnosis_digest"),
                    "execution_permitted": False,
                }
            )
            approval_detail_message += f",investigation_digest={(p73_investigation_digest or '')[:16]}"
        _append_event_row(
            db,
            row,
            events,
            stage="human_approval_recorded",
            status="APPROVED",
            detail=approval_event_detail,
        )
        _record_audit(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.approve",
            workflow_id,
            "allowed",
            approval_detail_message,
            receipt_json=json.dumps(approval_receipt, sort_keys=True),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except Exception:  # noqa: BLE001 - audit/db failure rolls back approval transition
        db.rollback()
        raise WorkflowIntegrationError(
            "Approval or audit persistence failed; decision was not recorded.",
            status_code=503,
            code="APPROVAL_PERSISTENCE_FAILED",
            workflow_id=workflow_id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, workflow_id)
    return build_workflow_view(
        refreshed, _load_events(db, workflow_id), deps=deps, db=db
    )


def reject_workflow(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    workflow_id: str,
    actor_id: str,
    actor_role: str,
    reason: str | None = None,
    principal: Any = None,
    verified_principal: VerifiedHumanPrincipal | None = None,
) -> dict[str, Any]:
    reject_msg = (
        "Only a human workspace owner or admin may record a rejection decision; "
        "model/agent identities are denied."
    )
    _authorize_workflow_decision_actor(
        db,
        deps,
        workspace_id=workspace_id,
        project_id=project_id,
        workflow_id=workflow_id,
        actor_id=actor_id,
        actor_role=actor_role,
        action="workflow.reject",
        principal=principal,
        verified_principal=verified_principal,
        human_required_message=reject_msg,
        role_required_message=reject_msg,
    )
    row = get_workflow_row(
        db, workspace_id=workspace_id, project_id=project_id, workflow_id=workflow_id
    )
    if row.status != "AWAITING_APPROVAL":
        raise WorkflowIntegrationError(
            f"Workflow '{workflow_id}' cannot be rejected from state '{row.status}'.",
            status_code=409,
            code="WORKFLOW_NOT_APPROVABLE",
            workflow_id=workflow_id,
            details={"status": row.status},
        )
    try:
        assert_transition(row.status, "REJECTED")
    except PlanIntegrityError as exc:  # pragma: no cover - guarded above
        raise WorkflowIntegrationError(
            exc.message,
            status_code=409,
            code="WORKFLOW_NOT_APPROVABLE",
            workflow_id=workflow_id,
        ) from None
    try:
        validate_approval_actor(
            actor_id,
            actor_role,
            human_required_message=(
                "Only a human workspace owner or admin may record a rejection decision; "
                "model/agent identities are denied."
            ),
            role_required_message=(
                "Only a human workspace owner or admin may record a rejection decision; "
                "model/agent identities are denied."
            ),
        )
    except ApprovalBindingError:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.reject",
            workflow_id,
            "code=APPROVAL_DENIED",
        )
        raise WorkflowIntegrationError(
            "Only a human workspace owner or admin may record a rejection decision; model/agent identities are denied.",
            status_code=403,
            code="APPROVAL_DENIED",
            workflow_id=workflow_id,
        ) from None
    events = _load_events(db, workflow_id)
    event_models = [_event_model(item) for item in events]
    if event_models and not verify_workflow_audit_chain(event_models):
        _record_denial(
            deps, db, workspace_id, actor_id, "workflow.reject", workflow_id, "code=AUDIT_CHAIN_INVALID"
        )
        raise WorkflowIntegrationError(
            "Workflow audit chain verification failed; rejection could not be recorded.",
            status_code=409,
            code="AUDIT_CHAIN_INVALID",
            workflow_id=workflow_id,
        )
    safe_reason = _redact(reason, max_bytes=1000) if reason else None
    try:
        result_data = json.loads(row.result_json or "{}")
        if not isinstance(result_data, dict):
            result_data = {}
    except ValueError:
        result_data = {}
    rejection_plan_binding = None
    try:
        plan_view_fields = plans_for_workflow_view(db, row)
        latest_plan = plan_view_fields.get("execution_plan")
        if isinstance(latest_plan, dict):
            rejection_plan_binding = {
                "plan_id": latest_plan.get("plan_id"),
                "plan_revision": latest_plan.get("revision"),
                "plan_digest": latest_plan.get("content_digest"),
                "evidence_digest": latest_plan.get("evidence_digest"),
                "diagnosis_digest": latest_plan.get("diagnosis_digest"),
                "patch_digest": latest_plan.get("patch_digest"),
                "validation_contract_revision": latest_plan.get("validation_contract_revision"),
            }
    except PlanIntegrityError:
        rejection_plan_binding = None
    is_p73 = result_data.get("contract_version") == P73_CONTRACT_VERSION
    p73_scope = "proposal_review_only" if row.proposal_id else "diagnosis_decision_only"
    decision_record = {
        "decision": "REJECTED",
        "workflow_id": workflow_id,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "proposal_id": row.proposal_id,
        "proposal_digest": row.proposal_digest,
        "reason": safe_reason,
        "recorded_at": _now_iso(),
        "write_execution_enabled": False,
        "plan_binding": rejection_plan_binding,
    }
    if is_p73:
        decision_record.update(
            {
                "contract_version": P73_CONTRACT_VERSION,
                "decision_scope": p73_scope,
                "investigation_digest": result_data.get("investigation_digest"),
                "diagnosis_digest": result_data.get("diagnosis_digest"),
                "execution_permitted": False,
            }
        )
    now_ts = _now_ts()
    try:
        updated = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == workflow_id,
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.project_id == project_id,
                EngineeringWorkflowRunRecord.status == "AWAITING_APPROVAL",
            )
            .values(
                status="REJECTED",
                approval_json=json.dumps(decision_record, ensure_ascii=False, separators=(",", ":")),
                approval_digest=None,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
            )
        )
        if not updated.rowcount:
            db.rollback()
            raise WorkflowIntegrationError(
                "Workflow state changed before rejection could be recorded.",
                status_code=409,
                code="WORKFLOW_NOT_APPROVABLE",
                workflow_id=workflow_id,
            )
        events = _load_events(db, workflow_id)
        rejection_event_detail = {
            "actor_id": actor_id,
            "actor_role": actor_role,
            "proposal_digest": row.proposal_digest,
            "write_execution_enabled": False,
            "plan_binding": rejection_plan_binding,
            "reason_sha256": _sha256_text(safe_reason) if safe_reason else None,
        }
        rejection_receipt = {
            "workflow_id": workflow_id,
            "decision": "REJECTED",
            "write_execution_enabled": False,
            "plan_binding": rejection_plan_binding,
        }
        if is_p73:
            rejection_event_detail.update(
                {
                    "contract_version": P73_CONTRACT_VERSION,
                    "decision_scope": p73_scope,
                    "investigation_digest": result_data.get("investigation_digest"),
                    "diagnosis_digest": result_data.get("diagnosis_digest"),
                    "execution_permitted": False,
                }
            )
            rejection_receipt.update(
                {
                    "contract_version": P73_CONTRACT_VERSION,
                    "decision_scope": p73_scope,
                    "investigation_digest": result_data.get("investigation_digest"),
                    "diagnosis_digest": result_data.get("diagnosis_digest"),
                    "execution_permitted": False,
                }
            )
        _append_event_row(
            db,
            row,
            events,
            stage="human_rejection_recorded",
            status="REJECTED",
            detail=rejection_event_detail,
        )
        _record_audit(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.reject",
            workflow_id,
            "allowed",
            "write_execution=disabled",
            receipt_json=json.dumps(rejection_receipt, sort_keys=True),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except Exception:  # noqa: BLE001
        db.rollback()
        raise WorkflowIntegrationError(
            "Rejection or audit persistence failed; decision was not recorded.",
            status_code=503,
            code="REJECTION_PERSISTENCE_FAILED",
            workflow_id=workflow_id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, workflow_id)
    return build_workflow_view(
        refreshed, _load_events(db, workflow_id), deps=deps, db=db
    )


def resume_workflow(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    workflow_id: str,
    actor_id: str,
    actor_role: str,
) -> dict[str, Any]:
    row = get_workflow_row(
        db, workspace_id=workspace_id, project_id=project_id, workflow_id=workflow_id
    )
    now_ts = _now_ts()
    if row.status not in {"FAILED", "RUNNING"}:
        raise WorkflowIntegrationError(
            f"Workflow '{workflow_id}' cannot be resumed from state '{row.status}'.",
            status_code=409,
            code="WORKFLOW_NOT_RESUMABLE",
            workflow_id=workflow_id,
            details={"status": row.status},
        )
    try:
        assert_transition(row.status, "RUNNING")
    except PlanIntegrityError as exc:  # pragma: no cover - guarded above
        raise WorkflowIntegrationError(
            exc.message,
            status_code=409,
            code="WORKFLOW_NOT_RESUMABLE",
            workflow_id=workflow_id,
        ) from None
    if (
        row.status == "RUNNING"
        and row.lease_expires_at is not None
        and int(row.lease_expires_at) >= now_ts
    ):
        raise WorkflowIntegrationError(
            "Workflow is already running under an active lease.",
            status_code=409,
            code="WORKFLOW_RESUME_CONFLICT",
            workflow_id=workflow_id,
            details={"lease_expires_at": row.lease_expires_at},
        )
    existing_events = _load_events(db, workflow_id)
    existing_models = [_event_model(item) for item in existing_events]
    if existing_models and not verify_workflow_audit_chain(existing_models):
        _record_denial(
            deps, db, workspace_id, actor_id, "workflow.resume", workflow_id, "code=AUDIT_CHAIN_INVALID"
        )
        raise WorkflowIntegrationError(
            "Workflow audit chain verification failed; resume is blocked.",
            status_code=409,
            code="AUDIT_CHAIN_INVALID",
            workflow_id=workflow_id,
        )
    try:
        context = resolve_workflow_context(
            db,
            app_state,
            deps,
            workspace_id=workspace_id,
            project_id=project_id,
            actor_id=actor_id,
            actor_role=actor_role,
            repository_id=row.repository_record_id,
        )
    except WorkflowIntegrationError as exc:
        _record_denial(
            deps, db, workspace_id, actor_id, "workflow.resume", workflow_id, f"code={exc.code}"
        )
        raise
    try:
        request_data = json.loads(row.request_json or "{}")
        if not isinstance(request_data, dict):
            request_data = {}
    except ValueError:
        request_data = {}
    payload = normalize_start_payload(
        {
            "objective": request_data.get("objective") or row.objective,
            "run_id": request_data.get("run_id"),
            "base_branch": request_data.get("base_branch"),
            "evidence_paths": request_data.get("evidence_paths"),
            "repository_id": row.repository_record_id,
        }
    )
    now_ts = _now_ts()
    lease_seconds = max(1, int(getattr(app_state, "workflow_lease_seconds", DEFAULT_LEASE_SECONDS)))
    lease_token = uuid.uuid4().hex
    worker_id = f"worker:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    claimable = or_(
        EngineeringWorkflowRunRecord.status == "FAILED",
        and_(
            EngineeringWorkflowRunRecord.status == "RUNNING",
            or_(
                EngineeringWorkflowRunRecord.lease_expires_at.is_(None),
                EngineeringWorkflowRunRecord.lease_expires_at < now_ts,
            ),
        ),
    )
    try:
        claimed = db.execute(
            update(EngineeringWorkflowRunRecord)
            .where(
                EngineeringWorkflowRunRecord.id == workflow_id,
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
                EngineeringWorkflowRunRecord.project_id == project_id,
                claimable,
            )
            .values(
                status="RUNNING",
                lease_token=lease_token,
                lease_owner=worker_id,
                lease_expires_at=now_ts + lease_seconds,
                attempt=EngineeringWorkflowRunRecord.attempt + 1,
                state_revision=EngineeringWorkflowRunRecord.state_revision + 1,
                updated_at=now_ts,
                resumed_at=now_ts,
                failure_json=None,
                result_json=None,
                proposal_id=None,
                proposal_digest=None,
                approval_digest=None,
                approval_json=None,
            )
        )
        if not claimed.rowcount:
            db.rollback()
            current = db.get(EngineeringWorkflowRunRecord, workflow_id)
            raise WorkflowIntegrationError(
                "Workflow could not be claimed for resume; another worker won the lease or the state changed.",
                status_code=409,
                code="WORKFLOW_RESUME_CONFLICT",
                workflow_id=workflow_id,
                details={"status": current.status if current is not None else None},
            )
        events = _load_events(db, workflow_id)
        _append_event_row(
            db,
            row,
            events,
            stage="workflow_resume_claimed",
            status="RUNNING",
            detail={
                "actor_id": actor_id,
                "actor_role": actor_role,
                "attempt": row.attempt + 1,
                "lease_owner": worker_id,
                "write_execution_enabled": False,
            },
        )
        _record_audit(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.resume",
            workflow_id,
            "allowed",
            f"attempt={row.attempt + 1},write_execution=disabled",
            receipt_json=json.dumps({"workflow_id": workflow_id, "status": "RUNNING"}, sort_keys=True),
        )
        db.commit()
    except WorkflowIntegrationError:
        db.rollback()
        raise
    except Exception:  # noqa: BLE001 - audit/db failure during claim
        db.rollback()
        raise WorkflowIntegrationError(
            "Workflow resume claim or audit persistence failed.",
            status_code=503,
            code="RESUME_PERSISTENCE_FAILED",
            workflow_id=workflow_id,
        ) from None
    db.expire_all()
    refreshed = db.get(EngineeringWorkflowRunRecord, workflow_id)
    if refreshed is None:  # pragma: no cover
        raise WorkflowIntegrationError("Workflow disappeared after resume claim.", status_code=503, code="RESUME_PERSISTENCE_FAILED", workflow_id=workflow_id)
    try:
        result = _orchestrate(app_state, refreshed, context, payload)
    except EngineeringWorkflowError as exc:
        _persist_failure(
            db,
            app_state,
            deps,
            refreshed,
            context,
            lease_token,
            exc.stage,
            _failure_code(exc.stage, exc.reason),
            exc.reason,
            list(exc.audit_events),
        )
        raise  # pragma: no cover
    except WorkflowIntegrationError:
        raise
    except Exception as exc:  # noqa: BLE001
        _persist_failure(
            db,
            app_state,
            deps,
            refreshed,
            context,
            lease_token,
            "orchestration",
            "WORKFLOW_ORCHESTRATION_FAILED",
            f"{type(exc).__name__}: {exc}",
            [],
        )
        raise RuntimeError("unreachable")  # pragma: no cover
    return _persist_success(db, app_state, deps, refreshed, context, result, lease_token)


def list_candidate_workflow_runs(
    db,
    app_state: Any,
    deps: WorkflowDependencies,
    *,
    workspace_id: str,
    project_id: str,
    actor_id: str,
    actor_role: str,
    repository_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """List authorized failed workflow runs via the frozen managed read-only tool.

    Server-side resolution binds the project/repository to an active managed
    connection and actor-scoped grant; no client-supplied connection or account
    identifier is trusted.
    """
    ctrl = _workspace_control(db, workspace_id)
    if ctrl["kill_switch_state"] == "emergency_halt":
        raise WorkflowIntegrationError(
            "Workspace emergency halt is active; workflows are blocked.",
            status_code=403,
            code="WORKSPACE_EMERGENCY_HALT",
        )
    evidence_mode = str(getattr(app_state, "workflow_evidence_mode", "m50") or "m50").lower()
    if evidence_mode not in {"m50", "managed_only", MANAGED_EVIDENCE_MODE}:
        raise WorkflowIntegrationError(
            "Configured workflow evidence mode is invalid.",
            status_code=409,
            code="EVIDENCE_MODE_INVALID",
        )
    if evidence_mode != MANAGED_EVIDENCE_MODE:
        raise WorkflowIntegrationError(
            "Candidate CI run discovery requires managed investigation evidence mode.",
            status_code=409,
            code="MANAGED_EVIDENCE_MODE_REQUIRED",
            details={
                "evidence_mode": evidence_mode,
                "required_mode": MANAGED_EVIDENCE_MODE,
                "fallback_allowed": False,
                "bypass_allowed": False,
            },
        )
    candidates, active_source, sources = _project_repo_candidates(db, workspace_id, project_id)
    if repository_id:
        repo = db.get(Repository, repository_id)
        if repo is None or repo.workspace_id != workspace_id:
            raise WorkflowIntegrationError(
                "Repository not found.", status_code=404, code="REPOSITORY_NOT_FOUND"
            )
        if repo.revoked:
            raise WorkflowIntegrationError(
                "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
            )
        if candidates and repo.id not in {item.id for item in candidates}:
            raise WorkflowIntegrationError(
                "Selected repository is not bound to this project.",
                status_code=409,
                code="REPOSITORY_NOT_BOUND_TO_PROJECT",
            )
    else:
        if not candidates:
            raise WorkflowIntegrationError(
                "No unambiguous repository is bound to this project.",
                status_code=409,
                code="REPOSITORY_UNAVAILABLE",
            )
        if len(candidates) > 1:
            raise WorkflowIntegrationError(
                "Multiple repositories are bound to this project; select one explicitly.",
                status_code=409,
                code="REPOSITORY_AMBIGUOUS",
            )
        repo = candidates[0]
        if repo.revoked:
            raise WorkflowIntegrationError(
                "Repository grant is revoked.", status_code=403, code="REPOSITORY_REVOKED"
            )
    managed_sources = [
        item
        for item in sources
        if item.source_type == "github_account_repository" and _source_matches_repo(item, repo)
    ]
    if len(managed_sources) > 1:
        raise WorkflowIntegrationError(
            "Multiple managed repository sources match this repository; explicit resolution required.",
            status_code=409,
            code="REPOSITORY_AMBIGUOUS",
        )
    source_row = managed_sources[0] if managed_sources else None
    try:
        _validate_source_grant(db, workspace_id, source_row, repo)
        binding = resolve_managed_investigation_binding(
            db,
            app_state,
            workspace_id=workspace_id,
            project_id=project_id,
            source=source_row,
            repo=repo,
            actor_id=actor_id,
            actor_role=actor_role,
            require_adapter=True,
        )
        discovery = discover_candidate_workflow_runs(binding, limit=limit)
    except WorkflowIntegrationError:
        raise
    except CIInvestigationError as exc:
        _record_denial(
            deps,
            db,
            workspace_id,
            actor_id,
            "workflow.runs",
            project_id,
            f"code={exc.code}",
        )
        raise _from_ci_error(exc) from None
    return {
        **discovery,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "evidence_mode": MANAGED_EVIDENCE_MODE,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "write_execution_enabled": False,
    }


def _serialize_conversation_workflow_link(
    link: ConversationWorkflowLink,
    workflow: EngineeringWorkflowRunRecord | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "link_id": link.id,
        "workspace_id": link.workspace_id,
        "conversation_id": link.conversation_id,
        "user_message_id": link.user_message_id,
        "assistant_message_id": link.assistant_message_id,
        "agent_run_id": link.agent_run_id,
        "project_id": link.project_id,
        "workflow_id": link.workflow_id,
        "created_by": link.created_by,
        "created_at": link.created_at,
        "updated_at": link.updated_at,
    }
    if workflow is not None:
        summary = _summary_view(workflow)
        result_data = None
        if workflow.result_json:
            try:
                parsed = json.loads(workflow.result_json)
                if isinstance(parsed, dict):
                    result_data = parsed
            except ValueError:
                result_data = None
        approval_data = None
        if workflow.approval_json:
            try:
                parsed = json.loads(workflow.approval_json)
                if isinstance(parsed, dict):
                    approval_data = parsed
            except ValueError:
                approval_data = None
        payload["workflow"] = {
            **summary,
            "approval": approval_data,
            "result": result_data,
        }
    return payload


def link_conversation_workflow(
    db: Any,
    *,
    workspace_id: str,
    conversation_id: str,
    workflow_id: str,
    project_id: str,
    created_by: str,
    user_message_id: int | None = None,
    assistant_message_id: int | None = None,
    agent_run_id: str | None = None,
) -> ConversationWorkflowLink:
    """Tenant-safe, idempotent creation/reconciliation of a conversation-to-workflow link.

    Validates that conversation, workflow, project, messages, and agent run all belong
    to ``workspace_id`` (and consistent conversation/project) before persisting.
    """
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.workspace_id != workspace_id:
        raise WorkflowIntegrationError(
            "Conversation does not belong to this workspace.",
            status_code=404,
            code="CONVERSATION_NOT_FOUND",
        )
    proj = db.get(Project, project_id)
    if proj is None or proj.workspace_id != workspace_id:
        raise WorkflowIntegrationError(
            "Project does not belong to this workspace.",
            status_code=404,
            code="PROJECT_NOT_FOUND",
        )
    wf = db.get(EngineeringWorkflowRunRecord, workflow_id)
    if wf is None or wf.workspace_id != workspace_id or wf.project_id != project_id:
        raise WorkflowIntegrationError(
            "Workflow does not belong to this workspace and project.",
            status_code=404,
            code="WORKFLOW_NOT_FOUND",
        )
    for msg_id in (user_message_id, assistant_message_id):
        if msg_id is None:
            continue
        msg = db.get(ChatMessage, msg_id)
        if msg is None or msg.workspace_id != workspace_id or msg.conversation_id != conversation_id:
            raise WorkflowIntegrationError(
                "Message does not belong to this workspace and conversation.",
                status_code=403,
                code="MESSAGE_SCOPE_MISMATCH",
            )
    if agent_run_id is not None:
        run = db.get(AgentRun, agent_run_id)
        if run is None or run.workspace_id != workspace_id:
            raise WorkflowIntegrationError(
                "Agent run does not belong to this workspace.",
                status_code=403,
                code="AGENT_RUN_SCOPE_MISMATCH",
            )
        if run.conversation_id is not None and run.conversation_id != conversation_id:
            raise WorkflowIntegrationError(
                "Agent run belongs to a different conversation.",
                status_code=403,
                code="AGENT_RUN_CONVERSATION_MISMATCH",
            )

    existing_query = select(ConversationWorkflowLink).where(
        ConversationWorkflowLink.workspace_id == workspace_id,
        ConversationWorkflowLink.conversation_id == conversation_id,
        ConversationWorkflowLink.workflow_id == workflow_id,
    )
    if user_message_id is None:
        existing_query = existing_query.where(ConversationWorkflowLink.user_message_id.is_(None))
    else:
        existing_query = existing_query.where(ConversationWorkflowLink.user_message_id == user_message_id)

    now_ts = _now_ts()
    existing = db.scalar(existing_query)
    if existing is not None:
        changed = False
        if assistant_message_id is not None and existing.assistant_message_id is None:
            existing.assistant_message_id = assistant_message_id
            changed = True
        if agent_run_id is not None and existing.agent_run_id is None:
            existing.agent_run_id = agent_run_id
            changed = True
        if changed:
            existing.updated_at = now_ts
            db.flush()
        return existing

    row = ConversationWorkflowLink(
        id=f"cwl_{uuid.uuid4().hex[:16]}",
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        assistant_message_id=assistant_message_id,
        agent_run_id=agent_run_id,
        project_id=project_id,
        workflow_id=workflow_id,
        created_by=created_by,
        created_at=now_ts,
        updated_at=now_ts,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
        return row
    except IntegrityError:
        found = db.scalar(existing_query)
        if found is None:
            raise
        changed = False
        if assistant_message_id is not None and found.assistant_message_id is None:
            found.assistant_message_id = assistant_message_id
            changed = True
        if agent_run_id is not None and found.agent_run_id is None:
            found.agent_run_id = agent_run_id
            changed = True
        if changed:
            found.updated_at = now_ts
            db.flush()
        return found


def _parse_workflow_history_cursor(cursor: str | int | None) -> tuple[int, str | None] | None:
    if cursor is None:
        return None
    if isinstance(cursor, int):
        return (cursor, None)
    raw = str(cursor).strip()
    if not raw:
        return None
    if ":" in raw:
        ts_part, id_part = raw.split(":", 1)
        if not ts_part.isdigit() or not id_part:
            raise WorkflowIntegrationError(
                "Invalid workflow history pagination cursor.",
                status_code=422,
                code="INVALID_CURSOR",
            )
        return (int(ts_part), id_part)
    if not raw.isdigit():
        raise WorkflowIntegrationError(
            "Invalid workflow history pagination cursor.",
            status_code=422,
            code="INVALID_CURSOR",
        )
    return (int(raw), None)


def list_conversation_workflows(
    db: Any,
    *,
    workspace_id: str,
    conversation_id: str,
    limit: int = 50,
    before_created_at: int | str | None = None,
) -> dict[str, Any]:
    """List durable workflow associations for a conversation, scoped by workspace.

    Uses a deterministic composite cursor ``"<created_at>:<link_id>"`` so records sharing
    the same ``created_at`` timestamp across page boundaries are never skipped or duplicated.
    """
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.workspace_id != workspace_id:
        raise WorkflowIntegrationError(
            "Conversation does not belong to this workspace.",
            status_code=404,
            code="CONVERSATION_NOT_FOUND",
        )
    bounded = max(1, min(int(limit), 100))
    query = (
        select(ConversationWorkflowLink, EngineeringWorkflowRunRecord)
        .join(
            EngineeringWorkflowRunRecord,
            and_(
                ConversationWorkflowLink.workflow_id == EngineeringWorkflowRunRecord.id,
                EngineeringWorkflowRunRecord.workspace_id == workspace_id,
            ),
        )
        .where(
            ConversationWorkflowLink.workspace_id == workspace_id,
            ConversationWorkflowLink.conversation_id == conversation_id,
        )
    )
    parsed_cursor = _parse_workflow_history_cursor(before_created_at)
    if parsed_cursor is not None:
        cursor_ts, cursor_id = parsed_cursor
        if cursor_id is not None:
            query = query.where(
                or_(
                    ConversationWorkflowLink.created_at < cursor_ts,
                    and_(
                        ConversationWorkflowLink.created_at == cursor_ts,
                        ConversationWorkflowLink.id < cursor_id,
                    ),
                )
            )
        else:
            query = query.where(ConversationWorkflowLink.created_at < cursor_ts)
    rows = db.execute(
        query.order_by(
            ConversationWorkflowLink.created_at.desc(),
            ConversationWorkflowLink.id.desc(),
        ).limit(bounded + 1)
    ).all()
    page = rows[:bounded]
    items = [_serialize_conversation_workflow_link(link, wf) for link, wf in page]
    next_cursor = None
    if len(rows) > bounded and page:
        last_link = page[-1][0]
        next_cursor = f"{last_link.created_at}:{last_link.id}"
    return {
        "workspace_id": workspace_id,
        "conversation_id": conversation_id,
        "items": items,
        "next_cursor": next_cursor,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "write_execution_enabled": False,
    }
