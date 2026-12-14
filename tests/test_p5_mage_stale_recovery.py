"""Independent P5 Mage stale-dispatch fencing & reconciliation tests (no external execution)."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from foundation.store import Base, MageOperationRecord, Workspace
from foundation.v3.mage_worker import reconcile_stale_mage_dispatch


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
