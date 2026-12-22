"""P6.7J authorization epoch integrity, failure semantics, and production security closure tests."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from foundation import app as application
from foundation.store import ResourceGrantRecord
from foundation.v3.composio_adapter import (
    BoundExecutionIdentity,
    ComposioSessionAdapter,
    ComposioSessionManager,
    ComposioUnavailable,
    _ACTIVE_BOUND_IDENTITY,
    build_stateful_composio_harness,
    composio_user_id,
    get_app_composio_session_manager,
)

API = "/api/v1"
PASSWORD = "disposable-p6-7j-password"
ORIGIN = {"Origin": application.ORIGIN}


@pytest.fixture
def epoch_env(tmp_path, monkeypatch):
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

    app = application.create_app(f"sqlite:///{(tmp_path / 'p6_7j.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport

    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner:
        assert owner.post(API + "/auth/register", json={"email": "p67j@example.test", "password": PASSWORD}).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "P6-7J Epoch Workspace"}).json()["id"]
        yield SimpleNamespace(app=app, owner=owner, wid=wid, base=f"{API}/workspaces/{wid}", state=state)


def _connect_and_grant(client: TestClient, base: str) -> tuple[str, str]:
    link = client.post(
        f"{base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link.status_code == 201
    comp = client.post(f"{base}/managed-integrations/attempts/{link.json()['attempt_id']}/complete")
    assert comp.status_code == 200
    conn_id = comp.json()["connection_id"]
    grant = client.post(
        f"{base}/managed-integrations/{conn_id}/repositories/grant",
        json={"repository_full_name": "fixture/repository"},
    )
    assert grant.status_code == 201
    return conn_id, grant.json()["resource_id"]


def test_p67j_epoch_uniqueness_across_grant_revoke_regrant_and_reconnect(epoch_env):
    """Every authorization state transition produces a distinct, monotonic epoch and new session."""
    conn_id, res_id = _connect_and_grant(epoch_env.owner, epoch_env.base)
    mgr = get_app_composio_session_manager(epoch_env.app.state)

    r1 = epoch_env.owner.post(
        f"{epoch_env.base}/managed-integrations/{conn_id}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_id, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r1.status_code == 200
    sid1 = r1.json()["session_id"]
    epoch1 = next(iter(mgr._cache.values())).state_epoch

    # Revoke grant -> execution fails closed
    with epoch_env.app.state.database.begin() as db:
        grant_id = db.scalar(
            select(ResourceGrantRecord.id).where(
                ResourceGrantRecord.workspace_id == epoch_env.wid,
                ResourceGrantRecord.connection_id == conn_id,
                ResourceGrantRecord.status == "ACTIVE",
            )
        )
    assert epoch_env.owner.post(f"{epoch_env.base}/connections/v31/{conn_id}/shares/{grant_id}/revoke").status_code == 200

    # Re-grant same repository -> must produce a distinct epoch (even within same second) and a fresh session
    regrant = epoch_env.owner.post(
        f"{epoch_env.base}/managed-integrations/{conn_id}/repositories/grant",
        json={"repository_full_name": "fixture/repository"},
    )
    assert regrant.status_code == 201
    new_res_id = regrant.json()["resource_id"]

    r2 = epoch_env.owner.post(
        f"{epoch_env.base}/managed-integrations/{conn_id}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": new_res_id, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r2.status_code == 200
    sid2 = r2.json()["session_id"]
    epoch2 = next(iter(mgr._cache.values())).state_epoch
    assert epoch2 != epoch1
    assert sid2 != sid1

    # Revoke connection and reconnect -> distinct epoch & fresh session
    assert epoch_env.owner.post(f"{epoch_env.base}/connections/v31/{conn_id}/revoke").status_code == 200
    conn2, res2 = _connect_and_grant(epoch_env.owner, epoch_env.base)
    r3 = epoch_env.owner.post(
        f"{epoch_env.base}/managed-integrations/{conn2}/execute",
        json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res2, "arguments": {"owner": "fixture", "repo": "repository"}},
    )
    assert r3.status_code == 200
    sid3 = r3.json()["session_id"]
    epoch3 = next(iter(mgr._cache.values())).state_epoch
    assert epoch3 not in {epoch1, epoch2}
    assert sid3 not in {sid1, sid2}
    assert epoch_env.state["tool_calls"] == []


def test_p67j_database_outage_in_epoch_check_fails_closed_and_evicts_session():
    """If DB state cannot be read during epoch verification, fail closed (503/ComposioUnavailable) and evict."""
    transport, state = build_stateful_composio_harness()
    fail_db = [False]

    def epoch_fn(_ws: str, _acc: str) -> str:
        if fail_db[0]:
            raise OperationalError("SELECT 1", {}, Exception("db connection lost"))
        return "epoch_ok"

    mgr = ComposioSessionManager()
    adapter = ComposioSessionAdapter(
        api_key="k",
        transport=transport,
        execution_mode="session",
        session_manager=mgr,
        state_epoch_fn=epoch_fn,
    )
    link = adapter.create_connect_link(workspace_id="ws-db", user_id="u-db", callback_url="https://app.example.test/cb")
    acc_id = link["pending_account_id"]
    state["accounts"][acc_id]["repositories"] = [{"repository_id": 31, "full_name": "fixture/repository"}]

    # Warm session while DB is healthy
    adapter.execute_governed_tool(
        workspace_id="ws-db",
        user_id="u-db",
        connected_account_id=acc_id,
        tool_slug="GITHUB_GET_A_REPOSITORY",
        arguments={"owner": "fixture", "repo": "repository"},
        authorized_repository_full_name="fixture/repository",
        expected_repository_id=31,
    )
    assert len(mgr._cache) == 1
    calls_before = len(state["session_calls"])

    # Simulate DB outage at pre-execute epoch check
    fail_db[0] = True
    bound = BoundExecutionIdentity(
        workspace_id="ws-db",
        user_id="u-db",
        composio_user_id=composio_user_id("ws-db", "u-db"),
        connected_account_id=acc_id,
        toolkit="github",
        external_account_id="gh_composio_101",
        repository_id=31,
        repository_full_name="fixture/repository",
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    tok = _ACTIVE_BOUND_IDENTITY.set(bound)
    try:
        with pytest.raises(ComposioUnavailable):
            adapter._execute_tool_raw(
                expected_entity=bound.composio_user_id,
                connected_account_id=acc_id,
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok)

    assert len(state["session_calls"]) == calls_before
    assert state["tool_calls"] == []
    assert mgr._cache == {}
