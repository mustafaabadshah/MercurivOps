"""P6-03B regression tests: execution-time canonical repository ID enforcement and strict per-tool schemas."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import ResourceGrantRecord, User
from foundation.v3.composio_adapter import (
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    composio_user_id,
    register_approved_fixture_transport,
)
from foundation.v3.connection_broker import ResourceGrantView

API = "/api/v1"
PASSWORD = "disposable-p6-03b-password"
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
    app = application.create_app(f"sqlite:///{(tmp_path / 'p6_03b.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner:
        assert owner.post(API + "/auth/register", json={
            "email": "p6-03b-owner@example.test", "password": PASSWORD,
        }).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "P6-03B Owner Workspace"}).json()["id"]
        with app.state.database() as db:
            owner_id = db.scalar(select(User.id).where(User.identity == "email:p6-03b-owner@example.test"))
        yield SimpleNamespace(
            app=app,
            owner=owner,
            wid=wid,
            owner_id=owner_id,
            state=state,
            transport=transport,
            base=f"{API}/workspaces/{wid}",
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


def _grant(env, conn_id, full_name="fixture/repository"):
    return env.owner.post(
        f"{env.base}/managed-integrations/{conn_id}/repositories/grant",
        json={"repository_full_name": full_name},
    )


def _execute(env, conn_id, resource_id, arguments, *, tool_slug="GITHUB_GET_A_REPOSITORY"):
    return env.owner.post(
        f"{env.base}/managed-integrations/{conn_id}/execute",
        json={"tool_slug": tool_slug, "resource_id": resource_id, "arguments": arguments},
    )


def _slugs(env):
    return [call["slug"] for call in env.state["tool_calls"]]


def _identity_transport(
    *,
    entity: str,
    acc_id: str,
    account_http: int = 200,
    account_status: str = "ACTIVE",
    tool_http: int = 500,
    tool_json=None,
    tool_raises: Exception | None = None,
    account_raises: Exception | None = None,
):
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and "/connected_accounts/" in path:
            calls.append(("GET_ACCOUNT", path.rsplit("/", 1)[-1]))
            if account_raises is not None:
                raise account_raises
            if account_http != 200:
                return httpx.Response(account_http, json={"detail": "controlled account failure"})
            return httpx.Response(200, json={
                "connected_account_id": acc_id,
                "user_id": entity,
                "toolkit": {"slug": "github"},
                "external_account_id": "gh_composio_101",
                "display_name": "composio-engineer",
                "status": account_status,
            })
        if request.method == "POST" and "/tools/execute/" in path:
            slug = path.rsplit("/", 1)[-1]
            calls.append(("EXECUTE", slug))
            if tool_raises is not None:
                raise tool_raises
            if tool_json is not None:
                return httpx.Response(tool_http, json=tool_json)
            return httpx.Response(tool_http, json={"detail": "controlled tool failure"})
        return httpx.Response(404, json={"detail": "Not found"})

    return register_approved_fixture_transport(httpx.MockTransport(handler)), calls


def test_execution_verifies_canonical_id_and_name_and_forwards_sanitized_args(managed_env):
    env = managed_env
    conn_id, _acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201, grant.text
    resource_id = grant.json()["resource_id"]
    assert resource_id == "github-repository:managed:31"
    env.state["tool_calls"].clear()

    resp = _execute(
        env,
        conn_id,
        resource_id,
        {"owner": "fixture", "repo": "repository", "branch": "main", "per_page": 25},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["workflow_runs"][0]["id"] == 842
    calls = env.state["tool_calls"]
    assert [c["slug"] for c in calls] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]
    assert calls[0]["arguments"] == {"owner": "fixture", "repo": "repository"}
    assert calls[1]["arguments"] == {
        "owner": "fixture",
        "repo": "repository",
        "branch": "main",
        "per_page": 25,
    }


def test_execution_denies_same_name_different_numeric_id(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    env.state["accounts"][acc_id]["repositories"] = [
        {"repository_id": 99, "full_name": "fixture/repository"}
    ]
    env.state["tool_calls"].clear()

    resp = _execute(
        env,
        conn_id,
        grant.json()["resource_id"],
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert resp.status_code == 403
    assert _slugs(env) == ["GITHUB_GET_A_REPOSITORY"]
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" not in _slugs(env)


def test_execution_denies_renamed_repo_same_id_and_new_label_is_not_authorized(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    env.state["accounts"][acc_id]["repositories"] = [
        {"repository_id": 31, "full_name": "fixture/renamed"}
    ]
    env.state["tool_calls"].clear()

    old_label = _execute(
        env,
        conn_id,
        resource_id,
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert old_label.status_code == 403
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" not in _slugs(env)
    calls_after_old_label = len(env.state["tool_calls"])

    new_label = _execute(
        env,
        conn_id,
        resource_id,
        {"repository": "fixture/renamed"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert new_label.status_code == 403
    assert len(env.state["tool_calls"]) == calls_after_old_label
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" not in _slugs(env)


def test_execution_denies_deleted_and_recreated_repo_with_different_id(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]

    env.state["accounts"][acc_id]["repositories"] = []
    env.state["tool_calls"].clear()
    deleted = _execute(
        env,
        conn_id,
        resource_id,
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert deleted.status_code == 403
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" not in _slugs(env)

    env.state["accounts"][acc_id]["repositories"] = [
        {"repository_id": 99, "full_name": "fixture/repository"}
    ]
    env.state["tool_calls"].clear()
    recreated = _execute(
        env,
        conn_id,
        resource_id,
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert recreated.status_code == 403
    assert _slugs(env) == ["GITHUB_GET_A_REPOSITORY"]
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" not in _slugs(env)


def test_execution_denies_missing_or_malformed_canonical_grant_resource_id(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    env.state["tool_calls"].clear()

    for bad_resource_id in (
        "github-repository:managed:0",
        "github-repository:managed:abc",
        "github-repository:managed:-1",
        "not-a-managed-repository",
    ):
        resp = _execute(
            env,
            conn_id,
            bad_resource_id,
            {"owner": "fixture", "repo": "repository"},
            tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        )
        assert resp.status_code == 403, (bad_resource_id, resp.status_code, resp.text)
    assert env.state["tool_calls"] == []

    with env.app.state.database.begin() as db:
        record = db.scalar(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == conn_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True))
        stored = ResourceGrantView.model_validate_json(record.grant_json)
        stored.resource_id = "github-repository:managed:0"
        record.resource_id = stored.resource_id
        record.grant_json = stored.model_dump_json()
    corrupted = _execute(
        env,
        conn_id,
        "github-repository:managed:0",
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert corrupted.status_code == 403
    assert env.state["tool_calls"] == []

    adapter = ComposioSessionAdapter(transport=env.transport)
    for bad_id in (None, 0, -1, True, "31"):
        with pytest.raises(ComposioDenied):
            adapter.execute_governed_tool(
                workspace_id=env.wid,
                user_id=env.owner_id,
                connected_account_id=acc_id,
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
                authorized_repository_full_name="fixture/repository",
                expected_repository_id=bad_id,
            )
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id=env.wid,
            user_id=env.owner_id,
            connected_account_id=acc_id,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
        )
    assert env.state["tool_calls"] == []


def test_execution_denies_unavailable_or_revoked_provider_identity(managed_env):
    env = managed_env
    conn_id, acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    entity = composio_user_id(env.wid, env.owner_id)
    args = {"owner": "fixture", "repo": "repository"}
    requested_slug = "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"

    env.state["tool_calls"].clear()
    env.state["revoked_accounts"].add(acc_id)
    revoked = _execute(env, conn_id, resource_id, args, tool_slug=requested_slug)
    assert revoked.status_code == 403
    assert env.state["tool_calls"] == []
    env.state["revoked_accounts"].discard(acc_id)

    cases = [
        ({"account_http": 403}, 403, [("GET_ACCOUNT", acc_id)]),
        ({"account_http": 500}, 503, [("GET_ACCOUNT", acc_id)]),
        ({"account_status": "INACTIVE"}, 403, [("GET_ACCOUNT", acc_id)]),
        ({"account_raises": httpx.ConnectError("controlled network failure")}, 503, [("GET_ACCOUNT", acc_id)]),
        ({"tool_http": 500}, 503, [("GET_ACCOUNT", acc_id), ("EXECUTE", "GITHUB_GET_A_REPOSITORY")]),
        ({"tool_http": 403}, 403, [("GET_ACCOUNT", acc_id), ("EXECUTE", "GITHUB_GET_A_REPOSITORY")]),
        ({"tool_raises": httpx.ConnectError("controlled network failure")}, 503, [("GET_ACCOUNT", acc_id), ("EXECUTE", "GITHUB_GET_A_REPOSITORY")]),
        ({"tool_http": 200, "tool_json": {"data": {"id": "31", "full_name": "fixture/repository"}}}, 403, [("GET_ACCOUNT", acc_id), ("EXECUTE", "GITHUB_GET_A_REPOSITORY")]),
        ({"tool_http": 200, "tool_json": {"data": {"id": 31, "full_name": "fixture/other"}}}, 403, [("GET_ACCOUNT", acc_id), ("EXECUTE", "GITHUB_GET_A_REPOSITORY")]),
    ]
    for kwargs, expected_status, expected_calls in cases:
        transport, calls = _identity_transport(entity=entity, acc_id=acc_id, **kwargs)
        env.app.state.composio_transport = transport
        resp = _execute(env, conn_id, resource_id, args, tool_slug=requested_slug)
        assert resp.status_code == expected_status, (kwargs, resp.status_code, resp.text)
        assert calls == expected_calls, (kwargs, calls)
        assert all(slug != requested_slug for kind, slug in calls if kind == "EXECUTE")

    env.app.state.composio_transport = None
    unavailable = _execute(env, conn_id, resource_id, args, tool_slug=requested_slug)
    assert unavailable.status_code == 503
    assert env.state["tool_calls"] == []
    env.app.state.composio_transport = env.transport


def test_execution_rejects_unsupported_tools_arguments_and_ambiguous_targets_before_vendor(managed_env):
    env = managed_env
    conn_id, _acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    env.state["tool_calls"].clear()

    cases = [
        ("GITHUB_CREATE_AN_ISSUE", {"owner": "fixture", "repo": "repository"}),
        ("GITLAB_LIST_PIPELINES", {"repository": "fixture/repository"}),
        ("COMPOSIO_RAW_HTTP", {}),
        ("GITHUB_GET_A_REPOSITORY", {"owner": "fixture", "repo": "repository", "repo_name": "repository"}),
        ("GITHUB_GET_A_REPOSITORY", {"owner": "fixture", "repo": "repository", "owner_login": "fixture"}),
        ("GITHUB_GET_A_REPOSITORY", {"owner_login": "fixture", "repo_name": "repository"}),
        ("GITHUB_GET_A_REPOSITORY", {"owner": "fixture", "repo": "repository", "full_name": "victim/private"}),
        ("GITHUB_GET_A_REPOSITORY", {"repository": {"full_name": "fixture/repository"}}),
        ("GITHUB_GET_A_REPOSITORY", {"owner": {"login": "fixture"}, "repo": "repository"}),
        ("GITHUB_GET_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "repository": {"full_name": "fixture/repository"},
        }),
        ("GITHUB_GET_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "repository": "fixture/repository",
        }),
        ("GITHUB_GET_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "repository": "victim/private",
        }),
        ("GITHUB_GET_A_REPOSITORY", {"owner": "fixture"}),
        ("GITHUB_GET_A_REPOSITORY", {"repo": "repository"}),
        ("GITHUB_GET_A_REPOSITORY", {"owner": "", "repo": "repository"}),
        ("GITHUB_GET_A_REPOSITORY", {"repository": ""}),
        ("GITHUB_GET_A_REPOSITORY", {"repository": "fixture/repository/extra"}),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "branch": ["main"],
        }),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "per_page": "10",
        }),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "per_page": 0,
        }),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "per_page": 101,
        }),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", {
            "owner": "fixture", "repo": "repository", "exclude_pull_requests": "yes",
        }),
        ("GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN", {"owner": "fixture", "repo": "repository"}),
        ("GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN", {
            "owner": "fixture", "repo": "repository", "run_id": "842",
        }),
        ("GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN", {
            "owner": "fixture", "repo": "repository", "run_id": True,
        }),
        ("GITHUB_GET_A_COMMIT", {"owner": "fixture", "repo": "repository"}),
        ("GITHUB_GET_A_COMMIT", {
            "owner": "fixture", "repo": "repository", "ref": "main", "sha": "a" * 40,
        }),
        ("GITHUB_GET_REPOSITORY_CONTENT", {
            "owner": "fixture", "repo": "repository", "path": "src/app.py", "ref": ["main"],
        }),
        ("GITHUB_LIST_PULL_REQUESTS", {
            "owner": "fixture", "repo": "repository", "labels": ["bug"],
        }),
        ("GITHUB_LIST_PULL_REQUESTS", {
            "owner": "fixture", "repo": "repository", "state": "merged",
        }),
    ]
    for tool_slug, arguments in cases:
        resp = _execute(env, conn_id, resource_id, arguments, tool_slug=tool_slug)
        assert resp.status_code == 403, (tool_slug, arguments, resp.status_code, resp.text)
        assert env.state["tool_calls"] == [], (tool_slug, arguments)


def test_execution_forwards_valid_non_target_arguments_and_rejects_missing_required(managed_env):
    env = managed_env
    conn_id, _acc_id = _connect(env)
    grant = _grant(env, conn_id)
    assert grant.status_code == 201
    resource_id = grant.json()["resource_id"]
    env.state["tool_calls"].clear()

    runs_args = {
        "owner": "fixture",
        "repo": "repository",
        "branch": "main",
        "per_page": 25,
        "page": 2,
        "exclude_pull_requests": False,
        "head_sha": "a" * 40,
        "check_suite_id": 77,
    }
    runs = _execute(
        env, conn_id, resource_id, runs_args,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert runs.status_code == 200, runs.text
    runs_calls = env.state["tool_calls"]
    assert [c["slug"] for c in runs_calls] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]
    assert runs_calls[-1]["arguments"] == runs_args

    env.state["tool_calls"].clear()
    jobs_args = {
        "repository": "fixture/repository",
        "run_id": 842,
        "filter": "latest",
        "per_page": 50,
        "page": 1,
    }
    jobs = _execute(
        env, conn_id, resource_id, jobs_args,
        tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    )
    assert jobs.status_code == 200, jobs.text
    jobs_calls = env.state["tool_calls"]
    assert [c["slug"] for c in jobs_calls] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    ]
    assert jobs_calls[0]["arguments"] == {"owner": "fixture", "repo": "repository"}
    assert jobs_calls[-1]["arguments"] == jobs_args

    env.state["tool_calls"].clear()
    commit_args = {
        "owner": "fixture",
        "repo": "repository",
        "ref": "main",
        "path": "README.md",
        "media_type": "application/vnd.github+json",
    }
    commit = _execute(env, conn_id, resource_id, commit_args, tool_slug="GITHUB_GET_A_COMMIT")
    assert commit.status_code == 200, commit.text
    assert env.state["tool_calls"][-1]["slug"] == "GITHUB_GET_A_COMMIT"
    assert env.state["tool_calls"][-1]["arguments"] == commit_args

    env.state["tool_calls"].clear()
    content_args = {"owner": "fixture", "repo": "repository", "path": "src/app.py", "ref": "main"}
    content = _execute(
        env, conn_id, resource_id, content_args,
        tool_slug="GITHUB_GET_REPOSITORY_CONTENT",
    )
    assert content.status_code == 200, content.text
    assert env.state["tool_calls"][-1]["slug"] == "GITHUB_GET_REPOSITORY_CONTENT"
    assert env.state["tool_calls"][-1]["arguments"] == content_args

    env.state["tool_calls"].clear()
    pr_args = {
        "owner": "fixture",
        "repo": "repository",
        "state": "open",
        "per_page": 10,
        "page": 1,
        "head": "fixture:feature",
        "base": "main",
        "sort": "updated",
        "direction": "desc",
        "milestone": "1",
        "labels": "bug,ui",
        "created": "2025-01-01..2025-12-31",
        "updated": "2025-01-01..2025-12-31",
    }
    prs = _execute(env, conn_id, resource_id, pr_args, tool_slug="GITHUB_LIST_PULL_REQUESTS")
    assert prs.status_code == 200, prs.text
    assert env.state["tool_calls"][-1]["slug"] == "GITHUB_LIST_PULL_REQUESTS"
    assert env.state["tool_calls"][-1]["arguments"] == pr_args

    env.state["tool_calls"].clear()
    missing_run_id = _execute(
        env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    )
    assert missing_run_id.status_code == 403
    assert env.state["tool_calls"] == []

    missing_commit_ref = _execute(
        env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_GET_A_COMMIT",
    )
    assert missing_commit_ref.status_code == 403
    both_commit_ref = _execute(
        env, conn_id, resource_id,
        {"owner": "fixture", "repo": "repository", "ref": "main", "sha": "a" * 40},
        tool_slug="GITHUB_GET_A_COMMIT",
    )
    assert both_commit_ref.status_code == 403
    assert env.state["tool_calls"] == []


def test_controlled_grant_execute_flow_counts_verification_and_requested_calls(managed_env):
    env = managed_env
    conn_id, _acc_id = _connect(env)
    assert env.state["tool_calls"] == []

    grant = _grant(env, conn_id)
    assert grant.status_code == 201, grant.text
    resource_id = grant.json()["resource_id"]
    assert _slugs(env) == ["GITHUB_GET_A_REPOSITORY"]

    executed = _execute(env, conn_id, resource_id, {"owner": "fixture", "repo": "repository"})
    assert executed.status_code == 200, executed.text
    assert executed.json()["data"]["id"] == 31
    assert executed.json()["data"]["full_name"] == "fixture/repository"
    assert _slugs(env) == ["GITHUB_GET_A_REPOSITORY"] * 3

    runs = _execute(
        env,
        conn_id,
        resource_id,
        {"owner": "fixture", "repo": "repository"},
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    )
    assert runs.status_code == 200, runs.text
    assert _slugs(env) == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]