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
    """Atomically fence and reconcile a stale DISPATCHING Mage operation without duplicate dispatch."""
    now_ts = int(time.time()) if ts is None else ts
    cutoff = now_ts - max(1, int(stale_after_seconds))
    op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    if op is None:
        return {"status": "MISSING"}
    if op.state != "DISPATCHING":
        return {"status": "NOT_STALE_OR_CLAIMED"}
    prior_receipt = op.receipt_json or "{}"
    lease = _parse_lease(prior_receipt)
    exp = lease.get("lease_expires_at")
    is_expired = (isinstance(exp, int) and exp <= now_ts) or (not isinstance(exp, int) and op.updated_at <= cutoff)
    if not is_expired:
        return {"status": "NOT_STALE_OR_CLAIMED"}
    next_token = int(lease.get("fencing_token") or 0) + 1
    fenced_receipt = (
        prior_receipt
        if lease.get("provider_run_id")
        else _lease_receipt_json(
            worker_id=worker_id,
            lease_expires_at=now_ts + max(1, int(lease_seconds)),
            fencing_token=next_token,
            prior=lease,
        )
    )
    claimed = db.execute(
        update(MageOperationRecord)
        .where(
            MageOperationRecord.id == operation_id,
            MageOperationRecord.state == "DISPATCHING",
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
        )
    return {"status": "RECONCILIATION_REQUIRED", "fenced_by": worker_id, "fencing_token": str(next_token)}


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
                       reconcile: bool = False, ts: int | None = None, lease_seconds: int = 120) -> dict[str, str]:
    ts = int(time.time()) if ts is None else ts
    op = db.get(MageOperationRecord, operation_id, populate_existing=True)
    if op is None:
        return {"status": "MISSING"}
    if reconcile and op.state == "DISPATCHING":
        return reconcile_stale_mage_dispatch(
            db, adapter=adapter, broker=broker, operation_id=operation_id, worker_id=worker_id, ts=ts,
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
    else:
        expected_state, expected_receipt = op.state, op.receipt_json
    prop_row = db.get(MageProposalRecord, op.proposal_id, populate_existing=True) if op.proposal_id else None
    if prop_row is None or not prop_row.approval_json:
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED"}
    proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
    approval = MageApprovalEnvelope.model_validate_json(prop_row.approval_json)
    conn = db.get(SelfServiceConnectionRecord, proposal.connection_id, populate_existing=True)
    if conn is None or conn.status != "CONNECTED":
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED"}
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
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED", "reason": str(exc)}

    prior: MageRunReceipt | None = None
    if reconcile and op.receipt_json and op.receipt_json != "{}" and "provider_run_id" in _parse_lease(op.receipt_json):
        prior_dict = _parse_lease(op.receipt_json)
        if not prior_dict.get("provider_run_id"):
            return {"status": "RECONCILIATION_REQUIRED"}
        prior = MageRunReceipt.model_validate(prior_dict)
    elif reconcile:
        return {"status": "RECONCILIATION_REQUIRED"}

    try:
        current_content = engine.pipeline_content_digest(proposal.connection_id, identity, proposal.pipeline_uuid)
        current_schedule = engine.schedule_pipeline(proposal.connection_id, identity, proposal.schedule_id)
    except PermissionError as exc:
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED", "reason": str(exc)}
    except MageApiError as exc:
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED", "reason": str(exc)}
    except Exception:
        op.state = "RECONCILIATION_REQUIRED"
        db.commit()
        return {"status": "RECONCILIATION_REQUIRED"}
    try:
        authorize_mage_dispatch(
            proposal, approval, now=ts, kill_switch_state=control["kill_switch_state"],
            current_connection_revision=view.revision, current_content_digest=current_content,
            current_schedule_pipeline=current_schedule, grant_allowed=_grant_allowed(db, proposal, view),
            artifact_applicable=_artifact_applicable(db, proposal),
        )
    except PermissionError as exc:
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED", "reason": str(exc)}
    except ValueError as exc:
        op.state = "RECONCILIATION_REQUIRED"
        db.commit()
        return {"status": "RECONCILIATION_REQUIRED", "reason": str(exc)}

    if reconcile and prior is not None:
        observed = engine.observe_run(proposal.connection_id, identity, proposal.pipeline_uuid, prior.provider_run_id)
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
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED", "reason": str(exc)}
    except Exception:
        op.state = "BLOCKED"
        db.commit()
        return {"status": "BLOCKED"}

    if not op.credential_ref:
        op.state = "RECONCILIATION_REQUIRED"
        db.commit()
        return {"status": "RECONCILIATION_REQUIRED"}
    try:
        _h, token = broker.resolve_for_execution(
            op.credential_ref, workspace_id=proposal.workspace_id, owner_id=conn.owner_id,
            connection_id=proposal.connection_id, provider_id=MAGE_TRIGGER_PROVIDER,
        )
    except Exception:
        op.state = "RECONCILIATION_REQUIRED"
        db.commit()
        return {"status": "RECONCILIATION_REQUIRED"}
    try:
        result = engine.trigger(proposal.connection_id, identity, proposal.schedule_id, token,
                                proposal.runtime_variables.as_dict())
    except (PermissionError, MageApiError):
        return _finalize(db, op, prop_row, proposal, None, accepted=False, observed=None, ts=ts, broker=broker,
                         owner_id=conn.owner_id)
    observed = engine.observe_run(proposal.connection_id, identity, proposal.pipeline_uuid, result.pipeline_run_id) \
        if result.pipeline_run_id else None
    return _finalize(db, op, prop_row, proposal, result.pipeline_run_id, accepted=result.accepted, observed=observed,
                     ts=ts, broker=broker, owner_id=conn.owner_id,
                     expected_state=expected_state, expected_receipt=expected_receipt)


def _finalize(db, op, prop_row, proposal, run_id, *, accepted, observed, ts, broker,
              owner_id: str | None = None, expected_state: str | None = None, expected_receipt: str | None = None) -> dict[str, str]:
    matched = bool(observed and observed.pipeline_run_id == run_id)
    status = (observed.status or "").lower() if matched else ""
    if matched and status in _TERMINAL:
        state = "EXECUTED"
        verified = True
    elif matched and status in {"failed", "cancelled", "canceled", "error"}:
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
    )
    receipt_str = receipt.model_dump_json()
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
