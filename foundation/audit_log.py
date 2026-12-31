"""The audit log: each record holds the hash of the one before it, so a changed or removed record shows."""
import hashlib
import threading
import time
from contextvars import ContextVar

from sqlalchemy import select

from foundation.store import AuditEvent

# Set for one request when Auto-approve, not a person, pressed the button.
auto_approved: ContextVar[bool] = ContextVar("auto_approved", default=False)

# Hold this around a whole transaction when several can write at the same moment: a record is linked to the last
# one saved, so the last one has to be saved before the next one looks.
audit_chain_lock = threading.RLock()

# Until this moment (2027-01-01 00:00 UTC) the tools of one answer could write two records linked to the same one.
# Those old forks are counted as known gaps. A later one means that the log was changed.
FORKS_FIXED_AT = 1798761600


def _hash(prev_hash, workspace_id, actor_id, action, target, decision, detail, recorded_at):
    payload = f"{prev_hash}|{workspace_id}|{actor_id}|{action}|{target}|{decision}|{detail}|{recorded_at}"
    return hashlib.sha256(payload.encode()).hexdigest()


def record_audit(db, workspace_id, actor_id, action, target, decision, detail, *, receipt_json=None, conversation_id=None):
    # What Auto-approve pressed is never recorded as if a person had pressed it.
    if auto_approved.get() and (action.endswith((".approve", ".execute", ".plan")) or action.startswith("slack.")):
        detail = f"{detail} (auto-approve)"
    with audit_chain_lock:
        ts = int(time.time())
        last = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id,
        ).order_by(AuditEvent.id.desc()).limit(1))
        prev_hash = last.event_hash if last else ("0" * 64)
        db.add(AuditEvent(
            workspace_id=workspace_id,
            actor_id=actor_id,
            action=action,
            conversation_id=conversation_id,
            receipt_json=receipt_json,
            target=target,
            decision=decision,
            detail=detail,
            recorded_at=ts,
            prev_hash=prev_hash,
            event_hash=_hash(prev_hash, workspace_id, actor_id, action, target, decision, detail, ts),
        ))


def verify_audit_chain(db, workspace_id):
    rows = db.scalars(select(AuditEvent).where(
        AuditEvent.workspace_id == workspace_id,
    ).order_by(AuditEvent.id.asc())).all()
    expected_prev, seen, known_gaps = "0" * 64, {"0" * 64}, 0
    for row in rows:
        old_fork = (row.action == "orchestrator.tool" and row.recorded_at < FORKS_FIXED_AT and row.prev_hash in seen)
        if (row.prev_hash != expected_prev and not old_fork) or row.event_hash != _hash(
                row.prev_hash, row.workspace_id, row.actor_id, row.action, row.target, row.decision, row.detail,
                row.recorded_at):
            return {"valid": False, "checked": len(rows), "known_gaps": known_gaps, "broken_at_id": row.id}
        known_gaps += row.prev_hash != expected_prev
        expected_prev = row.event_hash
        seen.add(expected_prev)
    return {"valid": True, "checked": len(rows), "known_gaps": known_gaps, "head_hash": expected_prev}
