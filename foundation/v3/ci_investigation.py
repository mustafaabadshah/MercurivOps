"""P7.3 read-only CI failure investigation and provider integration.

This module connects the frozen Composio managed read-only GitHub tools, the
explicit M50 CI-log evidence path, commit-pinned file reads, the existing
model-proposer abstraction, and the existing P7.0/P7.1 patch proposal and
approval foundations.

No GitHub write execution path exists in this module.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from foundation import github
from foundation.store import (
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    WorkspaceControl,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    EXECUTION_MODE_SESSION,
    MANAGED_GITHUB_TOOL_SCHEMAS,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    create_composio_adapter_for_app,
    get_app_composio_session_manager,
    resolve_app_managed_provider_config,
    validate_managed_provider_adapter,
    validate_repository_full_name,
)
from foundation.v3.composio_routes import (
    READ_OP,
    canonical_managed_grant_identity,
    parse_managed_resource_id,
)
from foundation.v3.connection_broker import (
    ResourceGrantView,
    SelfServiceConnectionView,
    check_resource_authority,
)
from foundation.v3.engineering_workflow import (
    DEFAULT_APPROVAL_OPERATIONS,
    EngineeringWorkflowError,
    WorkflowAuditEvent,
    verify_workflow_audit_chain,
)
from foundation.v3.execution_workspace import (
    ExecutionWorkspaceError,
    ExecutionWorkspaceManager,
    PatchOperation,
)
from foundation.v3.github_engineering import (
    GitHubChangeProposal,
    prepare_github_change_proposal,
    redact_ci_logs,
    triage_workflow_failure,
    validate_safe_repo_path,
)
from foundation.v3.managed_observability import get_app_managed_metrics
from foundation.v3.validation_contract import (
    ValidationContract,
    ValidationRunner,
    default_validation_invocation,
)
from foundation.v3.verification import _dir_hashes, verify_engineering_outcome
from services.local_agent.terminal_exec import CommandRequest, execute_governed_command

CAPABILITY_GAP_CI_JOB_LOGS = "CAPABILITY_GAP_CI_JOB_LOGS"
MANAGED_EVIDENCE_MODE = "managed_investigation"
COMPOSIO_SOURCE = "composio_managed_github_read_only"
M50_SOURCE = "m50_github_engine"
P73_CONTRACT_VERSION = "p7.3"
WRITE_EXECUTION_DISABLED: dict[str, Any] = {
    "enabled": False,
    "reason": "P7_3_WRITE_EXECUTION_DISABLED",
}

_SHA40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,256}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECRET_MARKER = "[REDACTED]"


class CIInvestigationError(RuntimeError):
    """Structured fail-closed error for P7.3 context and provider boundaries."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 409,
        code: str = "CI_INVESTIGATION_ERROR",
        failure_stage: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)
        self.code = code
        self.failure_stage = failure_stage
        self.details = dict(details or {})


class DiagnosisValidationError(ValueError):
    """Structured model diagnosis validation failure."""


class EvidencePayloadError(Exception):
    """Internal structured error used while normalizing provider evidence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _digest_json(value: Any) -> str:
    return _sha256_text(_canonical_json(value))


def _redact(value: str, max_bytes: int = 500) -> str:
    cleaned, _count, _truncated = redact_ci_logs(value, max_bytes=max_bytes)
    return cleaned


def _redact_value(value: str, max_chars: int) -> str:
    cleaned, _count, _truncated = redact_ci_logs(value, max_bytes=max(1, max_chars * 4))
    return cleaned[:max_chars].strip()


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


def _clean_label(value: Any, fallback: str, max_len: int = 256) -> str:
    text = _CONTROL_RE.sub("", str(value or "")).strip()
    return text[:max_len] if text else fallback


def _require_int(value: Any, *, positive: bool = True) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Expected an integer identifier.")
    if positive and value <= 0:
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Expected a positive integer identifier.")
    return value


_DECIMAL_ID_RE = re.compile(r"^[1-9][0-9]*$")
_PROVENANCE_STATUSES = frozenset({"available", "unknown", "unavailable"})


def _decimal_id_text(value: Any) -> str | None:
    """Return canonical decimal text for an ID without JS number coercion."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if value > 0 else None
    if isinstance(value, str) and _DECIMAL_ID_RE.fullmatch(value):
        return value
    return None


def _bool_or_none(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _resolve_provenance_view(raw_prov: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a consistent provenance view without inferring Composio use or defaulting to false."""
    provided = isinstance(raw_prov, dict)
    provenance: dict[str, Any] = dict(raw_prov) if provided else {}
    managed: bool | None = None
    for key in ("managed_execution_used", "managed_capability_used", "managed_execute_called"):
        managed = _bool_or_none(provenance.get(key))
        if managed is not None:
            break
    cm_raw = provenance.get("composio_managed")
    cm = cm_raw if isinstance(cm_raw, dict) else None
    m50_raw = provenance.get("m50_github_engine")
    m50 = m50_raw if isinstance(m50_raw, dict) else None
    if managed is None and cm is not None:
        managed = _bool_or_none(cm.get("used"))
    source_raw = provenance.get("evidence_retrieved_via")
    if not isinstance(source_raw, str) or not source_raw.strip():
        source_raw = provenance.get("evidence_retrieval_source")
    source = source_raw.strip() if isinstance(source_raw, str) and source_raw.strip() else None
    if source is None and cm is not None:
        cm_source = cm.get("source")
        if isinstance(cm_source, str) and cm_source.strip():
            source = cm_source.strip()
    if source is None and m50 is not None:
        m50_source = m50.get("source")
        if isinstance(m50_source, str) and m50_source.strip():
            source = m50_source.strip()
    if source is None and m50 is not None and m50.get("used") is True:
        source = M50_SOURCE
    composio_count = sum(1 for item in items if item.get("retrieval_source") == COMPOSIO_SOURCE)
    m50_count = sum(1 for item in items if item.get("retrieval_source") == M50_SOURCE)
    if source is None:
        if composio_count > 0 and m50_count > 0:
            source = "mixed"
        elif composio_count > 0:
            source = COMPOSIO_SOURCE
        elif m50_count > 0:
            source = M50_SOURCE
        elif cm is not None and cm.get("used") is True:
            source = COMPOSIO_SOURCE
    status_explicit = provenance.get("provenance_status")
    if isinstance(status_explicit, str) and status_explicit in _PROVENANCE_STATUSES:
        status = status_explicit
    elif managed is not None or source is not None:
        status = "available"
    elif not provided or not provenance:
        status = "unavailable"
    else:
        status = "unknown"
    provenance["evidence_retrieved_via"] = source
    provenance["evidence_retrieval_source"] = source
    for key in ("managed_execution_used", "managed_capability_used", "managed_execute_called"):
        provenance[key] = managed if managed is not None else (
            provenance.get(key) if isinstance(provenance.get(key), bool) else None
        )
    provenance["provenance_status"] = status
    if cm is not None:
        cm_out = dict(cm)
        cm_out["used"] = cm_out["used"] if isinstance(cm_out.get("used"), bool) else managed
        if "allowlist_unchanged" in cm_out and not isinstance(cm_out.get("allowlist_unchanged"), bool):
            cm_out["allowlist_unchanged"] = None
        provenance["composio_managed"] = cm_out
    if m50 is not None:
        m50_out = dict(m50)
        if not isinstance(m50_out.get("used"), bool):
            m50_out["used"] = (source == M50_SOURCE) if source is not None else None
        provenance["m50_github_engine"] = m50_out
    return provenance


def _api_evidence_item(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    for key in ("run_id", "job_id"):
        if key in out:
            out[key] = _decimal_id_text(out.get(key))
    details = out.get("details")
    if isinstance(details, dict):
        d = dict(details)
        for key in ("run_id", "job_id"):
            if key in d:
                d[key] = _decimal_id_text(d.get(key))
        if out.get("evidence_type") in {"workflow_run", "workflow_job"} and "id" in d:
            d["id"] = _decimal_id_text(d.get("id"))
        out["details"] = d
    return out


def serialize_investigation_result_ids(result: dict[str, Any]) -> dict[str, Any]:
    """Serialize persisted investigation IDs as decimal strings at the API boundary."""
    def _convert(value: Any) -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for key, val in value.items():
                if key in {"run_id", "job_id", "failing_run_id"} and not isinstance(val, (dict, list)):
                    out[key] = _decimal_id_text(val)
                else:
                    out[key] = _convert(val)
            return out
        if isinstance(value, list):
            return [_convert(item) for item in value]
        return value

    out = _convert(result)
    items = out.get("evidence_items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                item.update(_api_evidence_item(item))
    return out


def _normalize_branch(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Branch reference must be a string.")
    cleaned = _CONTROL_RE.sub("", value).strip()
    if not cleaned:
        return None
    if not _BRANCH_RE.match(cleaned) or ".." in cleaned:
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Branch reference is malformed.")
    return cleaned


class _Trail:
    """Local hash-chained audit trail matching P7.0/P7.1 WorkflowAuditEvent."""

    def __init__(self) -> None:
        self.events: list[WorkflowAuditEvent] = []
        self._prev = "0" * 64

    def emit(self, stage: str, status: str = "OK", detail: dict[str, Any] | None = None) -> WorkflowAuditEvent:
        safe_detail = _sanitize_detail(detail or {})
        sequence = len(self.events) + 1
        recorded_at = _now_iso()
        payload = {
            "sequence": sequence,
            "stage": stage,
            "status": status,
            "recorded_at": recorded_at,
            "detail": safe_detail,
            "prev_digest": self._prev,
        }
        digest = _sha256_text(_canonical_json(payload))
        event = WorkflowAuditEvent(
            sequence=sequence,
            stage=stage,
            status=status,
            recorded_at=recorded_at,
            detail=safe_detail,
            prev_digest=self._prev,
            event_digest=digest,
        )
        self.events.append(event)
        self._prev = digest
        return event


@dataclass
class ManagedInvestigationBinding:
    workspace_id: str
    project_id: str
    repository_record_id: str
    repository_github_id: int
    repository_full_name: str
    connection_id: str
    connected_account_id: str
    connection_view: SelfServiceConnectionView
    grant_id: str
    grant_view: ResourceGrantView
    actor_id: str
    actor_role: str
    adapter: Any = None


def _build_state_epoch_fn(app_state: Any):
    factory = getattr(app_state, "database", None)
    if factory is None or not callable(factory):
        def _missing_epoch(_workspace_id: str, _connected_account_id: str) -> str:
            raise ComposioUnavailable("Authorization state datastore is unavailable.")

        return _missing_epoch

    def _epoch(workspace_id: str, connected_account_id: str) -> str:
        try:
            with factory() as db:
                ctrl_row = db.get(WorkspaceControl, workspace_id)
                ks = ctrl_row.kill_switch_state if ctrl_row is not None else "normal"
                ks_ts = ctrl_row.updated_at if ctrl_row is not None else 0
                if ks == "emergency_halt":
                    raise ComposioDenied("Execution blocked by emergency_halt.")
                conn_rows = db.scalars(
                    select(SelfServiceConnectionRecord)
                    .where(
                        SelfServiceConnectionRecord.workspace_id == workspace_id,
                        SelfServiceConnectionRecord.credential_ref == connected_account_id,
                    )
                    .order_by(SelfServiceConnectionRecord.id)
                ).all()
                if not conn_rows or any(r.status != "CONNECTED" for r in conn_rows):
                    raise ComposioDenied("Managed connection is unavailable or revoked.")
                conn_parts = [f"{r.id}:{r.status}:{r.revision}:{r.updated_at}" for r in conn_rows]
                all_grants = db.scalars(
                    select(ResourceGrantRecord)
                    .where(
                        ResourceGrantRecord.workspace_id == workspace_id,
                        ResourceGrantRecord.connection_id.in_([r.id for r in conn_rows]),
                    )
                    .order_by(ResourceGrantRecord.id)
                ).all()
                grant_parts: list[str] = []
                for grant in all_grants:
                    try:
                        g_rev = ResourceGrantView.model_validate_json(grant.grant_json).revision
                    except ValueError:
                        g_rev = -1
                    grant_parts.append(f"{grant.id}:{grant.status}:{g_rev}:{grant.updated_at}")
                raw_epoch = f"{ks}:{ks_ts}|{'/'.join(conn_parts)}|{'/'.join(grant_parts)}"
                return hashlib.sha256(raw_epoch.encode("utf-8")).hexdigest()[:24]
        except (ComposioDenied, ComposioUnavailable):
            raise
        except Exception:  # noqa: BLE001 - fail closed on datastore failure
            raise ComposioUnavailable("Authorization state could not be verified; failing closed.") from None

    return _epoch


def _build_managed_adapter(app_state: Any, db: Any, binding: ManagedInvestigationBinding) -> Any:
    resolution = resolve_app_managed_provider_config(app_state)
    factory = getattr(app_state, "workflow_managed_adapter_factory", None)
    if factory is not None:
        if not callable(factory):
            raise CIInvestigationError(
                "Configured managed adapter factory is not callable.",
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                details={"fallback_allowed": False, "bypass_allowed": False},
            )
        try:
            adapter = factory(
                db=db,
                workspace_id=binding.workspace_id,
                project_id=binding.project_id,
                binding=binding,
            )
        except CIInvestigationError:
            raise
        except (ComposioDenied, ComposioUnavailable) as exc:
            raise CIInvestigationError(
                _redact(str(exc), max_bytes=300),
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                details={"fallback_allowed": False, "bypass_allowed": False},
            ) from None
        except Exception as exc:  # noqa: BLE001
            raise CIInvestigationError(
                f"Managed adapter factory failed: {type(exc).__name__}.",
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                details={"fallback_allowed": False, "bypass_allowed": False},
            ) from None
        if adapter is None:
            raise CIInvestigationError(
                "Managed adapter factory returned no adapter.",
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                details={"fallback_allowed": False, "bypass_allowed": False},
            )
        try:
            validate_managed_provider_adapter(adapter)
        except (ComposioDenied, ComposioUnavailable) as exc:
            raise CIInvestigationError(
                _redact(str(exc), max_bytes=300),
                status_code=409,
                code="MANAGED_INTEGRATION_UNAVAILABLE",
                details={"fallback_allowed": False, "bypass_allowed": False},
            ) from None
        return adapter

    if resolution.blocked_code is not None:
        raise CIInvestigationError(
            _redact(resolution.blocked_reason, max_bytes=300),
            status_code=409,
            code="MANAGED_INTEGRATION_UNAVAILABLE",
            details={"fallback_allowed": False, "bypass_allowed": False},
        )
    if not (resolution.fixture_authorized or resolution.credential_configured):
        raise CIInvestigationError(
            "Managed integration is not configured (no approved fixture transport or Composio key).",
            status_code=409,
            code="MANAGED_INTEGRATION_UNAVAILABLE",
            details={"fallback_allowed": False, "bypass_allowed": False},
        )
    try:
        fixture_default_mode = (
            EXECUTION_MODE_SESSION
            if resolution.fixture_authorized and not resolution.execution_mode_explicit
            else None
        )
        adapter = create_composio_adapter_for_app(
            app_state,
            session_manager=get_app_composio_session_manager(app_state),
            state_epoch_fn=_build_state_epoch_fn(app_state),
            metrics=get_app_managed_metrics(app_state),
            execution_mode=fixture_default_mode,
        )
        validate_managed_provider_adapter(adapter)
        return adapter
    except (ComposioDenied, ComposioUnavailable) as exc:
        raise CIInvestigationError(
            _redact(str(exc), max_bytes=300),
            status_code=409,
            code="MANAGED_INTEGRATION_UNAVAILABLE",
            details={"fallback_allowed": False, "bypass_allowed": False},
        ) from None


def _parse_managed_source_identity(source: ProjectSourceRecord | None, repo: Repository) -> str:
    if source is None or source.source_type != "github_account_repository":
        raise CIInvestigationError(
            "Managed investigation requires a github_account_repository project source.",
            status_code=409,
            code="MANAGED_REPOSITORY_SOURCE_REQUIRED",
        )
    if source.stale:
        raise CIInvestigationError(
            "Project repository source is stale.",
            status_code=409,
            code="PROJECT_SOURCE_STALE",
        )
    repo_id = parse_managed_resource_id(source.resource_id)
    if repo_id is None or int(repo_id) != int(repo.github_id):
        raise CIInvestigationError(
            "Managed repository source does not match the selected repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if not source.connection_id:
        raise CIInvestigationError(
            "Managed repository source has no authorized connection binding.",
            status_code=409,
            code="MANAGED_CONNECTION_REVOKED",
        )
    return str(source.connection_id)


def resolve_managed_investigation_binding(
    db,
    app_state: Any,
    *,
    workspace_id: str,
    project_id: str,
    source: ProjectSourceRecord | None,
    repo: Repository,
    actor_id: str,
    actor_role: str,
    require_adapter: bool = True,
) -> ManagedInvestigationBinding:
    """Resolve connection, grant, canonical repo identity, and managed adapter server-side."""
    connection_id = _parse_managed_source_identity(source, repo)
    if source is None:  # pragma: no cover - guarded above
        raise CIInvestigationError(
            "Managed repository source is missing.", status_code=409, code="MANAGED_REPOSITORY_SOURCE_REQUIRED"
        )
    connection_row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
    if (
        connection_row is None
        or connection_row.workspace_id != workspace_id
        or connection_row.status != "CONNECTED"
    ):
        raise CIInvestigationError(
            "Managed connection is revoked or unavailable.",
            status_code=403,
            code="MANAGED_CONNECTION_REVOKED",
        )
    try:
        connection_view = SelfServiceConnectionView.model_validate_json(connection_row.connection_json)
    except (ValueError, ValidationError):
        raise CIInvestigationError(
            "Managed connection state is malformed.",
            status_code=403,
            code="MANAGED_CONNECTION_INVALID",
        ) from None
    if (
        connection_view.connection_id != connection_row.id
        or connection_view.workspace_id != workspace_id
        or connection_view.owner_id != connection_row.owner_id
        or connection_row.provider_id != "github"
        or connection_view.provider_id != "github"
        or connection_view.auth_strategy != "composio_managed"
        or connection_view.status != "CONNECTED"
        or connection_row.status != "CONNECTED"
        or connection_view.health_status in {"revoked", "degraded"}
        or connection_view.rotation_pending is not None
        or connection_view.revocation_pending
        or not str(connection_row.credential_ref or "").strip()
        or not str(connection_view.credential_ref or "").strip()
        or str(connection_row.credential_ref) != str(connection_view.credential_ref)
    ):
        raise CIInvestigationError(
            "Managed connection identity or authorization strategy is invalid.",
            status_code=403,
            code="MANAGED_CONNECTION_INVALID",
        )
    if parse_managed_resource_id(source.resource_id) != int(repo.github_id):
        raise CIInvestigationError(
            "Managed repository source does not match the selected repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    grants = list(
        db.scalars(
            select(ResourceGrantRecord)
            .where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.connection_id == connection_row.id,
                ResourceGrantRecord.resource_id == source.resource_id,
                ResourceGrantRecord.status == "ACTIVE",
            )
            .execution_options(populate_existing=True)
        ).all()
    )
    if not grants:
        raise CIInvestigationError(
            "Managed repository grant is revoked or unavailable.",
            status_code=403,
            code="MANAGED_GRANT_REVOKED",
        )
    if len(grants) > 1:
        raise CIInvestigationError(
            "Multiple active managed repository grants match this binding; explicit resolution required.",
            status_code=409,
            code="MANAGED_GRANT_AMBIGUOUS",
        )
    grant_row = grants[0]
    try:
        grant_view = ResourceGrantView.model_validate_json(grant_row.grant_json)
    except (ValueError, ValidationError):
        raise CIInvestigationError(
            "Managed repository grant state is malformed.",
            status_code=403,
            code="MANAGED_GRANT_REVOKED",
        ) from None
    if (
        grant_view.grant_id != grant_row.id
        or grant_view.connection_id != connection_row.id
        or grant_view.workspace_id != workspace_id
        or grant_view.actor_id != grant_row.actor_id
        or grant_view.resource_id != grant_row.resource_id
        or grant_view.status != "ACTIVE"
        or grant_row.status != "ACTIVE"
        or grant_view.provider_id != "github"
    ):
        raise CIInvestigationError(
            "Managed repository grant identity does not match stored authorization state.",
            status_code=403,
            code="MANAGED_GRANT_REVOKED",
        )
    identity = canonical_managed_grant_identity(grant_view)
    if identity is None or int(identity[0]) != int(repo.github_id):
        raise CIInvestigationError(
            "Managed repository grant identity does not match the selected repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    canonical_label = identity[1]
    if canonical_label.lower() != repo.name.lower():
        raise CIInvestigationError(
            "Managed repository grant label does not match the selected repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    if READ_OP not in grant_view.permitted_operations:
        raise CIInvestigationError(
            "Managed repository grant does not permit the authenticated repository read operation.",
            status_code=403,
            code="MANAGED_GRANT_DENIED",
        )
    ctrl_row = db.get(WorkspaceControl, workspace_id)
    kill_switch_state = ctrl_row.kill_switch_state if ctrl_row is not None else "normal"
    allowed, reason = check_resource_authority(
        db,
        actor_id=actor_id,
        workspace_id=workspace_id,
        connection=connection_view,
        grant=grant_view,
        operation_id=READ_OP,
        kill_switch_state=kill_switch_state,
    )
    if not allowed:
        raise CIInvestigationError(
            "Managed repository grant is not authorized for this actor.",
            status_code=403,
            code="MANAGED_GRANT_DENIED",
            details={"reason": _redact(str(reason), max_bytes=160)},
        )
    binding = ManagedInvestigationBinding(
        workspace_id=workspace_id,
        project_id=project_id,
        repository_record_id=repo.id,
        repository_github_id=int(repo.github_id),
        repository_full_name=canonical_label,
        connection_id=connection_row.id,
        # For composio_managed this is the Composio connected-account identity, never a vaulted token.
        connected_account_id=str(connection_row.credential_ref),
        connection_view=connection_view,
        grant_id=grant_row.id,
        grant_view=grant_view,
        actor_id=actor_id,
        actor_role=actor_role,
    )
    if require_adapter:
        binding.adapter = _build_managed_adapter(app_state, db, binding)
    return binding


# ---------------------------------------------------------------------------
# Normalized evidence contract
# ---------------------------------------------------------------------------


class EvidenceRedaction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    applied: bool = False
    redacted_count: int = Field(default=0, ge=0)


class EvidenceTruncation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    truncated: bool = False
    limit_bytes: int | None = Field(default=None, ge=1)


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1, max_length=96)
    evidence_type: Literal[
        "repository",
        "workflow_run",
        "workflow_job",
        "commit",
        "repository_file",
        "ci_log",
    ]
    repository_id: int = Field(gt=0)
    repository_full_name: str = Field(min_length=3, max_length=256)
    run_id: int | None = Field(default=None, gt=0)
    job_id: int | None = Field(default=None, gt=0)
    commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    path: str | None = Field(default=None, max_length=400)
    retrieval_source: Literal["composio_managed_github_read_only", "m50_github_engine"]
    source_tool: str = Field(min_length=1, max_length=128)
    retrieved_at: str = Field(min_length=1, max_length=64)
    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    redaction: EvidenceRedaction = Field(default_factory=EvidenceRedaction)
    truncation: EvidenceTruncation = Field(default_factory=EvidenceTruncation)
    availability: Literal["available", "unavailable"] = "available"
    failure_code: str | None = Field(default=None, max_length=128)
    failure_reason: str | None = Field(default=None, max_length=500)
    details: dict[str, Any] = Field(default_factory=dict)


class DiagnosisLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=400)
    line: int | None = Field(default=None, ge=1, le=1_000_000)
    evidence_id: str = Field(min_length=1, max_length=96)


class InvestigationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=400)
    action: Literal["create", "modify"] = "modify"
    content: str = Field(max_length=65_536)


BoundedNote = Annotated[str, Field(min_length=1, max_length=500)]
RemediationText = Annotated[str, Field(min_length=1, max_length=1000)]
EvidenceIdText = Annotated[str, Field(min_length=1, max_length=96)]


class InvestigationDiagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    failure_summary: str = Field(min_length=1, max_length=1000)
    likely_root_cause: str = Field(min_length=1, max_length=2000)
    supporting_evidence_ids: list[EvidenceIdText] = Field(min_length=1, max_length=20)
    reasoning: str = Field(min_length=1, max_length=8000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    uncertainty: str = Field(min_length=1, max_length=2000)
    missing_evidence: list[BoundedNote] = Field(default_factory=list, max_length=20)
    limitations: list[BoundedNote] = Field(default_factory=list, max_length=20)
    remediation: list[RemediationText] = Field(min_length=1, max_length=10)
    affected_locations: list[DiagnosisLocation] = Field(default_factory=list, max_length=20)
    actionable: bool
    edits: list[InvestigationEdit] = Field(default_factory=list, max_length=10)


def parse_investigation_diagnosis(raw: Any) -> InvestigationDiagnosis:
    cleaned = raw
    if isinstance(raw, InvestigationDiagnosis):
        cleaned = raw.model_dump()
    elif isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].strip().startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise DiagnosisValidationError("MODEL_OUTPUT_INVALID: Model response did not contain a JSON object.")
        try:
            cleaned = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            raise DiagnosisValidationError("MODEL_OUTPUT_INVALID: Model response was not valid JSON.") from None
    if not isinstance(cleaned, dict):
        raise DiagnosisValidationError("MODEL_OUTPUT_INVALID: Model response JSON must be an object.")
    try:
        return InvestigationDiagnosis.model_validate(cleaned)
    except ValidationError as exc:
        raise DiagnosisValidationError(
            f"MODEL_OUTPUT_INVALID: diagnosis failed schema validation ({exc.error_count()} error(s))."
        ) from None


def _redact_diagnosis_fields(diagnosis: InvestigationDiagnosis) -> InvestigationDiagnosis:
    data = diagnosis.model_dump()
    data["failure_summary"] = _redact_value(str(data["failure_summary"]), 1000)
    data["likely_root_cause"] = _redact_value(str(data["likely_root_cause"]), 2000)
    data["reasoning"] = _redact_value(str(data["reasoning"]), 8000)
    data["uncertainty"] = _redact_value(str(data["uncertainty"]), 2000)
    data["missing_evidence"] = [_redact_value(item, 500) for item in data["missing_evidence"]]
    data["limitations"] = [_redact_value(item, 500) for item in data["limitations"]]
    data["remediation"] = [_redact_value(item, 1000) for item in data["remediation"]]
    data["affected_locations"] = [
        {**loc, "path": loc["path"].replace("\\", "/").strip()} for loc in data["affected_locations"]
    ]
    data["edits"] = [
        {**edit, "path": edit["path"].replace("\\", "/").strip()} for edit in data["edits"]
    ]
    try:
        return InvestigationDiagnosis.model_validate(data)
    except ValidationError as exc:
        raise DiagnosisValidationError(
            f"MODEL_OUTPUT_INVALID: diagnosis failed validation after redaction ({exc.error_count()} error(s))."
        ) from None


def validate_diagnosis_against_evidence(
    diagnosis: InvestigationDiagnosis, evidence_items: list[dict[str, Any]]
) -> dict[str, Any]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in evidence_items:
        eid = str(item.get("evidence_id") or "")
        if not eid or eid in by_id:
            raise DiagnosisValidationError("MODEL_EVIDENCE_REFERENCE_INVALID: duplicate/missing evidence id.")
        by_id[eid] = item
    available_ids = {
        eid for eid, item in by_id.items() if item.get("availability") == "available"
    }
    unavailable_ids = sorted(set(by_id) - available_ids)
    supporting = list(diagnosis.supporting_evidence_ids)
    if len(set(supporting)) != len(supporting):
        raise DiagnosisValidationError("MODEL_EVIDENCE_REFERENCE_INVALID: duplicate supporting evidence ids.")
    for eid in supporting:
        if eid not in by_id:
            raise DiagnosisValidationError(
                f"MODEL_EVIDENCE_REFERENCE_INVALID: unknown supporting evidence id '{eid}'."
            )
        if eid not in available_ids:
            raise DiagnosisValidationError(
                f"MODEL_EVIDENCE_REFERENCE_INVALID: unavailable evidence id '{eid}' cannot support a claim."
            )

    grounded_paths: set[str] = set()
    for item in evidence_items:
        if item.get("availability") != "available":
            continue
        if item.get("evidence_type") == "repository_file" and item.get("path"):
            try:
                grounded_paths.add(validate_safe_repo_path(str(item["path"])))
            except ValueError:
                continue
        if item.get("evidence_type") == "commit":
            for changed in (item.get("details") or {}).get("files", []) or []:
                if isinstance(changed, dict) and isinstance(changed.get("filename"), str):
                    try:
                        grounded_paths.add(validate_safe_repo_path(changed["filename"]))
                    except ValueError:
                        continue

    for location in diagnosis.affected_locations:
        if location.evidence_id not in by_id or location.evidence_id not in available_ids:
            raise DiagnosisValidationError(
                f"MODEL_EVIDENCE_REFERENCE_INVALID: location references unknown/unavailable evidence '{location.evidence_id}'."
            )
        try:
            safe_path = validate_safe_repo_path(location.path)
        except ValueError:
            raise DiagnosisValidationError(
                "MODEL_EVIDENCE_REFERENCE_INVALID: affected location path is unsafe."
            ) from None
        if safe_path not in grounded_paths:
            raise DiagnosisValidationError(
                f"MODEL_EVIDENCE_REFERENCE_INVALID: affected location '{safe_path}' is not grounded in evidence."
            )
        item = by_id[location.evidence_id]
        if item.get("evidence_type") == "repository_file" and item.get("path") != safe_path:
            raise DiagnosisValidationError(
                "MODEL_EVIDENCE_REFERENCE_INVALID: location evidence id does not match its file path."
            )
        if item.get("evidence_type") == "commit":
            commit_files = {
                changed.get("filename")
                for changed in (item.get("details") or {}).get("files", []) or []
                if isinstance(changed, dict)
            }
            if safe_path not in commit_files:
                raise DiagnosisValidationError(
                    "MODEL_EVIDENCE_REFERENCE_INVALID: location path is not in the cited commit evidence."
                )

    if diagnosis.actionable:
        has_actionable_evidence = any(
            by_id[eid].get("evidence_type") in {"ci_log", "repository_file"} for eid in supporting
        )
        if not has_actionable_evidence:
            raise DiagnosisValidationError(
                "MODEL_OUTPUT_INVALID: actionable diagnosis must cite available file or log evidence."
            )
    if diagnosis.edits and not diagnosis.actionable:
        raise DiagnosisValidationError(
            "MODEL_OUTPUT_INVALID: proposed edits require an actionable diagnosis."
        )
    if diagnosis.edits:
        available_file_paths = {
            str(item.get("path"))
            for item in evidence_items
            if item.get("availability") == "available"
            and item.get("evidence_type") == "repository_file"
            and item.get("path")
        }
        for edit in diagnosis.edits:
            try:
                safe_edit_path = validate_safe_repo_path(edit.path)
            except ValueError:
                raise DiagnosisValidationError(
                    "MODEL_EVIDENCE_REFERENCE_INVALID: proposed edit path is unsafe."
                ) from None
            if edit.action == "modify" and safe_edit_path not in available_file_paths:
                raise DiagnosisValidationError(
                    f"MODEL_EVIDENCE_REFERENCE_INVALID: proposed edit '{safe_edit_path}' is not grounded in pinned file evidence."
                )
            if edit.action == "create" and safe_edit_path in available_file_paths:
                raise DiagnosisValidationError(
                    f"MODEL_OUTPUT_INVALID: create edit targets an existing pinned file '{safe_edit_path}'."
                )

    runtime_gaps = [eid for eid in unavailable_ids]
    if runtime_gaps and not (diagnosis.missing_evidence or diagnosis.limitations):
        raise DiagnosisValidationError(
            "MODEL_OUTPUT_INVALID: unavailable evidence must be reported in missing_evidence or limitations."
        )

    return {
        "validated": True,
        "supporting_evidence_ids": supporting,
        "supporting_count": len(supporting),
        "available_evidence_count": len(available_ids),
        "unavailable_evidence_ids": unavailable_ids,
        "actionable": diagnosis.actionable,
        "missing_evidence_count": len(diagnosis.missing_evidence),
        "limitations_count": len(diagnosis.limitations),
        "grounded_paths": sorted(grounded_paths),
    }


# ---------------------------------------------------------------------------
# Managed provider retrieval
# ---------------------------------------------------------------------------


# (removed unused helper)


def _managed_call(
    binding: ManagedInvestigationBinding,
    *,
    tool_slug: str,
    arguments: dict[str, Any],
    stage: str,
    trail: _Trail,
    calls: list[dict[str, Any]],
) -> tuple[Any, bool, int, str | None]:
    if (
        tool_slug in EXCLUDED_META_TOOLS
        or tool_slug not in ALLOWED_GITHUB_READ_TOOLS
        or tool_slug not in MANAGED_GITHUB_TOOL_SCHEMAS
    ):
        raise CIInvestigationError(
            f"Managed tool '{tool_slug}' is blocked by MercurivOps governance.",
            status_code=403,
            code="COMPOSIO_TOOL_DENIED",
            failure_stage=stage,
            details={"fallback_allowed": False, "bypass_allowed": False},
        )
    if binding.adapter is None:
        raise CIInvestigationError(
            "Managed integration adapter is unavailable.",
            status_code=409,
            code="MANAGED_INTEGRATION_UNAVAILABLE",
            failure_stage=stage,
            details={"fallback_allowed": False, "bypass_allowed": False},
        )
    try:
        result = binding.adapter.execute_governed_tool(
            workspace_id=binding.workspace_id,
            user_id=binding.actor_id,
            connected_account_id=binding.connected_account_id,
            tool_slug=tool_slug,
            arguments=arguments,
            authorized_repository_full_name=binding.repository_full_name,
            expected_repository_id=binding.repository_github_id,
        )
    except ComposioDenied as exc:
        raise CIInvestigationError(
            _redact(str(exc), max_bytes=300),
            status_code=403,
            code="COMPOSIO_TOOL_DENIED",
            failure_stage=stage,
            details={"fallback_allowed": False, "bypass_allowed": False},
        ) from None
    except ComposioUnavailable as exc:
        raise CIInvestigationError(
            _redact(str(exc), max_bytes=300),
            status_code=503,
            code="MANAGED_INTEGRATION_UNAVAILABLE",
            failure_stage=stage,
            details={"fallback_allowed": False, "bypass_allowed": False},
        ) from None
    if not isinstance(result, dict):
        raise CIInvestigationError(
            "Managed tool returned a malformed response.",
            status_code=502,
            code="EVIDENCE_MALFORMED",
            failure_stage=stage,
        )
    if result.get("tool") != tool_slug:
        raise CIInvestigationError(
            "Managed tool response slug mismatch.",
            status_code=502,
            code="EVIDENCE_MALFORMED",
            failure_stage=stage,
        )
    observed_id = result.get("repository_id")
    observed_name = result.get("repository")
    if (
        isinstance(observed_id, bool)
        or not isinstance(observed_id, int)
        or observed_id != binding.repository_github_id
        or not isinstance(observed_name, str)
        or observed_name.lower() != binding.repository_full_name.lower()
    ):
        raise CIInvestigationError(
            "Managed tool response repository identity mismatch.",
            status_code=409,
            code="EVIDENCE_MISMATCH",
            failure_stage=stage,
        )
    data = result.get("data")
    truncated = bool(result.get("truncated"))
    redacted_count = result.get("redacted_secrets") if isinstance(result.get("redacted_secrets"), int) else 0
    session_id = result.get("session_id") if isinstance(result.get("session_id"), str) else None
    execution_mode = str(result.get("execution_mode") or "unknown")
    result_digest = _digest_json(
        {"tool": tool_slug, "repository_id": observed_id, "full_name": observed_name, "data": data}
    )
    call_record = {
        "tool_slug": tool_slug,
        "stage": stage,
        "execution_mode": execution_mode,
        "session_id": session_id,
        "repository_id": observed_id,
        "repository_full_name": observed_name,
        "untrusted_content": bool(result.get("untrusted_content")),
        "redacted_secrets": max(0, int(redacted_count or 0)),
        "truncated": truncated,
        "result_digest": result_digest,
    }
    calls.append(call_record)
    trail.emit(
        "managed_tool_executed",
        "OK",
        {
            "tool_slug": tool_slug,
            "stage": stage,
            "execution_mode": execution_mode,
            "session_id": session_id,
            "repository_id": observed_id,
            "repository_full_name": observed_name,
            "redacted_secrets": max(0, int(redacted_count or 0)),
            "truncated": truncated,
            "result_digest": result_digest,
        },
    )
    return data, truncated, max(0, int(redacted_count or 0)), session_id


def _provider_failure(stage: str, exc: CIInvestigationError, trail: _Trail) -> EngineeringWorkflowError:
    code = exc.code or "EVIDENCE_UNAVAILABLE"
    reason = f"{code}: {_redact(exc.message, max_bytes=500)}"
    trail.emit(stage, "FAILED", {"reason": reason, "code": code})
    trail.emit("workflow_failed", "FAILED", {"stage": stage, "reason": reason, "code": code})
    return EngineeringWorkflowError(stage, reason, audit_events=trail.events)


def _validate_repository_binding(
    obj: Any, *, expected_repo_id: int, expected_full_name: str, code: str = "EVIDENCE_MISMATCH"
) -> None:
    if obj is None:
        return
    if not isinstance(obj, dict):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository binding metadata is malformed.")
    if "id" in obj:
        rid = obj.get("id")
        if isinstance(rid, bool) or not isinstance(rid, int) or rid != expected_repo_id:
            raise EvidencePayloadError(code, "Cross-repository or mismatched repository id in provider evidence.")
    if "full_name" in obj:
        fname = obj.get("full_name")
        if not isinstance(fname, str) or fname.lower() != expected_full_name.lower():
            raise EvidencePayloadError(code, "Cross-repository or mismatched repository name in provider evidence.")


def _split_owner_repo(full_name: str) -> tuple[str, str]:
    try:
        canonical = validate_repository_full_name(full_name)
    except ValueError:
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Authorized repository name is not canonical.") from None
    owner, repo = canonical.split("/", 1)
    return owner, repo


def _normalize_runs(
    data: Any,
    *,
    expected_repo_id: int,
    expected_full_name: str,
    truncated: bool,
) -> list[dict[str, Any]]:
    if truncated or not isinstance(data, dict):
        raise EvidencePayloadError("EVIDENCE_UNAVAILABLE", "Workflow run evidence response was truncated or malformed.")
    raw_runs = data.get("workflow_runs")
    if not isinstance(raw_runs, list):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run evidence is missing workflow_runs list.")
    if len(raw_runs) > 100:
        raise EvidencePayloadError("EVIDENCE_LIMIT_EXCEEDED", "Workflow run evidence exceeded the bounded list limit.")
    normalized: dict[int, tuple[str, dict[str, Any]]] = {}
    for raw in raw_runs:
        if not isinstance(raw, dict):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run entry was not an object.")
        try:
            run_id = _require_int(raw.get("id"))
        except EvidencePayloadError:
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run is missing a valid numeric id.") from None
        head_sha = raw.get("head_sha")
        if not isinstance(head_sha, str) or not _SHA40_RE.match(head_sha):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run is missing a valid head_sha.")
        head_sha = head_sha.lower()
        _validate_repository_binding(
            raw.get("repository"),
            expected_repo_id=expected_repo_id,
            expected_full_name=expected_full_name,
        )
        _validate_repository_binding(
            raw.get("head_repository"),
            expected_repo_id=expected_repo_id,
            expected_full_name=expected_full_name,
        )
        if "repository_id" in raw:
            try:
                _validate_repository_binding(
                    {"id": raw.get("repository_id")},
                    expected_repo_id=expected_repo_id,
                    expected_full_name=expected_full_name,
                )
            except EvidencePayloadError:
                raise
        conclusion_raw = raw.get("conclusion")
        if conclusion_raw is not None and not isinstance(conclusion_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run conclusion is malformed.")
        status_raw = raw.get("status")
        if status_raw is not None and not isinstance(status_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run status is malformed.")
        attempt_raw = raw.get("run_attempt", raw.get("attempt"))
        attempt: int | None = None
        if attempt_raw is not None:
            if isinstance(attempt_raw, bool) or not isinstance(attempt_raw, int) or attempt_raw < 1:
                raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow run attempt is malformed.")
            attempt = attempt_raw
        workflow_id_raw = raw.get("workflow_id")
        if workflow_id_raw is not None and (
            isinstance(workflow_id_raw, bool) or not isinstance(workflow_id_raw, (int, str))
        ):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow id is malformed.")
        entry = {
            "id": run_id,
            "workflow_id": workflow_id_raw,
            "name": _clean_label(raw.get("name"), "workflow", 200),
            "status": _clean_label(status_raw, "unknown", 64),
            "conclusion": _clean_label(conclusion_raw, "unknown", 64) if conclusion_raw is not None else None,
            "head_branch": _normalize_branch(raw.get("head_branch")),
            "head_sha": head_sha,
            "event": _clean_label(raw.get("event"), "unknown", 128),
            "attempt": attempt,
            "created_at": _clean_label(raw.get("created_at"), "", 64) or None,
            "updated_at": _clean_label(raw.get("updated_at"), "", 64) or None,
            "html_url": _clean_label(raw.get("html_url"), "", 500) or None,
        }
        encoded = _canonical_json(entry)
        if run_id in normalized:
            if normalized[run_id][0] != encoded:
                raise EvidencePayloadError("EVIDENCE_CONTRADICTORY", "Contradictory duplicate workflow run evidence.")
            continue
        normalized[run_id] = (encoded, entry)
    runs = [item[1] for item in normalized.values()]
    runs.sort(key=lambda item: ((item.get("updated_at") or item.get("created_at") or ""), item["id"]), reverse=True)
    return runs


def _normalize_jobs(
    data: Any,
    *,
    expected_repo_id: int,
    expected_full_name: str,
    run_id: int,
    truncated: bool,
) -> list[dict[str, Any]]:
    if truncated or not isinstance(data, dict):
        raise EvidencePayloadError("EVIDENCE_UNAVAILABLE", "Workflow job evidence response was truncated or malformed.")
    raw_jobs = data.get("jobs")
    if not isinstance(raw_jobs, list):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job evidence is missing jobs list.")
    if len(raw_jobs) > 100:
        raise EvidencePayloadError("EVIDENCE_LIMIT_EXCEEDED", "Workflow job evidence exceeded the bounded list limit.")
    normalized: dict[int, tuple[str, dict[str, Any]]] = {}
    for raw in raw_jobs[:50]:
        if not isinstance(raw, dict):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job entry was not an object.")
        job_id = _require_int(raw.get("id"))
        if "run_id" in raw:
            raw_run_id = raw.get("run_id")
            if isinstance(raw_run_id, bool) or not isinstance(raw_run_id, int) or raw_run_id != run_id:
                raise EvidencePayloadError("EVIDENCE_MISMATCH", "Workflow job run_id does not match the selected run.")
        _validate_repository_binding(
            raw.get("repository"),
            expected_repo_id=expected_repo_id,
            expected_full_name=expected_full_name,
        )
        _validate_repository_binding(
            raw.get("head_repository"),
            expected_repo_id=expected_repo_id,
            expected_full_name=expected_full_name,
        )
        steps_out: list[dict[str, Any]] = []
        raw_steps = raw.get("steps")
        steps = raw_steps if isinstance(raw_steps, list) else []
        if raw_steps is not None and not isinstance(raw_steps, list):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job steps are malformed.")
        for step in steps[:50]:
            if not isinstance(step, dict):
                raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job step is malformed.")
            number = step.get("number")
            if number is not None and (isinstance(number, bool) or not isinstance(number, int) or number < 0):
                raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job step number is malformed.")
            steps_out.append(
                {
                    "number": number,
                    "name": _clean_label(step.get("name"), "step", 200),
                    "status": _clean_label(step.get("status"), "unknown", 64),
                    "conclusion": _clean_label(step.get("conclusion"), "", 64) or None,
                }
            )
        failed_step_raw = raw.get("failed_step")
        if failed_step_raw is not None and not isinstance(failed_step_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job failed_step is malformed.")
        failed_step = _clean_label(failed_step_raw, "", 200) or None
        if failed_step is None:
            for step in steps_out:
                if str(step.get("conclusion") or "").lower() == "failure":
                    failed_step = step["name"]
                    break
        conclusion_raw = raw.get("conclusion")
        status_raw = raw.get("status")
        if conclusion_raw is not None and not isinstance(conclusion_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job conclusion is malformed.")
        if status_raw is not None and not isinstance(status_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Workflow job status is malformed.")
        entry = {
            "id": job_id,
            "run_id": run_id,
            "name": _clean_label(raw.get("name"), "job", 200),
            "status": _clean_label(status_raw, "unknown", 64),
            "conclusion": _clean_label(conclusion_raw, "", 64) or None,
            "failed_step": failed_step,
            "steps": steps_out,
            "started_at": _clean_label(raw.get("started_at"), "", 64) or None,
            "completed_at": _clean_label(raw.get("completed_at"), "", 64) or None,
            "html_url": _clean_label(raw.get("html_url"), "", 500) or None,
        }
        encoded = _canonical_json(entry)
        if job_id in normalized:
            if normalized[job_id][0] != encoded:
                raise EvidencePayloadError("EVIDENCE_CONTRADICTORY", "Contradictory duplicate workflow job evidence.")
            continue
        normalized[job_id] = (encoded, entry)
    jobs = [item[1] for item in normalized.values()]
    jobs.sort(key=lambda item: item["id"])
    return jobs


def _normalize_commit(
    data: Any,
    *,
    expected_repo_id: int,
    expected_full_name: str,
    commit_sha: str,
    truncated: bool,
) -> dict[str, Any]:
    if truncated or not isinstance(data, dict):
        raise EvidencePayloadError("EVIDENCE_UNAVAILABLE", "Commit evidence response was truncated or malformed.")
    raw_sha = data.get("sha")
    if not isinstance(raw_sha, str) or not _SHA40_RE.match(raw_sha):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Commit evidence is missing a valid sha.")
    if raw_sha.lower() != commit_sha.lower():
        raise EvidencePayloadError("EVIDENCE_MISMATCH", "Commit evidence sha does not match the failing commit.")
    _validate_repository_binding(
        data.get("repository"),
        expected_repo_id=expected_repo_id,
        expected_full_name=expected_full_name,
    )
    commit_obj = data.get("commit") if isinstance(data.get("commit"), dict) else {}
    message_raw = commit_obj.get("message", data.get("message", ""))
    if message_raw is not None and not isinstance(message_raw, str):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Commit message is malformed.")
    message = _redact_value(str(message_raw or ""), 2000)
    author_raw = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else data.get("author")
    author_out: dict[str, Any] = {}
    if isinstance(author_raw, dict):
        author_out = {
            "name": _clean_label(author_raw.get("name"), "", 200) or None,
            "login": _clean_label(author_raw.get("login"), "", 200) or None,
            "date": _clean_label(author_raw.get("date"), "", 64) or None,
        }
    files_out: list[dict[str, Any]] = []
    raw_files = data.get("files")
    if raw_files is not None and not isinstance(raw_files, list):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Commit files metadata is malformed.")
    for raw_file in (raw_files or [])[:50]:
        if not isinstance(raw_file, dict):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Commit file entry is malformed.")
        filename_raw = raw_file.get("filename", raw_file.get("path"))
        if not isinstance(filename_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Commit file entry is missing a filename.")
        try:
            filename = validate_safe_repo_path(filename_raw)
        except ValueError:
            raise EvidencePayloadError(
                "EVIDENCE_PATH_REJECTED", "Unsafe repository path in commit evidence was rejected."
            ) from None
        status_raw = raw_file.get("status")
        entry: dict[str, Any] = {
            "filename": filename,
            "status": _clean_label(status_raw, "modified", 32),
        }
        for field in ("additions", "deletions", "changes"):
            value = raw_file.get(field)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise EvidencePayloadError("EVIDENCE_MALFORMED", f"Commit file {field} is malformed.")
            entry[field] = value
        files_out.append(entry)
    stats_out: dict[str, int] = {}
    stats_raw = data.get("stats")
    if isinstance(stats_raw, dict):
        for field in ("additions", "deletions", "total"):
            value = stats_raw.get(field)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                stats_out[field] = value
    return {
        "sha": raw_sha.lower(),
        "message": message,
        "author": author_out,
        "files": files_out,
        "stats": stats_out,
    }


def _file_content_result(
    data: Any,
    *,
    truncated: bool,
    path: str,
    commit_sha: str,
    max_file_bytes: int,
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Return (available details, unavailable reason code, truncated)."""
    if truncated or isinstance(data, str):
        return None, "EVIDENCE_RESPONSE_TRUNCATED", True
    if not isinstance(data, dict):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository content response was not an object.")
    if data.get("type") is not None and str(data.get("type")).lower() != "file":
        return None, "EVIDENCE_NOT_A_FILE", False
    if data.get("path") is not None:
        provider_path = data.get("path")
        if not isinstance(provider_path, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository content path is malformed.")
        try:
            normalized_path = validate_safe_repo_path(provider_path)
        except ValueError:
            raise EvidencePayloadError("EVIDENCE_PATH_REJECTED", "Unsafe path in repository content response.") from None
        if normalized_path != path:
            raise EvidencePayloadError("EVIDENCE_MISMATCH", "Repository content path does not match requested path.")
    encoding_raw = data.get("encoding")
    content_raw = data.get("content")
    if content_raw is None or encoding_raw is None:
        return None, "EVIDENCE_CONTENT_UNAVAILABLE", False
    if not isinstance(encoding_raw, str) or not isinstance(content_raw, str):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository content encoding/content is malformed.")
    if encoding_raw.lower() != "base64":
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository content must be base64-encoded.")
    cleaned_b64 = re.sub(r"\s+", "", content_raw)
    if len(cleaned_b64) > 131_072:
        return None, "EVIDENCE_TOO_LARGE", True
    try:
        decoded = base64.b64decode(cleaned_b64, validate=True)
    except (binascii.Error, ValueError):
        raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository content was not valid base64.") from None
    original_size = len(decoded)
    text = decoded.decode("utf-8", errors="replace")
    redacted, redacted_count, red_truncated = redact_ci_logs(text, max_bytes=max_file_bytes)
    was_truncated = bool(red_truncated or original_size > max_file_bytes)
    blob_sha = data.get("sha") if isinstance(data.get("sha"), str) else None
    return (
        {
            "path": path,
            "commit_sha": commit_sha,
            "content": redacted,
            "original_size": original_size,
            "blob_sha": _clean_label(blob_sha, "", 64) or None,
        },
        None,
        was_truncated,
    )


def _item_digest(item: dict[str, Any]) -> str:
    return _digest_json(item)


def _run_id_for_provider(owner: str, repo_name: str) -> dict[str, Any]:
    return {"owner": owner, "repo": repo_name}


def _collect_managed_evidence(
    binding: ManagedInvestigationBinding,
    *,
    run_id: int | None,
    evidence_paths: list[str] | None,
    trail: _Trail,
    max_evidence_files: int,
    max_file_bytes: int,
) -> dict[str, Any]:
    calls: list[dict[str, Any]] = []
    owner, repo_name = _split_owner_repo(binding.repository_full_name)
    repo_base = _run_id_for_provider(owner, repo_name)
    items: list[dict[str, Any]] = []
    runtime_gaps: list[dict[str, Any]] = []
    retrieved_at = _now_iso()

    def _call(slug: str, arguments: dict[str, Any], stage: str):
        try:
            return _managed_call(
                binding,
                tool_slug=slug,
                arguments=arguments,
                stage=stage,
                trail=trail,
                calls=calls,
            )
        except CIInvestigationError as exc:
            raise _provider_failure(stage, exc, trail) from None

    def _emit_evidence(item: EvidenceItem) -> None:
        trail.emit(
            "evidence_item_normalized",
            "OK" if item.availability == "available" else "UNAVAILABLE",
            {
                "evidence_id": item.evidence_id,
                "evidence_type": item.evidence_type,
                "repository_id": item.repository_id,
                "commit_sha": item.commit_sha,
                "run_id": item.run_id,
                "job_id": item.job_id,
                "path": item.path,
                "retrieval_source": item.retrieval_source,
                "source_tool": item.source_tool,
                "content_digest": item.content_digest,
                "redaction": item.redaction.model_dump(),
                "truncation": item.truncation.model_dump(),
                "availability": item.availability,
                "failure_code": item.failure_code,
            },
        )

    # Repository metadata evidence + identity validation.
    repo_data, repo_truncated, repo_adapter_redacted, _ = _call(
        "GITHUB_GET_A_REPOSITORY", dict(repo_base), "repository_read"
    )
    if repo_truncated or not isinstance(repo_data, dict):
        raise EvidencePayloadError("EVIDENCE_UNAVAILABLE", "Repository metadata response was truncated or malformed.")
    try:
        observed_repo_id = _require_int(repo_data.get("id"))
        observed_full_name_raw = repo_data.get("full_name")
        if not isinstance(observed_full_name_raw, str):
            raise EvidencePayloadError("EVIDENCE_MALFORMED", "Repository metadata is missing full_name.")
        observed_full_name = validate_repository_full_name(observed_full_name_raw)
    except (ValueError, EvidencePayloadError) as exc:
        raise EvidencePayloadError("EVIDENCE_MALFORMED", str(exc) or "Repository metadata is malformed.") from None
    if (
        observed_repo_id != binding.repository_github_id
        or observed_full_name.lower() != binding.repository_full_name.lower()
    ):
        raise EvidencePayloadError("EVIDENCE_MISMATCH", "Repository metadata does not match the authorized repository.")
    repo_details = {
        "id": observed_repo_id,
        "full_name": observed_full_name,
        "default_branch": _clean_label(repo_data.get("default_branch"), "main", 256),
        "private": bool(repo_data.get("private")) if "private" in repo_data else None,
        "html_url": _clean_label(repo_data.get("html_url"), "", 500) or None,
    }
    repo_digest = _digest_json(repo_details)
    repo_item = EvidenceItem(
        evidence_id=f"ev_repo_{observed_repo_id}",
        evidence_type="repository",
        repository_id=observed_repo_id,
        repository_full_name=observed_full_name,
        retrieval_source=COMPOSIO_SOURCE,
        source_tool="GITHUB_GET_A_REPOSITORY",
        retrieved_at=retrieved_at,
        content_digest=repo_digest,
        redaction=EvidenceRedaction(applied=repo_adapter_redacted > 0, redacted_count=repo_adapter_redacted),
        truncation=EvidenceTruncation(truncated=False),
        availability="available",
        details=repo_details,
    )
    items.append(repo_item.model_dump())
    _emit_evidence(repo_item)

    # Workflow runs.
    try:
        runs_data, runs_truncated, _runs_red, _ = _call(
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            {**repo_base, "per_page": 30},
            "ci_run_discovery",
        )
        runs = _normalize_runs(
            runs_data,
            expected_repo_id=binding.repository_github_id,
            expected_full_name=binding.repository_full_name,
            truncated=runs_truncated,
        )
    except CIInvestigationError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "ci_run_discovery", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "ci_run_discovery", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None
    except EvidencePayloadError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "ci_run_discovery", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "ci_run_discovery", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None

    selected_run: dict[str, Any] | None = None
    if run_id is not None:
        selected_run = next((item for item in runs if int(item["id"]) == int(run_id)), None)
        if selected_run is None:
            trail.emit(
                "workflow_failed",
                "FAILED",
                {"stage": "ci_run_discovery", "reason": f"WORKFLOW_RUN_NOT_FOUND: run {run_id} not found"},
            )
            raise EngineeringWorkflowError(
                "ci_run_discovery",
                f"WORKFLOW_RUN_NOT_FOUND: Workflow run {run_id} was not found in authorized repository evidence.",
                audit_events=trail.events,
            )
        if str(selected_run.get("conclusion") or "").lower() != "failure":
            trail.emit(
                "workflow_failed",
                "FAILED",
                {"stage": "ci_run_discovery", "reason": "WORKFLOW_RUN_NOT_FAILED"},
            )
            raise EngineeringWorkflowError(
                "ci_run_discovery",
                f"WORKFLOW_RUN_NOT_FAILED: Workflow run {run_id} is not a failed run.",
                audit_events=trail.events,
            )
    else:
        selected_run = next(
            (item for item in runs if str(item.get("conclusion") or "").lower() == "failure"), None
        )
        if selected_run is None:
            trail.emit(
                "workflow_failed",
                "FAILED",
                {"stage": "ci_run_discovery", "reason": "WORKFLOW_RUN_NOT_FOUND: no failed run"},
            )
            raise EngineeringWorkflowError(
                "ci_run_discovery",
                "WORKFLOW_RUN_NOT_FOUND: No failed workflow run was found for this repository.",
                audit_events=trail.events,
            )
    failing_run_id = int(selected_run["id"])
    commit_sha = str(selected_run["head_sha"]).lower()
    run_details = dict(selected_run)
    run_digest = _digest_json(run_details)
    run_item = EvidenceItem(
        evidence_id=f"ev_run_{failing_run_id}",
        evidence_type="workflow_run",
        repository_id=binding.repository_github_id,
        repository_full_name=binding.repository_full_name,
        run_id=failing_run_id,
        commit_sha=commit_sha,
        retrieval_source=COMPOSIO_SOURCE,
        source_tool="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        retrieved_at=retrieved_at,
        content_digest=run_digest,
        redaction=EvidenceRedaction(applied=False, redacted_count=0),
        truncation=EvidenceTruncation(truncated=False),
        availability="available",
        details=run_details,
    )
    items.append(run_item.model_dump())
    _emit_evidence(run_item)

    # Jobs for the selected failed run.
    try:
        jobs_data, jobs_truncated, _jobs_red, _ = _call(
            "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
            {**repo_base, "run_id": failing_run_id, "per_page": 100},
            "ci_job_evidence",
        )
        jobs = _normalize_jobs(
            jobs_data,
            expected_repo_id=binding.repository_github_id,
            expected_full_name=binding.repository_full_name,
            run_id=failing_run_id,
            truncated=jobs_truncated,
        )
    except CIInvestigationError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "ci_job_evidence", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "ci_job_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None
    except EvidencePayloadError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "ci_job_evidence", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "ci_job_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None
    for job in jobs:
        job_item = EvidenceItem(
            evidence_id=f"ev_job_{job['id']}",
            evidence_type="workflow_job",
            repository_id=binding.repository_github_id,
            repository_full_name=binding.repository_full_name,
            run_id=failing_run_id,
            job_id=int(job["id"]),
            commit_sha=commit_sha,
            retrieval_source=COMPOSIO_SOURCE,
            source_tool="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
            retrieved_at=retrieved_at,
            content_digest=_digest_json(job),
            redaction=EvidenceRedaction(applied=False, redacted_count=0),
            truncation=EvidenceTruncation(truncated=False),
            availability="available",
            details=job,
        )
        items.append(job_item.model_dump())
        _emit_evidence(job_item)
    if not jobs:
        runtime_gaps.append(
            {
                "code": "CI_JOBS_UNAVAILABLE",
                "need": "workflow_jobs",
                "message": "No workflow job evidence was returned for the failed run.",
                "evidence_id": None,
                "retrieval_source": COMPOSIO_SOURCE,
                "fallback_allowed": False,
                "bypass_allowed": False,
            }
        )

    # Commit metadata at the exact failing commit SHA.
    try:
        commit_data, commit_truncated, _commit_red, _ = _call(
            "GITHUB_GET_A_COMMIT",
            {**repo_base, "sha": commit_sha},
            "commit_evidence",
        )
        commit_details = _normalize_commit(
            commit_data,
            expected_repo_id=binding.repository_github_id,
            expected_full_name=binding.repository_full_name,
            commit_sha=commit_sha,
            truncated=commit_truncated,
        )
    except CIInvestigationError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "commit_evidence", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "commit_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None
    except EvidencePayloadError as exc:
        trail.emit("workflow_failed", "FAILED", {"stage": "commit_evidence", "reason": f"{exc.code}: {exc.message}"})
        raise EngineeringWorkflowError(
            "commit_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
        ) from None
    commit_digest = _digest_json(commit_details)
    commit_item = EvidenceItem(
        evidence_id=f"ev_commit_{commit_sha[:12]}",
        evidence_type="commit",
        repository_id=binding.repository_github_id,
        repository_full_name=binding.repository_full_name,
        run_id=failing_run_id,
        commit_sha=commit_sha,
        retrieval_source=COMPOSIO_SOURCE,
        source_tool="GITHUB_GET_A_COMMIT",
        retrieved_at=retrieved_at,
        content_digest=commit_digest,
        redaction=EvidenceRedaction(applied=False, redacted_count=0),
        truncation=EvidenceTruncation(truncated=False),
        availability="available",
        details=commit_details,
    )
    items.append(commit_item.model_dump())
    _emit_evidence(commit_item)

    # Select bounded, safe, commit-pinned repository file paths.
    if evidence_paths is not None:
        candidate_paths = []
        for raw_path in evidence_paths[:max_evidence_files]:
            try:
                candidate_paths.append(validate_safe_repo_path(raw_path))
            except ValueError as exc:
                trail.emit("workflow_failed", "FAILED", {"stage": "file_evidence", "reason": str(exc)})
                raise EngineeringWorkflowError(
                    "file_evidence", f"EVIDENCE_PATH_REJECTED: {exc}", audit_events=trail.events
                ) from None
    else:
        candidate_paths = []
        for changed in commit_details.get("files", []):
            if len(candidate_paths) >= max_evidence_files:
                break
            path_value = changed.get("filename")
            if isinstance(path_value, str) and path_value not in candidate_paths:
                candidate_paths.append(path_value)
    if not candidate_paths:
        runtime_gaps.append(
            {
                "code": "REPOSITORY_EVIDENCE_UNAVAILABLE",
                "need": "repository_content",
                "message": "No safe commit-pinned repository file paths were available to inspect.",
                "evidence_id": None,
                "retrieval_source": COMPOSIO_SOURCE,
                "fallback_allowed": False,
                "bypass_allowed": False,
            }
        )

    for path in candidate_paths[:max_evidence_files]:
        file_id = f"ev_file_{_sha256_text(path)[:12]}"
        try:
            file_data, file_truncated, _file_red, _ = _call(
                "GITHUB_GET_REPOSITORY_CONTENT",
                {**repo_base, "path": path, "sha": commit_sha},
                "file_evidence",
            )
        except CIInvestigationError as exc:
            trail.emit("workflow_failed", "FAILED", {"stage": "file_evidence", "reason": f"{exc.code}: {exc.message}"})
            raise EngineeringWorkflowError(
                "file_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
            ) from None
        try:
            details, unavailable_code, content_truncated = _file_content_result(
                file_data,
                truncated=file_truncated,
                path=path,
                commit_sha=commit_sha,
                max_file_bytes=max_file_bytes,
            )
        except EvidencePayloadError as exc:
            trail.emit("workflow_failed", "FAILED", {"stage": "file_evidence", "reason": f"{exc.code}: {exc.message}"})
            raise EngineeringWorkflowError(
                "file_evidence", f"{exc.code}: {_redact(exc.message, max_bytes=500)}", audit_events=trail.events
            ) from None
        if details is None:
            reason = unavailable_code or "EVIDENCE_UNAVAILABLE"
            marker = {"path": path, "commit_sha": commit_sha, "availability": "unavailable", "code": reason}
            file_item = EvidenceItem(
                evidence_id=file_id,
                evidence_type="repository_file",
                repository_id=binding.repository_github_id,
                repository_full_name=binding.repository_full_name,
                run_id=failing_run_id,
                commit_sha=commit_sha,
                path=path,
                retrieval_source=COMPOSIO_SOURCE,
                source_tool="GITHUB_GET_REPOSITORY_CONTENT",
                retrieved_at=retrieved_at,
                content_digest=_digest_json(marker),
                redaction=EvidenceRedaction(applied=False, redacted_count=0),
                truncation=EvidenceTruncation(truncated=bool(reason in {"EVIDENCE_RESPONSE_TRUNCATED", "EVIDENCE_TOO_LARGE"}), limit_bytes=max_file_bytes if reason in {"EVIDENCE_RESPONSE_TRUNCATED", "EVIDENCE_TOO_LARGE"} else None),
                availability="unavailable",
                failure_code=reason,
                failure_reason=_redact(f"Commit-pinned file evidence unavailable for '{path}'.", max_bytes=500),
                details={"path": path, "commit_sha": commit_sha},
            )
            items.append(file_item.model_dump())
            _emit_evidence(file_item)
            runtime_gaps.append(
                {
                    "code": reason,
                    "need": "repository_content",
                    "message": f"Commit-pinned file evidence unavailable for '{path}' ({reason}).",
                    "evidence_id": file_id,
                    "path": path,
                    "retrieval_source": COMPOSIO_SOURCE,
                    "fallback_allowed": False,
                    "bypass_allowed": False,
                }
            )
            continue
        content = str(details["content"])
        redacted_count = content.count(_SECRET_MARKER)
        file_item = EvidenceItem(
            evidence_id=file_id,
            evidence_type="repository_file",
            repository_id=binding.repository_github_id,
            repository_full_name=binding.repository_full_name,
            run_id=failing_run_id,
            commit_sha=commit_sha,
            path=path,
            retrieval_source=COMPOSIO_SOURCE,
            source_tool="GITHUB_GET_REPOSITORY_CONTENT",
            retrieved_at=retrieved_at,
            content_digest=_sha256_text(content),
            redaction=EvidenceRedaction(applied=redacted_count > 0, redacted_count=redacted_count),
            truncation=EvidenceTruncation(truncated=bool(content_truncated), limit_bytes=max_file_bytes if content_truncated else None),
            availability="available",
            details=details,
        )
        items.append(file_item.model_dump())
        _emit_evidence(file_item)

    return {
        "items": items,
        "failing_run_id": failing_run_id,
        "commit_sha": commit_sha,
        "selected_run": selected_run,
        "repository_details": repo_details,
        "jobs": jobs,
        "commit_details": commit_details,
        "runtime_gaps": runtime_gaps,
        "managed_calls": calls,
        "managed_adapter_redacted_total": sum(int(call.get("redacted_secrets") or 0) for call in calls),
        "managed_truncated_calls": sum(1 for call in calls if call.get("truncated")),
        "managed_tools_used": sorted({str(call["tool_slug"]) for call in calls}),
        "session_ids": sorted({str(call["session_id"]) for call in calls if call.get("session_id")}),
        "execution_modes": sorted({str(call.get("execution_mode")) for call in calls}),
    }


def discover_candidate_workflow_runs(
    binding: ManagedInvestigationBinding,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    """List authorized failed workflow runs through the frozen managed read-only tool."""
    owner, repo_name = _split_owner_repo(binding.repository_full_name)
    calls: list[dict[str, Any]] = []
    trail = _Trail()
    try:
        data, truncated, redacted_count, session_id = _managed_call(
            binding,
            tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            arguments={"owner": owner, "repo": repo_name, "per_page": min(100, max(1, int(limit) * 2))},
            stage="ci_run_discovery",
            trail=trail,
            calls=calls,
        )
        runs = _normalize_runs(
            data,
            expected_repo_id=binding.repository_github_id,
            expected_full_name=binding.repository_full_name,
            truncated=truncated,
        )
    except CIInvestigationError as exc:
        raise exc
    except EvidencePayloadError as exc:
        raise CIInvestigationError(
            f"{exc.code}: {_redact(exc.message, max_bytes=300)}",
            status_code=409,
            code=exc.code,
            failure_stage="ci_run_discovery",
        ) from None
    failed_runs = [item for item in runs if str(item.get("conclusion") or "").lower() == "failure"]
    bounded = failed_runs[: max(1, min(int(limit), 50))]
    api_runs: list[dict[str, Any]] = []
    for item in bounded:
        item_id = _decimal_id_text(item.get("id"))
        if item_id is None:
            raise CIInvestigationError(
                "Workflow run evidence is missing a valid numeric id.",
                status_code=409,
                code="EVIDENCE_MALFORMED",
                failure_stage="ci_run_discovery",
            )
        entry = dict(item)
        entry["id"] = item_id
        entry["id_text"] = item_id
        api_runs.append(entry)
    managed_tools_used = sorted({str(call["tool_slug"]) for call in calls})
    managed_used = bool(calls)
    allowlist_unchanged = all(tool in ALLOWED_GITHUB_READ_TOOLS for tool in managed_tools_used)
    candidate_provenance = {
        "provenance_status": "available",
        "evidence_retrieved_via": COMPOSIO_SOURCE if managed_used else None,
        "evidence_retrieval_source": COMPOSIO_SOURCE if managed_used else None,
        "managed_execution_used": managed_used,
        "managed_capability_used": managed_used,
        "managed_execute_called": managed_used,
        "tools_used": managed_tools_used,
        "tool_call_count": len(calls),
        "execution_mode": calls[0].get("execution_mode") if calls else None,
        "session_id": session_id,
        "redacted_secrets": redacted_count,
        "truncated": truncated,
        "allowlist_unchanged": allowlist_unchanged,
        "composio_managed": {
            "used": managed_used,
            "source": COMPOSIO_SOURCE,
            "execution_mode": calls[0].get("execution_mode") if calls else None,
            "tools_used": managed_tools_used,
            "tool_call_count": len(calls),
            "session_ids": sorted({str(call["session_id"]) for call in calls if call.get("session_id")}),
            "redacted_secrets": redacted_count,
            "truncated_payloads": sum(1 for call in calls if call.get("truncated")),
            "allowlist_unchanged": allowlist_unchanged,
            "fallback_allowed": False,
            "bypass_allowed": False,
        },
        "m50_github_engine": {
            "used": False,
            "source": None,
            "operations_used": [],
            "log_available": False,
            "fallback_allowed": False,
            "bypass_allowed": False,
        },
        "evidence_sources": {
            COMPOSIO_SOURCE: 1 if managed_used else 0,
            M50_SOURCE: 0,
        },
        "fallback_allowed": False,
        "bypass_allowed": False,
    }
    return {
        "repository": {
            "repository_record_id": binding.repository_record_id,
            "github_repository_id": binding.repository_github_id,
            "full_name": binding.repository_full_name,
        },
        "runs": api_runs,
        "total_failed_runs": len(failed_runs),
        "source": COMPOSIO_SOURCE if managed_used else None,
        "provenance": candidate_provenance,
        "write_execution": dict(WRITE_EXECUTION_DISABLED),
        "write_execution_enabled": False,
    }


def _collect_m50_log(
    *,
    engine: Any,
    installation_id: int,
    github_repository_id: int,
    repository_full_name: str,
    failing_run_id: int,
    max_log_bytes: int,
    trail: _Trail,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    retrieved_at = _now_iso()
    evidence_id = f"ev_log_{failing_run_id}"
    if not callable(getattr(engine, "read_logs", None)):
        failure_reason = "M50 GitHub engine does not expose the authorized bounded read_logs operation."
        marker = {
            "evidence_id": evidence_id,
            "availability": "unavailable",
            "code": "CI_LOG_UNAVAILABLE",
        }
        item = EvidenceItem(
            evidence_id=evidence_id,
            evidence_type="ci_log",
            repository_id=github_repository_id,
            repository_full_name=repository_full_name,
            run_id=failing_run_id,
            retrieval_source=M50_SOURCE,
            source_tool="read_logs",
            retrieved_at=retrieved_at,
            content_digest=_digest_json(marker),
            redaction=EvidenceRedaction(applied=False, redacted_count=0),
            truncation=EvidenceTruncation(truncated=False),
            availability="unavailable",
            failure_code="CI_LOG_UNAVAILABLE",
            failure_reason=_redact(failure_reason, max_bytes=500),
            details={"run_id": failing_run_id, "job_id": None},
        )
        trail.emit(
            "ci_log_unavailable",
            "UNAVAILABLE",
            {"evidence_id": evidence_id, "retrieval_source": M50_SOURCE, "reason": "CI_LOG_UNAVAILABLE"},
        )
        gap = {
            "code": "CI_LOG_UNAVAILABLE",
            "need": "ci_job_logs",
            "message": "CI job logs could not be retrieved from the M50 GitHub evidence engine; no fallback is used.",
            "evidence_id": evidence_id,
            "retrieval_source": M50_SOURCE,
            "fallback_allowed": False,
            "bypass_allowed": False,
        }
        return item.model_dump(), gap
    try:
        logs_res = engine.read_logs(
            installation_id,
            github_repository_id,
            failing_run_id,
            max_bytes=max_log_bytes,
        )
        excerpt = getattr(logs_res, "excerpt", None)
        if not isinstance(excerpt, str):
            raise ValueError("read_logs returned a malformed excerpt")
        excerpt_clean, local_redacted, local_truncated = redact_ci_logs(excerpt, max_bytes=max_log_bytes)
        redacted_count = max(0, int(getattr(logs_res, "redacted_count", 0) or 0)) + local_redacted
        truncated = bool(getattr(logs_res, "truncated", False) or local_truncated)
        details = {
            "run_id": failing_run_id,
            "job_id": getattr(logs_res, "job_id", None),
            "excerpt": excerpt_clean,
            "retrieval_note": "Bounded CI job log excerpt retrieved through the explicit M50 GitHub evidence engine.",
        }
        item = EvidenceItem(
            evidence_id=evidence_id,
            evidence_type="ci_log",
            repository_id=github_repository_id,
            repository_full_name=repository_full_name,
            run_id=failing_run_id,
            retrieval_source=M50_SOURCE,
            source_tool="read_logs",
            retrieved_at=retrieved_at,
            content_digest=_sha256_text(excerpt_clean),
            redaction=EvidenceRedaction(applied=redacted_count > 0, redacted_count=redacted_count),
            truncation=EvidenceTruncation(truncated=truncated, limit_bytes=max_log_bytes if truncated else None),
            availability="available",
            details=details,
        )
        trail.emit(
            "ci_log_retrieved",
            "OK",
            {
                "evidence_id": evidence_id,
                "retrieval_source": M50_SOURCE,
                "source_tool": "read_logs",
                "content_digest": item.content_digest,
                "redacted_count": redacted_count,
                "truncated": truncated,
                "limit_bytes": max_log_bytes,
            },
        )
        return item.model_dump(), None
    except Exception as exc:  # noqa: BLE001 - unavailable logs are reported honestly, never fabricated
        failure_reason = _redact(f"{type(exc).__name__}: {exc}", max_bytes=500)
        marker = {
            "evidence_id": evidence_id,
            "availability": "unavailable",
            "code": "CI_LOG_UNAVAILABLE",
        }
        item = EvidenceItem(
            evidence_id=evidence_id,
            evidence_type="ci_log",
            repository_id=github_repository_id,
            repository_full_name=repository_full_name,
            run_id=failing_run_id,
            retrieval_source=M50_SOURCE,
            source_tool="read_logs",
            retrieved_at=retrieved_at,
            content_digest=_digest_json(marker),
            redaction=EvidenceRedaction(applied=False, redacted_count=0),
            truncation=EvidenceTruncation(truncated=False),
            availability="unavailable",
            failure_code="CI_LOG_UNAVAILABLE",
            failure_reason=failure_reason,
            details={"run_id": failing_run_id, "job_id": None},
        )
        trail.emit(
            "ci_log_unavailable",
            "UNAVAILABLE",
            {"evidence_id": evidence_id, "retrieval_source": M50_SOURCE, "reason": "CI_LOG_UNAVAILABLE"},
        )
        gap = {
            "code": "CI_LOG_UNAVAILABLE",
            "need": "ci_job_logs",
            "message": "CI job logs could not be retrieved from the M50 GitHub evidence engine; no fallback is used.",
            "evidence_id": evidence_id,
            "retrieval_source": M50_SOURCE,
            "fallback_allowed": False,
            "bypass_allowed": False,
        }
        return item.model_dump(), gap


# ---------------------------------------------------------------------------
# Optional grounded patch validation
# ---------------------------------------------------------------------------


class PinnedEvidenceProvider:
    """Minimal pinned provider used only by prepare_github_change_proposal (no M50 file reads)."""

    def __init__(self, files: dict[str, str], commit_sha: str) -> None:
        self._files = dict(files)
        self._commit_sha = commit_sha.lower()

    def read_file_pinned(
        self, installation_id: int, repo_id: int, path: str, commit_sha: str
    ) -> str | None:  # noqa: ARG002
        if str(commit_sha).lower() != self._commit_sha:
            raise PermissionError("Pinned evidence provider rejected a non-failing commit read.")
        return self._files.get(path)


def _unavailable_patch(
    *,
    code: str,
    message: str,
    trail: _Trail,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {"status": "not_validated", "reason": code, "message": _redact(message, max_bytes=500)}
    if extra:
        payload.update(extra)
    trail.emit("patch_validation_unavailable", "UNAVAILABLE", {"code": code, "message": payload["message"], **(extra or {})})
    return payload


def _validate_and_build_patch(
    *,
    result_context: dict[str, Any],
    diagnosis: InvestigationDiagnosis,
    binding: ManagedInvestigationBinding,
    source_root: Path,
    context_base_commit: str | None,
    workspace_id: str,
    project_id: str,
    objective: str,
    base_branch: str,
    run_id: int,
    commit_sha: str,
    trail: _Trail,
    workspace_base_dir: str | Path | None,
    validation_executable: str,
    validation_args: list[str],
    validation_timeout_seconds: int,
    max_files: int,
    max_bytes: int,
    prefer_worktree: bool,
    cleanup_workspace: bool,
    validation_contract: Any = None,
    validation_isolation_backend: Any = None,
) -> dict[str, Any]:
    runner: ValidationRunner | None = None
    contract_summary: dict[str, Any] | None = None
    if validation_contract is not None:
        if not isinstance(validation_contract, ValidationContract):
            raise EngineeringWorkflowError(
                "patch_validation",
                "VALIDATION_CONTRACT_UNAVAILABLE: Workflow validation contract configuration is invalid.",
                audit_events=trail.events,
            )
        runner = ValidationRunner(
            validation_contract, isolation_backend=validation_isolation_backend
        )
        contract_summary = validation_contract.public_summary()
    contract_fields = {
        "validation_contract": contract_summary,
    }

    def _run_validation(workspace_root: Any) -> dict[str, Any]:
        if runner is None:
            return execute_governed_command(
                CommandRequest(
                    executable=validation_executable,
                    args=list(validation_args),
                    cwd=workspace_root,
                    timeout_seconds=validation_timeout_seconds,
                ),
                allowed_root=workspace_root,
            )
        result = runner.run(
            default_validation_invocation(validation_contract), workspace_root=workspace_root
        )
        return result.model_dump(mode="json")

    def _blocked_validation(result: dict[str, Any]) -> bool:
        return runner is not None and (
            str(result.get("status") or "") == "blocked" or result.get("executed") is False
        )

    if not diagnosis.edits:
        return {
            "proposed_edits": [],
            "patch": None,
            "github_proposal": None,
            "approval_operations": [],
            "patch_validation": {
                "status": "not_proposed",
                "reason": "NO_PATCH_PROPOSED",
                "message": "No patch was proposed; diagnosis and remediation guidance are available for review.",
            },
            "exec_workspace_id": None,
            "workspace_mode": None,
            "workspace_base_revision": None,
            "baseline_command": None,
            "validation_command": None,
            "verification": None,
            **contract_fields,
            "baseline_validation_result": None,
            "validation_result": None,
        }
    if not context_base_commit or str(context_base_commit).lower() != commit_sha.lower():
        return {
            "proposed_edits": [],
            "patch": None,
            "github_proposal": None,
            "approval_operations": [],
            "patch_validation": _unavailable_patch(
                code="SOURCE_CHECKOUT_COMMIT_MISMATCH",
                message="Authorized local checkout commit does not match the failing commit; proposed patch was not validated or surfaced.",
                trail=trail,
                extra={
                    "failing_commit_sha": commit_sha,
                    "checkout_commit_sha": context_base_commit,
                    "limitation": "Patch validation requires a checkout at the exact failing commit SHA.",
                },
            ),
            "exec_workspace_id": None,
            "workspace_mode": None,
            "workspace_base_revision": None,
            "baseline_command": None,
            "validation_command": None,
            "verification": None,
            **contract_fields,
            "baseline_validation_result": None,
            "validation_result": None,
        }

    pinned_files: dict[str, dict[str, Any]] = {}
    for item in result_context["items"]:
        if item.get("evidence_type") == "repository_file" and item.get("availability") == "available":
            pinned_files[str(item["path"])] = item

    normalized_edits: list[InvestigationEdit] = []
    seen_paths: set[str] = set()
    total_bytes = 0
    if len(diagnosis.edits) > max_files:
        raise EngineeringWorkflowError(
            "patch_validation",
            f"PATCH_VALIDATION_FAILED: Proposed patch exceeds max_files={max_files}.",
            audit_events=trail.events,
        )
    for edit in diagnosis.edits:
        try:
            safe_path = validate_safe_repo_path(edit.path)
        except ValueError as exc:
            trail.emit("patch_validation_failed", "FAILED", {"reason": str(exc)})
            raise EngineeringWorkflowError(
                "patch_validation", f"PATCH_VALIDATION_FAILED: {exc}", audit_events=trail.events
            ) from None
        if safe_path in seen_paths:
            trail.emit("patch_validation_failed", "FAILED", {"reason": f"duplicate path {safe_path}"})
            raise EngineeringWorkflowError(
                "patch_validation",
                f"PATCH_VALIDATION_FAILED: Duplicate proposed edit path rejected: {safe_path}",
                audit_events=trail.events,
            )
        seen_paths.add(safe_path)
        if not github.safe_text(edit.content):
            trail.emit("patch_validation_failed", "FAILED", {"reason": "credential pattern in proposed edit"})
            raise EngineeringWorkflowError(
                "patch_validation",
                f"PATCH_VALIDATION_FAILED: Credential pattern detected in proposed edit '{safe_path}'.",
                audit_events=trail.events,
            )
        total_bytes += len(edit.content.encode("utf-8"))
        if total_bytes > max_bytes:
            trail.emit("patch_validation_failed", "FAILED", {"reason": "patch byte limit"})
            raise EngineeringWorkflowError(
                "patch_validation",
                f"PATCH_VALIDATION_FAILED: Proposed patch exceeds total byte limit ({max_bytes}).",
                audit_events=trail.events,
            )
        if edit.action == "modify":
            pinned = pinned_files.get(safe_path)
            if pinned is None:
                trail.emit("patch_validation_failed", "FAILED", {"reason": "unpinned modify path"})
                raise EngineeringWorkflowError(
                    "patch_validation",
                    f"PATCH_VALIDATION_FAILED: Modify target '{safe_path}' is not grounded in available pinned file evidence.",
                    audit_events=trail.events,
                )
            if pinned.get("truncation", {}).get("truncated") or pinned.get("redaction", {}).get("applied"):
                trail.emit("patch_validation_failed", "FAILED", {"reason": "redacted/truncated base"})
                raise EngineeringWorkflowError(
                    "patch_validation",
                    f"PATCH_VALIDATION_FAILED: Pinned evidence for '{safe_path}' is redacted or truncated and cannot be used as an exact patch base.",
                    audit_events=trail.events,
                )
        normalized_edits.append(
            InvestigationEdit(path=safe_path, action=edit.action, content=edit.content)
        )
    trail.emit(
        "patch_candidate_validated",
        "OK",
        {"edit_paths": [edit.path for edit in normalized_edits], "total_bytes": total_bytes},
    )

    ws_mgr = ExecutionWorkspaceManager(base_dir=workspace_base_dir)
    ew = None
    source_hashes_before = _dir_hashes(source_root)
    patch_validation: dict[str, Any]
    patch_result: dict[str, Any] | None = None
    validation_result: dict[str, Any] | None = None
    baseline_result: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    github_proposal: GitHubChangeProposal | None = None
    try:
        try:
            ew = ws_mgr.create_workspace(str(source_root), prefer_worktree=prefer_worktree)
        except Exception as exc:  # noqa: BLE001
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": _unavailable_patch(
                    code="WORKSPACE_UNAVAILABLE",
                    message=f"Isolated validation workspace could not be created: {type(exc).__name__}.",
                    trail=trail,
                ),
                "exec_workspace_id": None,
                "workspace_mode": None,
                "workspace_base_revision": None,
                "baseline_command": None,
                "validation_command": None,
                "verification": None,
            }
        trail.emit(
            "workspace_created",
            "OK",
            {
                "exec_workspace_id": ew.exec_workspace_id,
                "mode": ew.mode,
                "base_revision": ew.base_revision,
                "dirty_source": ew.dirty_source,
                "file_count": len(ew.base_hashes),
            },
        )
        if ew.base_revision and str(ew.base_revision).lower() != commit_sha.lower():
            patch_validation = _unavailable_patch(
                code="SOURCE_CHECKOUT_COMMIT_MISMATCH",
                message="Validation workspace base revision does not match the failing commit.",
                trail=trail,
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": None,
                "validation_command": None,
                "verification": None,
            }

        patch_operations: list[PatchOperation] = []
        for edit in normalized_edits:
            exists_in_workspace = edit.path in ew.base_hashes
            if edit.action == "modify":
                pinned = pinned_files.get(edit.path)
                if pinned is None or not exists_in_workspace:
                    raise EngineeringWorkflowError(
                        "patch_validation",
                        f"PATCH_VALIDATION_FAILED: Workspace base for '{edit.path}' is missing.",
                        audit_events=trail.events,
                    )
                pinned_content = str((pinned.get("details") or {}).get("content") or "")
                workspace_text = ew.base_contents.get(edit.path)
                if workspace_text is None:
                    try:
                        workspace_text = (Path(ew.workspace_root) / edit.path).read_text(encoding="utf-8")
                    except OSError:
                        workspace_text = None
                if workspace_text is None or workspace_text.replace("\r\n", "\n") != pinned_content.replace("\r\n", "\n"):
                    trail.emit("patch_validation_failed", "FAILED", {"reason": f"base mismatch {edit.path}"})
                    raise EngineeringWorkflowError(
                        "patch_validation",
                        f"PATCH_VALIDATION_FAILED: Workspace base for '{edit.path}' does not match pinned commit evidence.",
                        audit_events=trail.events,
                    )
                if edit.content.replace("\r\n", "\n") == pinned_content.replace("\r\n", "\n"):
                    trail.emit("patch_validation_failed", "FAILED", {"reason": f"no-op edit {edit.path}"})
                    raise EngineeringWorkflowError(
                        "patch_validation",
                        f"PATCH_VALIDATION_FAILED: Proposed edit for '{edit.path}' does not change file content.",
                        audit_events=trail.events,
                    )
                patch_operations.append(
                    PatchOperation(
                        path=edit.path,
                        operation="modify",
                        content=edit.content,
                        expected_base_sha256=ew.base_hashes[edit.path],
                    )
                )
            else:
                if exists_in_workspace or edit.path in pinned_files:
                    trail.emit("patch_validation_failed", "FAILED", {"reason": f"create existing {edit.path}"})
                    raise EngineeringWorkflowError(
                        "patch_validation",
                        f"PATCH_VALIDATION_FAILED: Cannot create existing file: {edit.path}",
                        audit_events=trail.events,
                    )
                patch_operations.append(
                    PatchOperation(path=edit.path, operation="create", content=edit.content)
                )

        baseline_result = _run_validation(ew.workspace_root)
        if _blocked_validation(baseline_result):
            blocked_code = str(baseline_result.get("code") or "VALIDATION_ISOLATION_UNAVAILABLE")
            patch_validation = _unavailable_patch(
                code=blocked_code,
                message=str(
                    baseline_result.get("message")
                    or "Validation capability boundary blocked baseline execution; the proposed patch was not surfaced."
                ),
                trail=trail,
                extra={
                    "validation_contract": contract_summary,
                    "validation_isolation": baseline_result.get("isolation"),
                    "baseline_validation_result": baseline_result,
                },
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": None,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": None,
            }
        baseline_exit = int(baseline_result.get("exit_code", -1)) if baseline_result.get("exit_code") is not None else -1
        trail.emit(
            "baseline_command_completed",
            "FAILED" if baseline_exit != 0 else "OK",
            {
                "exit_code": baseline_exit,
                "timed_out": bool(baseline_result.get("timed_out")),
                "duration_ms": baseline_result.get("duration_ms"),
                "contract_revision": (contract_summary or {}).get("contract_revision"),
                "validation_result_digest": baseline_result.get("result_digest"),
            },
        )
        if baseline_result.get("timed_out"):
            patch_validation = _unavailable_patch(
                code="BASELINE_TIMEOUT",
                message="Baseline validation timed out; the proposed patch was not surfaced.",
                trail=trail,
                extra={"validation_contract": contract_summary, "baseline_validation_result": baseline_result},
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": None,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": None,
            }
        if baseline_exit == 0:
            patch_validation = _unavailable_patch(
                code="BASELINE_NOT_REPRODUCED",
                message="Baseline validation passed unexpectedly; the proposed patch was not surfaced.",
                trail=trail,
                extra={"validation_contract": contract_summary, "baseline_validation_result": baseline_result},
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": None,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": None,
            }

        try:
            patch_result = ws_mgr.apply_patch(
                ew.exec_workspace_id,
                patch_operations,
                max_files=max_files,
                max_bytes=max_bytes,
            )
        except ExecutionWorkspaceError as exc:
            trail.emit("patch_apply_failed", "FAILED", {"reason": str(exc)})
            patch_validation = _unavailable_patch(
                code="PATCH_APPLY_FAILED",
                message=f"Proposed patch could not be applied in isolation: {exc}",
                trail=trail,
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": None,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": None,
            }
        trail.emit(
            "patch_applied",
            "OK",
            {
                "changed_files": [item["path"] for item in patch_result["changed_files"]],
                "diff_digest": _sha256_text(patch_result["unified_diff"]),
                "diff_bytes": len(patch_result["unified_diff"].encode("utf-8")),
            },
        )

        validation_result = _run_validation(ew.workspace_root)
        if _blocked_validation(validation_result):
            blocked_code = str(validation_result.get("code") or "VALIDATION_ISOLATION_UNAVAILABLE")
            patch_validation = _unavailable_patch(
                code=blocked_code,
                message=str(
                    validation_result.get("message")
                    or "Validation capability boundary blocked post-patch validation; the proposed patch was not surfaced."
                ),
                trail=trail,
                extra={
                    "validation_contract": contract_summary,
                    "validation_isolation": validation_result.get("isolation"),
                    "baseline_validation_result": baseline_result,
                    "validation_result": validation_result,
                },
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": validation_result,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": validation_result,
            }
        validation_exit = int(validation_result.get("exit_code", -1)) if validation_result.get("exit_code") is not None else -1
        trail.emit(
            "validation_completed",
            "OK" if validation_exit == 0 and not validation_result.get("timed_out") else "FAILED",
            {
                "exit_code": validation_exit,
                "timed_out": bool(validation_result.get("timed_out")),
                "duration_ms": validation_result.get("duration_ms"),
                "contract_revision": (contract_summary or {}).get("contract_revision"),
                "validation_result_digest": validation_result.get("result_digest"),
            },
        )
        if validation_result.get("timed_out") or validation_exit != 0:
            patch_validation = _unavailable_patch(
                code="PATCH_VALIDATION_FAILED",
                message="Post-patch validation did not pass; the proposed patch was not surfaced.",
                trail=trail,
                extra={
                    "validation_exit_code": validation_exit,
                    "timed_out": bool(validation_result.get("timed_out")),
                    "validation_contract": contract_summary,
                    "baseline_validation_result": baseline_result,
                    "validation_result": validation_result,
                },
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": validation_result,
                "verification": None,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": validation_result,
            }

        verification = verify_engineering_outcome(
            approved_files={edit.path for edit in normalized_edits},
            actual_changed_files=[item["path"] for item in patch_result["changed_files"]],
            command_result=validation_result,
            expect_tests_run=True,
            source_root=source_root,
            expected_source_hashes=source_hashes_before,
        )
        trail.emit(
            "verification_completed",
            "OK" if verification["verified"] else "FAILED",
            {
                "verified": verification["verified"],
                "verdict": verification["verdict"],
                "original_preserved": verification["original_preserved"],
                "reason_count": len(verification["reasons"]),
            },
        )
        if not verification.get("original_preserved", False):
            raise EngineeringWorkflowError(
                "verification",
                "PATCH_VALIDATION_FAILED: Original source directory changed during isolated patch validation.",
                audit_events=trail.events,
            )
        if not verification.get("verified"):
            patch_validation = _unavailable_patch(
                code="INDEPENDENT_VERIFICATION_FAILED",
                message="Independent verification did not pass; the proposed patch was not surfaced.",
                trail=trail,
                extra={"reasons": list(verification.get("reasons") or [])[:5]},
            )
            return {
                "proposed_edits": [],
                "patch": None,
                "github_proposal": None,
                "approval_operations": [],
                "patch_validation": patch_validation,
                "exec_workspace_id": ew.exec_workspace_id,
                "workspace_mode": ew.mode,
                "workspace_base_revision": ew.base_revision,
                "baseline_command": baseline_result,
                "validation_command": validation_result,
                "verification": verification,
                **contract_fields,
                "baseline_validation_result": baseline_result,
                "validation_result": validation_result,
            }

        pinned_provider_files = {
            path: str((item.get("details") or {}).get("content") or "")
            for path, item in pinned_files.items()
            if not item.get("truncation", {}).get("truncated") and not item.get("redaction", {}).get("applied")
        }
        resolved_target_branch = f"mercurivops/ci-fix-run-{run_id}"
        if resolved_target_branch == base_branch:
            resolved_target_branch = f"mercurivops/ci-fix-run-{run_id}-proposal"
        try:
            github_proposal = prepare_github_change_proposal(
                workspace_id=workspace_id,
                project_id=project_id,
                repository_id=binding.repository_github_id,
                repository_name=binding.repository_full_name,
                installation_id=int(result_context.get("installation_id", 0)),
                base_branch=base_branch,
                base_commit=commit_sha,
                target_branch=resolved_target_branch,
                proposed_files={edit.path: edit.content for edit in normalized_edits},
                provider=PinnedEvidenceProvider(pinned_provider_files, commit_sha),
            )
        except (ValueError, PermissionError) as exc:
            raise EngineeringWorkflowError(
                "proposal_prepare",
                f"PATCH_VALIDATION_FAILED: Proposal preparation failed: {_redact(str(exc), max_bytes=300)}",
                audit_events=trail.events,
            ) from None
        trail.emit(
            "proposal_prepared",
            "OK",
            {
                "proposal_id": github_proposal.proposal_id,
                "proposal_digest": github_proposal.proposal_digest,
                "target_branch": github_proposal.target_branch,
                "files": [item.path for item in github_proposal.files],
                "required_permissions": github_proposal.required_permissions,
                "unexecuted": True,
            },
        )
        trail.emit(
            "awaiting_human_approval",
            "OK",
            {
                "proposal_id": github_proposal.proposal_id,
                "proposal_digest": github_proposal.proposal_digest,
                "approval_operations": list(DEFAULT_APPROVAL_OPERATIONS),
                "write_execution_enabled": False,
                "unexecuted": True,
            },
        )
        patch_validation = {
            "status": "validated",
            "reason": None,
            "message": "Patch validated in an isolated workspace; unexecuted and awaiting human decision only.",
            "unexecuted": True,
        }
        return {
            "proposed_edits": [edit.model_dump() for edit in normalized_edits],
            "patch": patch_result,
            "github_proposal": github_proposal,
            "approval_operations": list(DEFAULT_APPROVAL_OPERATIONS),
            "patch_validation": patch_validation,
            "exec_workspace_id": ew.exec_workspace_id,
            "workspace_mode": ew.mode,
            "workspace_base_revision": ew.base_revision,
            "baseline_command": baseline_result,
            "validation_command": validation_result,
            "verification": verification,
            **contract_fields,
            "baseline_validation_result": baseline_result,
            "validation_result": validation_result,
        }
    finally:
        if ew is not None and cleanup_workspace:
            try:
                ws_mgr.cleanup_workspace(ew.exec_workspace_id)
                trail.emit("workspace_cleaned", "OK", {"exec_workspace_id": ew.exec_workspace_id, "mode": ew.mode})
            except Exception as exc:  # noqa: BLE001 - cleanup failure must not hide the validated result
                trail.emit(
                    "workspace_cleanup_failed",
                    "FAILED",
                    {"exec_workspace_id": ew.exec_workspace_id, "error": type(exc).__name__},
                )


# ---------------------------------------------------------------------------
# Result + orchestrator
# ---------------------------------------------------------------------------


class ReadOnlyCIInvestigationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["p7.3"] = P73_CONTRACT_VERSION
    workflow_id: str = ""
    status: Literal["AWAITING_APPROVAL"] = "AWAITING_APPROVAL"
    workspace_id: str
    project_id: str
    repository: dict[str, Any]
    objective: str
    failing_run_id: int
    commit_sha: str
    base_branch: str
    evidence_items: list[dict[str, Any]] = Field(default_factory=list)
    evidence_gaps: list[dict[str, Any]] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)
    diagnosis: dict[str, Any] = Field(default_factory=dict)
    diagnosis_validation: dict[str, Any] = Field(default_factory=dict)
    diagnosis_digest: str = ""
    model_metadata: dict[str, Any] = Field(default_factory=dict)
    proposed_edits: list[InvestigationEdit] = Field(default_factory=list)
    patch: dict[str, Any] | None = None
    patch_validation: dict[str, Any] = Field(default_factory=dict)
    github_proposal: GitHubChangeProposal | None = None
    approval_required: bool = True
    approval_operations: list[str] = Field(default_factory=list)
    exec_workspace_id: str | None = None
    workspace_mode: str | None = None
    workspace_base_revision: str | None = None
    baseline_command: dict[str, Any] | None = None
    validation_command: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    validation_contract: dict[str, Any] | None = None
    baseline_validation_result: dict[str, Any] | None = None
    validation_result: dict[str, Any] | None = None
    investigation_digest: str = ""
    write_execution_enabled: bool = False
    created_at: str = Field(default_factory=_now_iso)
    audit_events: list[WorkflowAuditEvent] = Field(default_factory=list)
    audit_sink_errors: list[str] = Field(default_factory=list)


def compute_investigation_digest(result_data: dict[str, Any]) -> str:
    payload = {
        key: result_data.get(key)
        for key in (
            "contract_version",
            "workspace_id",
            "project_id",
            "repository",
            "objective",
            "failing_run_id",
            "commit_sha",
            "base_branch",
            "evidence_items",
            "evidence_gaps",
            "provenance",
            "diagnosis",
            "diagnosis_validation",
            "diagnosis_digest",
            "model_metadata",
            "proposed_edits",
            "patch",
            "patch_validation",
            "github_proposal",
            "approval_operations",
            "write_execution_enabled",
            "validation_contract",
            "baseline_validation_result",
            "validation_result",
        )
    }
    return _digest_json(payload)


def run_ci_investigation(
    *,
    workspace_id: str,
    project_id: str,
    engine: Any,
    installation_id: int,
    repository_id: int,
    repository_full_name: str,
    source_root: str | Path,
    proposer: Any,
    binding: ManagedInvestigationBinding,
    objective: str,
    base_branch: str | None = None,
    run_id: int | str | None = None,
    evidence_paths: list[str] | None = None,
    target_branch: str | None = None,  # noqa: ARG001 - P7.3 chooses a safe isolated branch
    validation_executable: str = "python",
    validation_args: list[str] | None = None,
    validation_timeout_seconds: int = 60,
    max_evidence_files: int = 12,
    max_log_bytes: int = 16_384,
    max_file_bytes: int = 16_384,
    max_files: int = 10,
    max_bytes: int = 65_536,
    workspace_base_dir: str | Path | None = None,
    prefer_worktree: bool = True,
    cleanup_workspace: bool = True,
    context_base_commit: str | None = None,
    validation_contract: Any = None,
    validation_isolation_backend: Any = None,
) -> ReadOnlyCIInvestigationResult:
    trail = _Trail()
    workflow_id = f"wfp_{uuid.uuid4().hex[:12]}"
    contract_summary: dict[str, Any] | None = None
    if validation_contract is not None:
        if not isinstance(validation_contract, ValidationContract):
            raise EngineeringWorkflowError(
                "validation_contract",
                "VALIDATION_CONTRACT_UNAVAILABLE: Workflow validation contract configuration is invalid.",
                audit_events=trail.events,
            )
        contract_summary = validation_contract.public_summary()
    if validation_args is None:
        validation_args = ["-m", "pytest", "-q"]
    if run_id is not None:
        if isinstance(run_id, bool):
            raise CIInvestigationError(
                "run_id must be a positive decimal integer string.",
                status_code=422,
                code="INVALID_RUN_ID",
            )
        if isinstance(run_id, str):
            if len(run_id) > 64 or not _DECIMAL_ID_RE.fullmatch(run_id):
                raise CIInvestigationError(
                    "run_id must be a positive decimal integer string.",
                    status_code=422,
                    code="INVALID_RUN_ID",
                )
            run_id = int(run_id)
        elif isinstance(run_id, int):
            if run_id <= 0:
                raise CIInvestigationError(
                    "run_id must be a positive decimal integer string.",
                    status_code=422,
                    code="INVALID_RUN_ID",
                )
        else:
            raise CIInvestigationError(
                "run_id must be a positive decimal integer string.",
                status_code=422,
                code="INVALID_RUN_ID",
            )
    if binding.repository_github_id != int(repository_id) or binding.repository_full_name.lower() != str(repository_full_name).lower():
        raise CIInvestigationError(
            "Managed binding does not match the resolved workflow repository.",
            status_code=409,
            code="REPOSITORY_IDENTITY_MISMATCH",
        )
    trail.emit(
        "workflow_started",
        "OK",
        {
            "workflow_id": workflow_id,
            "workspace_id": workspace_id,
            "project_id": project_id,
            "repository_id": int(repository_id),
            "repository_full_name": binding.repository_full_name,
            "evidence_mode": MANAGED_EVIDENCE_MODE,
            "objective": objective[:500],
            "write_execution_enabled": False,
            "proposer": proposer.describe() if callable(getattr(proposer, "describe", None)) else {"provider": "unknown"},
            "validation_contract_revision": (contract_summary or {}).get("contract_revision"),
        },
    )

    def _fail(stage: str, reason: str) -> None:
        trail.emit(stage, "FAILED", {"reason": _redact(reason, max_bytes=500)})
        trail.emit("workflow_failed", "FAILED", {"stage": stage, "reason": _redact(reason, max_bytes=500)})
        raise EngineeringWorkflowError(stage, reason, audit_events=trail.events)

    # Canonicalize caller-supplied path list defensively.
    normalized_paths: list[str] | None = None
    if evidence_paths is not None:
        normalized_paths = []
        for raw_path in evidence_paths:
            try:
                normalized_paths.append(validate_safe_repo_path(raw_path))
            except ValueError as exc:
                _fail("file_evidence", f"EVIDENCE_PATH_REJECTED: {exc}")

    try:
        collected = _collect_managed_evidence(
            binding,
            run_id=run_id,
            evidence_paths=normalized_paths,
            trail=trail,
            max_evidence_files=max_evidence_files,
            max_file_bytes=max_file_bytes,
        )
    except EngineeringWorkflowError as exc:
        if not any(getattr(event, "stage", None) == "workflow_failed" for event in trail.events):
            trail.emit("workflow_failed", "FAILED", {"stage": exc.stage, "reason": _redact(exc.reason, max_bytes=500)})
            raise EngineeringWorkflowError(exc.stage, exc.reason, audit_events=trail.events) from None
        raise
    except EvidencePayloadError as exc:
        _fail("evidence_normalization", f"{exc.code}: {_redact(exc.message, max_bytes=500)}")

    failing_run_id = int(collected["failing_run_id"])
    commit_sha = str(collected["commit_sha"])
    run_details = dict(collected["selected_run"])
    repo_details = dict(collected["repository_details"])
    resolved_base_branch = (
        base_branch
        or run_details.get("head_branch")
        or repo_details.get("default_branch")
    )
    if not isinstance(resolved_base_branch, str) or not _BRANCH_RE.match(resolved_base_branch) or ".." in resolved_base_branch:
        resolved_base_branch = "main"

    # M50 is used only for the explicit CI-log capability gap.
    log_item, log_gap = _collect_m50_log(
        engine=engine,
        installation_id=int(installation_id),
        github_repository_id=int(repository_id),
        repository_full_name=binding.repository_full_name,
        failing_run_id=failing_run_id,
        max_log_bytes=max_log_bytes,
        trail=trail,
    )
    items = list(collected["items"])
    items.append(log_item)
    gaps = list(collected["runtime_gaps"])
    if log_gap is not None:
        gaps.append(log_gap)
    # Normalize gaps for deterministic output.
    gaps.sort(key=lambda gap: str(gap.get("code")))

    jobs = list(collected["jobs"])
    files = [
        dict(item)
        for item in items
        if item.get("evidence_type") == "repository_file" and item.get("availability") == "available"
    ]
    log_excerpt = (
        str((log_item.get("details") or {}).get("excerpt") or "")
        if log_item.get("availability") == "available"
        else ""
    )
    missing_evidence: list[str] = []
    for gap in gaps:
        missing_evidence.append(
            f"{gap.get('code')}: {gap.get('message')}"
        )
    if not files:
        if not any(gap.get("code") == "REPOSITORY_EVIDENCE_UNAVAILABLE" for gap in gaps):
            gaps.append(
                {
                    "code": "REPOSITORY_EVIDENCE_UNAVAILABLE",
                    "need": "repository_content",
                    "message": "No available commit-pinned repository file evidence was collected.",
                    "evidence_id": None,
                    "retrieval_source": COMPOSIO_SOURCE,
                    "fallback_allowed": False,
                    "bypass_allowed": False,
                }
            )
        missing_evidence.append("No commit-pinned repository file evidence was available.")

    managed_calls = list(collected.get("managed_calls") or [])
    managed_tools_used = list(collected.get("managed_tools_used") or [])
    managed_used = bool(managed_calls)
    composio_items = [item for item in items if item.get("retrieval_source") == COMPOSIO_SOURCE]
    m50_items = [item for item in items if item.get("retrieval_source") == M50_SOURCE]
    evidence_retrieved_via = COMPOSIO_SOURCE if composio_items else (M50_SOURCE if m50_items else None)
    m50_log_item = bool(log_item and log_item.get("retrieval_source") == M50_SOURCE)
    m50_log_used = m50_log_item and callable(getattr(engine, "read_logs", None))
    allowlist_unchanged = all(tool in ALLOWED_GITHUB_READ_TOOLS for tool in managed_tools_used)
    provenance = {
        "evidence_mode": MANAGED_EVIDENCE_MODE,
        "provenance_status": "available",
        "evidence_retrieved_via": evidence_retrieved_via,
        "evidence_retrieval_source": evidence_retrieved_via,
        "managed_execution_used": managed_used,
        "managed_capability_used": managed_used,
        "managed_execute_called": managed_used,
        "repository_id": binding.repository_github_id,
        "repository_full_name": binding.repository_full_name,
        "commit_sha": commit_sha,
        "allowlist_unchanged": allowlist_unchanged,
        "fallback_allowed": False,
        "bypass_allowed": False,
        "composio_managed": {
            "used": managed_used,
            "source": COMPOSIO_SOURCE,
            "execution_mode": collected["execution_modes"][0] if collected["execution_modes"] else ("unavailable" if not managed_used else "session"),
            "tools_used": managed_tools_used,
            "tool_call_count": len(managed_calls),
            "session_ids": collected["session_ids"],
            "redacted_secrets": int(collected["managed_adapter_redacted_total"]),
            "truncated_payloads": int(collected["managed_truncated_calls"]),
            "calls": managed_calls,
            "allowlist_unchanged": allowlist_unchanged,
            "fallback_allowed": False,
            "bypass_allowed": False,
        },
        "m50_github_engine": {
            "used": m50_log_used,
            "source": M50_SOURCE if m50_log_used else None,
            "operations_used": ["read_logs"] if m50_log_used else [],
            "reason": "Composio managed allowlist has no CI job-log capability.",
            "capability_gap_code": CAPABILITY_GAP_CI_JOB_LOGS,
            "log_evidence_id": (log_item or {}).get("evidence_id") if m50_log_item else None,
            "log_available": bool(log_item and log_item.get("availability") == "available"),
            "fallback_allowed": False,
            "bypass_allowed": False,
        },
        "evidence_sources": {
            COMPOSIO_SOURCE: len(composio_items),
            M50_SOURCE: len(m50_items),
        },
        "unavailable_evidence_count": sum(1 for item in items if item.get("availability") != "available"),
        "capability_gap_codes": [CAPABILITY_GAP_CI_JOB_LOGS] if m50_log_item else [],
        "runtime_gap_codes": [str(gap.get("code")) for gap in gaps],
    }

    # Model-driven structured diagnosis via the existing proposer abstraction.
    trail.emit(
        "model_requested",
        "OK",
        {
            "proposer": proposer.describe() if callable(getattr(proposer, "describe", None)) else {"provider": "unknown"},
            "evidence_ids": [item.get("evidence_id") for item in items],
            "evidence_count": len(items),
            "runtime_gap_codes": [str(gap.get("code")) for gap in gaps],
        },
    )
    if not callable(getattr(proposer, "diagnose", None)):
        _fail(
            "model_diagnosis",
            "MODEL_DIAGNOSIS_UNSUPPORTED: Configured model proposer does not implement structured CI diagnosis.",
        )
    failing_run_for_model = {
        "id": failing_run_id,
        "evidence_id": f"ev_run_{failing_run_id}",
        **{k: v for k, v in run_details.items() if k != "id"},
    }
    try:
        raw_diagnosis = proposer.diagnose(
            objective=objective,
            repository={"id": binding.repository_github_id, "full_name": binding.repository_full_name, **repo_details},
            failing_run=failing_run_for_model,
            jobs=jobs,
            log_excerpt=log_excerpt,
            evidence_files=[
                {
                    "evidence_id": item.get("evidence_id"),
                    "path": item.get("path"),
                    "commit_sha": item.get("commit_sha"),
                    "sha256": item.get("content_digest"),
                    "content": (item.get("details") or {}).get("content"),
                    "truncated": (item.get("truncation") or {}).get("truncated"),
                    "redaction": item.get("redaction"),
                    "availability": item.get("availability"),
                }
                for item in items
                if item.get("evidence_type") == "repository_file"
            ],
            evidence_items=items,
            capability_gaps=[CAPABILITY_GAP_CI_JOB_LOGS] + [str(gap.get("code")) for gap in gaps],
            missing_evidence=missing_evidence,
        )
        diagnosis = parse_investigation_diagnosis(raw_diagnosis)
        diagnosis = _redact_diagnosis_fields(diagnosis)
        diagnosis_validation = validate_diagnosis_against_evidence(diagnosis, items)
    except DiagnosisValidationError as exc:
        _fail("model_diagnosis", str(exc))
    except EngineeringWorkflowError as exc:
        if not any(getattr(event, "stage", None) == "workflow_failed" for event in trail.events):
            trail.emit("workflow_failed", "FAILED", {"stage": exc.stage, "reason": _redact(exc.reason, max_bytes=500)})
            raise EngineeringWorkflowError(exc.stage, exc.reason, audit_events=trail.events) from None
        raise
    except Exception as exc:  # noqa: BLE001 - model failures fail closed with a safe structured reason
        _fail(
            "model_diagnosis",
            f"MODEL_DIAGNOSIS_FAILED: {type(exc).__name__}: {_redact(str(exc), max_bytes=300)}",
        )

    public_diagnosis = diagnosis.model_dump(exclude={"edits"})
    diagnosis_digest = _digest_json(public_diagnosis)
    diagnosis_validation = {
        **diagnosis_validation,
        "diagnosis_digest": diagnosis_digest,
    }
    trail.emit(
        "diagnosis_validated",
        "OK",
        {
            "diagnosis_digest": diagnosis_digest,
            "supporting_evidence_ids": diagnosis_validation["supporting_evidence_ids"],
            "actionable": diagnosis.actionable,
            "confidence": diagnosis.confidence,
            "edit_count": len(diagnosis.edits),
            "missing_evidence_count": len(diagnosis.missing_evidence),
            "limitations_count": len(diagnosis.limitations),
        },
    )

    try:
        patch_bundle = _validate_and_build_patch(
            result_context={**collected, "items": items, "installation_id": int(installation_id)},
            diagnosis=diagnosis,
            binding=binding,
            source_root=Path(source_root),
            context_base_commit=context_base_commit,
            workspace_id=workspace_id,
            project_id=project_id,
            objective=objective,
            base_branch=resolved_base_branch,
            run_id=failing_run_id,
            commit_sha=commit_sha,
            trail=trail,
            workspace_base_dir=workspace_base_dir,
            validation_executable=validation_executable,
            validation_args=list(validation_args),
            validation_timeout_seconds=validation_timeout_seconds,
            max_files=max_files,
            max_bytes=max_bytes,
            prefer_worktree=prefer_worktree,
            cleanup_workspace=cleanup_workspace,
            validation_contract=validation_contract,
            validation_isolation_backend=validation_isolation_backend,
        )
    except EngineeringWorkflowError as exc:
        if not any(getattr(event, "stage", None) == "workflow_failed" for event in trail.events):
            trail.emit("workflow_failed", "FAILED", {"stage": exc.stage, "reason": _redact(exc.reason, max_bytes=500)})
            raise EngineeringWorkflowError(exc.stage, exc.reason, audit_events=trail.events) from None
        raise

    result = ReadOnlyCIInvestigationResult(
        workflow_id=workflow_id,
        workspace_id=workspace_id,
        project_id=project_id,
        repository={
            "repository_record_id": binding.repository_record_id,
            "github_repository_id": binding.repository_github_id,
            "installation_id": int(installation_id),
            "full_name": binding.repository_full_name,
            "default_branch": repo_details.get("default_branch"),
            "default_branch_verified": True,
        },
        objective=objective,
        failing_run_id=failing_run_id,
        commit_sha=commit_sha,
        base_branch=resolved_base_branch,
        evidence_items=items,
        evidence_gaps=gaps,
        provenance=provenance,
        diagnosis=public_diagnosis,
        diagnosis_validation=diagnosis_validation,
        diagnosis_digest=diagnosis_digest,
        model_metadata={
            "proposer": proposer.describe() if callable(getattr(proposer, "describe", None)) else {"provider": "unknown"},
            "offline_deterministic": bool(
                callable(getattr(proposer, "describe", None))
                and (proposer.describe() or {}).get("live_calls") is False
            ),
            "live_model_call_made": False,
        },
        proposed_edits=patch_bundle["proposed_edits"],
        patch=patch_bundle["patch"],
        patch_validation=patch_bundle["patch_validation"],
        github_proposal=patch_bundle["github_proposal"],
        approval_required=True,
        approval_operations=patch_bundle["approval_operations"],
        exec_workspace_id=patch_bundle["exec_workspace_id"],
        workspace_mode=patch_bundle["workspace_mode"],
        workspace_base_revision=patch_bundle["workspace_base_revision"],
        baseline_command=patch_bundle["baseline_command"],
        validation_command=patch_bundle["validation_command"],
        verification=patch_bundle["verification"],
        validation_contract=patch_bundle.get("validation_contract", contract_summary),
        baseline_validation_result=patch_bundle.get("baseline_validation_result"),
        validation_result=patch_bundle.get("validation_result"),
        write_execution_enabled=False,
        created_at=_now_iso(),
        audit_events=trail.events,
        audit_sink_errors=[],
    )
    return result


# (context base commit helper removed)


def derive_p73_view_fields(
    result: dict[str, Any], *, row: Any, capability: dict[str, Any]
) -> dict[str, Any]:
    items = [dict(item) for item in (result.get("evidence_items") or []) if isinstance(item, dict)]
    item_by_id = {str(item.get("evidence_id")): item for item in items}
    diagnostic_items = []
    for item in items:
        diagnostic_items.append(
            {
                **_api_evidence_item(item),
                "retrieved_via": item.get("retrieval_source"),
                "unavailable": item.get("availability") != "available",
            }
        )
    run_item = next((item for item in items if item.get("evidence_type") == "workflow_run"), None)
    run_details = dict((run_item or {}).get("details") or {})
    failing_run = None
    if run_item is not None:
        run_id_text = _decimal_id_text(run_item.get("run_id")) or _decimal_id_text(run_details.get("id"))
        failing_run = {
            "id": run_id_text,
            "id_text": run_id_text,
            **{k: v for k, v in run_details.items() if k not in {"id", "run_id"}},
            "evidence_id": run_item.get("evidence_id"),
            "retrieved_via": run_item.get("retrieval_source"),
            "availability": run_item.get("availability"),
            "redaction": run_item.get("redaction"),
            "truncation": run_item.get("truncation"),
        }
    jobs = []
    for item in items:
        if item.get("evidence_type") != "workflow_job":
            continue
        details = dict(item.get("details") or {})
        job_id_text = _decimal_id_text(item.get("job_id")) or _decimal_id_text(details.get("id"))
        job_run_id_text = _decimal_id_text(item.get("run_id")) or _decimal_id_text(details.get("run_id"))
        jobs.append(
            {
                **{k: v for k, v in details.items() if k not in {"id", "job_id", "run_id"}},
                "id": job_id_text,
                "job_id": job_id_text,
                "run_id": job_run_id_text,
                "evidence_id": item.get("evidence_id"),
                "retrieved_via": item.get("retrieval_source"),
                "availability": item.get("availability"),
                "redaction": item.get("redaction"),
                "truncation": item.get("truncation"),
            }
        )
    files = []
    for item in items:
        if item.get("evidence_type") != "repository_file":
            continue
        file_api_item = _api_evidence_item(item)
        details = dict(file_api_item.get("details") or {})
        files.append(
            {
                "path": item.get("path"),
                "commit_sha": item.get("commit_sha"),
                "content": details.get("content"),
                "sha256": details.get("sha256") or item.get("content_digest"),
                "content_digest": item.get("content_digest"),
                "size": details.get("original_size"),
                "truncated": bool((item.get("truncation") or {}).get("truncated")),
                "redacted_count": int((item.get("redaction") or {}).get("redacted_count") or 0),
                "redaction": item.get("redaction"),
                "truncation": item.get("truncation"),
                "retrieved_via": item.get("retrieval_source"),
                "managed_capability_available": item.get("retrieval_source") == COMPOSIO_SOURCE,
                "availability": item.get("availability"),
                "failure_code": item.get("failure_code"),
                "failure_reason": item.get("failure_reason"),
                "evidence_id": item.get("evidence_id"),
                "details": details,
            }
        )
    log_item = next((item for item in items if item.get("evidence_type") == "ci_log"), None)
    log_available = bool(log_item and log_item.get("availability") == "available")
    log_details = dict((log_item or {}).get("details") or {})
    log_excerpt = log_details.get("excerpt") if log_available else None
    log_source = ((log_item or {}).get("retrieval_source")
                  or (M50_SOURCE if log_item is not None else "unavailable"))
    log_payload = {
        "evidence_id": (log_item or {}).get("evidence_id"),
        "retrieval_source": log_source,
        "retrieved_via": log_source,
        "source_tool": "read_logs",
        "run_id": _decimal_id_text((log_item or {}).get("run_id")) if log_item else None,
        "availability": (log_item or {}).get("availability"),
        "failure_code": (log_item or {}).get("failure_code"),
        "failure_reason": (log_item or {}).get("failure_reason"),
        "redaction": (log_item or {}).get("redaction"),
        "truncation": (log_item or {}).get("truncation"),
        "content_digest": (log_item or {}).get("content_digest"),
        "excerpt": log_excerpt,
    }
    triage_payload = None
    try:
        triage = triage_workflow_failure(
            run_id=int(result.get("failing_run_id") or 0),
            jobs=jobs,
            log_excerpt=str(log_excerpt or ""),
        )
        triage_payload = triage.model_dump(mode="json")
        if isinstance(triage_payload, dict) and "run_id" in triage_payload:
            triage_payload["run_id"] = _decimal_id_text(triage_payload.get("run_id"))
    except Exception:  # noqa: BLE001 - triage is an auxiliary deterministic summary
        triage_payload = None
    repo_evidence = next((item for item in items if item.get("evidence_type") == "repository"), None)
    repository = {
        **(result.get("repository") or {}),
        "metadata": (repo_evidence or {}).get("details"),
        "evidence_id": (repo_evidence or {}).get("evidence_id"),
    }
    provenance = _resolve_provenance_view(result.get("provenance"), items)
    derived_source = provenance.get("evidence_retrieved_via")
    if not derived_source:
        derived_source = "unavailable" if provenance.get("provenance_status") == "unavailable" else "unknown"
    evidence = {
        "source": derived_source,
        "retrieval_source": derived_source,
        "provenance": provenance,
        "repository": repository,
        "failing_run": failing_run,
        "jobs": jobs,
        "log_excerpt": log_excerpt,
        "log_redacted_count": int(((log_item or {}).get("redaction") or {}).get("redacted_count") or 0) if log_item else None,
        "log_truncated": bool(((log_item or {}).get("truncation") or {}).get("truncated")) if log_item else None,
        "log_available": log_available,
        "log_retrieval_source": log_source,
        "log_failure_code": (log_item or {}).get("failure_code"),
        "log": log_payload,
        "triage": triage_payload,
        "files": files,
        "items": diagnostic_items,
        "evidence_gaps": list(result.get("evidence_gaps") or []),
        "runtime_gaps": list(result.get("evidence_gaps") or []),
        "managed_capabilities": capability.get("capabilities", []),
        "capability_gaps": capability.get("capability_gaps", []),
    }
    diagnosis = dict(result.get("diagnosis") or {})
    supporting = list(diagnosis.get("supporting_evidence_ids") or [])
    supporting_evidence = []
    for eid in supporting:
        item = item_by_id.get(str(eid))
        if item is None:
            continue
        details = item.get("details") or {}
        supporting_evidence.append(
            {
                "evidence_id": eid,
                "evidence_type": item.get("evidence_type"),
                "availability": item.get("availability"),
                "retrieval_source": item.get("retrieval_source"),
                "path": item.get("path"),
                "run_id": _decimal_id_text(item.get("run_id")),
                "job_id": _decimal_id_text(item.get("job_id")),
                "commit_sha": item.get("commit_sha"),
                "summary": details.get("name") or details.get("path") or item.get("evidence_type"),
                "content_digest": item.get("content_digest"),
            }
        )
    diagnosis_public = {
        **diagnosis,
        "supporting_evidence": supporting_evidence,
        "diagnosis_digest": result.get("diagnosis_digest"),
        "validation": result.get("diagnosis_validation"),
    }
    patch_validation = dict(result.get("patch_validation") or {})
    proposal = result.get("github_proposal") if isinstance(result.get("github_proposal"), dict) else None
    patch = result.get("patch") if isinstance(result.get("patch"), dict) else None
    limitations = list(diagnosis.get("limitations") or [])
    if patch_validation.get("message") and patch_validation.get("status") != "validated":
        limitations.append(str(patch_validation["message"]))
    proposed_changes = {
        "root_cause": diagnosis.get("likely_root_cause"),
        "explanation": diagnosis.get("reasoning"),
        "confidence": diagnosis.get("confidence"),
        "failure_summary": diagnosis.get("failure_summary"),
        "uncertainty": diagnosis.get("uncertainty"),
        "missing_evidence": diagnosis.get("missing_evidence", []),
        "limitations": limitations,
        "remediation": diagnosis.get("remediation", []),
        "actionable": diagnosis.get("actionable"),
        "affected_locations": diagnosis.get("affected_locations", []),
        "supporting_evidence_ids": diagnosis.get("supporting_evidence_ids", []),
        "supporting_evidence": supporting_evidence,
        "diagnosis": diagnosis_public,
        "proposed_edits": result.get("proposed_edits", []),
        "patch": patch,
        "unified_diff": (patch or {}).get("unified_diff"),
        "patch_validation": patch_validation,
        "patch_status": patch_validation.get("status"),
        "proposal": proposal,
        "proposal_id": row.proposal_id,
        "proposal_digest": row.proposal_digest,
        "base_branch": (proposal or {}).get("base_branch") or result.get("base_branch"),
        "base_commit": (proposal or {}).get("base_commit") or result.get("commit_sha"),
        "target_branch": (proposal or {}).get("target_branch"),
        "approval_operations": result.get("approval_operations", []),
        "unexecuted": True,
        "write_execution_enabled": False,
        "investigation_digest": result.get("investigation_digest"),
    }
    test_verification = {
        "baseline_command": result.get("baseline_command"),
        "validation_command": result.get("validation_command"),
        "verification": result.get("verification"),
        "workspace_mode": result.get("workspace_mode"),
        "workspace_base_revision": result.get("workspace_base_revision"),
        "patch_validation": patch_validation,
    }
    investigation = {
        "contract_version": P73_CONTRACT_VERSION,
        "workflow_id": row.id,
        "investigation_digest": result.get("investigation_digest"),
        "diagnosis_digest": result.get("diagnosis_digest"),
        "failing_run_id": _decimal_id_text(result.get("failing_run_id")),
        "commit_sha": result.get("commit_sha"),
        "base_branch": result.get("base_branch"),
        "evidence_gap_codes": [str(gap.get("code")) for gap in (result.get("evidence_gaps") or [])],
        "provenance": provenance,
        "diagnosis": diagnosis_public,
        "patch_validation": patch_validation,
        "approval_scope": "proposal_review_only" if proposal else "diagnosis_decision_only",
    }
    return {
        "contract_version": P73_CONTRACT_VERSION,
        "evidence": evidence,
        "proposed_changes": proposed_changes,
        "test_verification": test_verification,
        "investigation": investigation,
        "evidence_gaps": list(result.get("evidence_gaps") or []),
    }
