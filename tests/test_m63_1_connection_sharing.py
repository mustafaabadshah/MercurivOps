"""M63.1 owner-authorized read sharing of an existing connected account."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from test_m31_deep_agents import ScriptedToolChatModel
from test_m57_aws import ACCOUNT, SUBNET, VPC, fixture_aws_adapter

from foundation import app as app_module
from foundation.store import (
    Member,
    OrganizationMember,
    Project,
    ResourceGrantRecord,
    User,
    Workspace,
)
from foundation.v3 import SelfServiceConnectionView, compute_effective_authority
from foundation.v3.aws_engineering import INSPECT_SUBNET, INSPECT_VPC
from foundation.v3.connection_broker import ResourceGrantView

PASSWORD = "fixture-connection-sharing-password"
VPC_ARN = f"arn:aws:ec2:us-east-1:{ACCOUNT}:vpc/{VPC}"
SUBNET_ARN = f"arn:aws:ec2:us-east-1:{ACCOUNT}:subnet/{SUBNET}"


def _client(app):
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    return client


def _setup(tmp_path):
    adapter, calls = fixture_aws_adapter()
    app = app_module.create_app(f"sqlite:///{tmp_path / 'sharing.sqlite3'}", aws_read_adapter=adapter)
    owner = _client(app)
    member = _client(app)
    outsider = _client(app)
    assert owner.post("/auth/register", json={"email": "share-owner@example.test", "password": PASSWORD}).status_code == 201
    assert member.post("/auth/register", json={"email": "share-member@example.test", "password": PASSWORD}).status_code == 201
    assert outsider.post("/auth/register", json={"email": "share-outsider@example.test", "password": PASSWORD}).status_code == 201
    workspace = owner.post("/workspaces", json={"name": "Sharing"}).json()["id"]
    assert owner.put(f"/api/v1/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    outsider_workspace = outsider.post("/workspaces", json={"name": "Outsider"}).json()["id"]
    assert outsider.put(f"/api/v1/workspaces/{outsider_workspace}/model", json={"provider": "local"}).status_code == 200
    with app.state.database.begin() as db:
        owner_id = db.scalar(select(User.id).where(User.identity == "email:share-owner@example.test"))
        member_id = db.scalar(select(User.id).where(User.identity == "email:share-member@example.test"))
        organization_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == workspace))
        db.add(Member(workspace_id=workspace, user_id=member_id, role="member"))
        db.add(OrganizationMember(organization_id=organization_id, user_id=member_id, role="member"))
        db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        db.add(Project(id="other", workspace_id=workspace, name="Other", created_at=1, updated_at=1))
    base = f"/workspaces/{workspace}/projects/lab/aws/connections"
    setup = {
        "display_name": "Scoped role",
        "account_id": ACCOUNT,
        "role_arn": f"arn:aws:iam::{ACCOUNT}:role/ReadOnly",
        "region": "us-east-1",
    }
    created = owner.post(base, json=setup)
    assert created.status_code == 201, created.text
    connection = created.json()["connection_id"]
    assert owner.post(f"{base}/{connection}/verify").status_code == 200
    assert owner.post(f"{base}/{connection}/vpc-grants", json={"vpc_id": VPC}).status_code == 200
    return {
        "app": app, "owner": owner, "member": member, "outsider": outsider,
        "workspace": workspace, "outsider_workspace": outsider_workspace,
        "owner_id": owner_id, "member_id": member_id, "connection": connection,
        "calls": calls, "base": base,
    }


def _share(ctx, client=None, **overrides):
    body = {
        "grantee_user_id": ctx["member_id"],
        "resource_id": VPC_ARN,
        "permitted_operations": [INSPECT_VPC],
    }
    body.update(overrides)
    return (client or ctx["owner"]).post(
        f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/share", json=body,
    )


def _script(capability, connection, arguments):
    return ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "aws-discover", "name": "discover_connector_reads",
                                           "args": {"connector_id": "aws"}}]),
        AIMessage(content="", tool_calls=[{"id": "aws-invoke", "name": "invoke_connector_read", "args": {
            "capability_id": capability, "arguments": arguments, "instance_id": connection, "schema_version": 1,
        }}]),
    ])


def _run(client, workspace, monkeypatch, scripted, **extra):
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
    return client.post(f"/workspaces/{workspace}/agent/run", json={"question": "Inspect the authorized VPC", **extra})


def _teardown(ctx):
    for key in ("outsider", "member", "owner"):
        ctx[key].__exit__(None, None, None)


def test_owner_grant_actor_is_enforced(tmp_path):
    connection = SelfServiceConnectionView(
        connection_id="c1", provider_id="aws", display_name="AWS", owner_id="owner",
        workspace_id="ws", auth_strategy="aws_sts_external_id", ownership_scope="PROJECT",
        status="CONNECTED",
    )
    grant = ResourceGrantView(
        grant_id="g1", connection_id="c1", workspace_id="ws", project_id="p", actor_id="alice",
        provider_id="aws", resource_id="r", permitted_operations=["aws.ec2.vpc.inspect"],
    )
    denied, reason = compute_effective_authority(
        actor_id="bob", actor_role="member", workspace_id="ws", connection=connection, grant=grant,
        operation_id="aws.ec2.vpc.inspect",
    )
    assert denied is False and "different actor" in reason
    allowed, _ = compute_effective_authority(
        actor_id="alice", actor_role="member", workspace_id="ws", connection=connection, grant=grant,
        operation_id="aws.ec2.vpc.inspect",
    )
    assert allowed is True


def test_owner_shares_read_grant_and_member_uses_chat_without_secrets(tmp_path, monkeypatch):
    ctx = _setup(tmp_path)
    try:
        shared = _share(ctx)
        assert shared.status_code == 200, shared.text
        assert shared.json()["actor_id"] == ctx["member_id"]
        assert shared.json()["granted_by"] == ctx["owner_id"]
        assert shared.json()["subject_scope"] == "USER"

        listing = ctx["member"].get(f"/workspaces/{ctx['workspace']}/connections/v31")
        assert listing.status_code == 200, listing.text
        visible = {item["connection_id"]: item for item in listing.json()["connections"]}
        assert ctx["connection"] in visible
        assert "credential_ref" not in visible[ctx["connection"]]
        assert visible[ctx["connection"]]["owner_id"] == ctx["owner_id"]
        assert "fixture-secret" not in listing.text and "fixture-token" not in listing.text

        run = _run(ctx["member"], ctx["workspace"], monkeypatch, _script(INSPECT_VPC, ctx["connection"], {"vpc_id": VPC}),
                   project_id="lab", aws_connection_id=ctx["connection"])
        assert run.status_code == 200, run.text
        body = run.json()
        assert any(item["tool_name"] == INSPECT_VPC and item["allowed"] for item in body["tool_calls"]), body
        assert VPC in body["answer"]

        with ctx["app"].state.database() as db:
            row = db.get(app_module.SelfServiceConnectionRecord, ctx["connection"])
            grant_row = db.scalar(select(ResourceGrantRecord).where(
                ResourceGrantRecord.connection_id == ctx["connection"], ResourceGrantRecord.actor_id == ctx["member_id"],
            ))
            assert row.owner_id == ctx["owner_id"]
            assert grant_row.actor_id == ctx["member_id"]

        assert _share(ctx, client=ctx["member"]).status_code == 403
        assert ctx["member"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/rotate",
            json={"new_secret": "synthetic-replacement"},
        ).status_code == 403
        assert ctx["member"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/revoke",
        ).status_code == 403
        assert ctx["member"].get(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/shares",
        ).status_code == 403
    finally:
        _teardown(ctx)


def test_member_without_grant_is_denied(tmp_path):
    ctx = _setup(tmp_path)
    try:
        denied = ctx["member"].post(
            f"{ctx['base']}/{ctx['connection']}/vpc-inspection", json={"vpc_id": VPC},
        )
        assert denied.status_code in {403, 404}, denied.text
        run = ctx["member"].post(f"/workspaces/{ctx['workspace']}/agent/run", json={
            "question": "Inspect", "project_id": "lab", "aws_connection_id": ctx["connection"],
        })
        assert run.status_code in {403, 404}, run.text
    finally:
        _teardown(ctx)


def test_shared_grant_is_scoped_to_project_and_resource(tmp_path):
    ctx = _setup(tmp_path)
    try:
        assert _share(ctx).status_code == 200
        other_project = ctx["member"].post(
            f"/workspaces/{ctx['workspace']}/projects/other/aws/connections/{ctx['connection']}/vpc-inspection",
            json={"vpc_id": VPC},
        )
        assert other_project.status_code in {403, 404}, other_project.text
        assert ctx["member"].post(f"/workspaces/{ctx['workspace']}/agent/run", json={
            "question": "Inspect", "project_id": "other", "aws_connection_id": ctx["connection"],
        }).status_code in {403, 404}

        wrong_resource = ctx["member"].post(
            f"{ctx['base']}/{ctx['connection']}/resources/subnet/inspect", json={"resource_id": SUBNET},
        )
        assert wrong_resource.status_code == 403, wrong_resource.text
    finally:
        _teardown(ctx)


def test_revoking_one_share_keeps_connection_and_other_grants(tmp_path):
    ctx = _setup(tmp_path)
    try:
        assert ctx["owner"].post(f"{ctx['base']}/{ctx['connection']}/resources/subnet/grant",
                                 json={"resource_id": SUBNET}).status_code == 200
        vpc_share = _share(ctx)
        assert vpc_share.status_code == 200
        subnet_share = _share(ctx, resource_id=SUBNET_ARN, permitted_operations=[INSPECT_SUBNET])
        assert subnet_share.status_code == 200
        revoke = ctx["owner"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/shares/"
            f"{vpc_share.json()['grant_id']}/revoke",
        )
        assert revoke.status_code == 200 and revoke.json()["status"] == "REVOKED"

        assert ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection",
                                  json={"vpc_id": VPC}).status_code == 403
        kept = ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/resources/subnet/inspect",
                                  json={"resource_id": SUBNET})
        assert kept.status_code == 200, kept.text
        assert ctx["owner"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection",
                                 json={"vpc_id": VPC}).status_code == 200
        listing = ctx["member"].get(f"/workspaces/{ctx['workspace']}/connections/v31").json()
        assert ctx["connection"] in {item["connection_id"] for item in listing["connections"]}
    finally:
        _teardown(ctx)


def test_revoked_and_expired_grants_deny(tmp_path):
    ctx = _setup(tmp_path)
    try:
        assert _share(ctx).status_code == 200
        share = ctx["owner"].get(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/shares",
        ).json()["shares"]
        assert ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection",
                                  json={"vpc_id": VPC}).status_code == 200
        grant_id = next(item["grant_id"] for item in share if item["actor_id"] == ctx["member_id"])
        assert ctx["owner"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/shares/{grant_id}/revoke",
        ).status_code == 200
        assert ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection",
                                  json={"vpc_id": VPC}).status_code == 403

        expired = _share(ctx, expires_at=int(time.time()) - 10)
        assert expired.status_code == 200, expired.text
        denied = ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection", json={"vpc_id": VPC})
        assert denied.status_code == 403, denied.text
    finally:
        _teardown(ctx)


def test_full_disconnect_revokes_all_shares(tmp_path):
    ctx = _setup(tmp_path)
    try:
        assert _share(ctx).status_code == 200
        assert ctx["owner"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/revoke",
        ).status_code == 200
        assert ctx["member"].post(f"{ctx['base']}/{ctx['connection']}/vpc-inspection",
                                  json={"vpc_id": VPC}).status_code in {403, 404}
        with ctx["app"].state.database() as db:
            statuses = list(db.scalars(select(ResourceGrantRecord.status).where(
                ResourceGrantRecord.connection_id == ctx["connection"],
            )))
        assert statuses and set(statuses) == {"REVOKED"}
    finally:
        _teardown(ctx)


def test_shared_read_ends_when_owner_source_grant_is_revoked(tmp_path):
    ctx = _setup(tmp_path)
    try:
        shared = _share(ctx)
        assert shared.status_code == 200
        source_id = shared.json()["source_grant_id"]
        path = f"{ctx['base']}/{ctx['connection']}/vpc-inspection"
        assert ctx["member"].post(path, json={"vpc_id": VPC}).status_code == 200
        with ctx["app"].state.database.begin() as db:
            db.get(ResourceGrantRecord, source_id).status = "REVOKED"
        assert ctx["member"].post(path, json={"vpc_id": VPC}).status_code == 403
    finally:
        _teardown(ctx)


def test_cross_workspace_access_is_denied(tmp_path):
    ctx = _setup(tmp_path)
    try:
        assert _share(ctx).status_code == 200
        assert ctx["outsider"].get(
            f"/workspaces/{ctx['workspace']}/connections/v31",
        ).status_code in {403, 404}
        assert ctx["outsider"].post(
            f"/workspaces/{ctx['workspace']}/connections/v31/{ctx['connection']}/share",
            json={"grantee_user_id": ctx["member_id"], "resource_id": VPC_ARN,
                  "permitted_operations": [INSPECT_VPC]},
        ).status_code in {403, 404}
        assert ctx["outsider"].post(
            f"{ctx['base']}/{ctx['connection']}/vpc-inspection", json={"vpc_id": VPC},
        ).status_code in {403, 404}
    finally:
        _teardown(ctx)
