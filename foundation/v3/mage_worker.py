"""Durable Mage pipeline-run worker core (claim -> authoritative revalidation -> dispatch -> receipt).

Reused by the independently launchable worker in services/cloud_worker.py and preserves the
same governance contract as the API path. Trigger tokens are resolved from a durable credential
reference through the UniversalCredentialBroker, never from API-process memory or receipts.
"""

from __future__ import annotations

import json
import time

from sqlalchemy import or_, select, update

from foundation.authorization import current_membership
from foundation.store import (
    ArtifactBundleRecord,
    MageOperationRecord,
    MageProposalRecord,
    RequirementsProfileRecord,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    WorkspaceControl,
)
from foundation.v3.artifact_compiler import ArtifactBundle
from foundation.v3.connection_broker import (
    ResourceGrantView,
    SelfServiceConnectionView,
    check_resource_authority,
)
from foundation.v3.mage_engineering import MageApiError, MageIdentity
from foundation.v3.mage_execution import (
    MAGE_EXECUTE_OP,
    MAGE_READ_OPS,
    MAGE_TRIGGER_PROVIDER,
    MageApprovalEnvelope,
    MageExecutionEngine,
    MageExecutionProposal,
    MageRunReceipt,
    authorize_mage_approver,
    authorize_mage_dispatch,
)

_TERMINAL = {"success", "succeeded", "complete", "completed"}


def _control(db, workspace_id: str) -> dict[str, str]:
    ctrl = db.get(WorkspaceControl, workspace_id)
    if not ctrl:
        return {"kill_switch_state": "normal", "max_autonomy": "L2"}
    return {"kill_switch_state": ctrl.kill_switch_state, "max_autonomy": ctrl.max_autonomy}


def _actor_role(db, workspace_id: str, actor_id: str) -> str | None:
    member = current_membership(db, actor_id, workspace_id)
    return member.role if member is not None else None


def _grant_allowed(db, proposal: MageExecutionProposal, view: SelfServiceConnectionView) -> bool:
    role = _actor_role(db, proposal.workspace_id, proposal.actor_id)
    if role is None:
        return False
    control = _control(db, proposal.workspace_id)
    rows = db.scalars(select(ResourceGrantRecord).where(
        ResourceGrantRecord.workspace_id == proposal.workspace_id,
        ResourceGrantRecord.project_id == proposal.project_id,
        ResourceGrantRecord.connection_id == proposal.connection_id,
        ResourceGrantRecord.actor_id == proposal.actor_id,
        ResourceGrantRecord.resource_id == proposal.pipeline_uuid,
        ResourceGrantRecord.status == "ACTIVE",
    ))
    for row in rows:
        allowed, _ = check_resource_authority(db,
            actor_id=proposal.actor_id, actor_role=role, workspace_id=proposal.workspace_id,
            connection=view, grant=ResourceGrantView.model_validate_json(row.grant_json),
            operation_id=MAGE_EXECUTE_OP, kill_switch_state=control["kill_switch_state"],
        )
        if allowed:
            return True
    return False


def _read_grant_allowed(db, proposal: MageExecutionProposal, view: SelfServiceConnectionView) -> bool:
    """A cross-member proposal also requires a live read grant at dispatch time."""
    if proposal.actor_id == view.owner_id and (
        proposal.connection_owner_id is None or proposal.connection_owner_id == view.owner_id
    ):
        return True
    role = _actor_role(db, proposal.workspace_id, proposal.actor_id)
    if role is None:
        return False
    control = _control(db, proposal.workspace_id)
    rows = db.scalars(select(ResourceGrantRecord).where(
        ResourceGrantRecord.workspace_id == proposal.workspace_id,
        ResourceGrantRecord.project_id == proposal.project_id,
        ResourceGrantRecord.connection_id == proposal.connection_id,
        ResourceGrantRecord.actor_id == proposal.actor_id,
        ResourceGrantRecord.resource_id == proposal.pipeline_uuid,
        ResourceGrantRecord.status == "ACTIVE",
    ))
    for row in rows:
        grant = ResourceGrantView.model_validate_json(row.grant_json)
        read_ops = sorted(set(grant.permitted_operations) & MAGE_READ_OPS)
        if not read_ops:
            continue
        allowed, _ = check_resource_authority(db,
            actor_id=proposal.actor_id, actor_role=role, workspace_id=proposal.workspace_id,
            connection=view, grant=grant, operation_id=read_ops[0],
            kill_switch_state=control["kill_switch_state"],
        )
        if allowed:
            return True
    return False


def _artifact_applicable(db, proposal: MageExecutionProposal) -> bool:
    if not proposal.requires_artifact or not proposal.artifact_bundle_id:
        return False
    row = db.get(ArtifactBundleRecord, proposal.artifact_bundle_id)
    if row is None:
        return False
    bundle = ArtifactBundle.model_validate_json(row.bundle_json)
    req = db.scalars(select(RequirementsProfileRecord).where(
        RequirementsProfileRecord.workspace_id == proposal.workspace_id,
        RequirementsProfileRecord.project_id == proposal.project_id,
    ).order_by(RequirementsProfileRecord.revision.desc())).first()
    req_rev = req.revision if req else 1
    return (not bundle.stale) and bundle.requirements_revision == req_rev


def _parse_lease(receipt_json: str) -> dict:
    if not receipt_json or receipt_json == "{}":
        return {}
    try:
        data = json.loads(receipt_json)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _lease_receipt_json(
    *,
    worker_id: str,
    lease_expires_at: int,
    fencing_token: int,
    prior: dict | None = None,
) -> str:
    base = dict(prior or {})
    base.update({
        "lease_owner": worker_id,
        "lease_expires_at": lease_expires_at,
        "fencing_token": fencing_token,
    })
    return json.dumps(base, sort_keys=True)


def _merge_receipt(prior_json: str, updates: dict) -> str:
    base = _parse_lease(prior_json)
    base.update({k: v for k, v in updates.items() if v is not None or k in base})
    return json.dumps(base, sort_keys=True)


def _is_lease_expired(receipt_json: str, *, now_ts: int, updated_at: int, cutoff: int) -> bool:
    lease = _parse_lease(receipt_json)
    exp = lease.get("lease_expires_at")
    if isinstance(exp, int):
        return exp <= now_ts
    return updated_at <= cutoff


def _fenced_transition(
    db,
    op_id: str,
    prop_row,
    *,
    new_state: str,
    expected_state: str,
    expected_receipt: str,
    ts: int,
    reason: str | None = None,
    failure_category: str | None = None,
    provider_outcome: str | None = None,
    reconciliation_outcome: str | None = None,
    extra: dict | None = None,
) -> dict[str, str]:
    updates: dict = {
        "state": new_state,
        "unreconciled": new_state == "RECONCILIATION_REQUIRED",
    }
    if reason is not None:
        updates["failure_reason"] = reason
    if failure_category is not None:
        updates["failure_category"] = failure_category
    if provider_outcome is not None:
        updates["provider_outcome"] = provider_outcome
    if reconciliation_outcome is not None:
        updates["reconciliation_outcome"] = reconciliation_outcome
    if extra:
        updates.update(extra)
    next_receipt = _merge_receipt(expected_receipt, updates)
    updated = db.execute(
        update(MageOperationRecord)
        .where(
            MageOperationRecord.id == op_id,
            MageOperationRecord.state == expected_state,
            MageOperationRecord.receipt_json == expected_receipt,
        )
        .values(state=new_state, receipt_json=next_receipt, updated_at=ts)
    )
    if updated.rowcount != 1:
        db.rollback()
        return {"status": "STALE_WORKER_FENCED"}
    if prop_row is not None and new_state in {"BLOCKED", "RECONCILIATION_REQUIRED", "EXECUTED", "FAILED"}:
        prop_row.status = new_state
        prop_row.updated_at = ts
    db.commit()
    out: dict[str, str] = {"status": new_state}
    if reason:
        out["reason"] = reason
    if failure_category:
        out["failure_category"] = failure_category
    return out


def renew_mage_lease(
    db,
    *,
    operation_id: str,
    worker_id: str,
    fencing_token: int,
    lease_seconds: int = 120,
    ts: int | None = None,
) -> dict[str, str]:
    """Extend an active worker lease only if ownership, fencing token, and expiry still hold."""
    now_ts = int(time.time()) if ts is None else ts
    op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    if op is None:
        return {"status": "MISSING"}
    if op.state not in {"DISPATCHING", "RECONCILIATION_REQUIRED"}:
        return {"status": "STALE_WORKER_FENCED", "reason": "not_active"}
    prior_receipt = op.receipt_json or "{}"
    lease = _parse_lease(prior_receipt)
    exp = lease.get("lease_expires_at")
    if (
        lease.get("lease_owner") != worker_id
        or int(lease.get("fencing_token") or 0) != fencing_token
        or not isinstance(exp, int)
        or exp <= now_ts
    ):
        return {"status": "STALE_WORKER_FENCED", "reason": "lease_expired_or_fenced"}
    new_exp = now_ts + max(1, int(lease_seconds))
    renewed_receipt = _lease_receipt_json(
        worker_id=worker_id,
        lease_expires_at=new_exp,
        fencing_token=fencing_token,
        prior=lease,
    )
    updated = db.execute(
        update(MageOperationRecord)
        .where(
            MageOperationRecord.id == operation_id,
            MageOperationRecord.state == op.state,
            MageOperationRecord.receipt_json == prior_receipt,
        )
        .values(receipt_json=renewed_receipt, updated_at=now_ts)
    )
    if updated.rowcount != 1:
        db.rollback()
        return {"status": "STALE_WORKER_FENCED", "reason": "concurrent_modification"}
    db.commit()
    return {
        "status": "RENEWED",
        "fencing_token": str(fencing_token),
        "lease_expires_at": str(new_exp),
        "receipt_json": renewed_receipt,
    }


def pending_mage_operation_ids(
    db,
    *,
    reconcile: bool = False,
    stale_after_seconds: int = 120,
    ts: int | None = None,
) -> list[str]:
    if not reconcile:
        return list(db.scalars(select(MageOperationRecord.id).where(
            MageOperationRecord.operation_type == "mage.pipeline.run",
            MageOperationRecord.state == "QUEUED",
        )))
    now_ts = int(time.time()) if ts is None else ts
    cutoff = now_ts - max(1, int(stale_after_seconds))
    rows = db.scalars(select(MageOperationRecord).where(
        MageOperationRecord.operation_type == "mage.pipeline.run",
        or_(
            MageOperationRecord.state == "RECONCILIATION_REQUIRED",
            MageOperationRecord.state == "DISPATCHING",
        ),
    )).all()
    out: list[str] = []
    for row in rows:
        if row.state == "RECONCILIATION_REQUIRED":
            out.append(row.id)
            continue
        lease = _parse_lease(row.receipt_json)
        exp = lease.get("lease_expires_at")
        if (isinstance(exp, int) and exp <= now_ts) or (not isinstance(exp, int) and row.updated_at <= cutoff):
            out.append(row.id)
    return out


def reconcile_stale_mage_dispatch(
    db,
    *,
    adapter,
    broker,
    operation_id: str,
    worker_id: str,
    stale_after_seconds: int = 120,
    lease_seconds: int = 120,
    ts: int | None = None,
) -> dict[str, str]:
    """Atomically fence and reconcile a stale DISPATCHING or RECONCILIATION_REQUIRED Mage operation."""
    now_ts = int(time.time()) if ts is None else ts
    cutoff = now_ts - max(1, int(stale_after_seconds))
    op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    if op is None:
        return {"status": "MISSING"}
    if op.state not in {"DISPATCHING", "RECONCILIATION_REQUIRED"}:
        return {"status": "NOT_STALE_OR_CLAIMED"}
    prior_state = op.state
    prior_receipt = op.receipt_json or "{}"
    lease = _parse_lease(prior_receipt)
    if not _is_lease_expired(prior_receipt, now_ts=now_ts, updated_at=op.updated_at, cutoff=cutoff):
        return {"status": "NOT_STALE_OR_CLAIMED"}
    next_token = int(lease.get("fencing_token") or 0) + 1
    prior_for_fence = dict(lease)
    if not lease.get("provider_run_id"):
        prior_for_fence.setdefault("provider_outcome", "unknown")
        prior_for_fence.setdefault("reconciliation_outcome", "MANUAL_RECONCILIATION_REQUIRED")
        prior_for_fence["unreconciled"] = True
    fenced_receipt = _lease_receipt_json(
        worker_id=worker_id,
        lease_expires_at=now_ts + max(1, int(lease_seconds)),
        fencing_token=next_token,
        prior=prior_for_fence,
    )
    claimed = db.execute(
        update(MageOperationRecord)
        .where(
            MageOperationRecord.id == operation_id,
            MageOperationRecord.state == prior_state,
            MageOperationRecord.receipt_json == prior_receipt,
        )
        .values(state="RECONCILIATION_REQUIRED", receipt_json=fenced_receipt, updated_at=now_ts)
    )
    db.commit()
    if not claimed.rowcount:
        return {"status": "NOT_STALE_OR_CLAIMED"}
    if lease.get("provider_run_id"):
        return run_mage_operation(
            db,
            adapter=adapter,
            broker=broker,
            operation_id=operation_id,
            worker_id=worker_id,
            reconcile=True,
            ts=now_ts,
            lease_seconds=lease_seconds,
            _claimed_receipt=fenced_receipt,
        )
    return {
        "status": "RECONCILIATION_REQUIRED",
        "fenced_by": worker_id,
        "fencing_token": str(next_token),
        "receipt_json": fenced_receipt,
    }


def enqueue_mage_operation(db, proposal_row: MageProposalRecord, operation_id: str, credential_ref: str, ts: int,
                           *, credential_version: int | None = None) -> None:
    db.add(MageOperationRecord(
        id=operation_id, workspace_id=proposal_row.workspace_id, project_id=proposal_row.project_id,
        pipeline_uuid=proposal_row.pipeline_uuid, operation_type="mage.pipeline.run", state="QUEUED",
        receipt_json="{}", proposal_id=proposal_row.id, credential_ref=credential_ref,
        credential_version=credential_version, updated_at=ts,
    ))
    proposal_row.status = "EXECUTING"
    proposal_row.updated_at = ts


def run_mage_operation(db, *, adapter, broker, operation_id: str, worker_id: str,
                       reconcile: bool = False, ts: int | None = None, lease_seconds: int = 120,
                       _claimed_receipt: str | None = None) -> dict[str, str]:
    ts = int(time.time()) if ts is None else ts
    op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    if op is None:
        return {"status": "MISSING"}
    if reconcile and op.state == "DISPATCHING":
        return reconcile_stale_mage_dispatch(
            db, adapter=adapter, broker=broker, operation_id=operation_id, worker_id=worker_id,
            lease_seconds=lease_seconds, ts=ts,
        )
    if not reconcile:
        claim_receipt = _lease_receipt_json(worker_id=worker_id, lease_expires_at=ts + max(1, int(lease_seconds)), fencing_token=1)
        claimed = db.execute(update(MageOperationRecord).where(
            MageOperationRecord.id == operation_id, MageOperationRecord.state == "QUEUED",
        ).values(state="DISPATCHING", receipt_json=claim_receipt, updated_at=ts))
        db.commit()
        if not claimed.rowcount:
            return {"status": "NOT_CLAIMED"}
        expected_state, expected_receipt = "DISPATCHING", claim_receipt
        op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    elif _claimed_receipt is not None:
        expected_state, expected_receipt = op.state, _claimed_receipt
    else:
        if op.state in {"EXECUTED", "FAILED", "BLOCKED"}:
            return {"status": op.state, **_parse_lease(op.receipt_json)}
        if op.state != "RECONCILIATION_REQUIRED":
            return {"status": "NOT_CLAIMED"}
        prior_receipt = op.receipt_json or "{}"
        lease = _parse_lease(prior_receipt)
        exp = lease.get("lease_expires_at")
        owner = lease.get("lease_owner")
        if owner and owner != worker_id and isinstance(exp, int) and exp > ts:
            return {"status": "NOT_CLAIMED"}
        next_token = int(lease.get("fencing_token") or 0) + 1
        claim_receipt = _lease_receipt_json(
            worker_id=worker_id,
            lease_expires_at=ts + max(1, int(lease_seconds)),
            fencing_token=next_token,
            prior=lease,
        )
        claimed = db.execute(
            update(MageOperationRecord)
            .where(
                MageOperationRecord.id == operation_id,
                MageOperationRecord.state == "RECONCILIATION_REQUIRED",
                MageOperationRecord.receipt_json == prior_receipt,
            )
            .values(receipt_json=claim_receipt, updated_at=ts)
        )
        db.commit()
        if not claimed.rowcount:
            return {"status": "NOT_CLAIMED"}
        expected_state, expected_receipt = "RECONCILIATION_REQUIRED", claim_receipt
        op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    prop_row = db.get(MageProposalRecord, op.proposal_id, populate_existing=True) if op.proposal_id else None
    if prop_row is None or not prop_row.approval_json:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason="Missing proposal or approval.",
            failure_category="MISSING_APPROVAL",
        )
    proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
    approval = MageApprovalEnvelope.model_validate_json(prop_row.approval_json)
    conn = db.get(SelfServiceConnectionRecord, proposal.connection_id, populate_existing=True)
    if conn is None or conn.status != "CONNECTED":
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason="Connection is disconnected or missing.",
            failure_category="AUTHORIZATION_REVOKED",
        )
    view = SelfServiceConnectionView.model_validate_json(conn.connection_json)
    identity = MageIdentity(api_server=view.external_account_id, api_key_ref=view.credential_ref or "unprovisioned")
    control = _control(db, proposal.workspace_id)
    engine = MageExecutionEngine(adapter)

    try:
        if conn.workspace_id != proposal.workspace_id or view.workspace_id != proposal.workspace_id:
            raise PermissionError("Proposal does not match the stored connection workspace.")
        if proposal.connection_owner_id is not None and proposal.connection_owner_id != conn.owner_id:
            raise PermissionError("Connection ownership changed since review; re-proposal required.")
        authorize_mage_approver(
            proposal, approver_id=approval.approved_by,
            approver_role=_actor_role(db, proposal.workspace_id, approval.approved_by),
            connection_owner_id=conn.owner_id,
        )
    except PermissionError as exc:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason=str(exc),
            failure_category="AUTHORIZATION_REVOKED",
        )

    prior: MageRunReceipt | None = None
    if reconcile:
        prior_dict = _parse_lease(expected_receipt)
        if prior_dict.get("provider_run_id"):
            receipt_fields = {k: v for k, v in prior_dict.items() if k in MageRunReceipt.model_fields}
            if {"operation_id", "workspace_id", "project_id", "proposal_digest", "pipeline_uuid", "schedule_id", "state"} <= receipt_fields.keys():
                prior = MageRunReceipt.model_validate(receipt_fields)
            else:
                prior = MageRunReceipt(
                    operation_id=op.id,
                    workspace_id=proposal.workspace_id,
                    project_id=proposal.project_id,
                    proposal_digest=proposal.digest,
                    pipeline_uuid=proposal.pipeline_uuid,
                    schedule_id=proposal.schedule_id,
                    provider_run_id=str(prior_dict["provider_run_id"]),
                    accepted=bool(prior_dict.get("accepted", True)),
                    state="RECONCILIATION_REQUIRED",
                    unreconciled=True,
                )

    try:
        current_content = engine.pipeline_content_digest(proposal.connection_id, identity, proposal.pipeline_uuid)
        current_schedule = engine.schedule_pipeline(proposal.connection_id, identity, proposal.schedule_id)
    except (PermissionError, MageApiError) as exc:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason=str(exc),
            failure_category="AUTHORIZATION_OR_PROVIDER_DENIED",
        )
    except Exception:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts,
            reason="Provider inspection failed during execution or recovery.",
            failure_category="PROVIDER_LOOKUP_UNAVAILABLE", provider_outcome="unknown",
        )
    try:
        authorize_mage_dispatch(
            proposal, approval, now=ts, kill_switch_state=control["kill_switch_state"],
            current_connection_revision=view.revision, current_content_digest=current_content,
            current_schedule_pipeline=current_schedule, grant_allowed=_grant_allowed(db, proposal, view),
            artifact_applicable=_artifact_applicable(db, proposal),
        )
    except PermissionError as exc:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason=str(exc),
            failure_category="AUTHORIZATION_REVOKED",
        )
    except ValueError as exc:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason=str(exc),
            failure_category="RECONCILIATION_REQUIRED",
        )

    if reconcile and prior is None:
        finder = getattr(adapter, "find_run_for_operation", None)
        found_run_id: str | None = None
        if callable(finder):
            try:
                found_run_id = finder(proposal.connection_id, identity, proposal.pipeline_uuid, op.id)
            except Exception:
                return _fenced_transition(
                    db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED",
                    expected_state=expected_state, expected_receipt=expected_receipt, ts=ts,
                    reason="Provider lookup unavailable during reconciliation.",
                    failure_category="PROVIDER_LOOKUP_UNAVAILABLE", provider_outcome="unknown",
                    reconciliation_outcome="MANUAL_RECONCILIATION_REQUIRED",
                )
        if not found_run_id:
            return _fenced_transition(
                db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED",
                expected_state=expected_state, expected_receipt=expected_receipt, ts=ts,
                reason="No authoritative provider run receipt found; manual reconciliation required.",
                failure_category="MISSING_PROVIDER_RECEIPT", provider_outcome="unknown",
                reconciliation_outcome="MANUAL_RECONCILIATION_REQUIRED",
            )
        persisted_receipt = _merge_receipt(expected_receipt, {"provider_run_id": found_run_id, "accepted": True})
        updated = db.execute(
            update(MageOperationRecord)
            .where(
                MageOperationRecord.id == op.id,
                MageOperationRecord.state == expected_state,
                MageOperationRecord.receipt_json == expected_receipt,
            )
            .values(receipt_json=persisted_receipt, updated_at=ts)
        )
        db.commit()
        if updated.rowcount != 1:
            return {"status": "STALE_WORKER_FENCED"}
        expected_receipt = persisted_receipt
        prior = MageRunReceipt(
            operation_id=op.id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
            proposal_digest=proposal.digest, pipeline_uuid=proposal.pipeline_uuid,
            schedule_id=proposal.schedule_id, provider_run_id=found_run_id, accepted=True,
            state="RECONCILIATION_REQUIRED", unreconciled=True,
        )

    if reconcile and prior is not None:
        try:
            observed = engine.observe_run(proposal.connection_id, identity, proposal.pipeline_uuid, prior.provider_run_id)
        except Exception:
            return _fenced_transition(
                db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED",
                expected_state=expected_state, expected_receipt=expected_receipt, ts=ts,
                reason="Provider observation unavailable during reconciliation.",
                failure_category="PROVIDER_LOOKUP_UNAVAILABLE", provider_outcome="accepted_unverified",
                reconciliation_outcome="RETRY_OBSERVATION_OR_MANUAL",
            )
        return _finalize(db, op, prop_row, proposal, prior.provider_run_id, accepted=True, observed=observed, ts=ts,
                         broker=broker, owner_id=conn.owner_id,
                         expected_state=expected_state, expected_receipt=expected_receipt)

    # Dispatch-only live authority checks: the actor must still hold both the
    # execution and read authority, and neither credential may have rotated.
    try:
        if not _read_grant_allowed(db, proposal, view):
            raise PermissionError("No active read grant covers this pipeline at dispatch time.")
        if proposal.connection_credential_version is not None:
            if not view.credential_ref:
                raise PermissionError("Connection credential reference is missing at dispatch time.")
            current_credential = broker.credential_version(
                view.credential_ref, workspace_id=proposal.workspace_id, owner_id=conn.owner_id,
                connection_id=proposal.connection_id, provider_id="mage",
            )
            if current_credential != proposal.connection_credential_version:
                raise PermissionError("Connection credential rotated since review; re-proposal required.")
        if op.credential_version is not None:
            if not op.credential_ref:
                raise PermissionError("Dispatch credential reference is missing.")
            trigger_credential = broker.credential_version(
                op.credential_ref, workspace_id=proposal.workspace_id, owner_id=conn.owner_id,
                connection_id=proposal.connection_id, provider_id=MAGE_TRIGGER_PROVIDER,
            )
            if trigger_credential != op.credential_version:
                raise PermissionError("Dispatch credential rotated since enqueue; fresh approval required.")
    except PermissionError as exc:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason=str(exc),
            failure_category="AUTHORIZATION_REVOKED",
        )
    except Exception:
        return _fenced_transition(
            db, op.id, prop_row, new_state="BLOCKED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts,
            reason="Authorization or credential validation failed.",
            failure_category="AUTHORIZATION_REVOKED",
        )

    if not op.credential_ref:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason="Missing dispatch credential reference.",
            failure_category="MISSING_CREDENTIAL_REF", provider_outcome="unknown",
        )
    try:
        _h, token = broker.resolve_for_execution(
            op.credential_ref, workspace_id=proposal.workspace_id, owner_id=conn.owner_id,
            connection_id=proposal.connection_id, provider_id=MAGE_TRIGGER_PROVIDER,
        )
    except Exception:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts, reason="Dispatch credential resolution failed.",
            failure_category="CREDENTIAL_UNAVAILABLE", provider_outcome="unknown",
        )
    try:
        result = engine.trigger(proposal.connection_id, identity, proposal.schedule_id, token,
                                proposal.runtime_variables.as_dict())
    except (PermissionError, MageApiError) as exc:
        return _finalize(db, op, prop_row, proposal, None, accepted=False, observed=None, ts=ts, broker=broker,
                         owner_id=conn.owner_id, expected_state=expected_state, expected_receipt=expected_receipt,
                         failure_reason=str(exc))
    except Exception:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts,
            reason="Ambiguous provider dispatch outcome; manual reconciliation required.",
            failure_category="AMBIGUOUS_DISPATCH", provider_outcome="unknown",
            reconciliation_outcome="MANUAL_RECONCILIATION_REQUIRED",
        )
    if result.pipeline_run_id:
        persisted_receipt = _merge_receipt(
            expected_receipt,
            {
                "provider_run_id": result.pipeline_run_id,
                "accepted": bool(result.accepted),
                "provider_outcome": "accepted" if result.accepted else "unknown",
            },
        )
        persisted = db.execute(
            update(MageOperationRecord)
            .where(
                MageOperationRecord.id == op.id,
                MageOperationRecord.state == expected_state,
                MageOperationRecord.receipt_json == expected_receipt,
            )
            .values(receipt_json=persisted_receipt, updated_at=ts)
        )
        db.commit()
        if persisted.rowcount != 1:
            return {"status": "STALE_WORKER_FENCED"}
        expected_receipt = persisted_receipt
    try:
        observed = engine.observe_run(proposal.connection_id, identity, proposal.pipeline_uuid, result.pipeline_run_id) \
            if result.pipeline_run_id else None
    except Exception:
        return _fenced_transition(
            db, op.id, prop_row, new_state="RECONCILIATION_REQUIRED", expected_state=expected_state,
            expected_receipt=expected_receipt, ts=ts,
            reason="Provider accepted dispatch, but observation lookup failed.",
            failure_category="PROVIDER_LOOKUP_UNAVAILABLE",
            provider_outcome="accepted_unverified" if result.pipeline_run_id else "unknown",
            reconciliation_outcome="RETRY_OBSERVATION_OR_MANUAL",
        )
    return _finalize(db, op, prop_row, proposal, result.pipeline_run_id, accepted=result.accepted, observed=observed,
                     ts=ts, broker=broker, owner_id=conn.owner_id,
                     expected_state=expected_state, expected_receipt=expected_receipt)


def _finalize(db, op, prop_row, proposal, run_id, *, accepted, observed, ts, broker,
              owner_id: str | None = None, expected_state: str | None = None, expected_receipt: str | None = None,
              failure_reason: str | None = None) -> dict[str, str]:
    if expected_receipt is not None:
        exp = _parse_lease(expected_receipt).get("lease_expires_at")
        if isinstance(exp, int) and exp <= ts:
            db.rollback()
            return {"status": "STALE_WORKER_FENCED", "reason": "lease_expired"}
    matched = bool(observed and observed.pipeline_run_id == run_id)
    status = (observed.status or "").lower() if matched else ""
    if matched and status in _TERMINAL:
        state = "EXECUTED"
        verified = True
    elif matched and status in {"failed", "cancelled", "canceled", "error"}:
        state = "FAILED"
        verified = False
    elif not accepted and run_id is None:
        state = "FAILED"
        verified = False
    else:
        # Accepted/pending, unrelated, or unattributable: never fabricated success.
        state = "RECONCILIATION_REQUIRED"
        verified = False
    receipt = MageRunReceipt(
        operation_id=op.id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
        proposal_digest=proposal.digest, pipeline_uuid=proposal.pipeline_uuid, schedule_id=proposal.schedule_id,
        provider_run_id=run_id, accepted=accepted, state=state,
        observed_state=observed.status if observed else None, verified=verified,
        unreconciled=(state == "RECONCILIATION_REQUIRED"),
        failure_reason=failure_reason,
    )
    receipt_payload = receipt.model_dump(mode="json")
    if expected_receipt is not None:
        lease_meta = _parse_lease(expected_receipt)
        for key in ("lease_owner", "lease_expires_at", "fencing_token"):
            if key in lease_meta:
                receipt_payload[key] = lease_meta[key]
        receipt_payload["provider_outcome"] = "confirmed" if verified else ("rejected" if state == "FAILED" else "accepted_unverified")
    receipt_str = json.dumps(receipt_payload, sort_keys=True)
    if expected_state is not None and expected_receipt is not None:
        updated = db.execute(
            update(MageOperationRecord)
            .where(
                MageOperationRecord.id == op.id,
                MageOperationRecord.state == expected_state,
                MageOperationRecord.receipt_json == expected_receipt,
            )
            .values(state=state, receipt_json=receipt_str, updated_at=ts)
        )
        if updated.rowcount != 1:
            db.rollback()
            return {"status": "STALE_WORKER_FENCED"}
    else:
        op.state = state
        op.receipt_json = receipt_str
        op.updated_at = ts
    prop_row.status = "EXECUTED" if verified else state
    prop_row.updated_at = ts
    if state in {"EXECUTED", "FAILED"} and op.credential_ref:
        try:
            broker.revoke_secret(op.credential_ref, workspace_id=proposal.workspace_id,
                                 owner_id=owner_id or proposal.actor_id)
        except Exception:
            pass
    db.commit()
    return {"status": state, **receipt.model_dump(mode="json")}
