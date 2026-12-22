"""Immutable, versioned ExecutionPlan records and workflow lifecycle contract (M40-A)."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

from foundation.v3.github_engineering import redact_ci_logs

PLAN_CONTRACT_VERSION = "m40a.plan.v1"

# Explicit persisted workflow state machine (M40-A).
WORKFLOW_STATES = (
    "RUNNING",
    "AWAITING_APPROVAL",
    "APPROVED",
    "REJECTED",
    "FAILED",
)
ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "RUNNING": ("RUNNING", "AWAITING_APPROVAL", "FAILED"),
    "AWAITING_APPROVAL": ("AWAITING_APPROVAL", "APPROVED", "REJECTED", "FAILED"),
    "APPROVED": (),
    "REJECTED": (),
    "FAILED": ("RUNNING",),
}


class PlanIntegrityError(RuntimeError):
    def __init__(self, message: str, *, code: str = "PLAN_INTEGRITY_FAILED") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _redact(value: Any, max_bytes: int = 500) -> Any:
    if isinstance(value, str):
        cleaned, _count, _truncated = redact_ci_logs(value, max_bytes=max_bytes)
        return cleaned
    return value


def _evidence_refs(result_data: dict[str, Any]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    if isinstance(result_data.get("evidence_items"), list):
        for item in result_data["evidence_items"]:
            if not isinstance(item, dict):
                continue
            refs.append(
                {
                    "evidence_id": item.get("evidence_id"),
                    "evidence_type": item.get("evidence_type"),
                    "path": item.get("path"),
                    "commit_sha": item.get("commit_sha"),
                    "content_digest": item.get("content_digest"),
                    "retrieval_source": item.get("retrieval_source"),
                    "availability": item.get("availability", "available"),
                }
            )
    elif isinstance(result_data.get("evidence_files"), list):
        commit = (result_data.get("failing_run") or {}).get("head_sha") if isinstance(result_data.get("failing_run"), dict) else None
        for item in result_data["evidence_files"]:
            if not isinstance(item, dict):
                continue
            refs.append(
                {
                    "evidence_id": None,
                    "evidence_type": "repository_file",
                    "path": item.get("path"),
                    "commit_sha": item.get("commit_sha") or commit,
                    "content_digest": item.get("sha256"),
                    "retrieval_source": "m50_github_engine",
                    "availability": "available",
                }
            )
    return refs


def _diagnosis_section(result_data: dict[str, Any]) -> dict[str, Any]:
    diagnosis = result_data.get("diagnosis")
    if isinstance(diagnosis, dict) and diagnosis:
        return {
            "failure_summary": _redact(diagnosis.get("failure_summary")),
            "root_cause": _redact(diagnosis.get("likely_root_cause")),
            "uncertainty": _redact(diagnosis.get("uncertainty")),
            "confidence": diagnosis.get("confidence"),
            "missing_evidence": list(diagnosis.get("missing_evidence") or [])[:20],
            "limitations": list(diagnosis.get("limitations") or [])[:20],
            "remediation": list(diagnosis.get("remediation") or [])[:10],
            "actionable": bool(diagnosis.get("actionable")),
        }
    return {
        "failure_summary": _redact(str(result_data.get("root_cause") or ""))[:1000] or None,
        "root_cause": _redact(str(result_data.get("root_cause") or ""))[:2000] or None,
        "uncertainty": _redact(str(result_data.get("explanation") or ""))[:2000] or None,
        "confidence": result_data.get("confidence"),
        "missing_evidence": [],
        "limitations": [],
        "remediation": [],
        "actionable": bool(result_data.get("root_cause")),
    }


def _capability_gaps(result_data: dict[str, Any]) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for gap in result_data.get("evidence_gaps") or []:
        if isinstance(gap, dict):
            code = gap.get("code")
            if isinstance(code, str):
                seen.add(code)
            gaps.append(
                {
                    "code": code,
                    "need": gap.get("need"),
                    "message": _redact(str(gap.get("message") or ""))[:500],
                    "fallback_allowed": bool(gap.get("fallback_allowed", False)),
                    "bypass_allowed": bool(gap.get("bypass_allowed", False)),
                }
            )
    provenance = result_data.get("provenance")
    if isinstance(provenance, dict):
        m50 = provenance.get("m50_github_engine")
        reason = str((m50 or {}).get("reason") or "") if isinstance(m50, dict) else ""
        for code in provenance.get("capability_gap_codes") or []:
            if not isinstance(code, str) or not code or code in seen:
                continue
            seen.add(code)
            gaps.append(
                {
                    "code": code,
                    "need": "ci_job_logs" if code == "CAPABILITY_GAP_CI_JOB_LOGS" else "capability",
                    "message": _redact(
                        reason or f"Capability gap recorded by investigation provenance: {code}."
                    )[:500],
                    "fallback_allowed": False,
                    "bypass_allowed": False,
                }
            )
    return gaps


def _proposed_scope(result_data: dict[str, Any]) -> dict[str, Any]:
    edits = result_data.get("proposed_edits") or []
    files = []
    for item in edits:
        if isinstance(item, dict):
            files.append({"path": item.get("path"), "action": item.get("action", "modify")})
    patch = result_data.get("patch") if isinstance(result_data.get("patch"), dict) else None
    proposal = result_data.get("github_proposal") if isinstance(result_data.get("github_proposal"), dict) else None
    if proposal and isinstance(proposal.get("files"), list):
        files = [{"path": f.get("path"), "action": f.get("action", "modify")} for f in proposal["files"] if isinstance(f, dict)]
    scope_material = {
        "files": files,
        "unified_diff": (patch or {}).get("unified_diff"),
        "proposed_edits": edits,
    }
    patch_digest = None
    if files or edits or patch:
        patch_digest = sha256_text(canonical_json(scope_material))
    return {
        "files": files,
        "patch_digest": patch_digest,
        "proposal_id": (proposal or {}).get("proposal_id") or result_data.get("proposal_id"),
        "proposal_digest": (proposal or {}).get("proposal_digest") or result_data.get("proposal_digest"),
        "unexecuted": True,
    }


def _validation_section(result_data: dict[str, Any]) -> dict[str, Any]:
    contract = result_data.get("validation_contract") if isinstance(result_data.get("validation_contract"), dict) else None
    validation = result_data.get("validation_result") if isinstance(result_data.get("validation_result"), dict) else None
    if validation is None and isinstance(result_data.get("validation_command"), dict):
        validation = result_data.get("validation_command")
    revision = (
        (contract or {}).get("contract_revision")
        or (validation or {}).get("contract_revision")
        or "unconfigured"
    )
    return {
        "contract_revision": revision,
        "required": True,
        "network_access": "denied",
        "shell_allowed": False,
        "result": validation,
        "patch_validation": result_data.get("patch_validation") or {},
        "independent_verification": result_data.get("verification"),
    }


def build_plan_document(
    result_data: dict[str, Any],
    *,
    row: Any,
    revision: int,
    parent_revision_id: str | None,
    created_at: int,
) -> dict[str, Any]:
    evidence_refs = _evidence_refs(result_data)
    evidence_digest = sha256_text(canonical_json(evidence_refs))
    diagnosis = _diagnosis_section(result_data)
    diagnosis_digest = sha256_text(
        canonical_json(
            {
                "diagnosis": diagnosis,
                "diagnosis_digest": result_data.get("diagnosis_digest"),
            }
        )
    )
    scope = _proposed_scope(result_data)
    validation = _validation_section(result_data)
    base_commit = result_data.get("commit_sha") or (
        (result_data.get("failing_run") or {}).get("head_sha")
        if isinstance(result_data.get("failing_run"), dict)
        else None
    )
    document: dict[str, Any] = {
        "contract_version": PLAN_CONTRACT_VERSION,
        "plan_id": f"eplan_{uuid.uuid4().hex[:16]}",
        "workflow_id": row.id,
        "workspace_id": row.workspace_id,
        "project_id": row.project_id,
        "repository": {
            "repository_record_id": row.repository_record_id,
            "github_repository_id": row.github_repository_id,
            "installation_id": row.installation_id,
            "full_name": row.repository_full_name,
        },
        "revision": revision,
        "parent_revision_id": parent_revision_id,
        "status": "FINALIZED",
        "base_commit": base_commit,
        "base_branch": result_data.get("base_branch"),
        "evidence_refs": evidence_refs,
        "evidence_digest": evidence_digest,
        "diagnosis": diagnosis,
        "diagnosis_digest": diagnosis_digest,
        "capability_gaps": _capability_gaps(result_data),
        "proposed_change_scope": scope,
        "patch_digest": scope["patch_digest"],
        "validation": validation,
        "validation_contract_revision": validation["contract_revision"],
        "created_by": row.created_by,
        "created_by_role": row.created_by_role,
        "created_at": created_at,
        "audit_linkage": {
            "workflow_id": row.id,
            "audit_action": "workflow.plan_revision",
        },
    }
    return document


def compute_plan_content_digest(document: dict[str, Any]) -> str:
    payload = {k: v for k, v in document.items() if k not in {"content_digest"}}
    return "epl_" + sha256_text(canonical_json(payload))


def persist_plan_revision(
    db,
    row: Any,
    result_data: dict[str, Any],
    *,
    created_at: int | None = None,
) -> tuple[Any, bool, dict[str, Any]]:
    """Append a new immutable plan revision when any bound input changes.

    Returns ``(record, created_new_revision, document)``. Existing rows are never
    mutated; identical content reuses the latest revision.
    """
    from sqlalchemy import select

    from foundation.store import EngineeringExecutionPlanRecord

    previous = db.scalar(
        select(EngineeringExecutionPlanRecord)
        .where(
            EngineeringExecutionPlanRecord.workspace_id == row.workspace_id,
            EngineeringExecutionPlanRecord.workflow_id == row.id,
        )
        .order_by(EngineeringExecutionPlanRecord.revision.desc())
        .limit(1)
    )
    # Build with candidate revision/parent first; content digest includes them.
    created_at = int(created_at if created_at is not None else time.time())
    revision = (previous.revision + 1) if previous is not None else 1
    document = build_plan_document(
        result_data,
        row=row,
        revision=revision,
        parent_revision_id=previous.id if previous is not None else None,
        created_at=created_at,
    )
    if previous is not None:
        # Reuse the existing identity when the semantic content is unchanged.
        previous_doc = json.loads(previous.payload_json)
        previous_semantic = {
            k: v
            for k, v in previous_doc.items()
            if k not in {"plan_id", "revision", "parent_revision_id", "created_at", "content_digest"}
        }
        candidate_semantic = {
            k: v
            for k, v in document.items()
            if k not in {"plan_id", "revision", "parent_revision_id", "created_at", "content_digest"}
        }
        if previous_semantic == candidate_semantic:
            return previous, False, previous_doc
    document["content_digest"] = compute_plan_content_digest(document)
    record = EngineeringExecutionPlanRecord(
        id=document["plan_id"],
        workspace_id=row.workspace_id,
        project_id=row.project_id,
        workflow_id=row.id,
        repository_record_id=row.repository_record_id,
        github_repository_id=row.github_repository_id,
        revision=revision,
        parent_revision_id=document["parent_revision_id"],
        status=document["status"],
        base_commit=document["base_commit"],
        evidence_digest=document["evidence_digest"],
        diagnosis_digest=document["diagnosis_digest"],
        patch_digest=document["patch_digest"],
        validation_contract_revision=document["validation_contract_revision"],
        content_digest=document["content_digest"],
        payload_json=canonical_json(document),
        created_by=row.created_by,
        created_by_role=row.created_by_role,
        created_at=created_at,
    )
    db.add(record)
    db.flush()
    return record, True, document


def verify_plan_record(record: Any) -> dict[str, Any]:
    """Recompute digests and verify the persisted plan has not been tampered with."""
    try:
        document = json.loads(record.payload_json or "{}")
    except ValueError:
        raise PlanIntegrityError("Persisted execution plan payload is unreadable.", code="PLAN_TAMPERED") from None
    if not isinstance(document, dict):
        raise PlanIntegrityError("Persisted execution plan payload is invalid.", code="PLAN_TAMPERED")
    if document.get("plan_id") != record.id or document.get("revision") != record.revision:
        raise PlanIntegrityError("Persisted execution plan identity mismatch.", code="PLAN_TAMPERED")
    if document.get("workspace_id") != record.workspace_id or document.get("workflow_id") != record.workflow_id:
        raise PlanIntegrityError("Persisted execution plan tenant/workflow mismatch.", code="PLAN_TAMPERED")
    if document.get("content_digest") != record.content_digest:
        raise PlanIntegrityError("Persisted execution plan digest mismatch.", code="PLAN_DIGEST_MISMATCH")
    if (
        document.get("project_id") != record.project_id
        or document.get("evidence_digest") != record.evidence_digest
        or document.get("diagnosis_digest") != record.diagnosis_digest
        or document.get("patch_digest") != record.patch_digest
        or document.get("validation_contract_revision") != record.validation_contract_revision
        or document.get("base_commit") != record.base_commit
    ):
        raise PlanIntegrityError("Persisted execution plan columns do not match payload.", code="PLAN_TAMPERED")
    computed = compute_plan_content_digest(document)
    if computed != record.content_digest:
        raise PlanIntegrityError("Persisted execution plan content was modified.", code="PLAN_TAMPERED")
    return document


def load_plan_chain(db, *, workspace_id: str, workflow_id: str) -> list[Any]:
    from sqlalchemy import select

    from foundation.store import EngineeringExecutionPlanRecord

    return list(
        db.scalars(
            select(EngineeringExecutionPlanRecord)
            .where(
                EngineeringExecutionPlanRecord.workspace_id == workspace_id,
                EngineeringExecutionPlanRecord.workflow_id == workflow_id,
            )
            .order_by(EngineeringExecutionPlanRecord.revision.asc())
        ).all()
    )


def plan_view(record: Any, *, latest_id: str | None) -> dict[str, Any]:
    document = verify_plan_record(record)
    return {
        "plan_id": record.id,
        "workflow_id": record.workflow_id,
        "workspace_id": record.workspace_id,
        "project_id": record.project_id,
        "repository": document.get("repository"),
        "revision": record.revision,
        "parent_revision_id": record.parent_revision_id,
        "status": "SUPERSEDED" if latest_id and record.id != latest_id else "CURRENT",
        "superseded": bool(latest_id and record.id != latest_id),
        "base_commit": record.base_commit,
        "base_branch": document.get("base_branch"),
        "evidence_digest": record.evidence_digest,
        "evidence_refs": document.get("evidence_refs", []),
        "diagnosis": document.get("diagnosis", {}),
        "diagnosis_digest": record.diagnosis_digest,
        "capability_gaps": document.get("capability_gaps", []),
        "proposed_change_scope": document.get("proposed_change_scope", {}),
        "patch_digest": record.patch_digest,
        "validation": document.get("validation", {}),
        "validation_contract_revision": record.validation_contract_revision,
        "content_digest": record.content_digest,
        "created_by": record.created_by,
        "created_by_role": record.created_by_role,
        "created_at": record.created_at,
        "audit_linkage": document.get("audit_linkage", {}),
    }


def plans_for_workflow_view(db, row: Any) -> dict[str, Any]:
    records = load_plan_chain(db, workspace_id=row.workspace_id, workflow_id=row.id)
    if not records:
        return {"execution_plan": None, "plan_revisions": [], "latest_plan_revision": 0}
    latest = records[-1]
    views = [plan_view(record, latest_id=latest.id) for record in records]
    return {
        "execution_plan": views[-1],
        "plan_revisions": views,
        "latest_plan_revision": latest.revision,
        "latest_plan_digest": latest.content_digest,
    }


def verify_approval_plan_binding(
    db,
    row: Any,
    result_data: dict[str, Any],
    *,
    requested_plan_id: str | None = None,
    requested_revision: int | None = None,
    requested_digest: str | None = None,
    actor_id: str | None = None,
    actor_role: str | None = None,
    expected_workspace_id: str | None = None,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Fail closed when approving stale, superseded, tampered, or mismatched plans."""
    records = load_plan_chain(db, workspace_id=row.workspace_id, workflow_id=row.id)
    if not records:
        raise PlanIntegrityError("No persisted execution plan exists for this workflow.", code="PLAN_UNAVAILABLE")
    verified: list[tuple[Any, dict[str, Any]]] = [(record, verify_plan_record(record)) for record in records]
    latest_record, latest_doc = verified[-1]
    if requested_plan_id is not None and requested_plan_id != latest_record.id:
        raise PlanIntegrityError("Requested plan is not the current workflow revision.", code="PLAN_STALE")
    if requested_revision is not None and int(requested_revision) != int(latest_record.revision):
        raise PlanIntegrityError("Requested plan revision is stale.", code="PLAN_STALE")
    if requested_digest is not None and requested_digest != latest_record.content_digest:
        raise PlanIntegrityError("Requested plan digest does not match the current revision.", code="PLAN_DIGEST_MISMATCH")

    # The plan's bound diagnosis/evidence/patch must match the persisted result.
    expected_plan = build_plan_document(
        result_data,
        row=row,
        revision=latest_record.revision,
        parent_revision_id=latest_record.parent_revision_id,
        created_at=latest_record.created_at,
    )
    if expected_plan["evidence_digest"] != latest_record.evidence_digest:
        raise PlanIntegrityError("Persisted evidence set changed after plan revision creation.", code="PLAN_STALE")
    if expected_plan["patch_digest"] != latest_record.patch_digest:
        raise PlanIntegrityError("Persisted patch changed after plan revision creation.", code="PLAN_STALE")
    if expected_plan["validation_contract_revision"] != latest_record.validation_contract_revision:
        raise PlanIntegrityError("Validation contract changed after plan revision creation.", code="PLAN_STALE")
    if expected_plan["diagnosis_digest"] != latest_record.diagnosis_digest:
        raise PlanIntegrityError("Persisted diagnosis changed after plan revision creation.", code="PLAN_STALE")
    if expected_plan["base_commit"] != latest_record.base_commit:
        raise PlanIntegrityError("Persisted base commit changed after plan revision creation.", code="PLAN_STALE")
    if expected_plan["proposed_change_scope"].get("proposal_id") != (
        latest_doc.get("proposed_change_scope") or {}
    ).get("proposal_id") or expected_plan["proposed_change_scope"].get("proposal_digest") != (
        latest_doc.get("proposed_change_scope") or {}
    ).get("proposal_digest"):
        raise PlanIntegrityError("Persisted proposal binding changed after plan revision creation.", code="PLAN_STALE")
    from foundation.approval_binding import validate_workflow_plan_approval

    # Actor context is mandatory: missing identity/role must fail closed rather than
    # skipping actor and workflow binding checks.
    validate_workflow_plan_approval(
        latest_record,
        latest_doc,
        row,
        actor_id=actor_id,
        actor_role=actor_role,
        workspace_id=expected_workspace_id,
        project_id=expected_project_id,
    )
    return {
        "plan_id": latest_record.id,
        "plan_revision": latest_record.revision,
        "plan_digest": latest_record.content_digest,
        "evidence_digest": latest_record.evidence_digest,
        "diagnosis_digest": latest_record.diagnosis_digest,
        "patch_digest": latest_record.patch_digest,
        "validation_contract_revision": latest_record.validation_contract_revision,
    }


def assert_transition(current: str, target: str) -> None:
    allowed = ALLOWED_TRANSITIONS.get(current)
    if allowed is None or target not in allowed:
        raise PlanIntegrityError(
            f"Workflow transition {current} -> {target} is not permitted.",
            code="WORKFLOW_TRANSITION_INVALID",
        )
