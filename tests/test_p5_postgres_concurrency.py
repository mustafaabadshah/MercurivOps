"""Deterministic PostgreSQL multi-process P5 concurrency, fencing, and crash-recovery qualification."""
from __future__ import annotations

import json
import multiprocessing
import os
import time
from types import SimpleNamespace

import pytest

from foundation.store import (
    MageOperationRecord,
    MageProposalRecord,
    Member,
    Organization,
    OrganizationMember,
    Project,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
    database,
)
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView
from foundation.v3.mage_engineering import MagePipelineEvidence, MageRunEvidence, MageTriggerResult
from foundation.v3.mage_execution import (
    MAGE_EXECUTE_OP,
    issue_mage_approval,
    prepare_mage_execution_proposal,
)
from foundation.v3.mage_worker import (
    _finalize,
    _lease_receipt_json,
    enqueue_mage_operation,
    reconcile_stale_mage_dispatch,
    renew_mage_lease,
    run_mage_operation,
)
from services.migrate_database import upgrade
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres

_CONTENT_DIGEST = "c" * 64


def _join_bounded(proc, timeout: float = 120.0) -> int:
    proc.join(timeout=timeout)
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=5)
        pytest.fail(f"spawned worker {proc.name} exceeded {timeout}s bound")
    return proc.exitcode


def _join_pair_bounded(p1, p2, timeout: float = 120.0) -> tuple[int, int]:
    deadline = time.monotonic() + timeout
    try:
        for proc in (p1, p2):
            proc.join(timeout=max(0.1, deadline - time.monotonic()))
        codes = []
        for proc in (p1, p2):
            if proc.is_alive():
                pytest.fail(f"spawned worker {proc.name} exceeded {timeout}s bound")
            codes.append(proc.exitcode)
        return codes[0], codes[1]
    finally:
        for proc in (p1, p2):
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)


class _BrokerStub:
    def __init__(self, secret: str = "super-secret-mage-trigger-token"):
        self._secret = secret
        self.revoked: list[str] = []

    def credential_version(self, ref, **_kwargs) -> int:
        return 1

    def resolve_for_execution(self, ref, **_kwargs) -> tuple[dict, str]:
        return {"ref": ref}, self._secret

    def revoke_secret(self, ref, **_kwargs) -> None:
        self.revoked.append(ref)


class _AdapterStub:
    def __init__(
        self,
        *,
        trigger_run_id: str = "mage_run_001",
        run_status: str = "completed",
        trigger_exc: Exception | None = None,
        observe_exc: Exception | None = None,
        lookup_run_id: str | None = None,
        lookup_exc: Exception | None = None,
        enable_lookup: bool = False,
        crash_after_trigger: bool = False,
        trigger_count_file: str | None = None,
    ):
        self.trigger_run_id = trigger_run_id
        self.run_status = run_status
        self.trigger_exc = trigger_exc
        self.observe_exc = observe_exc
        self.lookup_run_id = lookup_run_id
        self.lookup_exc = lookup_exc
        self.enable_lookup = enable_lookup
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

    def trigger_pipeline_run(self, connection_id, identity, schedule_id, token, variables=None):
        self.triggers += 1
        if self.trigger_count_file:
            with open(self.trigger_count_file, "a", encoding="utf-8") as fh:
                fh.write("1\n")
        if self.trigger_exc is not None:
            raise self.trigger_exc
        if self.crash_after_trigger:
            os._exit(1)
        return MageTriggerResult(
            pipeline_run_id=self.trigger_run_id,
            accepted=True,
        )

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

    def find_run_for_operation(self, connection_id, identity, pipeline_uuid, operation_id):
        if not self.enable_lookup:
            return None
        if self.lookup_exc is not None:
            raise self.lookup_exc
        return self.lookup_run_id


def _seed_mage_operation(
    factory,
    *,
    op_id: str,
    ts: int,
    conn_id: str = "conn_p5",
    prop_id: str = "prop_p5",
    ws_id: str = "ws_p5",
    proj_id: str = "proj_p5",
    actor_id: str = "user_p5",
) -> None:
    with factory() as db:
        if db.get(Organization, "org_p5") is None:
            db.add(Organization(id="org_p5", name="P5 Org"))
        if db.get(User, actor_id) is None:
            db.add(User(id=actor_id, identity=f"{actor_id}@example.test", label="P5"))
        if db.get(Workspace, ws_id) is None:
            db.add(Workspace(id=ws_id, organization_id="org_p5", name="P5 WS"))
        if db.get(Member, (ws_id, actor_id)) is None:
            db.add(Member(workspace_id=ws_id, user_id=actor_id, role="owner"))
        if db.get(OrganizationMember, ("org_p5", actor_id)) is None:
            db.add(OrganizationMember(organization_id="org_p5", user_id=actor_id, role="owner"))
        if db.get(Project, proj_id) is None:
            db.add(Project(id=proj_id, workspace_id=ws_id, name="P5 Project", created_at=ts, updated_at=ts))
        db.flush()

        if db.get(SelfServiceConnectionRecord, conn_id) is None:
            conn_view = SelfServiceConnectionView(
                connection_id=conn_id,
                workspace_id=ws_id,
                project_id=proj_id,
                provider_id="mage",
                auth_strategy="api_key",
                ownership_scope="PROJECT",
                owner_id=actor_id,
                display_name="Mage P5",
                external_account_id="https://mage.invalid",
                credential_ref="cred_conn_p5",
                status="CONNECTED",
                revision=1,
            )
            db.add(SelfServiceConnectionRecord(
                id=conn_id,
                workspace_id=ws_id,
                project_id=proj_id,
                provider_id="mage",
                ownership_scope="PROJECT",
                owner_id=actor_id,
                credential_ref="cred_conn_p5",
                status="CONNECTED",
                connection_json=conn_view.model_dump_json(),
                updated_at=ts,
            ))
            db.flush()
            grant_view = ResourceGrantView(
                grant_id="grant_p5",
                workspace_id=ws_id,
                project_id=proj_id,
                connection_id=conn_id,
                provider_id="mage",
                actor_id=actor_id,
                resource_id="pipe_p5",
                permitted_operations=[MAGE_EXECUTE_OP, "mage.pipeline.inspect", "mage.pipeline.runs.list"],
                status="ACTIVE",
            )
            db.add(ResourceGrantRecord(
                id="grant_p5",
                workspace_id=ws_id,
                project_id=proj_id,
                connection_id=conn_id,
                actor_id=actor_id,
                resource_id="pipe_p5",
                status="ACTIVE",
                grant_json=grant_view.model_dump_json(),
                updated_at=ts,
            ))

        proposal = prepare_mage_execution_proposal(
            workspace_id=ws_id,
            project_id=proj_id,
            actor_id=actor_id,
            connection_id=conn_id,
            connection_revision=1,
            pipeline_uuid="pipe_p5",
            schedule_id="100",
            pipeline_content_digest=_CONTENT_DIGEST,
            requirements_revision=1,
            grant_id="grant_p5",
            connection_owner_id=actor_id,
            connection_credential_version=1,
        )
        proposal.proposal_id = prop_id
        proposal.digest = proposal.compute_digest()
        approval = issue_mage_approval(
            proposal,
            approved_by=actor_id,
            approver_role="owner",
            kill_switch_state="normal",
            max_autonomy="L2",
            now=ts,
        )
        db.add(MageProposalRecord(
            id=prop_id,
            workspace_id=ws_id,
            project_id=proj_id,
            connection_id=conn_id,
            pipeline_uuid="pipe_p5",
            schedule_id="100",
            digest=proposal.digest,
            status="APPROVED",
            proposal_json=proposal.model_dump_json(),
            approval_json=approval.model_dump_json(),
            created_by=actor_id,
            created_at=ts,
            updated_at=ts,
        ))
        db.flush()
        enqueue_mage_operation(
            db,
            db.get(MageProposalRecord, prop_id),
            op_id,
            f"cred_{op_id}",
            ts,
            credential_version=1,
        )
        db.commit()


def _mp_claim_worker(pg_url: str, op_id: str, worker_id: str, ts: int, barrier, out_q, count_file: str) -> None:
    engine, factory = database(pg_url)
    try:
        barrier.wait(timeout=60)
        with factory() as db:
            res = run_mage_operation(
                db,
                adapter=_AdapterStub(trigger_run_id=f"run_{worker_id}", trigger_count_file=count_file),
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                ts=ts,
            )
        out_q.put((worker_id, res["status"]))
    finally:
        engine.dispose()


def _mp_crash_after_trigger_worker(pg_url: str, op_id: str, worker_id: str, ts: int, count_file: str) -> None:
    engine, factory = database(pg_url)
    try:
        with factory() as db:
            run_mage_operation(
                db,
                adapter=_AdapterStub(trigger_run_id="run_crashed_e", crash_after_trigger=True, trigger_count_file=count_file),
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                ts=ts,
                lease_seconds=30,
            )
    finally:
        engine.dispose()


def _mp_late_worker_finalize(pg_url: str, op_id: str, stale_receipt: str, ts: int, out_q) -> None:
    engine, factory = database(pg_url)
    try:
        with factory() as db:
            op = db.get(MageOperationRecord, op_id, populate_existing=True)
            prop_row = db.get(MageProposalRecord, op.proposal_id, populate_existing=True)
            from foundation.v3.mage_execution import MageExecutionProposal
            proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
            res = _finalize(
                db, op, prop_row, proposal, "run_late_a",
                accepted=True,
                observed=SimpleNamespace(pipeline_run_id="run_late_a", status="completed"),
                ts=ts,
                broker=_BrokerStub(),
                expected_state="DISPATCHING",
                expected_receipt=stale_receipt,
            )
        out_q.put(res)
    finally:
        engine.dispose()


def _mp_reconcile_race_worker(pg_url: str, op_id: str, worker_id: str, ts: int, barrier, out_q, run_id: str) -> None:
    engine, factory = database(pg_url)
    try:
        barrier.wait(timeout=60)
        with factory() as db:
            res = run_mage_operation(
                db,
                adapter=_AdapterStub(trigger_run_id=run_id),
                broker=_BrokerStub(),
                operation_id=op_id,
                worker_id=worker_id,
                reconcile=True,
                ts=ts,
            )
        out_q.put((worker_id, res["status"]))
    finally:
        engine.dispose()


def test_p5_a_competing_worker_claims_postgres_multiprocess(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    ctx = multiprocessing.get_context("spawn")
    now = int(time.time())

    for i in range(5):
        op_id = f"op_p5a_{i}"
        count_file = str(tmp_path / f"triggers_{i}.txt")
        _seed_mage_operation(factory, op_id=op_id, prop_id=f"prop_p5a_{i}", ts=now)
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        p1 = ctx.Process(target=_mp_claim_worker, args=(pg_url, op_id, "w1", now, barrier, q, count_file))
        p2 = ctx.Process(target=_mp_claim_worker, args=(pg_url, op_id, "w2", now, barrier, q, count_file))
        p1.start()
        p2.start()
        codes = _join_pair_bounded(p1, p2)
        assert codes == (0, 0)
        outcomes = sorted([q.get(timeout=30)[1], q.get(timeout=30)[1]])
        assert outcomes == ["EXECUTED", "NOT_CLAIMED"]
        with open(count_file, encoding="utf-8") as fh:
            assert len(fh.readlines()) == 1
        with factory() as db:
            row = db.get(MageOperationRecord, op_id)
            assert row is not None and row.state == "EXECUTED"
            assert json.loads(row.receipt_json)["fencing_token"] == 1


def test_p5_b_lease_expiration_renewal_and_reclamation_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = 1_700_000_000
    _seed_mage_operation(factory, op_id="op_p5b", prop_id="prop_p5b", ts=now)

    with factory() as db:
        claim_receipt = _lease_receipt_json(worker_id="w_a", lease_expires_at=now + 30, fencing_token=1)
        from sqlalchemy import update
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == "op_p5b", MageOperationRecord.state == "QUEUED")
            .values(state="DISPATCHING", receipt_json=claim_receipt, updated_at=now)
        )
        db.commit()

        # Renew before expiry -> succeeds
        renewed = renew_mage_lease(db, operation_id="op_p5b", worker_id="w_a", fencing_token=1, lease_seconds=30, ts=now + 20)
        assert renewed["status"] == "RENEWED"
        assert int(renewed["lease_expires_at"]) == now + 50
        renewed_receipt = renewed["receipt_json"]

        # Reclaim before expiry -> denied
        not_stale = reconcile_stale_mage_dispatch(
            db, adapter=_AdapterStub(), broker=_BrokerStub(), operation_id="op_p5b", worker_id="w_b", ts=now + 40
        )
        assert not_stale["status"] == "NOT_STALE_OR_CLAIMED"

        # After expiry: old worker cannot renew or finalize
        expired_renew = renew_mage_lease(db, operation_id="op_p5b", worker_id="w_a", fencing_token=1, lease_seconds=30, ts=now + 60)
        assert expired_renew["status"] == "STALE_WORKER_FENCED"

        op = db.get(MageOperationRecord, "op_p5b")
        prop_row = db.get(MageProposalRecord, "prop_p5b")
        from foundation.v3.mage_execution import MageExecutionProposal
        proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
        expired_fin = _finalize(
            db, op, prop_row, proposal, "run_exp",
            accepted=True, observed=SimpleNamespace(pipeline_run_id="run_exp", status="completed"),
            ts=now + 60, broker=_BrokerStub(), expected_state="DISPATCHING", expected_receipt=renewed_receipt,
        )
        assert expired_fin["status"] == "STALE_WORKER_FENCED"

        # Worker B reclaims expired lease -> fencing_token increments to 2
        reclaimed = reconcile_stale_mage_dispatch(
            db, adapter=_AdapterStub(), broker=_BrokerStub(), operation_id="op_p5b", worker_id="w_b", ts=now + 60
        )
        assert reclaimed["status"] == "RECONCILIATION_REQUIRED"
        assert reclaimed["fencing_token"] == "2"


def test_p5_c_monotonic_fencing_and_p5_g_late_finalize_multiprocess(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    now = int(time.time())
    _seed_mage_operation(factory, op_id="op_p5cg", prop_id="prop_p5cg", ts=now)

    # Worker A claims (token 1), then stalls past lease expiry
    stale_receipt = _lease_receipt_json(worker_id="worker_a", lease_expires_at=now + 10, fencing_token=1)
    with factory() as db:
        from sqlalchemy import update
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == "op_p5cg", MageOperationRecord.state == "QUEUED")
            .values(state="DISPATCHING", receipt_json=stale_receipt, updated_at=now)
        )
        db.commit()

    # Worker B reclaims (token 2)
    with factory() as db:
        rec1 = reconcile_stale_mage_dispatch(
            db, adapter=_AdapterStub(), broker=_BrokerStub(),
            operation_id="op_p5cg", worker_id="worker_b", lease_seconds=10, ts=now + 20,
        )
        assert rec1["fencing_token"] == "2"

    # Worker C reclaims expired reconciliation lease (token 3) with persisted provider_run_id and finalizes
    with factory() as db:
        rec2 = reconcile_stale_mage_dispatch(
            db, adapter=_AdapterStub(), broker=_BrokerStub(),
            operation_id="op_p5cg", worker_id="worker_c", lease_seconds=60, ts=now + 40,
        )
        assert rec2["fencing_token"] == "3"
        # Simulate C having observed/finalized EXECUTED
        op = db.get(MageOperationRecord, "op_p5cg")
        prop_row = db.get(MageProposalRecord, "prop_p5cg")
        from foundation.v3.mage_execution import MageExecutionProposal
        proposal = MageExecutionProposal.model_validate_json(prop_row.proposal_json)
        fin_c = _finalize(
            db, op, prop_row, proposal, "run_worker_c",
            accepted=True, observed=SimpleNamespace(pipeline_run_id="run_worker_c", status="completed"),
            ts=now + 45, broker=_BrokerStub(), expected_state="RECONCILIATION_REQUIRED", expected_receipt=rec2["receipt_json"],
        )
        assert fin_c["status"] == "EXECUTED"

    # Spawned process holding Worker A's stale token=1 tries to finalize late -> fenced!
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=_mp_late_worker_finalize, args=(pg_url, "op_p5cg", stale_receipt, now + 50, q))
    p.start()
    assert _join_bounded(p) == 0
    late = q.get(timeout=30)
    assert late["status"] == "STALE_WORKER_FENCED"

    with factory() as db:
        row = db.get(MageOperationRecord, "op_p5cg")
        assert row is not None and row.state == "EXECUTED"
        saved = json.loads(row.receipt_json)
        assert saved["provider_run_id"] == "run_worker_c"
        assert saved["fencing_token"] == 3


def test_p5_d_and_p5_e_provider_acceptance_crash_recovery_postgres(pg, tmp_path):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    ctx = multiprocessing.get_context("spawn")
    now = int(time.time())

    # Case 1: Worker A crashes AFTER provider acceptance, BEFORE local receipt persistence -> adapter supports lookup
    count_file_1 = str(tmp_path / "triggers_e1.txt")
    _seed_mage_operation(factory, op_id="op_p5e1", prop_id="prop_p5e1", ts=now)
    p = ctx.Process(target=_mp_crash_after_trigger_worker, args=(pg_url, "op_p5e1", "w_crash", now, count_file_1))
    p.start()
    assert _join_bounded(p) != 0  # Simulated SIGKILL / os._exit(1)

    with factory() as db:
        row = db.get(MageOperationRecord, "op_p5e1")
        assert row is not None and row.state == "DISPATCHING"
        assert "provider_run_id" not in json.loads(row.receipt_json)

        # Worker B recovers after lease expiry using authoritative lookup -> NO duplicate trigger
        rec = reconcile_stale_mage_dispatch(
            db,
            adapter=_AdapterStub(trigger_run_id="run_crashed_e", enable_lookup=True, lookup_run_id="run_crashed_e"),
            broker=_BrokerStub(),
            operation_id="op_p5e1",
            worker_id="w_recover",
            ts=now + 60,
        )
        assert rec["status"] == "RECONCILIATION_REQUIRED"
        fin = run_mage_operation(
            db,
            adapter=_AdapterStub(trigger_run_id="run_crashed_e", enable_lookup=True, lookup_run_id="run_crashed_e"),
            broker=_BrokerStub(),
            operation_id="op_p5e1",
            worker_id="w_recover",
            reconcile=True,
            ts=now + 61,
        )
        assert fin["status"] == "EXECUTED"
        assert fin["provider_run_id"] == "run_crashed_e"

    with open(count_file_1, encoding="utf-8") as fh:
        assert len(fh.readlines()) == 1  # Never redispatched!

    # Case 2: No provider lookup available -> stays RECONCILIATION_REQUIRED, 0 duplicate dispatches
    _seed_mage_operation(factory, op_id="op_p5e2", prop_id="prop_p5e2", ts=now)
    with factory() as db:
        from sqlalchemy import update
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == "op_p5e2")
            .values(state="DISPATCHING", receipt_json=_lease_receipt_json(worker_id="w_dead", lease_expires_at=now + 10, fencing_token=1))
        )
        db.commit()
        adapter_no_lookup = _AdapterStub(enable_lookup=False)
        res = run_mage_operation(
            db, adapter=adapter_no_lookup, broker=_BrokerStub(),
            operation_id="op_p5e2", worker_id="w_rec2", reconcile=True, ts=now + 30,
        )
        assert res["status"] == "RECONCILIATION_REQUIRED", res
        assert adapter_no_lookup.triggers == 0
        saved = json.loads(db.get(MageOperationRecord, "op_p5e2").receipt_json)
        assert saved["provider_outcome"] == "unknown"


def test_p5_f_ambiguous_dispatch_and_lookup_unavailable_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())

    # 1. Network timeout on trigger -> RECONCILIATION_REQUIRED with AMBIGUOUS_DISPATCH
    _seed_mage_operation(factory, op_id="op_p5f1", prop_id="prop_p5f1", ts=now)
    with factory() as db:
        res = run_mage_operation(
            db,
            adapter=_AdapterStub(trigger_exc=TimeoutError("gateway timed out")),
            broker=_BrokerStub(),
            operation_id="op_p5f1",
            worker_id="w_f1",
            ts=now,
        )
        assert res["status"] == "RECONCILIATION_REQUIRED", res
        assert res["failure_category"] == "AMBIGUOUS_DISPATCH"
        saved = json.loads(db.get(MageOperationRecord, "op_p5f1").receipt_json)
        assert saved["provider_outcome"] == "unknown"
        assert saved["unreconciled"] is True

    # 2. Provider accepted + returned run_id, then observe_run failed -> provider_run_id preserved!
    _seed_mage_operation(factory, op_id="op_p5f2", prop_id="prop_p5f2", ts=now)
    with factory() as db:
        res2 = run_mage_operation(
            db,
            adapter=_AdapterStub(trigger_run_id="run_f2_persisted", observe_exc=ConnectionError("lookup down")),
            broker=_BrokerStub(),
            operation_id="op_p5f2",
            worker_id="w_f2",
            ts=now,
        )
        assert res2["status"] == "RECONCILIATION_REQUIRED"
        assert res2["failure_category"] == "PROVIDER_LOOKUP_UNAVAILABLE"
        saved2 = json.loads(db.get(MageOperationRecord, "op_p5f2").receipt_json)
        assert saved2["provider_run_id"] == "run_f2_persisted"
        assert saved2["provider_outcome"] == "accepted_unverified"


def test_p5_h_authorization_revocation_blocks_dispatch_and_recovery_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    now = int(time.time())
    secret_val = "secret-token-must-never-leak-999"

    # 1. Revoke connection while QUEUED -> BLOCKED, 0 triggers, no secret leaked
    _seed_mage_operation(factory, op_id="op_p5h1", prop_id="prop_p5h1", ts=now)
    with factory() as db:
        conn = db.get(SelfServiceConnectionRecord, "conn_p5")
        conn.status = "REVOKED"
        db.commit()
        adapter = _AdapterStub()
        res = run_mage_operation(db, adapter=adapter, broker=_BrokerStub(secret=secret_val), operation_id="op_p5h1", worker_id="w_h1", ts=now)
        assert res["status"] == "BLOCKED"
        assert adapter.triggers == 0
        assert secret_val not in json.dumps(res)

    # 2. Restore connection, seed RECONCILIATION_REQUIRED with persisted run_id, then revoke grant -> BLOCKED, preserves run_id
    with factory() as db:
        db.get(SelfServiceConnectionRecord, "conn_p5").status = "CONNECTED"
        db.commit()
    _seed_mage_operation(factory, op_id="op_p5h2", prop_id="prop_p5h2", ts=now)
    with factory() as db:
        from sqlalchemy import update
        prior_receipt = json.dumps({
            "lease_owner": "w_old",
            "lease_expires_at": now - 10,
            "fencing_token": 1,
            "provider_run_id": "run_prior_preserved",
            "accepted": True,
        }, sort_keys=True)
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == "op_p5h2")
            .values(state="RECONCILIATION_REQUIRED", receipt_json=prior_receipt)
        )
        db.get(ResourceGrantRecord, "grant_p5").status = "REVOKED"
        db.commit()

        rec = run_mage_operation(
            db, adapter=_AdapterStub(), broker=_BrokerStub(secret=secret_val),
            operation_id="op_p5h2", worker_id="w_h2", reconcile=True, ts=now + 20,
        )
        assert rec["status"] == "BLOCKED"
        saved = json.loads(db.get(MageOperationRecord, "op_p5h2").receipt_json)
        assert saved["provider_run_id"] == "run_prior_preserved"
        assert secret_val not in json.dumps(saved)


def test_p5_i_reconciliation_failure_and_concurrent_restart_postgres(pg):
    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    ctx = multiprocessing.get_context("spawn")
    now = int(time.time())

    _seed_mage_operation(factory, op_id="op_p5i", prop_id="prop_p5i", ts=now)
    with factory() as db:
        from sqlalchemy import update
        prior_receipt = json.dumps({
            "lease_owner": "w_crashed",
            "lease_expires_at": now - 10,
            "fencing_token": 1,
            "provider_run_id": "run_p5i",
            "accepted": True,
        }, sort_keys=True)
        db.execute(
            update(MageOperationRecord)
            .where(MageOperationRecord.id == "op_p5i")
            .values(state="RECONCILIATION_REQUIRED", receipt_json=prior_receipt)
        )
        db.commit()

        # First recovery attempt fails observation -> stays RECONCILIATION_REQUIRED, safe to resume
        fail_obs = run_mage_operation(
            db, adapter=_AdapterStub(trigger_run_id="run_p5i", observe_exc=ConnectionError("transient")),
            broker=_BrokerStub(), operation_id="op_p5i", worker_id="w_rec_fail", reconcile=True, ts=now + 5,
            lease_seconds=10,
        )
        assert fail_obs["status"] == "RECONCILIATION_REQUIRED"

    # After lease expires at now+20, two independent recovery processes race -> exactly one claims & finalizes
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p1 = ctx.Process(target=_mp_reconcile_race_worker, args=(pg_url, "op_p5i", "w_r1", now + 20, barrier, q, "run_p5i"))
    p2 = ctx.Process(target=_mp_reconcile_race_worker, args=(pg_url, "op_p5i", "w_r2", now + 20, barrier, q, "run_p5i"))
    p1.start()
    p2.start()
    codes = _join_pair_bounded(p1, p2)
    assert codes == (0, 0)
    outcomes = sorted([q.get(timeout=30)[1], q.get(timeout=30)[1]])
    assert outcomes == ["EXECUTED", "NOT_CLAIMED"]
