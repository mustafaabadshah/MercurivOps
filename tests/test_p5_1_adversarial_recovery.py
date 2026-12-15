"""P5.1 adversarial PostgreSQL recovery tests (deterministic, spawned-process concurrency)."""
from __future__ import annotations

import inspect
import json
import logging
import multiprocessing
import os
import time
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import event, select, update

from foundation.store import (
    MageOperationRecord,
    MageProposalRecord,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    database,
)
from foundation.v3.mage_controlled import DEFAULT_STATE, ControlledMageTransport
from foundation.v3.mage_engineering import (
    MageAdapter,
    MageIdentity,
    MagePipelineEvidence,
    MageRunEvidence,
    MageTriggerResult,
)
from foundation.v3.mage_execution import MageExecutionEngine, MageExecutionProposal
from foundation.v3.mage_worker import (
    _finalize,
    _lease_receipt_json,
    reconcile_stale_mage_dispatch,
    renew_mage_lease,
    run_mage_operation,
)
from services.migrate_database import upgrade
from tests.test_p5_postgres_concurrency import _BrokerStub, _seed_mage_operation
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres

_CONTENT_DIGEST = "c" * 64


class _P51Adapter:
    supports_authoritative_absence = False
    supports_idempotency = False

    def __init__(
        self,
        *,
        trigger_run_id: str = "mage_run_001",
        run_status: str = "completed",
        trigger_exc: Exception | None = None,
        observe_exc: Exception | None = None,
        crash_after_trigger: bool = False,
        trigger_count_file: str | None = None,
    ):
        self.trigger_run_id = trigger_run_id
        self.run_status = run_status
        self.trigger_exc = trigger_exc
        self.observe_exc = observe_exc
        self.crash_after_trigger = crash_after_trigger
        self.trigger_count_file = trigger_count_file
        self.triggers = 0

    def inspect_pipeline(self, connection_id, identity, pipeline_uuid):
        return MagePipelineEvidence(
            uuid=pipeline_uuid,
            name="demo",
            pipeline_type="python",
            content_digest=_CONTENT_DIGEST,
        )

    def inspect_schedule(self, connection_id, identity, schedule_id):
        return "pipe_p5"

    def _record_trigger(self) -> None:
        self.triggers += 1
        if self.trigger_count_file:
            with open(self.trigger_count_file, "a", encoding="utf-8") as fh:
                fh.write("1\n")

    def trigger_pipeline_run(self, connection_id, identity, schedule_id, token, variables=None):
        self._record_trigger()
        if self.trigger_exc is not None:
            raise self.trigger_exc
        if self.crash_after_trigger:
            os._exit(1)
        return MageTriggerResult(pipeline_run_id=self.trigger_run_id, accepted=True)

    def pipeline_runs(self, connection_id, identity, pipeline_uuid):
        if self.observe_exc is not None:
            raise self.observe_exc
        return [
            MageRunEvidence(
                pipeline_run_id=self.trigger_run_id,
                pipeline_uuid=pipeline_uuid,
                status=self.run_status,
            )
        ]


class _LookupP51Adapter(_P51Adapter):
    def __init__(self, *, lookup_mode: str = "none", lookup_run_id: str | None = None, **kwargs):
        super().__init__(**kwargs)
        self.lookup_mode = lookup_mode
        self.lookup_run_id = lookup_run_id
        self.lookup_calls = 0

    def find_run_for_operation(self, connection_id, identity, pipeline_uuid, operation_id):
        self.lookup_calls += 1
        if self.lookup_mode == "raise":
            raise ConnectionError("provider lookup unavailable")
        if self.lookup_mode == "found":
            return self.lookup_run_id
        return None


class _BlockingProviderAdapter(_P51Adapter):
    def __init__(self, *, started, release, wait_timeout: float = 30.0, **kwargs):
        super().__init__(**kwargs)
        self._started = started
        self._release = release
        self._wait_timeout = wait_timeout

    def trigger_pipeline_run(self, connection_id, identity, schedule_id, token, variables=None):
        self._record_trigger()
        self._started.set()
        if not self._release.wait(timeout=self._wait_timeout):
            raise TimeoutError("blocking provider release barrier timed out")
        return MageTriggerResult(pipeline_run_id=self.trigger_run_id, accepted=True)


def _build_adapter(config: dict):
    cfg = dict(config or {})
    lookup_mode = cfg.pop("lookup_mode", "missing")
    lookup_run_id = cfg.pop("lookup_run_id", None)
    trigger_exc = cfg.pop("trigger_exc", None)
    if trigger_exc == "timeout":
        trigger_exc = TimeoutError("provider dispatch timed out")
    observe_exc = cfg.pop("observe_exc", None)
    if observe_exc == "connection":
        observe_exc = ConnectionError("provider observation unavailable")
    if lookup_mode == "missing":
        return _P51Adapter(trigger_exc=trigger_exc, observe_exc=observe_exc, **cfg)
    return _LookupP51Adapter(
        lookup_mode=lookup_mode,
        lookup_run_id=lookup_run_id,
        trigger_exc=trigger_exc,
        observe_exc=observe_exc,
        **cfg,
    )


def _count_lines(path: str) -> int:
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as fh:
        return len(fh.readlines())


def _join_ok(proc, timeout: float = 120.0) -> None:
    proc.join(timeout=timeout)
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=5)
        pytest.fail(f"spawned worker {proc.name} exceeded {timeout}s bound")
    assert proc.exitcode == 0, f"spawned worker {proc.name} exited with {proc.exitcode}"


def _join_all_ok(procs, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    try:
        for proc in procs:
            proc.join(timeout=max(0.1, deadline - time.monotonic()))
        for proc in procs:
            if proc.is_alive():
                pytest.fail(f"spawned worker {proc.name} exceeded {timeout}s bound")
            assert proc.exitcode == 0, f"spawned worker {proc.name} exited with {proc.exitcode}"
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)


def _run_worker(ctx, target, args, timeout: float = 120.0):
    proc = ctx.Process(target=target, args=args)
    proc.start()
    try:
        _join_ok(proc, timeout=timeout)
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
    return proc


def _mp_run_operation_worker(
    pg_url: str,
    op_id: str,
    worker_id: str,
    ts: int | None,
    reconcile: bool,
    lease_seconds: int,
    adapter_config: dict,
    barrier,
    out_q,
) -> None:
    engine, factory = database(pg_url)
    try:
        if barrier is not None:
            barrier.wait(timeout=60)
        adapter = _build_adapter(adapter_config)
        with factory() as db:
            res = run_mage_operation(
                db,
                adapter=adapter,
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                reconcile=reconcile,
                ts=ts,
                lease_seconds=lease_seconds,
            )
        out_q.put((worker_id, res))
    finally:
        engine.dispose()


def _mp_blocking_dispatch_worker(
    pg_url: str,
    op_id: str,
    worker_id: str,
    lease_seconds: int,
    run_id: str,
    run_status: str,
    started,
    release,
    count_file: str,
    out_q,
) -> None:
    engine, factory = database(pg_url)
    try:
        adapter = _BlockingProviderAdapter(
            trigger_run_id=run_id,
            run_status=run_status,
            started=started,
            release=release,
            trigger_count_file=count_file,
        )
        with factory() as db:
            res = run_mage_operation(
                db,
                adapter=adapter,
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                lease_seconds=lease_seconds,
            )
        out_q.put(res)
    finally:
        engine.dispose()


def _mp_renew_worker(
    pg_url: str,
    op_id: str,
    worker_id: str,
    fencing_token: int,
    lease_seconds: int,
    ts: int,
    barrier,
    out_q,
) -> None:
    engine, factory = database(pg_url)
    try:
        if barrier is not None:
            barrier.wait(timeout=60)
        with factory() as db:
            res = renew_mage_lease(
                db,
                operation_id=op_id,
                worker_id=worker_id,
                fencing_token=fencing_token,
                lease_seconds=lease_seconds,
                ts=ts,
            )
        out_q.put((worker_id, res))
    finally:
        engine.dispose()


def _mp_reconcile_stale_worker(pg_url: str, op_id: str, worker_id: str, ts: int, barrier, out_q) -> None:
    engine, factory = database(pg_url)
    try:
        if barrier is not None:
            barrier.wait(timeout=60)
        with factory() as db:
            res = reconcile_stale_mage_dispatch(
                db,
                adapter=_P51Adapter(),
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                ts=ts,
            )
        out_q.put((worker_id, res))
    finally:
        engine.dispose()


def _seed_state(factory, *, op_id: str, prop_id: str, state: str, receipt: dict, ts: int) -> None:
    _seed_mage_operation(factory, op_id=op_id, prop_id=prop_id, ts=ts)
    with factory() as db:
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == op_id)
            .values(state=state, receipt_json=json.dumps(receipt, sort_keys=True), updated_at=ts)
        )
        db.commit()


def _install_update_failure(engine, max_failures: int):
    state = {"remaining": max_failures, "statements": []}

    def listener(conn, cursor, statement, parameters, context, executemany):
        if state["remaining"] <= 0:
            return
        if statement.lstrip().upper().startswith("UPDATE MAGE_OPERATIONS") and "provider_run_id" in str(parameters):
            state["remaining"] -= 1
            state["statements"].append(statement)
            raise RuntimeError("injected provider_run_id persistence failure")

    event.listen(engine, "before_cursor_execute", listener)
    return listener, state


def test_p5_1_a_temporary_empty_lookup_then_found_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())
    op_id = "op_p51a"
    count_file = str(tmp_path / "triggers_a.txt")
    _seed_state(
        factory,
        op_id=op_id,
        prop_id="prop_p51a",
        state="DISPATCHING",
        receipt={
            "lease_owner": "w_dead",
            "lease_expires_at": now - 10,
            "fencing_token": 1,
            "dispatch_intent": {"operation_id": op_id, "fencing_token": 1, "issued_at": now - 20},
            "provider_outcome": "unknown",
        },
        ts=now - 20,
    )

    with factory() as db:
        empty_adapter = _build_adapter(
            {"lookup_mode": "none", "trigger_count_file": count_file},
        )
        fenced = run_mage_operation(
            db, adapter=empty_adapter, broker=_BrokerStub(), operation_id=op_id,
            worker_id="w_rec1", reconcile=True, ts=now, lease_seconds=5,
        )
        assert fenced["status"] == "RECONCILIATION_REQUIRED"
        empty = run_mage_operation(
            db, adapter=empty_adapter, broker=_BrokerStub(), operation_id=op_id,
            worker_id="w_rec1", reconcile=True, ts=now, lease_seconds=5,
        )
        assert empty["status"] == "RECONCILIATION_REQUIRED"
        assert empty["failure_category"] == "MISSING_PROVIDER_RECEIPT"
        assert empty["provider_outcome"] == "unknown"
        assert empty["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
        assert empty["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"
        assert empty_adapter.lookup_calls == 1
        assert empty_adapter.triggers == 0
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        saved = json.loads(row.receipt_json)
        assert row.state == "RECONCILIATION_REQUIRED"
        assert saved["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"
        assert saved["provider_outcome"] == "unknown"
        assert "provider_run_id" not in saved

    with factory() as db:
        found_adapter = _build_adapter(
            {
                "lookup_mode": "found",
                "lookup_run_id": "run_a_found",
                "trigger_run_id": "run_a_found",
                "run_status": "completed",
                "trigger_count_file": count_file,
            },
        )
        adopted = run_mage_operation(
            db, adapter=found_adapter, broker=_BrokerStub(), operation_id=op_id,
            worker_id="w_rec2", reconcile=True, ts=now + 20, lease_seconds=5,
        )
        assert adopted["status"] == "EXECUTED"
        assert adopted["provider_run_id"] == "run_a_found"
        assert found_adapter.lookup_calls == 1
        assert found_adapter.triggers == 0
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        saved = json.loads(row.receipt_json)
        assert row.state == "EXECUTED"
        assert saved["provider_run_id"] == "run_a_found"
        assert saved["lookup_outcome"] == "FOUND"
        assert saved["provider_outcome"] == "confirmed"
        assert saved.get("failure_category") is None
    assert _count_lines(count_file) == 0


def test_p5_1_b_inflight_dispatch_after_lease_expiry_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    now = int(time.time())
    op_id = "op_p51b"
    count_file = str(tmp_path / "triggers_b.txt")
    _seed_mage_operation(factory, op_id=op_id, prop_id="prop_p51b", ts=now)
    ctx = multiprocessing.get_context("spawn")
    started = ctx.Event()
    release = ctx.Event()
    q = ctx.Queue()
    proc = ctx.Process(
        target=_mp_blocking_dispatch_worker,
        args=(pg_url, op_id, "worker_a", 3, "run_inflight_a", "completed", started, release, count_file, q),
    )
    proc.start()
    try:
        assert started.wait(timeout=60), "worker A never reached provider trigger"
        with factory() as db:
            row = db.get(MageOperationRecord, op_id, populate_existing=True)
            assert row.state == "DISPATCHING"
            lease = json.loads(row.receipt_json)
            assert lease["lease_owner"] == "worker_a"
            assert lease["fencing_token"] == 1
            assert lease["dispatch_intent"]["operation_id"] == op_id
            assert lease["dispatch_intent"]["fencing_token"] == 1
            expires_at = lease["lease_expires_at"]
        deadline = time.monotonic() + 15
        while time.time() < expires_at and time.monotonic() < deadline:
            time.sleep(0.02)
        assert time.time() >= expires_at, "lease did not expire within bound"
        with factory() as db:
            adapter_b = _build_adapter(
                {"lookup_mode": "none", "trigger_count_file": count_file},
            )
            fenced = run_mage_operation(
                db, adapter=adapter_b, broker=_BrokerStub(), operation_id=op_id,
                worker_id="worker_b", reconcile=True, ts=expires_at + 1, lease_seconds=5,
            )
            assert fenced["status"] == "RECONCILIATION_REQUIRED"
            lookup = run_mage_operation(
                db, adapter=adapter_b, broker=_BrokerStub(), operation_id=op_id,
                worker_id="worker_b", reconcile=True, ts=expires_at + 1, lease_seconds=5,
            )
            assert lookup["status"] == "RECONCILIATION_REQUIRED"
            assert lookup["failure_category"] == "MISSING_PROVIDER_RECEIPT"
            assert lookup["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"
            assert adapter_b.triggers == 0
        release.set()
        _join_ok(proc)
        late_a = q.get(timeout=30)
    finally:
        release.set()
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
    assert late_a["status"] == "STALE_WORKER_FENCED"
    evidence = late_a["late_evidence"]
    assert evidence["operation_id"] == op_id
    assert evidence["worker_id"] == "worker_a"
    assert evidence["fencing_token"] == 1
    assert evidence["provider_run_id"] == "run_inflight_a"
    assert evidence["outcome"] == "accepted"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert saved["lease_owner"] == "worker_b"
        assert saved["fencing_token"] == 3
        assert saved["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"
        assert "provider_run_id" not in saved


def test_p5_1_c_db_failure_after_provider_acceptance_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())

    # C1: one-shot failure persisting provider_run_id; fallback transition persists uncertainty.
    count_file_1 = str(tmp_path / "triggers_c1.txt")
    _seed_mage_operation(factory, op_id="op_p51c1", prop_id="prop_p51c1", ts=now)
    listener, failure_state = _install_update_failure(engine, 1)
    try:
        with factory() as db:
            adapter = _build_adapter({"trigger_run_id": "run_c1", "trigger_count_file": count_file_1})
            res = run_mage_operation(
                db, adapter=adapter, broker=_BrokerStub(), operation_id="op_p51c1",
                worker_id="w_c1", ts=now, lease_seconds=5,
            )
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert len(failure_state["statements"]) == 1
    assert adapter.triggers == 1
    assert res["status"] == "RECONCILIATION_REQUIRED"
    assert res["failure_category"] == "PROVIDER_ACCEPTANCE_PERSISTENCE_FAILED"
    assert res["provider_outcome"] == "accepted_unverified"
    assert res["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
    assert res["provider_run_id"] == "run_c1"
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p51c1", populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        assert row.state != "FAILED"
        saved = json.loads(row.receipt_json)
        assert saved["failure_category"] == "PROVIDER_ACCEPTANCE_PERSISTENCE_FAILED"
        assert saved["provider_outcome"] == "accepted_unverified"
        assert saved["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
        assert saved["provider_run_id"] == "run_c1"
    with factory() as db:
        recovery_adapter = _build_adapter({"trigger_run_id": "run_c1", "trigger_count_file": count_file_1})
        recovered = run_mage_operation(
            db, adapter=recovery_adapter, broker=_BrokerStub(), operation_id="op_p51c1",
            worker_id="w_c1_rec", reconcile=True, ts=now + 20, lease_seconds=5,
        )
        assert recovered["status"] == "EXECUTED"
        assert recovered["provider_run_id"] == "run_c1"
        assert recovery_adapter.triggers == 0
        row = db.get(MageOperationRecord, "op_p51c1", populate_existing=True)
        assert row.state == "EXECUTED"
        assert json.loads(row.receipt_json)["provider_run_id"] == "run_c1"
    assert _count_lines(count_file_1) == 1

    # C2: persistence and fallback transition both fail -> stays DISPATCHING with dispatch intent,
    # then recovery with lookup adopts the accepted run without retrigger.

    count_file_2 = str(tmp_path / "triggers_c2.txt")
    _seed_mage_operation(factory, op_id="op_p51c2", prop_id="prop_p51c2", ts=now)
    listener, failure_state2 = _install_update_failure(engine, 2)
    try:
        with factory() as db:
            adapter2 = _build_adapter({"trigger_run_id": "run_c2", "trigger_count_file": count_file_2})
            res2 = run_mage_operation(
                db, adapter=adapter2, broker=_BrokerStub(), operation_id="op_p51c2",
                worker_id="w_c2", ts=now, lease_seconds=5,
            )
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert len(failure_state2["statements"]) == 2
    assert adapter2.triggers == 1
    assert res2["status"] == "RECONCILIATION_REQUIRED"
    assert res2["failure_category"] == "PROVIDER_ACCEPTANCE_PERSISTENCE_FAILED"
    assert res2["provider_outcome"] == "accepted_unverified"
    assert res2["provider_run_id"] == "run_c2"
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p51c2", populate_existing=True)
        assert row.state == "DISPATCHING"
        assert row.state != "FAILED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_outcome"] == "unknown"
        assert saved["dispatch_intent"]["operation_id"] == "op_p51c2"
        assert "provider_run_id" not in saved
    with factory() as db:
        recovery_adapter2 = _build_adapter(
            {
                "lookup_mode": "found",
                "lookup_run_id": "run_c2",
                "trigger_run_id": "run_c2",
                "run_status": "completed",
                "trigger_count_file": count_file_2,
            },
        )
        first = run_mage_operation(
            db, adapter=recovery_adapter2, broker=_BrokerStub(), operation_id="op_p51c2",
            worker_id="w_c2_rec", reconcile=True, ts=now + 20, lease_seconds=5,
        )
        assert first["status"] == "RECONCILIATION_REQUIRED"
        second = run_mage_operation(
            db, adapter=recovery_adapter2, broker=_BrokerStub(), operation_id="op_p51c2",
            worker_id="w_c2_rec", reconcile=True, ts=now + 20, lease_seconds=5,
        )
        assert second["status"] == "EXECUTED"
        assert second["provider_run_id"] == "run_c2"
        assert recovery_adapter2.triggers == 0
        assert recovery_adapter2.lookup_calls == 1
        row = db.get(MageOperationRecord, "op_p51c2", populate_existing=True)
        assert row.state == "EXECUTED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_c2"
        assert saved["lookup_outcome"] == "FOUND"
    assert _count_lines(count_file_2) == 1


def test_p5_1_d_receipt_persisted_finalization_missing_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())
    op_id = "op_p51d"
    count_file = str(tmp_path / "triggers_d.txt")
    _seed_state(
        factory,
        op_id=op_id,
        prop_id="prop_p51d",
        state="DISPATCHING",
        receipt={
            "lease_owner": "w_d_dead",
            "lease_expires_at": now - 10,
            "fencing_token": 1,
            "provider_run_id": "run_d_persisted",
            "accepted": True,
            "provider_outcome": "accepted_unverified",
            "dispatch_intent": {"operation_id": op_id, "fencing_token": 1, "issued_at": now - 20},
        },
        ts=now - 20,
    )
    with factory() as db:
        adapter = _build_adapter(
            {
                "trigger_run_id": "run_d_persisted",
                "run_status": "completed",
                "trigger_count_file": count_file,
            },
        )
        res = reconcile_stale_mage_dispatch(
            db, adapter=adapter, broker=_BrokerStub(), operation_id=op_id,
            worker_id="w_d_rec", ts=now, lease_seconds=10,
        )
        assert res["status"] == "EXECUTED"
        assert res["provider_run_id"] == "run_d_persisted"
        assert adapter.triggers == 0
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "EXECUTED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_d_persisted"
        assert saved["fencing_token"] == 2
        assert saved["lease_owner"] == "w_d_rec"
        assert saved["provider_outcome"] == "confirmed"
    assert _count_lines(count_file) == 0


def test_p5_1_e_lookup_categories_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())

    def seed(op_id: str, prop_id: str) -> None:
        _seed_state(
            factory,
            op_id=op_id,
            prop_id=prop_id,
            state="RECONCILIATION_REQUIRED",
            receipt={
                "lease_owner": "w_old",
                "lease_expires_at": now - 10,
                "fencing_token": 1,
                "provider_outcome": "unknown",
                "reconciliation_outcome": "MANUAL_RECONCILIATION_REQUIRED",
            },
            ts=now - 20,
        )

    # UNSUPPORTED: adapter without operation lookup
    seed("op_e_unsupported", "prop_e_unsupported")
    with factory() as db:
        adapter = _build_adapter({})
        res = run_mage_operation(
            db, adapter=adapter, broker=_BrokerStub(), operation_id="op_e_unsupported",
            worker_id="w_e1", reconcile=True, ts=now + 5, lease_seconds=10,
        )
        assert res["status"] == "RECONCILIATION_REQUIRED"
        assert res["failure_category"] == "MISSING_PROVIDER_RECEIPT"
        assert res["provider_outcome"] == "unknown"
        assert res["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
        assert res["lookup_outcome"] == "UNSUPPORTED"
        assert adapter.triggers == 0
        assert not hasattr(adapter, "find_run_for_operation")
        saved = json.loads(db.get(MageOperationRecord, "op_e_unsupported").receipt_json)
        assert saved["failure_category"] == "MISSING_PROVIDER_RECEIPT"
        assert saved["provider_outcome"] == "unknown"
        assert saved["lookup_outcome"] == "UNSUPPORTED"
        assert saved["supports_authoritative_absence"] is False
        assert saved["supports_idempotency"] is False

    # UNAVAILABLE: lookup raises
    seed("op_e_unavailable", "prop_e_unavailable")
    with factory() as db:
        adapter = _build_adapter({"lookup_mode": "raise"})
        res = run_mage_operation(
            db, adapter=adapter, broker=_BrokerStub(), operation_id="op_e_unavailable",
            worker_id="w_e2", reconcile=True, ts=now + 5, lease_seconds=10,
        )
        assert res["status"] == "RECONCILIATION_REQUIRED"
        assert res["failure_category"] == "PROVIDER_LOOKUP_UNAVAILABLE"
        assert res["provider_outcome"] == "unknown"
        assert res["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
        assert res["lookup_outcome"] == "UNAVAILABLE"
        assert adapter.lookup_calls == 1
        assert adapter.triggers == 0
        saved = json.loads(db.get(MageOperationRecord, "op_e_unavailable").receipt_json)
        assert saved["failure_category"] == "PROVIDER_LOOKUP_UNAVAILABLE"
        assert saved["provider_outcome"] == "unknown"
        assert saved["lookup_outcome"] == "UNAVAILABLE"

    # EMPTY_NON_AUTHORITATIVE: lookup returns None
    seed("op_e_empty", "prop_e_empty")
    with factory() as db:
        adapter = _build_adapter({"lookup_mode": "none"})
        res = run_mage_operation(
            db, adapter=adapter, broker=_BrokerStub(), operation_id="op_e_empty",
            worker_id="w_e3", reconcile=True, ts=now + 5, lease_seconds=10,
        )
        assert res["status"] == "RECONCILIATION_REQUIRED"
        assert res["failure_category"] == "MISSING_PROVIDER_RECEIPT"
        assert res["provider_outcome"] == "unknown"
        assert res["reconciliation_outcome"] == "MANUAL_RECONCILIATION_REQUIRED"
        assert res["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"
        assert adapter.lookup_calls == 1
        assert adapter.triggers == 0
        saved = json.loads(db.get(MageOperationRecord, "op_e_empty").receipt_json)
        assert saved["failure_category"] == "MISSING_PROVIDER_RECEIPT"
        assert saved["provider_outcome"] == "unknown"
        assert saved["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"

    # FOUND: matching run adopts and observes to EXECUTED without trigger
    seed("op_e_found", "prop_e_found")
    with factory() as db:
        adapter = _build_adapter(
            {
                "lookup_mode": "found",
                "lookup_run_id": "run_e_found",
                "trigger_run_id": "run_e_found",
                "run_status": "completed",
            },
        )
        res = run_mage_operation(
            db, adapter=adapter, broker=_BrokerStub(), operation_id="op_e_found",
            worker_id="w_e4", reconcile=True, ts=now + 5, lease_seconds=10,
        )
        assert res["status"] == "EXECUTED"
        assert res["provider_run_id"] == "run_e_found"
        assert adapter.lookup_calls == 1
        assert adapter.triggers == 0
        row = db.get(MageOperationRecord, "op_e_found", populate_existing=True)
        assert row.state == "EXECUTED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_e_found"
        assert saved["lookup_outcome"] == "FOUND"
        assert saved["provider_outcome"] == "confirmed"
        assert saved.get("failure_category") is None


def test_p5_1_f_idempotency_limitation_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())

    assert MageAdapter.supports_idempotency is False
    assert MageAdapter.supports_authoritative_absence is False
    assert not hasattr(MageAdapter, "find_run_for_operation")
    trigger_params = list(inspect.signature(MageAdapter.trigger_pipeline_run).parameters)
    assert trigger_params == ["self", "connection_id", "identity", "schedule_id", "token", "variables"]
    assert all("idempot" not in p.lower() and "operation" not in p.lower() for p in trigger_params)
    engine_params = list(inspect.signature(MageExecutionEngine.trigger).parameters)
    assert all("idempot" not in p.lower() and "operation" not in p.lower() for p in engine_params)

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"pipeline_run": {"id": "run_prod_1"}})

    prod_adapter = MageAdapter(
        credentials=lambda connection_id, identity: "synthetic-api-key",
        transport=httpx.MockTransport(handler),
    )
    identity = MageIdentity(api_server="https://mage.invalid", api_key_ref="cred_ref")
    result = prod_adapter.trigger_pipeline_run("conn_f", identity, "100", "tok_f", variables={"w": "daily"})
    assert result.accepted is True
    assert result.pipeline_run_id == "run_prod_1"
    request = captured["request"]
    assert request.method == "POST"
    assert request.url.path == "/api/pipeline_schedules/100/pipeline_runs/tok_f"
    assert set(request.url.params.keys()) == {"api_key"}
    assert json.loads(request.content) == {"pipeline_run": {"variables": {"w": "daily"}}}
    lowered_url = str(request.url).lower()
    assert "idempot" not in lowered_url
    assert "operation_id" not in lowered_url
    lowered_headers = {key.lower(): value for key, value in request.headers.items()}
    assert not any("idempot" in key or "operation" in key for key in lowered_headers)

    # Controlled transport performs no provider-side deduplication: identical POSTs both trigger.
    state_path = tmp_path / "controlled_state.json"
    state_path.write_text(json.dumps(DEFAULT_STATE), encoding="utf-8")
    with httpx.Client(transport=ControlledMageTransport(state_path)) as client:
        for _ in range(2):
            response = client.post("https://mage.invalid/api/pipeline_schedules/100/pipeline_runs/tok_f")
            assert response.status_code == 200
    assert json.loads(state_path.read_text(encoding="utf-8"))["trigger_count"] == 2

    count_file = str(tmp_path / "triggers_f.txt")
    _seed_mage_operation(factory, op_id="op_p51f", prop_id="prop_p51f", ts=now)
    with factory() as db:
        initial_adapter = _build_adapter({"trigger_exc": "timeout", "trigger_count_file": count_file})
        initial = run_mage_operation(
            db, adapter=initial_adapter, broker=_BrokerStub(), operation_id="op_p51f",
            worker_id="w_f_initial", ts=now, lease_seconds=5,
        )
        assert initial["status"] == "RECONCILIATION_REQUIRED"
        assert initial["failure_category"] == "AMBIGUOUS_DISPATCH"
        assert initial_adapter.triggers == 1
        assert _count_lines(count_file) == 1
        cycles = [
            ("w_f_r1", now + 20, {}, "UNSUPPORTED"),
            ("w_f_r2", now + 40, {"lookup_mode": "none"}, "EMPTY_NON_AUTHORITATIVE"),
            ("w_f_r3", now + 60, {"lookup_mode": "none"}, "EMPTY_NON_AUTHORITATIVE"),
        ]
        for worker_id, ts, cfg, expected_lookup in cycles:
            adapter = _build_adapter({**cfg, "trigger_count_file": count_file})
            res = run_mage_operation(
                db, adapter=adapter, broker=_BrokerStub(), operation_id="op_p51f",
                worker_id=worker_id, reconcile=True, ts=ts, lease_seconds=5,
            )
            assert res["status"] == "RECONCILIATION_REQUIRED"
            assert res["lookup_outcome"] == expected_lookup
            assert res["failure_category"] in {"MISSING_PROVIDER_RECEIPT", "PROVIDER_LOOKUP_UNAVAILABLE"}
            assert adapter.triggers == 0
        assert _count_lines(count_file) == 1
        row = db.get(MageOperationRecord, "op_p51f", populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert "provider_run_id" not in saved
        assert saved["lookup_outcome"] == "EMPTY_NON_AUTHORITATIVE"


def test_p5_1_g_stale_receipt_late_response_postgres(pg, caplog):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())
    op_id = "op_p51g"
    stale_receipt = _lease_receipt_json(
        worker_id="worker_a",
        lease_expires_at=now + 10,
        fencing_token=1,
        prior={
            "provider_run_id": "run_b_owned",
            "accepted": True,
            "provider_outcome": "accepted_unverified",
            "dispatch_intent": {"operation_id": op_id, "fencing_token": 1, "issued_at": now - 5},
        },
    )
    _seed_state(
        factory,
        op_id=op_id,
        prop_id="prop_p51g",
        state="DISPATCHING",
        receipt=json.loads(stale_receipt),
        ts=now,
    )
    with factory() as db:
        adapter_b = _build_adapter({"trigger_run_id": "run_b_owned", "run_status": "completed"})
        res_b = reconcile_stale_mage_dispatch(
            db, adapter=adapter_b, broker=_BrokerStub(), operation_id=op_id,
            worker_id="worker_b", ts=now + 40,
        )
        assert res_b["status"] == "EXECUTED"
        assert res_b["provider_run_id"] == "run_b_owned"
        assert adapter_b.triggers == 0
        row_b = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row_b.state == "EXECUTED"
        saved_b = json.loads(row_b.receipt_json)
        assert saved_b["provider_run_id"] == "run_b_owned"
        assert saved_b["lease_owner"] == "worker_b"
        assert saved_b["fencing_token"] == 2
        receipt_after_b = row_b.receipt_json

    with factory() as db:
        op = db.get(MageOperationRecord, op_id, populate_existing=True)
        prop_row = db.get(MageProposalRecord, "prop_p51g", populate_existing=True)
        proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
        with caplog.at_level(logging.WARNING, logger="foundation.v3.mage_worker"):
            late = _finalize(
                db, op, prop_row, proposal, "run_a_late",
                accepted=True,
                observed=SimpleNamespace(pipeline_run_id="run_a_late", status="completed"),
                ts=now + 40,
                broker=_BrokerStub(),
                expected_state="DISPATCHING",
                expected_receipt=stale_receipt,
            )
        assert late["status"] == "STALE_WORKER_FENCED"
        assert late["reason"] == "lease_expired"
        evidence = late["late_evidence"]
        assert evidence["operation_id"] == op_id
        assert evidence["worker_id"] == "worker_a"
        assert evidence["fencing_token"] == 1
        assert evidence["provider_run_id"] == "run_a_late"
        assert evidence["outcome"] == "confirmed"
        assert "mage_worker.late_response" in caplog.text
        assert "run_a_late" in caplog.text
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "EXECUTED"
        assert row.receipt_json == receipt_after_b
        assert json.loads(row.receipt_json)["provider_run_id"] == "run_b_owned"
        assert "run_a_late" not in row.receipt_json


def test_p5_1_h_revocation_during_inflight_dispatch_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    now = int(time.time())
    op_id = "op_p51h"
    count_file = str(tmp_path / "triggers_h.txt")
    _seed_mage_operation(factory, op_id=op_id, prop_id="prop_p51h", ts=now)
    ctx = multiprocessing.get_context("spawn")
    started = ctx.Event()
    release = ctx.Event()
    q = ctx.Queue()
    proc = ctx.Process(
        target=_mp_blocking_dispatch_worker,
        args=(pg_url, op_id, "worker_h", 30, "run_h_inflight", "running", started, release, count_file, q),
    )
    proc.start()
    try:
        assert started.wait(timeout=60), "worker H never reached provider trigger"
        with factory() as db:
            connection = db.get(SelfServiceConnectionRecord, "conn_p5", populate_existing=True)
            connection.status = "REVOKED"
            grant = db.get(ResourceGrantRecord, "grant_p5", populate_existing=True)
            grant.status = "REVOKED"
            db.commit()
        release.set()
        _join_ok(proc)
        res_a = q.get(timeout=30)
    finally:
        release.set()
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
    assert res_a["status"] == "RECONCILIATION_REQUIRED"
    assert res_a["status"] not in {"FAILED", "BLOCKED"}
    assert res_a["provider_run_id"] == "run_h_inflight"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_h_inflight"
        assert saved["provider_outcome"] == "accepted_unverified"
        lease_expires_at = saved["lease_expires_at"]

    q2 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, op_id, "worker_h_recover", lease_expires_at + 5, True, 5,
            {"trigger_count_file": count_file}, None, q2,
        ),
    )
    _, res_b = q2.get(timeout=30)
    assert res_b["status"] == "BLOCKED"
    assert res_b["failure_category"] == "AUTHORIZATION_REVOKED"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "BLOCKED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_h_inflight"
        assert saved["failure_category"] == "AUTHORIZATION_REVOKED"

    # Independent spawned dispatch worker on a QUEUED operation after revocation is blocked.
    _seed_mage_operation(factory, op_id="op_p51h_queued", prop_id="prop_p51h_queued", ts=now)
    q3 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, "op_p51h_queued", "worker_h_queued", now, False, 10,
            {"trigger_count_file": count_file}, None, q3,
        ),
    )
    _, res_queued = q3.get(timeout=30)
    assert res_queued["status"] == "BLOCKED"
    assert res_queued["failure_category"] == "AUTHORIZATION_REVOKED"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p51h_queued", populate_existing=True)
        assert row.state == "BLOCKED"
        saved = json.loads(row.receipt_json)
        assert saved["failure_category"] == "AUTHORIZATION_REVOKED"


def test_p5_1_i_repeated_restarts_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())
    op_id = "op_p51i"
    count_file = str(tmp_path / "triggers_i.txt")
    _seed_state(
        factory,
        op_id=op_id,
        prop_id="prop_p51i",
        state="RECONCILIATION_REQUIRED",
        receipt={
            "lease_owner": "w_seed",
            "lease_expires_at": now - 10,
            "fencing_token": 1,
            "reconcile_attempts": 0,
            "provider_run_id": "run_i_stable",
            "accepted": True,
            "provider_outcome": "accepted_unverified",
        },
        ts=now - 20,
    )
    adapter = _build_adapter(
        {
            "trigger_run_id": "run_i_stable",
            "run_status": "running",
            "trigger_count_file": count_file,
        },
    )
    for cycle in range(1, 5):
        with factory() as db:
            res = run_mage_operation(
                db, adapter=adapter, broker=_BrokerStub(), operation_id=op_id,
                worker_id=f"w_i{cycle}", reconcile=True, ts=now + cycle * 10, lease_seconds=5,
            )
            assert res["status"] == "RECONCILIATION_REQUIRED"
            assert res["state"] == "RECONCILIATION_REQUIRED"
            assert res["provider_run_id"] == "run_i_stable"
            row = db.get(MageOperationRecord, op_id, populate_existing=True)
            assert row.id == op_id
            assert row.state == "RECONCILIATION_REQUIRED"
            saved = json.loads(row.receipt_json)
            assert saved["fencing_token"] == cycle + 1
            assert saved["reconcile_attempts"] == cycle
            assert saved["provider_run_id"] == "run_i_stable"
            assert saved["provider_outcome"] == "accepted_unverified"
            prop_row = db.get(MageProposalRecord, "prop_p51i", populate_existing=True)
            assert prop_row.status == "RECONCILIATION_REQUIRED"
    assert adapter.triggers == 0
    assert _count_lines(count_file) == 0
    with factory() as db:
        rows = list(db.scalars(select(MageOperationRecord).where(MageOperationRecord.workspace_id == "ws_p5")))
        assert [r.id for r in rows] == [op_id]


def test_p5_b_competing_lease_renewal_and_reclaim_spawned_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    now = int(time.time())
    op_id = "op_p5b_mp"
    _seed_state(
        factory,
        op_id=op_id,
        prop_id="prop_p5b_mp",
        state="DISPATCHING",
        receipt={"lease_owner": "w_a", "lease_expires_at": now + 30, "fencing_token": 1},
        ts=now,
    )
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p_renew = ctx.Process(target=_mp_renew_worker, args=(pg_url, op_id, "w_a", 1, 30, now + 20, barrier, q))
    p_rec = ctx.Process(target=_mp_reconcile_stale_worker, args=(pg_url, op_id, "w_b", now + 20, barrier, q))
    p_renew.start()
    p_rec.start()
    _join_all_ok([p_renew, p_rec])
    phase1 = dict([q.get(timeout=30), q.get(timeout=30)])
    assert phase1["w_a"]["status"] == "RENEWED"
    assert phase1["w_b"]["status"] == "NOT_STALE_OR_CLAIMED"
    with factory() as db:
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        saved = json.loads(row.receipt_json)
        assert saved["lease_owner"] == "w_a"
        assert saved["fencing_token"] == 1
        assert saved["lease_expires_at"] == now + 50

    barrier2 = ctx.Barrier(3)
    q2 = ctx.Queue()
    p_renew2 = ctx.Process(target=_mp_renew_worker, args=(pg_url, op_id, "w_a", 1, 30, now + 60, barrier2, q2))
    p_rec_b = ctx.Process(target=_mp_reconcile_stale_worker, args=(pg_url, op_id, "w_b", now + 60, barrier2, q2))
    p_rec_c = ctx.Process(target=_mp_reconcile_stale_worker, args=(pg_url, op_id, "w_c", now + 60, barrier2, q2))
    p_renew2.start()
    p_rec_b.start()
    p_rec_c.start()
    _join_all_ok([p_renew2, p_rec_b, p_rec_c])
    phase2 = {worker_id: res for worker_id, res in [q2.get(timeout=30) for _ in range(3)]}
    assert phase2["w_a"]["status"] == "STALE_WORKER_FENCED"
    reclaim_statuses = sorted([phase2["w_b"]["status"], phase2["w_c"]["status"]])
    assert reclaim_statuses == ["NOT_STALE_OR_CLAIMED", "RECONCILIATION_REQUIRED"]
    with factory() as db:
        row = db.get(MageOperationRecord, op_id, populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert saved["fencing_token"] == 2
        assert saved["lease_owner"] in {"w_b", "w_c"}
        assert saved["lease_expires_at"] == now + 180
        assert saved["reconcile_attempts"] == 1


def test_p5_f_ambiguous_dispatch_and_recovery_spawned_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    now = int(time.time())
    ctx = multiprocessing.get_context("spawn")
    count_file = str(tmp_path / "triggers_f_mp1.txt")
    _seed_mage_operation(factory, op_id="op_p5f_mp1", prop_id="prop_p5f_mp1", ts=now)
    q1 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, "op_p5f_mp1", "w_f_mp1", now, False, 10,
            {"trigger_exc": "timeout", "trigger_run_id": "run_f_mp1", "trigger_count_file": count_file},
            None, q1,
        ),
    )
    _, first = q1.get(timeout=30)
    assert first["status"] == "RECONCILIATION_REQUIRED"
    assert first["failure_category"] == "AMBIGUOUS_DISPATCH"
    assert first["provider_outcome"] == "unknown"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p5f_mp1", populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert saved["failure_category"] == "AMBIGUOUS_DISPATCH"
        assert saved["provider_outcome"] == "unknown"
        assert "provider_run_id" not in saved
    q2 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, "op_p5f_mp1", "w_f_mp1_rec", now + 30, True, 10,
            {
                "lookup_mode": "found",
                "lookup_run_id": "run_f_mp1",
                "trigger_run_id": "run_f_mp1",
                "run_status": "completed",
                "trigger_count_file": count_file,
            },
            None, q2,
        ),
    )
    _, second = q2.get(timeout=30)
    assert second["status"] == "EXECUTED"
    assert second["provider_run_id"] == "run_f_mp1"
    assert _count_lines(count_file) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p5f_mp1", populate_existing=True)
        assert row.state == "EXECUTED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_f_mp1"
        assert saved["lookup_outcome"] == "FOUND"

    count_file2 = str(tmp_path / "triggers_f_mp2.txt")
    _seed_mage_operation(factory, op_id="op_p5f_mp2", prop_id="prop_p5f_mp2", ts=now)
    q3 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, "op_p5f_mp2", "w_f_mp2", now, False, 10,
            {"trigger_exc": "timeout", "trigger_run_id": "run_f_mp2", "trigger_count_file": count_file2},
            None, q3,
        ),
    )
    _, first2 = q3.get(timeout=30)
    assert first2["status"] == "RECONCILIATION_REQUIRED"
    assert first2["failure_category"] == "AMBIGUOUS_DISPATCH"
    assert _count_lines(count_file2) == 1
    q4 = ctx.Queue()
    _run_worker(
        ctx,
        _mp_run_operation_worker,
        (
            pg_url, "op_p5f_mp2", "w_f_mp2_rec", now + 30, True, 10,
            {"trigger_count_file": count_file2}, None, q4,
        ),
    )
    _, second2 = q4.get(timeout=30)
    assert second2["status"] == "RECONCILIATION_REQUIRED"
    assert second2["failure_category"] == "MISSING_PROVIDER_RECEIPT"
    assert second2["lookup_outcome"] == "UNSUPPORTED"
    assert _count_lines(count_file2) == 1
    with factory() as db:
        row = db.get(MageOperationRecord, "op_p5f_mp2", populate_existing=True)
        assert row.state == "RECONCILIATION_REQUIRED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_outcome"] == "unknown"
        assert saved["lookup_outcome"] == "UNSUPPORTED"
        assert "provider_run_id" not in saved
