"""P6-03 regression tests: provider-verified Composio repository grants and execution containment."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import (
    Member,
    OrganizationMember,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
)
from foundation.v3.composio_adapter import (
    build_stateful_composio_harness,
    composio_user_id,
    register_approved_fixture_transport,
)
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView

API = "/api/v1"
PASSWORD = "disposable-p6-03-password"
ORIGIN = {"Origin": application.ORIGIN}


@pytest.fixture
def managed_env(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    app = application.create_app(f"sqlite:///{(tmp_path / 'p6_03.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    with (
        TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner,
        TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as member,
        TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as outsider,
    ):
        assert owner.post(API + "/auth/register", json={"email": "p6-03-owner@example.test", "password": PASSWORD}).status_code == 201
        assert member.post(API + "/auth/register", json={"email": "p6-03-member@example.test", "password": PASSWORD}).status_code == 201
        assert outsider.post(API + "/auth/register", json={"email": "p6-03-outsider@example.test", "password": PASSWORD}).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "P6-03 Owner Workspace"}).json()["id"]
        wid_out = outsider.post(API + "/workspaces", json={"name": "P6-03 Outsider Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            owner_id = db.scalar(select(User.id).where(User.identity == "email:p6-03-owner@example.test"))
            member_id = db.scalar(select(User.id).where(User.identity == "email:p6-03-member@example.test"))
            outsider_id = db.scalar(select(User.id).where(User.identity == "email:p6-03-outsider@example.test"))
            org_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == wid))
            db.add(Member(workspace_id=wid, user_id=member_id, role="member"))
            db.add(OrganizationMember(organization_id=org_id, user_id=member_id, role="member"))
        yield SimpleNamespace(
            app=app,
            owner=owner,
            member=member,
            outsider=outsider,
            wid=wid,
            wid_out=wid_out,
            owner_id=owner_id,
            member_id=member_id,
            outsider_id=outsider_id,
            org_id=org_id,
            state=state,
            transport=transport,
            base=f"{API}/workspaces/{wid}",
            base_out=f"{API}/workspaces/{wid_out}",
        )


def _connect(env):
    link = env.owner.post(
        f"{env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link.status_code == 201, link.text
    attempt_id = link.json()["attempt_id"]
    comp = env.owner.post(f"{env.base}/managed-integrations/attempts/{attempt_id}/complete")
    assert comp.status_code == 200, comp.text
    return comp.json()["connection_id"], comp.json()["connected_account_id"]


def _grant(env, conn_id, body, *, client=None, base=None):
    return (client or env.owner).post(
        f"{(base or env.base)}/managed-integrations/{conn_id}/repositories/grant",
        json=body,
    )


def _execute(env, conn_id, resource_id, arguments, *, tool_slug="GITHUB_GET_A_REPOSITORY", client=None, base=None, extra=None):
    body = {"tool_slug": tool_slug, "resource_id": resource_id, "arguments": arguments}
    if extra:
        body.update(extra)
    return (client or env.owner).post(
        f"{(base or env.base)}/managed-integrations/{conn_id}/execute",
        json=body,
    )


def _active_grants(env, conn_id):
    with env.app.state.database() as db:
        return db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == conn_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True)).all()


def _account_transport(
    *,
    entity: str,
    acc_id: str,
    tool_response=None,
    tool_raises: Exception | None = None,
    account_status: str = "ACTIVE",
    toolkit: str = "github",
    user_id: str | None = None,
    external_account_id: str = "gh_composio_101",
    calls: list | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and "/connected_accounts/" in path:
            if calls is not None:
                calls.append(("GET", path))
            return httpx.Response(200, json={
                "connected_account_id": acc_id,
                "user_id": user_id if user_id is not None else entity,
                "toolkit": {"slug": toolkit} if isinstance(toolkit, str) else toolkit,
                "external_account_id": external_account_id,
                "display_name": "controlled-github-alpha",
                "status": account_status,
            })
        if request.method == "POST" and "/tools/execute/" in path:
            if calls is not None:
                calls.append(("POST", path))
            if tool_raises is not None:
                raise tool_raises
            if isinstance(tool_response, tuple):
                status, body = tool_response
            else:
                status, body = 200, tool_response
            if isinstance(body, (str, bytes)):
                return httpx.Response(status, content=body, headers={"content-type": "application/json"})
            return httpx.Response(status, json=body)
        return httpx.Response(404, json={"detail": "Not found"})
    return register_approved_fixture_transport(httpx.MockTransport(handler))


def test_grant_requires_provider_observed_canonical_identity_and_rejects_client_ids(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    assert _active_grants(env, conn_id) == []
    initial_tool_calls = len(env.state["tool_calls"])

    old_payload = _grant(env, conn_id, {
        "installation_id": 9,
        "repository_id": 31,
        "repository_full_name": "fixture/repository",
    })
    assert old_payload.status_code == 422
    assert _active_grants(env, conn_id) == []
    assert len(env.state["tool_calls"]) == initial_tool_calls

    for bad_name in ["not-a-repo", "a/b/c", "/repo", "owner/..", "owner/repo "]:
        resp = _grant(env, conn_id, {"repository_full_name": bad_name})
        assert resp.status_code == 422, (bad_name, resp.status_code, resp.text)
    assert _active_grants(env, conn_id) == []
    assert len(env.state["tool_calls"]) == initial_tool_calls

    grant = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert grant.status_code == 201, grant.text
    body = grant.json()
    assert body["resource_id"] == "github-repository:managed:31"
    assert body["repository_full_name"] == "fixture/repository"
    assert body["status"] == "ACTIVE"
    assert [c["slug"] for c in env.state["tool_calls"][initial_tool_calls:]] == ["GITHUB_GET_A_REPOSITORY"]
    grants = _active_grants(env, conn_id)
    assert len(grants) == 1
    stored = ResourceGrantView.model_validate_json(grants[0].grant_json)
    assert stored.resource_id == "github-repository:managed:31"
    assert stored.resource_label == "fixture/repository"

    duplicate = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert duplicate.status_code == 201
    assert duplicate.json()["grant_id"] == body["grant_id"]
    assert len(_active_grants(env, conn_id)) == 1

    # Provider now reports a conflicting canonical label for the same canonical repository id.
    env.state["accounts"][acc_id]["repositories"] = [
        {"repository_id": 31, "full_name": "fixture/renamed"}
    ]
    conflict = _grant(env, conn_id, {"repository_full_name": "fixture/renamed"})
    assert conflict.status_code == 409
    grants_after_conflict = _active_grants(env, conn_id)
    assert len(grants_after_conflict) == 1
    assert ResourceGrantView.model_validate_json(grants_after_conflict[0].grant_json).resource_label == "fixture/repository"

    # Legacy client-ID-derived grants are rejected at authorization time without vendor calls.
    with env.app.state.database.begin() as db:
        legacy = ResourceGrantView(
            grant_id="rg_legacy_1",
            connection_id=conn_id,
            workspace_id=env.wid,
            actor_id=env.owner_id,
            provider_id="github",
            resource_id="github-repository:9:31",
            resource_label="fixture/repository",
            permitted_operations=["github.account.repository.read"],
            granted_by=env.owner_id,
            subject_scope="USER",
        )
        db.add(ResourceGrantRecord(
            id="rg_legacy_1",
            connection_id=conn_id,
            workspace_id=env.wid,
            actor_id=env.owner_id,
            resource_id="github-repository:9:31",
            status="ACTIVE",
            grant_json=legacy.model_dump_json(),
            updated_at=0,
        ))
    calls_before = len(env.state["tool_calls"])
    legacy_exec = _execute(env, conn_id, "github-repository:9:31", {"owner": "fixture", "repo": "repository"})
    assert legacy_exec.status_code == 403
    assert len(env.state["tool_calls"]) == calls_before


def test_grant_rejection_paths_never_persist_active_grant(managed_env, monkeypatch):
    env = managed_env
    conn_id, acc_id = _connect(env)
    entity = composio_user_id(env.wid, env.owner_id)

    # Provider denies a repository that is not accessible to the connected account.
    denied = _grant(env, conn_id, {"repository_full_name": "victim/private"})
    assert denied.status_code == 403
    assert _active_grants(env, conn_id) == []
    assert env.state["tool_calls"][-1]["slug"] == "GITHUB_GET_A_REPOSITORY"

    # Missing API configuration/transport fails closed.
    env.app.state.composio_transport = None
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    unavailable = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert unavailable.status_code == 503
    assert _active_grants(env, conn_id) == []
    env.app.state.composio_transport = env.transport

    failure_responses = [
        ({"data": {"full_name": "fixture/repository"}}, 403),
        ({"data": {"id": 31}}, 403),
        ({"data": {"id": "31", "full_name": "fixture/repository"}}, 403),
        ({"data": {"id": 0, "full_name": "fixture/repository"}}, 403),
        ({"data": {"id": True, "full_name": "fixture/repository"}}, 403),
        ({"data": {"id": 31, "full_name": "other/repository"}}, 403),
        ({"data": "{not-json"}, 503),
        ("not-json", 503),
        ((403, {"detail": "denied"}), 403),
        ((401, {"detail": "unauthorized"}), 403),
        ((404, {"detail": "not found"}), 403),
        ((400, {"detail": "bad request"}), 403),
        ((429, {"detail": "rate limited"}), 503),
        ((500, {"detail": "server error"}), 503),
        ((503, {"detail": "unavailable"}), 503),
    ]
    for response, expected_status in failure_responses:
        env.app.state.composio_transport = _account_transport(
            entity=entity, acc_id=acc_id, tool_response=response
        )
        resp = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
        assert resp.status_code == expected_status, (response, resp.status_code, resp.text)
        assert _active_grants(env, conn_id) == []

    env.app.state.composio_transport = _account_transport(
        entity=entity, acc_id=acc_id, tool_raises=httpx.ConnectError("controlled transport failure")
    )
    transport_failure = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert transport_failure.status_code == 503
    assert _active_grants(env, conn_id) == []

    # Provider-observed evidence may arrive as a JSON-encoded data string.
    env.app.state.composio_transport = _account_transport(
        entity=entity,
        acc_id=acc_id,
        tool_response={"data": json.dumps({"id": 31, "full_name": "fixture/repository"})},
    )
    success = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert success.status_code == 201, success.text
    assert success.json()["resource_id"] == "github-repository:managed:31"
    assert len(_active_grants(env, conn_id)) == 1
    env.app.state.composio_transport = env.transport


def test_grant_rejects_non_composio_wrong_provider_revoked_and_conflicting_identity(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    entity = composio_user_id(env.wid, env.owner_id)

    # Non-Composio plain v31 GitHub connection cannot receive a managed grant.
    plain = env.owner.post(f"{env.base}/connections/v31", json={
        "provider_id": "github",
        "display_name": "Plain GitHub connection",
        "auth_strategy": "github_app",
        "secret": "disposable-plain-secret",
    })
    assert plain.status_code == 200, plain.text
    plain_id = plain.json()["connection_id"]
    calls_before = len(env.state["tool_calls"])
    plain_grant = _grant(env, plain_id, {"repository_full_name": "fixture/repository"})
    assert plain_grant.status_code == 403
    assert len(env.state["tool_calls"]) == calls_before
    assert _active_grants(env, plain_id) == []

    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
        original_view = SelfServiceConnectionView.model_validate_json(row.connection_json)

    # Wrong provider in stored view or row is rejected before any provider call.
    for mutate in ("view", "row"):
        with env.app.state.database.begin() as db:
            row = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            view.provider_id = "github"
            row.provider_id = "github"
            if mutate == "view":
                view.provider_id = "gitlab"
            else:
                row.provider_id = "gitlab"
            row.connection_json = view.model_dump_json()
        calls_before = len(env.state["tool_calls"])
        resp = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
        assert resp.status_code == 403
        assert len(env.state["tool_calls"]) == calls_before
        assert _active_grants(env, conn_id) == []

    # Conflicting stored external account identity is rejected.
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.provider_id = "github"
        view.external_account_id = "different-provider-identity"
        row.provider_id = "github"
        row.connection_json = view.model_dump_json()
    conflict = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert conflict.status_code == 403
    assert _active_grants(env, conn_id) == []

    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
        row.provider_id = "github"
        row.connection_json = original_view.model_dump_json()

    # Revoked/inactive provider account is rejected; only account verification is attempted.
    env.state["revoked_accounts"].add(acc_id)
    calls_before = len(env.state["tool_calls"])
    revoked = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert revoked.status_code == 403
    assert len(env.state["tool_calls"]) == calls_before
    assert _active_grants(env, conn_id) == []

    # Conflicting account identity/toolkit/status evidence is rejected without tool calls.
    for kwargs in [
        {"user_id": composio_user_id(env.wid, env.member_id)},
        {"toolkit": "gitlab"},
        {"account_status": "INACTIVE"},
        {"account_status": "REVOKED"},
    ]:
        env.app.state.composio_transport = _account_transport(
            entity=entity, acc_id=acc_id, tool_response={"data": {"id": 31, "full_name": "fixture/repository"}}, **kwargs
        )
        calls_before = len(env.state["tool_calls"])
        resp = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
        assert resp.status_code == 403, (kwargs, resp.text)
        assert len(env.state["tool_calls"]) == calls_before
        assert _active_grants(env, conn_id) == []
    env.app.state.composio_transport = env.transport


def test_canonical_grant_authorization_preserved_for_user_workspace_project_and_org(managed_env):
    env = managed_env
    conn_id, _acc_id = _connect(env)
    grant = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    assert resource_id == "github-repository:managed:31"
    env.state["tool_calls"].clear()

    ok = _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["id"] == 31
    assert ok.json()["data"]["full_name"] == "fixture/repository"
    assert [c["slug"] for c in env.state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
    ]
    env.state["tool_calls"].clear()

    # Cross-user member in same workspace.
    listed = env.member.get(f"{env.base}/connections/v31")
    assert listed.status_code == 200
    assert listed.json()["connections"] == [] and listed.json()["grants"] == []
    member_grant = _grant(env, conn_id, {"repository_full_name": "fixture/repository"}, client=env.member)
    assert member_grant.status_code == 404
    member_exec = _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"}, client=env.member)
    assert member_exec.status_code == 403
    assert env.state["tool_calls"] == []

    # Cross-workspace / cross-organization outsider.
    assert _grant(env, conn_id, {"repository_full_name": "fixture/repository"}, client=env.outsider).status_code == 404
    assert _grant(env, conn_id, {"repository_full_name": "fixture/repository"}, client=env.outsider, base=env.base_out).status_code == 404
    assert _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"}, client=env.outsider).status_code == 404
    assert _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"}, client=env.outsider, base=env.base_out).status_code == 403
    assert env.state["tool_calls"] == []

    # Project-scoped fields are rejected and no project scope is persisted.
    project_grant = _grant(env, conn_id, {
        "repository_full_name": "fixture/repository", "project_id": "proj_other",
    })
    assert project_grant.status_code == 422
    project_exec = _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"}, extra={"project_id": "proj_other"})
    assert project_exec.status_code == 422
    assert env.state["tool_calls"] == []
    with env.app.state.database() as db:
        grants = db.scalars(select(ResourceGrantRecord).where(ResourceGrantRecord.connection_id == conn_id)).all()
        assert all(g.project_id is None for g in grants)

    # Owner execution remains authorized after denied cross-tenant/project attempts.
    again = _execute(env, conn_id, resource_id, {"repository": "fixture/repository"})
    assert again.status_code == 200


def test_execution_target_validation_and_provider_error_mapping(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    env.state["tool_calls"].clear()

    invalid_arguments = [
        {},
        {"owner": "fixture"},
        {"repo": "repository"},
        {"owner": "", "repo": "repository"},
        {"owner": "fixture", "repo": ""},
        {"repository": ""},
        {"owner": "fixture", "repo": "repository", "repository": "victim/private"},
        {"owner": "victim", "repo": "private"},
        {"repository": "victim/private"},
        {"owner": "fixture", "repo": "repository/extra"},
        {"owner": "fixture", "repo": ".."},
    ]
    for arguments in invalid_arguments:
        resp = _execute(env, conn_id, resource_id, arguments)
        assert resp.status_code == 403, (arguments, resp.status_code, resp.text)
        assert env.state["tool_calls"] == [], arguments

    missing_target = _execute(
        env, conn_id, resource_id, {}, tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    )
    assert missing_target.status_code == 403
    assert env.state["tool_calls"] == []

    alternate = _execute(env, conn_id, resource_id, {"repository": "fixture/repository"})
    assert alternate.status_code == 200, alternate.text
    uppercase = _execute(env, conn_id, resource_id, {"owner": "FIXTURE", "repo": "REPOSITORY"})
    assert uppercase.status_code == 200, uppercase.text
    agreeing = _execute(env, conn_id, resource_id, {
        "owner": "fixture", "repo": "repository", "repository": "fixture/repository",
    })
    assert agreeing.status_code == 403
    assert [c["slug"] for c in env.state["tool_calls"]] == ["GITHUB_GET_A_REPOSITORY"] * 4
    assert env.state["tool_calls"][0]["arguments"] == {"owner": "fixture", "repo": "repository"}
    assert env.state["tool_calls"][1]["arguments"] == {"repository": "fixture/repository"}
    assert env.state["tool_calls"][2]["arguments"] == {"owner": "fixture", "repo": "repository"}
    assert env.state["tool_calls"][3]["arguments"] == {"owner": "FIXTURE", "repo": "REPOSITORY"}
    env.state["tool_calls"].clear()

    entity = composio_user_id(env.wid, env.owner_id)
    error_cases = [
        ({"tool_response": (403, {"detail": "denied"})}, 403),
        ({"tool_response": (401, {"detail": "unauthorized"})}, 403),
        ({"tool_response": (404, {"detail": "missing"})}, 403),
        ({"tool_response": (500, {"detail": "server error"})}, 503),
        ({"tool_response": (429, {"detail": "rate limited"})}, 503),
        ({"tool_raises": httpx.ConnectError("controlled transport failure")}, 503),
    ]
    for kwargs, expected in error_cases:
        env.app.state.composio_transport = _account_transport(entity=entity, acc_id=acc_id, **kwargs)
        resp = _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"})
        assert resp.status_code == expected, (kwargs, resp.status_code, resp.text)
    env.app.state.composio_transport = env.transport


def test_valid_controlled_verify_grant_execute_flow(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        credential_ref = row.credential_ref
    assert view.provider_id == "github"
    assert view.auth_strategy == "composio_managed"
    assert credential_ref == acc_id
    assert env.state["tool_calls"] == []

    grant = _grant(env, conn_id, {"repository_full_name": "fixture/repository"})
    assert grant.status_code == 201, grant.text
    assert grant.json()["resource_id"] == "github-repository:managed:31"
    assert grant.json()["repository_full_name"] == "fixture/repository"
    assert [c["slug"] for c in env.state["tool_calls"]] == ["GITHUB_GET_A_REPOSITORY"]
    assert len(_active_grants(env, conn_id)) == 1

    exec_resp = _execute(
        env, conn_id, grant.json()["resource_id"], {"owner": "fixture", "repo": "repository"}
    )
    assert exec_resp.status_code == 200, exec_resp.text
    assert exec_resp.json()["repository"] == "fixture/repository"
    assert exec_resp.json()["data"]["id"] == 31
    assert exec_resp.json()["data"]["full_name"] == "fixture/repository"
    assert [c["slug"] for c in env.state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
    ]

    runs = _execute(
        env,
        conn_id,
        grant.json()["resource_id"],
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert runs.status_code == 200, runs.text
    assert runs.json()["data"]["workflow_runs"][0]["id"] == 842
    assert [c["slug"] for c in env.state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]
