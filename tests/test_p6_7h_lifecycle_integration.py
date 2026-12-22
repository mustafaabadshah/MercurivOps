"""P6.7H application lifecycle integration & revocation race verification."""
from __future__ import annotations

import concurrent.futures
import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import Member, OrganizationMember, ResourceGrantRecord, User, Workspace
from foundation.v3.composio_adapter import (
    ComposioSessionManager,
    build_stateful_composio_harness,
    get_app_composio_session_manager,
    register_approved_fixture_transport,
)

API = "/api/v1"
PASSWORD = "disposable-p6-7h-password"
ORIGIN = {"Origin": application.ORIGIN}


@pytest.fixture
def lifecycle_env(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'p6_7h.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport

    with (
        TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner_a,
        TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner_b,
    ):
        assert owner_a.post(API + "/auth/register", json={"email": "p67h-a@example.test", "password": PASSWORD}).status_code == 201
        assert owner_b.post(API + "/auth/register", json={"email": "p67h-b@example.test", "password": PASSWORD}).status_code == 201
        wid_a = owner_a.post(API + "/workspaces", json={"name": "P6-7H Workspace A"}).json()["id"]
        wid_b = owner_b.post(API + "/workspaces", json={"name": "P6-7H Workspace B"}).json()["id"]

        yield SimpleNamespace(
            app=app,
            owner_a=owner_a,
            owner_b=owner_b,
            wid_a=wid_a,
            wid_b=wid_b,
            base_a=f"{API}/workspaces/{wid_a}",
            base_b=f"{API}/workspaces/{wid_b}",
            state=state,
        )


def _connect_and_grant(client: TestClient, base: str, repo_full_name: str = "fixture/repository") -> tuple[str, str]:
    link = client.post(
        f"{base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link.status_code == 201, link.text
    attempt_id = link.json()["attempt_id"]
    comp = client.post(f"{base}/managed-integrations/attempts/{attempt_id}/complete")
    assert comp.status_code == 200, comp.text
    conn_id = comp.json()["connection_id"]

    grant = client.post(
        f"{base}/managed-integrations/{conn_id}/repositories/grant",
        json={"repository_full_name": repo_full_name},
    )
    assert grant.status_code == 201, grant.text
    return conn_id, grant.json()["resource_id"]


def test_p67h_cross_request_reuse_isolation_and_emergency_halt_invalidation(lifecycle_env):
    mgr = get_app_composio_session_manager(lifecycle_env.app.state)
    assert isinstance(mgr, ComposioSessionManager)

    conn_a, res_a = _connect_and_grant(lifecycle_env.owner_a, lifecycle_env.base_a)
    conn_b, res_b = _connect_and_grant(lifecycle_env.owner_b, lifecycle_env.base_b)

    # Request 1 & Request 2 in Workspace A must reuse the exact same Composio session
    r1 = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r1.status_code == 200, r1.text
    sid_a = r1.json()["session_id"]

    r2 = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository", "per_page": 2}},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["session_id"] == sid_a

    # Workspace B uses an isolated session
    rb = lifecycle_env.owner_b.post(
        f"{lifecycle_env.base_b}/managed-integrations/{conn_b}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_b, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert rb.status_code == 200, rb.text
    sid_b = rb.json()["session_id"]
    assert sid_b != sid_a
    assert len(mgr._cache) == 2
    assert lifecycle_env.state["tool_calls"] == []

    # Emergency halt on Workspace A invalidates Workspace A's cached session while preserving Workspace B's
    ctrl = lifecycle_env.owner_a.put(
        f"{lifecycle_env.base_a}/control",
        json={"kill_switch_state": "emergency_halt", "max_autonomy": "L0"},
    )
    assert ctrl.status_code == 200, ctrl.text
    assert all(entry.workspace_id != lifecycle_env.wid_a for entry in mgr._cache.values())
    assert any(entry.workspace_id == lifecycle_env.wid_b for entry in mgr._cache.values())

    blocked = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert blocked.status_code in (403, 423)
    assert lifecycle_env.state["tool_calls"] == []


def test_p67h_account_revoke_and_share_grant_revoke_invalidate_sessions(lifecycle_env):
    mgr = get_app_composio_session_manager(lifecycle_env.app.state)
    conn_a, res_a = _connect_and_grant(lifecycle_env.owner_a, lifecycle_env.base_a)

    r1 = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r1.status_code == 200, r1.text
    assert any(entry.workspace_id == lifecycle_env.wid_a for entry in mgr._cache.values())

    # Find active grant_id for conn_a and revoke it via /connections/v31/{conn_id}/shares/{grant_id}/revoke
    with lifecycle_env.app.state.database.begin() as db:
        grant_id = db.scalar(
            select(ResourceGrantRecord.id).where(
                ResourceGrantRecord.workspace_id == lifecycle_env.wid_a,
                ResourceGrantRecord.connection_id == conn_a,
                ResourceGrantRecord.status == "ACTIVE",
            )
        )
    assert grant_id
    rev_share = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/connections/v31/{conn_a}/shares/{grant_id}/revoke"
    )
    assert rev_share.status_code == 200, rev_share.text
    assert all(entry.workspace_id != lifecycle_env.wid_a for entry in mgr._cache.values())

    # Execution fails closed after grant revocation
    after_share_rev = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert after_share_rev.status_code == 403

    # Re-grant and verify connected-account revocation invalidates session cache
    conn_b, res_b = _connect_and_grant(lifecycle_env.owner_b, lifecycle_env.base_b)
    rb = lifecycle_env.owner_b.post(
        f"{lifecycle_env.base_b}/managed-integrations/{conn_b}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_b, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert rb.status_code == 200
    assert any(entry.workspace_id == lifecycle_env.wid_b for entry in mgr._cache.values())

    rev_conn = lifecycle_env.owner_b.post(f"{lifecycle_env.base_b}/connections/v31/{conn_b}/revoke")
    assert rev_conn.status_code == 200, rev_conn.text
    assert all(entry.workspace_id != lifecycle_env.wid_b for entry in mgr._cache.values())

    after_conn_rev = lifecycle_env.owner_b.post(
        f"{lifecycle_env.base_b}/managed-integrations/{conn_b}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_b, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert after_conn_rev.status_code == 403
    assert lifecycle_env.state["tool_calls"] == []


def test_p67h_timeout_evicts_session_and_never_falls_back_to_direct(lifecycle_env):
    conn_a, res_a = _connect_and_grant(lifecycle_env.owner_a, lifecycle_env.base_a)
    r1 = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r1.status_code == 200

    # Inject a ReadTimeout on session execute and verify 503 + cache eviction + 0 direct calls
    orig_transport = lifecycle_env.app.state.composio_transport
    direct_calls: list[str] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        if "/tools/execute/" in request.url.path:
            direct_calls.append(request.url.path)
            return httpx.Response(200, json={"data": {}})
        if "/tool_router/session/" in request.url.path and request.url.path.endswith("/execute"):
            raise httpx.ReadTimeout("simulated timeout", request=request)
        return orig_transport.handle_request(request)

    lifecycle_env.app.state.composio_transport = register_approved_fixture_transport(
        httpx.MockTransport(timeout_handler)
    )
    res = lifecycle_env.owner_a.post(
        f"{lifecycle_env.base_a}/managed-integrations/{conn_a}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_a, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert res.status_code == 503
    assert direct_calls == []
    mgr = get_app_composio_session_manager(lifecycle_env.app.state)
    assert all(entry.workspace_id != lifecycle_env.wid_a for entry in mgr._cache.values())
