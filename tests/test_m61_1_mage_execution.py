"""M61.1 Phase D: governed Mage pipeline-run execution (proposal -> approval -> revalidation -> worker -> receipt)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.mage_execution import (
    MageApprovalEnvelope,
    authorize_mage_dispatch,
    issue_mage_approval,
    prepare_mage_execution_proposal,
)

PASSWORD = "fixture-mage-exec-password"
EMAIL = "mage-exec@example.test"
SCHEDULE = "7"


class Harness:
    def __init__(self):
        self.content_version = "v1"
        self.schedule_pipeline = "p1"
        self.mode = "success"
        self.trigger_count = 0
        self.runs: dict[str, dict[str, str]] = {}
        self.next_id = 1000

    def responder(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/api/pipeline_schedules/" in path and request.method == "POST":
            self.trigger_count += 1
            if self.mode == "error":
                return httpx.Response(200, json={"error": {"code": 500, "message": "trigger failed"}})
            if self.mode == "ambiguous":
                return httpx.Response(200, json={"pipeline_run": {}})
            run_id = str(self.next_id)
            self.next_id += 1
            if self.mode == "unrelated":
                self.runs["1000"] = {"pipeline_uuid": "p1", "status": "success"}
                return httpx.Response(200, json={"pipeline_run": {"id": 999}})
            self.runs[run_id] = {"pipeline_uuid": "p1", "status": "success"}
            return httpx.Response(200, json={"pipeline_run": {"id": int(run_id)}})
        if path.startswith("/api/pipeline_schedules/"):
            return httpx.Response(200, json={"pipeline_schedule": {"id": int(SCHEDULE), "pipeline_uuid": self.schedule_pipeline}})
        if path.endswith("/api/pipeline_runs"):
            return httpx.Response(200, json={"pipeline_runs": [
                {"id": int(rid), "status": r["status"]} for rid, r in self.runs.items()
                if r["pipeline_uuid"] == request.url.params.get("pipeline_uuid")
            ]})
        if path.startswith("/api/pipelines/"):
            return httpx.Response(200, json={"pipeline": {"uuid": "p1", "name": self.content_version, "blocks": [{"type": "loader"}]}})
        if path.endswith("/api/pipelines"):
            return httpx.Response(200, json={"pipelines": [{"uuid": "p1", "name": "orders", "blocks": []}]})
        return httpx.Response(200, json={})


def _setup(tmp_path, monkeypatch, harness):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    app = app_module.create_app(f"sqlite:///{tmp_path / 'exec.sqlite3'}")
    app.state.mage_adapter.transport = httpx.MockTransport(harness.responder)
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    assert client.post("/auth/register", json={"email": EMAIL, "password": PASSWORD}).status_code == 201
    ws = client.post("/workspaces", json={"name": "Exec"}).json()["id"]
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=ws, name="Lab", created_at=1, updated_at=1))
    base = f"/workspaces/{ws}/projects/lab/mage/connections"
    conn = client.post(base, json={"api_server": "https://mage.example.test", "display_name": "Exec", "api_key": "exec-secret"}).json()["connection_id"]
    assert client.post(base + "/" + conn + "/verify").status_code == 200
    return client, ws, conn


def _paths(ws, conn):
    root = f"/workspaces/{ws}/projects/lab/mage"
    return {
        "read_grant": f"{root}/connections/{conn}/grants",
        "exec_grant": f"{root}/connections/{conn}/executions",
        "proposals": f"{root}/executions",
        "revoke_conn": f"{root}/connections/{conn}/revoke",
    }


def _grant_exec(client, paths, conn, revoke=False):
    if revoke:
        # find grant id from the exec grant route response is not stored; revoke by listing grants not exposed.
        return
    return client.post(f"/workspaces/{paths['proposals'].split('/')[2]}/projects/lab/mage/connections/{conn}/execution-grants",
                       json={"pipeline_uuid": "p1"})


def _propose(client, paths, conn, variables=None, bundle=None):
    return client.post(paths["proposals"], json={
        "connection_id": conn, "pipeline_uuid": "p1", "schedule_id": SCHEDULE,
        "variables": variables or {}, "artifact_bundle_id": bundle,
    })


def test_read_grant_cannot_authorize_execution(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        # Only a read grant exists.
        assert client.post(paths["read_grant"], json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]}).status_code == 201
        assert _propose(client, paths, conn).status_code == 403
        assert h.trigger_count == 0
    finally:
        client.__exit__(None, None, None)


def test_no_effect_before_approval_and_valid_run(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        assert client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"}).status_code == 201
        prop = _propose(client, paths, conn, variables={"window": "daily"}).json()
        # Executing before approval is denied and produces no provider effect.
        assert client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute",
                           json={"operation_id": "op1", "trigger_token": "tok"}).status_code == 409
        assert h.trigger_count == 0
        assert client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/approve").status_code == 200
        res = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute",
                          json={"operation_id": "op1", "trigger_token": "tok"})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["verified"] is True and body["state"] == "EXECUTED"
        assert body["provider_run_id"]
        assert h.trigger_count == 1
        # Durable receipt visible after reload (list does not need trigger).
        ops = client.get(paths["proposals"]).json()["operations"]
        assert any(o["operation_id"] == "op1" for o in ops)
        assert "tok" not in str(ops)  # trigger token never persisted
    finally:
        client.__exit__(None, None, None)


def test_schedule_mismatch_denied(tmp_path, monkeypatch):
    h = Harness()
    h.schedule_pipeline = "p2"
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        assert _propose(client, paths, conn).status_code == 409
    finally:
        client.__exit__(None, None, None)


def test_changed_provider_content_denied(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = _propose(client, paths, conn).json()
        client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/approve")
        h.content_version = "v2"  # provider content changed after review
        res = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute",
                          json={"operation_id": "op2", "trigger_token": "tok"})
        assert res.status_code == 403
        assert h.trigger_count == 0
    finally:
        client.__exit__(None, None, None)


def test_duplicate_dispatch_is_idempotent(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = _propose(client, paths, conn).json()
        client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/approve")
        first = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute", json={"operation_id": "op3", "trigger_token": "tok"})
        second = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute", json={"operation_id": "op3", "trigger_token": "tok"})
        assert first.status_code == 200 and second.status_code == 200
        assert h.trigger_count == 1  # no duplicate provider trigger
    finally:
        client.__exit__(None, None, None)


def test_ambiguous_response_requires_reconciliation_without_retrigger(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = _propose(client, paths, conn).json()
        client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/approve")
        h.mode = "ambiguous"
        res = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute", json={"operation_id": "op4", "trigger_token": "tok"})
        assert res.status_code == 200
        assert res.json()["state"] == "RECONCILIATION_REQUIRED"
        # A new attempt cannot blindly retrigger (proposal no longer APPROVED).
        again = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute", json={"operation_id": "op5", "trigger_token": "tok"})
        assert again.status_code == 409
        assert h.trigger_count == 1
    finally:
        client.__exit__(None, None, None)


def test_unrelated_run_cannot_satisfy_verification(tmp_path, monkeypatch):
    h = Harness()
    client, ws, conn = _setup(tmp_path, monkeypatch, h)
    try:
        paths = _paths(ws, conn)
        client.post(f"/workspaces/{ws}/projects/lab/mage/connections/{conn}/execution-grants", json={"pipeline_uuid": "p1"})
        prop = _propose(client, paths, conn).json()
        client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/approve")
        h.mode = "unrelated"
        res = client.post(paths["proposals"] + "/" + prop["proposal_id"] + "/execute", json={"operation_id": "op6", "trigger_token": "tok"})
        assert res.status_code == 200
        assert res.json()["verified"] is False and res.json()["state"] != "EXECUTED"
    finally:
        client.__exit__(None, None, None)


def _proposal(requires_artifact=False):
    return prepare_mage_execution_proposal(
        workspace_id="w", project_id="p", actor_id="a", connection_id="c", connection_revision=1,
        pipeline_uuid="p1", schedule_id="7", pipeline_content_digest="d", requirements_revision=1,
        grant_id="g", variables={"x": "1"}, requires_artifact=requires_artifact, artifact_applicable=requires_artifact,
    )


def test_authorize_rejects_expired_halt_and_stale_artifact():
    prop = _proposal()
    env = issue_mage_approval(prop, approved_by="a", approver_role="owner", kill_switch_state="normal", max_autonomy="L2", now=1000, ttl_seconds=60)
    base = dict(current_connection_revision=1, current_content_digest="d", current_schedule_pipeline="p1", grant_allowed=True, artifact_applicable=False)
    # valid at t=1000
    authorize_mage_dispatch(prop, env, now=1000, kill_switch_state="normal", **base)
    with pytest.raises(PermissionError):
        authorize_mage_dispatch(prop, env, now=2000, kill_switch_state="normal", **base)  # expired
    with pytest.raises(PermissionError):
        authorize_mage_dispatch(prop, env, now=1000, kill_switch_state="halt", **base)  # emergency halt
    stale = _proposal(requires_artifact=True)
    env2 = issue_mage_approval(stale, approved_by="a", approver_role="owner", kill_switch_state="normal", max_autonomy="L2", now=1000, ttl_seconds=60)
    with pytest.raises(PermissionError):
        authorize_mage_dispatch(stale, env2, now=1000, kill_switch_state="normal", current_connection_revision=1,
                                current_content_digest="d", current_schedule_pipeline="p1", grant_allowed=True, artifact_applicable=False)


def test_authorize_rejects_changed_content_and_wrong_approval():
    prop = _proposal()
    env = MageApprovalEnvelope(approval_digest="wrong", approved_by="a", approver_role="owner", approved_at=1, expires_at=10**9)
    with pytest.raises(PermissionError):
        authorize_mage_dispatch(prop, env, now=1000, kill_switch_state="normal", current_connection_revision=1,
                                current_content_digest="d", current_schedule_pipeline="p1", grant_allowed=True, artifact_applicable=False)
    good = issue_mage_approval(prop, approved_by="a", approver_role="owner", kill_switch_state="normal", max_autonomy="L2", now=1000)
    with pytest.raises(PermissionError):
        authorize_mage_dispatch(prop, good, now=1000, kill_switch_state="normal", current_connection_revision=1,
                                current_content_digest="changed", current_schedule_pipeline="p1", grant_allowed=True, artifact_applicable=False)

