"""Independent P5 Mage stale-dispatch fencing & reconciliation tests (no external execution)."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from foundation.store import Base, MageOperationRecord, MageProposalRecord, Workspace
from foundation.v3.mage_execution import MageExecutionProposal
from foundation.v3.mage_worker import (
    _finalize,
    _lease_receipt_json,
    pending_mage_operation_ids,
    reconcile_stale_mage_dispatch,
)


def test_stale_mage_dispatch_fencing_and_no_duplicate_trigger(tmp_path):
    db_path = tmp_path / "p5_mage_stale.sqlite3"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    now = int(time.time())
    with factory() as db:
        db.add(Workspace(id="ws_p5", organization_id="org_p5", name="P5"))
        # 1. Active (non-stale) DISPATCHING operation must NOT be hijacked
        db.add(MageOperationRecord(
            id="op_active",
            workspace_id="ws_p5",
            project_id="proj_p5",
            pipeline_uuid="pipe_1",
            operation_type="mage.pipeline.run",
            state="DISPATCHING",
            receipt_json="{}",
            updated_at=now - 10,
        ))
        # 2. Stale DISPATCHING operation with lost receipt (no provider_run_id)
        db.add(MageOperationRecord(
            id="op_stale_lost",
            workspace_id="ws_p5",
            project_id="proj_p5",
            pipeline_uuid="pipe_1",
            operation_type="mage.pipeline.run",
            state="DISPATCHING",
            receipt_json="{}",
            updated_at=now - 300,
        ))
        db.commit()

    with factory() as db:
        active_res = reconcile_stale_mage_dispatch(
            db, adapter=None, broker=None, operation_id="op_active", worker_id="w_a", stale_after_seconds=120, ts=now
        )
        assert active_res["status"] == "NOT_STALE_OR_CLAIMED"

    # Concurrent fencing race on op_stale_lost: exactly one worker claims RECONCILIATION_REQUIRED
    def _race(wid: str) -> str:
        with factory() as db:
            return reconcile_stale_mage_dispatch(
                db, adapter=None, broker=None, operation_id="op_stale_lost", worker_id=wid, stale_after_seconds=120, ts=now
            )["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_race, "w_1")
        f2 = pool.submit(_race, "w_2")
        outcomes = sorted([f1.result(), f2.result()])

    assert outcomes == ["NOT_STALE_OR_CLAIMED", "RECONCILIATION_REQUIRED"]
    with factory() as db:
        row = db.get(MageOperationRecord, "op_stale_lost")
        assert row is not None and row.state == "RECONCILIATION_REQUIRED"


def test_stale_worker_late_finalize_is_fenced_and_pending_discovers_expired_leases(tmp_path):
    db_path = tmp_path / "p5_mage_fence.sqlite3"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    now = int(time.time())
    worker_a_receipt = _lease_receipt_json(worker_id="worker_a", lease_expires_at=now - 5, fencing_token=1)
    active_receipt = _lease_receipt_json(worker_id="worker_c", lease_expires_at=now + 90, fencing_token=1)
    with factory() as db:
        db.add(Workspace(id="ws_f", organization_id="org_f", name="Fence"))
        db.add(MageProposalRecord(
            id="prop_f",
            workspace_id="ws_f",
            project_id="proj_f",
            connection_id="conn_f",
            pipeline_uuid="pipe_f",
            schedule_id="sched_f",
            digest="d" * 64,
            status="EXECUTING",
            proposal_json="{}",
            approval_json="{}",
            created_by="u1",
            created_at=now - 200,
            updated_at=now - 200,
        ))
        db.add(MageOperationRecord(
            id="op_fenced",
            workspace_id="ws_f",
            project_id="proj_f",
            pipeline_uuid="pipe_f",
            operation_type="mage.pipeline.run",
            state="DISPATCHING",
            receipt_json=worker_a_receipt,
            proposal_id="prop_f",
            updated_at=now - 100,
        ))
        db.add(MageOperationRecord(
            id="op_live_lease",
            workspace_id="ws_f",
            project_id="proj_f",
            pipeline_uuid="pipe_f",
            operation_type="mage.pipeline.run",
            state="DISPATCHING",
            receipt_json=active_receipt,
            updated_at=now - 10,
        ))
        db.commit()

    # cloud_worker discovery (reconcile=True) must find expired lease op_fenced, never active op_live_lease
    with factory() as db:
        found = pending_mage_operation_ids(db, reconcile=True, ts=now)
        assert found == ["op_fenced"]

    # Worker B reclaims expired op_fenced -> increments fencing_token to 2
    with factory() as db:
        reclaimed = reconcile_stale_mage_dispatch(
            db, adapter=None, broker=None, operation_id="op_fenced", worker_id="worker_b", ts=now
        )
        assert reclaimed["status"] == "RECONCILIATION_REQUIRED"
        assert reclaimed["fenced_by"] == "worker_b"

    # Worker A wakes up late and attempts _finalize with its stale receipt -> must be fenced!
    proposal = MageExecutionProposal(
        proposal_id="prop_f",
        workspace_id="ws_f",
        project_id="proj_f",
        connection_id="conn_f",
        pipeline_uuid="pipe_f",
        schedule_id="100",
        actor_id="u1",
        pipeline_content_digest="c" * 64,
        requirements_revision=1,
        grant_id="grant_f",
        connection_revision=1,
        digest="d" * 64,
    )
    with factory() as db:
        op = db.get(MageOperationRecord, "op_fenced")
        prop = db.get(MageProposalRecord, "prop_f")
        late = _finalize(
            db,
            op,
            prop,
            proposal,
            "run_late_1",
            accepted=True,
            observed=SimpleNamespace(pipeline_run_id="run_late_1", status="completed"),
            ts=now + 1,
            broker=None,
            expected_state="DISPATCHING",
            expected_receipt=worker_a_receipt,
        )
        assert late["status"] == "STALE_WORKER_FENCED"
        refreshed = db.get(MageOperationRecord, "op_fenced", populate_existing=True)
        assert refreshed.state == "RECONCILIATION_REQUIRED"
        assert "worker_b" in refreshed.receipt_json
