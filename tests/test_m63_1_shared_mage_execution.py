"""M63.1 cross-member governed Mage execution: owner-granted read+execution, trusted owner approval,
durable enqueue, independent worker credential resolution as the connection owner, verified receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import (
    AuditEvent,
    Member,
    OrganizationMember,
    Project,
    SelfServiceConnectionRecord,
    User,
    Workspace,
)
from foundation.v3.connection_broker import SelfServiceConnectionView, UniversalCredentialBroker
from foundation.v3.mage_controlled import DEFAULT_STATE, _write

REPO = Path(__file__).resolve().parents[1]
PASSWORD = "fixture-shared-mage-password"
CONNECTION_SECRET = "shared-connection-api-key-never-exposed"
TRIGGER_TOKEN = "shared-trigger-token-never-exposed"
SCHEDULE = "7"


def _client(app):
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    return client


def _setup(tmp_path, monkeypatch, tag="shared"):
    vault = tmp_path / f"vault_{tag}"
    state = tmp_path / f"state_{tag}.json"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_MAGE_CONTROLLED_STATE", str(state))
    _write(state, dict(DEFAULT_STATE))
    db_url = f"sqlite:///{tmp_path / (tag + '.sqlite3')}"
    app = app_module.create_app(db_url)
    owner = _client(app)
    member = _client(app)
    stranger = _client(app)
    outsider = _client(app)
    owner_email = f"{tag}-owner@example.test"
    member_email = f"{tag}-member@example.test"
    stranger_email = f"{tag}-stranger@example.test"
    outsider_email = f"{tag}-outsider@example.test"
    for client, email in ((owner, owner_email), (member, member_email),
                          (stranger, stranger_email), (outsider, outsider_email)):
        assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
    workspace = owner.post("/workspaces", json={"name": "Shared Mage"}).json()["id"]
    assert owner.put(f"/api/v1/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    outsider_workspace = outsider.post("/workspaces", json={"name": "Outsider"}).json()["id"]
    assert outsider.put(f"/api/v1/workspaces/{outsider_workspace}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        owner_id = db.scalar(select(User.id).where(User.identity == f"email:{owner_email}"))
        member_id = db.scalar(select(User.id).where(User.identity == f"email:{member_email}"))
        stranger_id = db.scalar(select(User.id).where(User.identity == f"email:{stranger_email}"))
        organization_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == workspace))
        for user_id in (member_id, stranger_id):
            db.add(Member(workspace_id=workspace, user_id=user_id, role="member"))
            db.add(OrganizationMember(organization_id=organization_id, user_id=user_id, role="member"))
        db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        db.add(Project(id="other", workspace_id=workspace, name="Other", created_at=1, updated_at=1))
    connections = f"/workspaces/{workspace}/projects/lab/mage/connections"
    created = owner.post(connections, json={
        "api_server": "https://mage.example.test", "display_name": "Shared", "api_key": CONNECTION_SECRET,
    })
    assert created.status_code == 201, created.text
    connection = created.json()["connection_id"]
    assert owner.post(f"{connections}/{connection}/verify").status_code == 200
    return {
        "app": app, "vault": vault, "state": state, "db_url": db_url,
        "owner": owner, "member": member, "stranger": stranger, "outsider": outsider,
        "workspace": workspace, "outsider_workspace": outsider_workspace,
        "owner_id": owner_id, "member_id": member_id, "stranger_id": stranger_id,
        "connection": connection, "connections": connections,
        "executions": f"/workspaces/{workspace}/projects/lab/mage/executions",
    }


def _teardown(ctx):
    for key in ("outsider", "stranger", "member", "owner"):
        ctx[key].__exit__(None, None, None)


def _grant_owner_read(ctx, resource="p1", operations=("mage.pipeline.inspect",)):
    resp = ctx["owner"].post(
        f"{ctx['connections']}/{ctx['connection']}/grants",
        json={"resource_id": resource, "permitted_operations": list(operations)},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _share_read(ctx, resource="p1", operations=("mage.pipeline.inspect",), expires_at=None):
    body = {
        "grantee_user_id": ctx["member_id"], "resource_id": resource,
        "permitted_operations": list(operations),
    }
    if expires_at is not None:
        body["expires_at"] = expires_at
    resp = ctx["owner"].post(
        f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/share", json=body,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _grant_exec(ctx, grantee=None, client=None):
    body = {"pipeline_uuid": "p1"}
    if grantee is not None:
        body["grantee_user_id"] = grantee
    resp = (client or ctx["owner"]).post(
        f"{ctx['connections']}/{ctx['connection']}/execution-grants", json=body,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _propose(ctx, client=None):
    return (client or ctx["member"]).post(ctx["executions"], json={
        "connection_id": ctx["connection"], "pipeline_uuid": "p1", "schedule_id": SCHEDULE,
    })


def _approve(ctx, proposal_id, client=None):
    return (client or ctx["owner"]).post(f"{ctx['executions']}/{proposal_id}/approve")


def _enqueue(ctx, proposal_id, operation_id, client=None, token=TRIGGER_TOKEN):
    return (client or ctx["owner"]).post(f"{ctx['executions']}/{proposal_id}/enqueue", json={
        "operation_id": operation_id, "trigger_token": token,
    })


def _run_worker_process(ctx):
    env = dict(os.environ)
    env["MERCURIVOPS_LOCAL_VAULT_DIR"] = str(ctx["vault"])
    env["MERCURIVOPS_MAGE_CONTROLLED_STATE"] = str(ctx["state"])
    return subprocess.run(
        [sys.executable, "-m", "services.cloud_worker", "--provider", "mage",
         "--database-url", ctx["db_url"], "--max-polls", "1", "--interval", "0.1"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=180,
    )


def _worker_state(ctx):
    return json.loads(ctx["state"].read_text(encoding="utf-8"))


def _worker_inproc(ctx, operation_id):
    return ctx["app"].state.run_mage_pipeline_run(operation_id, "test-worker")


def _propose_and_enqueue(ctx, operation_id):
    prop = _propose(ctx)
    assert prop.status_code == 201, prop.text
    body = prop.json()
    assert _approve(ctx, body["proposal_id"]).status_code == 200
    assert _enqueue(ctx, body["proposal_id"], operation_id).status_code == 201
    return body


def test_cross_member_governed_execution_end_to_end(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "e2e")
    try:
        _grant_owner_read(ctx)
        share = _share_read(ctx)
        assert share["actor_id"] == ctx["member_id"]
        assert share["granted_by"] == ctx["owner_id"]
        execution_grant = _grant_exec(ctx, ctx["member_id"])
        assert execution_grant["actor_id"] == ctx["member_id"]
        assert execution_grant["granted_by"] == ctx["owner_id"]

        proposed = _propose(ctx)
        assert proposed.status_code == 201, proposed.text
        proposal = proposed.json()
        assert proposal["actor_id"] == ctx["member_id"]
        assert proposal["connection_owner_id"] == ctx["owner_id"]
        assert proposal["grant_id"] == execution_grant["grant_id"]

        # Member never gains approval/enqueue or management authority.
        assert _approve(ctx, proposal["proposal_id"], ctx["member"]).status_code == 403
        assert _approve(ctx, proposal["proposal_id"], ctx["stranger"]).status_code == 403
        assert _enqueue(ctx, proposal["proposal_id"], "op_denied", ctx["member"]).status_code == 403
        assert ctx["member"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/rotate",
            json={"new_secret": "member-rotation-attempt"},
        ).status_code == 403
        assert ctx["member"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/revoke",
        ).status_code == 403
        assert ctx["member"].post(
            f"{ctx['connections']}/{ctx['connection']}/revoke",
        ).status_code in {403, 404}

        envelope = _approve(ctx, proposal["proposal_id"])
        assert envelope.status_code == 200, envelope.text
        assert envelope.json()["approved_by"] == ctx["owner_id"]
        assert envelope.json()["approval_digest"] == proposal["digest"]
        enqueued = _enqueue(ctx, proposal["proposal_id"], "op_shared")
        assert enqueued.status_code == 201 and enqueued.json()["state"] == "QUEUED", enqueued.text

        # The API process must not have produced a provider effect.
        assert _worker_state(ctx)["trigger_count"] == 0
        proc = _run_worker_process(ctx)
        assert proc.returncode == 0, proc.stderr[-2000:]
        state = _worker_state(ctx)
        assert state["trigger_count"] == 1
        assert len(state["runs"]) == 1

        # Replay must not retrigger.
        assert _worker_inproc(ctx, "op_shared")["status"] == "NOT_CLAIMED"
        assert _worker_state(ctx)["trigger_count"] == 1

        member_ops = ctx["member"].get(ctx["executions"])
        assert member_ops.status_code == 200, member_ops.text
        receipt = next(o for o in member_ops.json()["operations"] if o["operation_id"] == "op_shared")
        assert receipt["verified"] is True and receipt["state"] == "EXECUTED"
        assert receipt["provider_run_id"]

        listed = ctx["member"].get(f"/workspaces/{ctx['workspace']}/connections/v31")
        assert listed.status_code == 200
        visible = {item["connection_id"]: item for item in listed.json()["connections"]}
        assert ctx["connection"] in visible
        assert "credential_ref" not in visible[ctx["connection"]]
        member_text = listed.text + member_ops.text + ctx["member"].get(ctx["executions"].rsplit("/", 1)[0] + "/proposals").text
        assert CONNECTION_SECRET not in member_text
        assert TRIGGER_TOKEN not in member_text
        assert "credential_ref" not in member_ops.text

        with ctx["app"].state.database() as db:
            events = list(db.scalars(select(AuditEvent).where(
                AuditEvent.workspace_id == ctx["workspace"],
            ).order_by(AuditEvent.id)))
        propose_events = [e for e in events if e.action == "mage.execution.propose"]
        approve_events = [e for e in events if e.action == "mage.execution.approve"]
        assert propose_events and propose_events[-1].actor_id == ctx["member_id"]
        assert approve_events and approve_events[-1].actor_id == ctx["owner_id"]
        assert any(e.action == "mage.execution.grant" and e.actor_id == ctx["owner_id"] for e in events)
    finally:
        _teardown(ctx)


def test_member_without_execution_grant_denied(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "noexec")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx)
        denied = _propose(ctx)
        assert denied.status_code == 403, denied.text
        assert _worker_state(ctx)["trigger_count"] == 0
    finally:
        _teardown(ctx)


def test_member_without_active_read_grant_denied(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "noread")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx, expires_at=int(time.time()) - 10)
        _grant_exec(ctx, ctx["member_id"])
        denied = _propose(ctx)
        assert denied.status_code == 403, denied.text
        assert _worker_state(ctx)["trigger_count"] == 0
    finally:
        _teardown(ctx)


def test_revoked_execution_grant_blocks_prepare_and_dispatch(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "revokeexec")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx)
        grant = _grant_exec(ctx, ctx["member_id"])
        _propose_and_enqueue(ctx, "op_revoked_exec")
        assert ctx["owner"].post(
            f"{ctx['connections']}/{ctx['connection']}/grants/{grant['grant_id']}/revoke",
        ).status_code == 200
        assert _propose(ctx).status_code == 403
        assert _worker_inproc(ctx, "op_revoked_exec")["status"] == "BLOCKED"
        assert _worker_state(ctx)["trigger_count"] == 0
    finally:
        _teardown(ctx)


def test_revoked_read_grant_blocks_prepare_and_dispatch(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "revokeread")
    try:
        _grant_owner_read(ctx)
        share = _share_read(ctx)
        _grant_exec(ctx, ctx["member_id"])
        _propose_and_enqueue(ctx, "op_revoked_read")
        assert ctx["owner"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/shares/"
            f"{share['grant_id']}/revoke",
        ).status_code == 200
        assert _propose(ctx).status_code == 403
        assert _worker_inproc(ctx, "op_revoked_read")["status"] == "BLOCKED"
        assert _worker_state(ctx)["trigger_count"] == 0
    finally:
        _teardown(ctx)


def test_credential_rotation_between_proposal_and_dispatch_blocks(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "rotate")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx)
        _grant_exec(ctx, ctx["member_id"])
        _propose_and_enqueue(ctx, "op_rotated")
        with ctx["app"].state.database() as db:
            row = db.get(SelfServiceConnectionRecord, ctx["connection"])
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            credential_ref = view.credential_ref
            owner_id = row.owner_id
            revision = row.revision
        assert credential_ref
        UniversalCredentialBroker(str(ctx["vault"])).rotate_secret(
            credential_ref, workspace_id=ctx["workspace"], owner_id=owner_id,
            connection_id=ctx["connection"], new_plaintext_secret="rotated-connection-secret",
        )
        with ctx["app"].state.database() as db:
            assert db.get(SelfServiceConnectionRecord, ctx["connection"]).revision == revision
        result = _worker_inproc(ctx, "op_rotated")
        assert result["status"] == "BLOCKED", result
        assert _worker_state(ctx)["trigger_count"] == 0
    finally:
        _teardown(ctx)


def test_cross_workspace_cannot_prepare_approve_or_enqueue(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "crossws")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx)
        _grant_exec(ctx, ctx["member_id"])
        proposed = _propose(ctx)
        assert proposed.status_code == 201, proposed.text
        proposal_id = proposed.json()["proposal_id"]
        assert _propose(ctx, ctx["outsider"]).status_code == 404
        assert _approve(ctx, proposal_id, ctx["outsider"]).status_code == 404
        assert _enqueue(ctx, proposal_id, "op_foreign", ctx["outsider"]).status_code == 404
        assert ctx["outsider"].get(ctx["executions"]).status_code == 404
    finally:
        _teardown(ctx)


def test_member_agent_can_prepare_without_secrets(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "agent")
    try:
        _grant_owner_read(ctx)
        _share_read(ctx)
        _grant_exec(ctx, ctx["member_id"])
        scripted = ScriptedToolChatModel(script=[AIMessage(content="", tool_calls=[{
            "id": "prepare", "name": "prepare_mage_pipeline_run",
            "args": {"pipeline_uuid": "p1", "schedule_id": SCHEDULE, "variables_json": "{}",
                     "connection_id": ctx["connection"]},
        }])])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
        run = ctx["member"].post(f"/workspaces/{ctx['workspace']}/agent/run", json={
            "question": "Prepare the reviewed pipeline", "project_id": "lab",
        })
        assert run.status_code == 200, run.text
        answer = run.json()["answer"]
        assert "prepared" in answer
        assert CONNECTION_SECRET not in answer and TRIGGER_TOKEN not in answer
        assert _worker_state(ctx)["trigger_count"] == 0
        proposals = ctx["member"].get(f"/workspaces/{ctx['workspace']}/projects/lab/mage/proposals").json()["proposals"]
        assert proposals
        assert proposals[0]["status"] == "PROPOSED"
    finally:
        _teardown(ctx)


def test_owner_journey_is_preserved(tmp_path, monkeypatch):
    ctx = _setup(tmp_path, monkeypatch, "ownerflow")
    try:
        _grant_exec(ctx, None)
        proposed = _propose(ctx, ctx["owner"])
        assert proposed.status_code == 201, proposed.text
        proposal = proposed.json()
        assert proposal["actor_id"] == ctx["owner_id"]
        assert _approve(ctx, proposal["proposal_id"]).status_code == 200
        assert _enqueue(ctx, proposal["proposal_id"], "op_owner").status_code == 201
        assert _worker_inproc(ctx, "op_owner")["status"] == "EXECUTED"
        assert _worker_state(ctx)["trigger_count"] == 1
    finally:
        _teardown(ctx)
