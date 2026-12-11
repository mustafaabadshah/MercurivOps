"""M61.1 Phase D residual: durable separate-process Mage worker execution."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.mage_controlled import DEFAULT_STATE, _write

REPO = Path(__file__).resolve().parents[1]
PASSWORD = "fixture-mage-worker-password"
EMAIL = "mage-worker@example.test"


def test_separate_process_worker_executes_approved_mage_run(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    state = tmp_path / "mage_state.json"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(state))
    _write(state, dict(DEFAULT_STATE))
    db_url = f"sqlite:///{tmp_path / 'worker.sqlite3'}"

    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c:
        assert c.post("/auth/register", json={"email": EMAIL, "password": PASSWORD}).status_code == 201
        ws = c.post("/workspaces", json={"name": "Worker"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=ws, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{ws}/projects/lab/mage/connections"
        created = c.post(base, json={"api_server": "https://mage.example.test", "display_name": "Worker", "api_key": "worker-secret"})
        assert created.status_code == 201, created.text
        conn = created.json()["connection_id"]
        assert c.post(base + "/" + conn + "/verify").status_code == 200
        assert c.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants",
                      json={"pipeline_uuid": "p1"}).status_code == 201
        prop = c.post(f"/workspaces/{ws}/projects/lab/mage/executions", json={
            "connection_id": conn, "pipeline_uuid": "p1", "schedule_id": "7", "variables": {"w": "daily"},
        }).json()
        assert prop["digest"]
        assert c.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/approve").status_code == 200
        enq = c.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/enqueue",
                     json={"operation_id": "opw1", "trigger_token": "tokw"})
        assert enq.status_code == 201 and enq.json()["state"] == "QUEUED", enq.text
        # The API process must NOT have produced a provider effect.
        assert json.loads(state.read_text())["trigger_count"] == 0

    # Independent worker process drains the durable queued operation.
    env = dict(os.environ)
    env["MERCURIVOPS_LOCAL_VAULT_DIR"] = str(vault)
    env["MERCURIVOPS_MAGE_CONTROLLED_STATE"] = str(state)
    proc = subprocess.run(
        [sys.executable, "-m", "services.cloud_worker", "--provider", "mage",
         "--database-url", db_url, "--max-polls", "1", "--interval", "0.1"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert json.loads(state.read_text())["trigger_count"] == 1

    # Recreated application retrieves the durable receipt written by the worker.
    app2 = app_module.create_app(db_url)
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c2.post("/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 200
        ops = c2.get(f"/workspaces/{ws}/projects/lab/mage/executions").json()["operations"]
        op = next(o for o in ops if o["operation_id"] == "opw1")
        assert op["verified"] is True and op["state"] == "EXECUTED"
        assert op["provider_run_id"]
        assert "tokw" not in json.dumps(ops)  # trigger token never persisted


def _setup_app(tmp_path, monkeypatch, tag):
    vault = tmp_path / f"vault_{tag}"
    state = tmp_path / f"state_{tag}.json"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(state))
    _write(state, dict(DEFAULT_STATE))
    db_url = f"sqlite:///{tmp_path / (tag + '.sqlite3')}"
    app = app_module.create_app(db_url)
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    email = f"{tag}@example.test"
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    ws = client.post("/workspaces", json={"name": "W"}).json()["id"]
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=ws, name="Lab", created_at=1, updated_at=1))
    base = f"/workspaces/{ws}/projects/lab/mage/connections"
    conn = client.post(base, json={"api_server": "https://mage.example.test", "display_name": "Worker", "api_key": "s"}).json()["connection_id"]
    assert client.post(base + "/" + conn + "/verify").status_code == 200
    return app, client, ws, conn, state


def _propose_approve_enqueue(client, ws, conn, op_id):
    grant = client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"}).json()
    prop = client.post(f"/workspaces/{ws}/projects/lab/mage/executions", json={"connection_id": conn, "pipeline_uuid": "p1", "schedule_id": "7"}).json()
    assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/approve").status_code == 200
    assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/enqueue", json={"operation_id": op_id, "trigger_token": "t"}).status_code == 201
    return grant, prop


def test_worker_denies_revoked_execution_grant_after_approval(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "revokegrant")
    try:
        grant, _prop = _propose_approve_enqueue(client, ws, conn, "oprg")
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/grants/{grant['grant_id']}/revoke").status_code == 200
        res = app.state.run_mage_pipeline_run("oprg", "w")
        assert res["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_rejects_changed_provider_content(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "changedcontent")
    try:
        _propose_approve_enqueue(client, ws, conn, "opcc")
        st = json.loads(state.read_text())
        st["content_version"] = "v2"
        _write(state, st)
        res = app.state.run_mage_pipeline_run("opcc", "w")
        assert res["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)



def test_worker_denies_revoked_connection_after_approval(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "revokeconn")
    try:
        _propose_approve_enqueue(client, ws, conn, "oprc")
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/revoke").status_code == 200
        assert app.state.run_mage_pipeline_run("oprc", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_denies_expired_approval(tmp_path, monkeypatch):
    from foundation.store import MageProposalRecord
    from foundation.v3.mage_execution import MageApprovalEnvelope

    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "expiredappr")
    try:
        _grant, prop = _propose_approve_enqueue(client, ws, conn, "opex")
        with app.state.database.begin() as db:
            row = db.get(MageProposalRecord, prop["proposal_id"], populate_existing=True)
            env = MageApprovalEnvelope.model_validate_json(row.approval_json)
            env.expires_at = 1
            row.approval_json = env.model_dump_json()
        assert app.state.run_mage_pipeline_run("opex", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_execute_and_enqueue_cannot_double_dispatch(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "shareddispatch")
    try:
        _grant, prop = _propose_approve_enqueue(client, ws, conn, "opsd")
        # Enqueue already claimed APPROVED->EXECUTING; the sync /execute path must refuse.
        ex = client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/execute",
                         json={"operation_id": "opsd2", "trigger_token": "t"})
        assert ex.status_code == 409
        app.state.run_mage_pipeline_run("opsd", "w")
        assert json.loads(state.read_text())["trigger_count"] == 1
    finally:
        client.__exit__(None, None, None)


def test_worker_reconciliation_finalizes_pending_success(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "reconsucc")
    try:
        _propose_approve_enqueue(client, ws, conn, "oprs")
        st = json.loads(state.read_text())
        st["mode"] = "pending"
        _write(state, st)
        res = app.state.run_mage_pipeline_run("oprs", "w")
        assert res["status"] == "RECONCILIATION_REQUIRED" and res["provider_run_id"]
        st = json.loads(state.read_text())
        rid = next(iter(st["runs"]))
        st["runs"][rid]["status"] = "success"
        _write(state, st)
        rec = app.state.run_mage_pipeline_run("oprs", "w", reconcile=True)
        assert rec["status"] == "EXECUTED" and rec["verified"] is True
        assert json.loads(state.read_text())["trigger_count"] == 1  # no blind retrigger
    finally:
        client.__exit__(None, None, None)


def test_worker_reconciliation_finalizes_pending_failure(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "reconfail")
    try:
        _propose_approve_enqueue(client, ws, conn, "oprf")
        st = json.loads(state.read_text())
        st["mode"] = "pending"
        _write(state, st)
        app.state.run_mage_pipeline_run("oprf", "w")
        st = json.loads(state.read_text())
        rid = next(iter(st["runs"]))
        st["runs"][rid]["status"] = "failed"
        _write(state, st)
        rec = app.state.run_mage_pipeline_run("oprf", "w", reconcile=True)
        assert rec["status"] == "FAILED" and rec["verified"] is False
    finally:
        client.__exit__(None, None, None)


def _set_control(app, ws, state):
    from foundation.store import WorkspaceControl

    with app.state.database.begin() as db:
        db.merge(WorkspaceControl(workspace_id=ws, kill_switch_state=state, max_autonomy="L2", updated_by="t", updated_at=1))


def test_worker_denies_emergency_halt(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "halt")
    try:
        _propose_approve_enqueue(client, ws, conn, "oph")
        _set_control(app, ws, "emergency_halt")
        assert app.state.run_mage_pipeline_run("oph", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_denies_changed_schedule_after_approval(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "schedchange")
    try:
        _propose_approve_enqueue(client, ws, conn, "opsch")
        st = json.loads(state.read_text())
        st["schedule_pipeline"] = "p2"
        _write(state, st)
        assert app.state.run_mage_pipeline_run("opsch", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_denies_changed_policy(tmp_path, monkeypatch):
    from foundation.store import MageProposalRecord
    from foundation.v3.mage_execution import MageExecutionProposal

    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "polchange")
    try:
        _grant, prop = _propose_approve_enqueue(client, ws, conn, "oppol")
        with app.state.database.begin() as db:
            row = db.get(MageProposalRecord, prop["proposal_id"], populate_existing=True)
            p = MageExecutionProposal.model_validate_json(row.proposal_json)
            p.policy_revision = "mage.exec.policy.v0"
            row.proposal_json = p.model_dump_json()
        assert app.state.run_mage_pipeline_run("oppol", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_denies_revoked_credential(tmp_path, monkeypatch):
    import os

    from foundation.store import SelfServiceConnectionRecord
    from foundation.v3.connection_broker import SelfServiceConnectionView, UniversalCredentialBroker

    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "revokecred")
    try:
        _propose_approve_enqueue(client, ws, conn, "opcr")
        with app.state.database.begin() as db:
            row = db.get(SelfServiceConnectionRecord, conn)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            ref, owner = view.credential_ref, row.owner_id
        UniversalCredentialBroker(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"]).revoke_secret(ref, workspace_id=ws, owner_id=owner)
        assert app.state.run_mage_pipeline_run("opcr", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_worker_reconciliation_is_idempotent(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "reconidem")
    try:
        _propose_approve_enqueue(client, ws, conn, "opri")
        st = json.loads(state.read_text())
        st["mode"] = "pending"
        _write(state, st)
        app.state.run_mage_pipeline_run("opri", "w")
        st = json.loads(state.read_text())
        rid = next(iter(st["runs"]))
        st["runs"][rid]["status"] = "success"
        _write(state, st)
        first = app.state.run_mage_pipeline_run("opri", "w", reconcile=True)
        second = app.state.run_mage_pipeline_run("opri", "w", reconcile=True)
        assert first["status"] == "EXECUTED" and second["status"] == "EXECUTED"
        assert json.loads(state.read_text())["trigger_count"] == 1
    finally:
        client.__exit__(None, None, None)


def test_worker_lost_response_preserves_uncertainty_without_retrigger(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "lostresp")
    try:
        _propose_approve_enqueue(client, ws, conn, "opl")
        st = json.loads(state.read_text())
        st["mode"] = "ambiguous"
        _write(state, st)
        res = app.state.run_mage_pipeline_run("opl", "w")
        assert res["status"] == "RECONCILIATION_REQUIRED" and not res["provider_run_id"]
        again = app.state.run_mage_pipeline_run("opl", "w", reconcile=True)
        assert again["status"] == "RECONCILIATION_REQUIRED"
        assert json.loads(state.read_text())["trigger_count"] == 1
    finally:
        client.__exit__(None, None, None)


def test_foreign_workspace_cannot_read_executions(tmp_path, monkeypatch):
    app, client, ws, conn, _state = _setup_app(tmp_path, monkeypatch, "foreign")
    try:
        _propose_approve_enqueue(client, ws, conn, "opf")
        outsider = TestClient(app, headers={"Origin": app_module.ORIGIN})
        outsider.__enter__()
        assert outsider.post("/auth/register", json={"email": "outsider-w@example.test", "password": PASSWORD}).status_code == 201
        resp = outsider.get(f"/workspaces/{ws}/projects/lab/mage/executions")
        assert resp.status_code in (403, 404)
        outsider.__exit__(None, None, None)
    finally:
        client.__exit__(None, None, None)


def test_controlled_transport_off_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", raising=False)
    app = app_module.create_app(f"sqlite:///{tmp_path / 'prod.sqlite3'}")
    assert app.state.mage_adapter.transport is None


def test_worker_denies_provider_config_change_after_approval(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "configchange")
    try:
        _propose_approve_enqueue(client, ws, conn, "opcfg")
        st = json.loads(state.read_text())
        st["config_version"] = "c2"
        _write(state, st)
        assert app.state.run_mage_pipeline_run("opcfg", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_generated_artifact_execution_target_is_blocked(tmp_path, monkeypatch):
    _app, client, ws, conn, _state = _setup_app(tmp_path, monkeypatch, "genart")
    try:
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        resp = client.post(f"/workspaces/{ws}/projects/lab/mage/executions", json={
            "connection_id": conn, "pipeline_uuid": "p1", "schedule_id": "7",
            "execution_target": "generated_artifact",
        })
        assert resp.status_code == 409  # generated local artifacts are not deployed provider content
    finally:
        client.__exit__(None, None, None)


def test_worker_denies_stale_artifact_after_requirement_change(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from foundation.store import ArtifactBundleRecord, RequirementsProfileRecord
    from foundation.v3.architecture_engine import generate_architecture_candidates
    from foundation.v3.artifact_compiler import ArtifactCompilationRequest, compile_engineering_artifacts
    from foundation.v3.compatibility_engine import evaluate_and_rank_candidates
    from foundation.v3.incremental_indexer import IncrementalProjectIndexer
    from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
    from foundation.v3.requirements_engine import DataOpsRequirements, build_or_refine_requirements_profile

    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "staleart")
    try:
        docs = [SimpleNamespace(path="README.md", blob=hashlib.sha256(b"x").hexdigest()[:12], text="# p\n")]
        snap = IncrementalProjectIndexer().index(docs, project_id="lab", workspace_id=ws, revision="rev1")
        prof = build_or_refine_requirements_profile(ws, "lab", snap, message="batch ETL CSV",
                                                    dataops=DataOpsRequirements(kind="dataops", execution_mode="batch"))
        with app.state.database.begin() as db:
            db.add(RequirementsProfileRecord(id=f"{prof.profile_id}_r1", workspace_id=ws, project_id="lab", revision=1,
                                             readiness_status=prof.readiness.status, revision_digest=prof.revision_digest,
                                             source_snapshot_id=prof.source_snapshot_id, source_revision=prof.source_revision,
                                             profile_json=prof.model_dump_json(), created_at=1, updated_at=1))
        arch = generate_architecture_candidates(prof, snap)
        pipes = enumerate_pipeline_candidates(arch, prof, snap)
        ev = evaluate_and_rank_candidates(prof, snap, arch, pipes)
        mage_pipe = next(p for p in pipes.eligible_candidates + pipes.conditional_candidates
                         if p.deployment_strategy == "mage_governed_run")
        ev_mage = next(e for e in ev.evaluations if e.pipeline_candidate_id == mage_pipe.candidate_id)
        bundle = compile_engineering_artifacts(prof, snap, arch, pipes, ev, request=ArtifactCompilationRequest(
            workspace_id=ws, project_id="lab", candidate_id=ev_mage.candidate_id))
        with app.state.database.begin() as db:
            db.add(ArtifactBundleRecord(id=bundle.bundle_id, workspace_id=ws, project_id="lab",
                                        requirements_revision=bundle.requirements_revision,
                                        architecture_candidate_id=bundle.architecture_candidate_id,
                                        pipeline_candidate_id=bundle.pipeline_candidate_id,
                                        evaluation_id=bundle.evaluation_id, source_revision=bundle.source_revision,
                                        bundle_fingerprint=bundle.bundle_fingerprint, status=bundle.status,
                                        stale=bundle.stale, bundle_json=bundle.model_dump_json(), created_at=1))
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = client.post(f"/workspaces/{ws}/projects/lab/mage/executions", json={
            "connection_id": conn, "pipeline_uuid": "p1", "schedule_id": "7", "artifact_bundle_id": bundle.bundle_id,
        }).json()
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/approve").status_code == 200
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/executions/{prop['proposal_id']}/enqueue",
                           json={"operation_id": "opstale", "trigger_token": "t"}).status_code == 201
        # Material requirements change -> persisted bundle no longer applicable.
        prof2 = build_or_refine_requirements_profile(ws, "lab", snap, message="switch to streaming",
                                                     dataops=DataOpsRequirements(kind="dataops", execution_mode="streaming"),
                                                     prior_profile=prof)
        with app.state.database.begin() as db:
            db.add(RequirementsProfileRecord(id=f"{prof2.profile_id}_r2", workspace_id=ws, project_id="lab", revision=2,
                                             readiness_status=prof2.readiness.status, revision_digest=prof2.revision_digest,
                                             source_snapshot_id=prof2.source_snapshot_id, source_revision=prof2.source_revision,
                                             profile_json=prof2.model_dump_json(), created_at=2, updated_at=2))
        assert app.state.run_mage_pipeline_run("opstale", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)


def test_volatile_provider_field_does_not_invalidate_approval(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "volatile")
    try:
        _propose_approve_enqueue(client, ws, conn, "opvol")
        st = json.loads(state.read_text())
        st["volatile"] = "t2"  # unrelated volatile field must not alter material content identity
        _write(state, st)
        res = app.state.run_mage_pipeline_run("opvol", "w")
        assert res["status"] == "EXECUTED" and res["verified"] is True
        assert json.loads(state.read_text())["trigger_count"] == 1
    finally:
        client.__exit__(None, None, None)


def test_missing_material_blocks_blocks_dispatch(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "noblocks")
    try:
        _propose_approve_enqueue(client, ws, conn, "opnb")
        st = json.loads(state.read_text())
        st["mode"] = "no_blocks"
        _write(state, st)
        assert app.state.run_mage_pipeline_run("opnb", "w")["status"] == "BLOCKED"
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)
