"""P6.7I distributed session consistency, concurrency, and in-flight revocation assurance."""
from __future__ import annotations

import concurrent.futures
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import ResourceGrantRecord
from foundation.v3.composio_adapter import (
    BoundExecutionIdentity,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioSessionManager,
    _ACTIVE_BOUND_IDENTITY,
    build_stateful_composio_harness,
    composio_user_id,
    get_app_composio_session_manager,
    register_approved_fixture_transport,
)

API = "/api/v1"
PASSWORD = "disposable-p6-7i-password"
ORIGIN = {"Origin": application.ORIGIN}


def test_p67i_concurrent_session_creation_single_flight_no_duplicates():
    """Simultaneous requests for the same scope must create exactly one vendor session."""
    transport, state = build_stateful_composio_harness(repo_full_name="org/repo", repository_id=77)
    create_count = 0
    count_lock = threading.Lock()
    orig_handle = transport.handle_request

    def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal create_count
        if request.method == "POST" and request.url.path.endswith("/tool_router/session"):
            time.sleep(0.03)
            with count_lock:
                create_count += 1
        return orig_handle(request)

    mgr = ComposioSessionManager()
    adapter = ComposioSessionAdapter(
        api_key="k",
        transport=register_approved_fixture_transport(httpx.MockTransport(counting_handler)),
        execution_mode="session",
        session_manager=mgr,
    )
    link = adapter.create_connect_link(
        workspace_id="ws-sf",
        user_id="u-sf",
        callback_url="https://app.example.test/cb",
    )
    acc_id = link["pending_account_id"]
    state["accounts"][acc_id]["repositories"] = [{"repository_id": 77, "full_name": "org/repo"}]

    def _run(_i: int) -> str:
        res = adapter.execute_governed_tool(
            workspace_id="ws-sf",
            user_id="u-sf",
            connected_account_id=acc_id,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "org", "repo": "repo"},
            authorized_repository_full_name="org/repo",
            expected_repository_id=77,
        )
        return res["session_id"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        sids = list(pool.map(_run, range(8)))

    assert create_count == 1
    assert len(set(sids)) == 1
    assert state["tool_calls"] == []


def test_p67i_multi_worker_shared_db_revocation_and_halt_propagation(tmp_path, monkeypatch):
    """Worker B revoking or halting in shared DB must invalidate Worker A's stale local cache."""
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

    db_url = f"sqlite:///{(tmp_path / 'p6_7i_shared.sqlite3').as_posix()}"
    transport, state = build_stateful_composio_harness()

    worker_a = application.create_app(db_url)
    worker_b = application.create_app(db_url)
    worker_a.state.composio_transport = transport
    worker_b.state.composio_transport = transport

    with (
        TestClient(worker_a, headers=ORIGIN, raise_server_exceptions=False) as client_a,
        TestClient(worker_b, headers=ORIGIN, raise_server_exceptions=False) as client_b,
    ):
        assert client_a.post(API + "/auth/register", json={"email": "p67i@example.test", "password": PASSWORD}).status_code == 201
        assert client_b.post(API + "/auth/login", json={"email": "p67i@example.test", "password": PASSWORD}).status_code == 200
        wid = client_a.post(API + "/workspaces", json={"name": "P6-7I Shared DB Workspace"}).json()["id"]
        base = f"{API}/workspaces/{wid}"

        link = client_a.post(
            f"{base}/managed-integrations/github/connect-link",
            json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
        )
        assert link.status_code == 201
        comp = client_a.post(f"{base}/managed-integrations/attempts/{link.json()['attempt_id']}/complete")
        assert comp.status_code == 200
        conn_id = comp.json()["connection_id"]
        grant = client_a.post(
            f"{base}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "fixture/repository"},
        )
        assert grant.status_code == 201
        res_id = grant.json()["resource_id"]

        # Worker A executes and caches session locally in worker_a.state
        r_a = client_a.post(
            f"{base}/managed-integrations/{conn_id}/execute",
            json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_id, "arguments": {"owner": "fixture", "repo": "repository"}},
        )
        assert r_a.status_code == 200
        mgr_a = get_app_composio_session_manager(worker_a.state)
        mgr_b = get_app_composio_session_manager(worker_b.state)
        assert mgr_a is not mgr_b
        assert len(mgr_a._cache) == 1
        assert len(mgr_b._cache) == 0

        # Worker B triggers emergency halt in shared DB (only worker_b's local manager is directly invalidated)
        halt = client_b.put(f"{base}/control", json={"kill_switch_state": "emergency_halt", "max_autonomy": "L0"})
        assert halt.status_code == 200

        # Worker A still had its local cache entry until its next call; Worker A MUST fail closed & never execute
        calls_before = len(state["session_calls"])
        blocked_a = client_a.post(
            f"{base}/managed-integrations/{conn_id}/execute",
            json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_id, "arguments": {"owner": "fixture", "repo": "repository"}},
        )
        assert blocked_a.status_code in (403, 423)
        assert len(state["session_calls"]) == calls_before
        assert state["tool_calls"] == []

        # Lift halt on Worker B, then revoke share grant on Worker B -> Worker A's stale epoch must miss & fail closed
        unhalt = client_b.put(f"{base}/control", json={"kill_switch_state": "normal", "max_autonomy": "L2"})
        assert unhalt.status_code == 200

        with worker_b.state.database.begin() as db:
            grant_id = db.scalar(
                select(ResourceGrantRecord.id).where(
                    ResourceGrantRecord.workspace_id == wid,
                    ResourceGrantRecord.connection_id == conn_id,
                    ResourceGrantRecord.status == "ACTIVE",
                )
            )
        rev_b = client_b.post(f"{base}/connections/v31/{conn_id}/shares/{grant_id}/revoke")
        assert rev_b.status_code == 200

        calls_before_rev = len(state["session_calls"])
        blocked_after_rev = client_a.post(
            f"{base}/managed-integrations/{conn_id}/execute",
            json={"tool_slug": "GITHUB_GET_A_REPOSITORY", "resource_id": res_id, "arguments": {"owner": "fixture", "repo": "repository"}},
        )
        assert blocked_after_rev.status_code == 403
        assert len(state["session_calls"]) == calls_before_rev
        assert state["tool_calls"] == []


def test_p67i_inflight_epoch_bump_blocks_vendor_post_and_evicts_session():
    """If state epoch changes after session acquisition and before vendor POST, execution aborts."""
    transport, state = build_stateful_composio_harness()
    epoch_val = ["v1"]

    def epoch_fn(_ws: str, _acc: str) -> str:
        return epoch_val[0]

    mgr = ComposioSessionManager()
    adapter = ComposioSessionAdapter(
        api_key="k",
        transport=transport,
        execution_mode="session",
        session_manager=mgr,
        state_epoch_fn=epoch_fn,
    )
    link = adapter.create_connect_link(workspace_id="ws-in", user_id="u-in", callback_url="https://app.example.test/cb")
    acc_id = link["pending_account_id"]
    state["accounts"][acc_id]["repositories"] = [{"repository_id": 31, "full_name": "fixture/repository"}]

    # Acquire session under v1
    entry = adapter._get_or_create_session(
        workspace_id="ws-in",
        user_id="u-in",
        expected_entity=composio_user_id("ws-in", "u-in"),
        connected_account_id=acc_id,
    )
    assert entry.state_epoch == "v1"

    # Simulate concurrent state change right before _execute_tool_raw fires
    orig_get_or_create = adapter._get_or_create_session

    def _bumped_get_or_create(**kwargs):
        res = orig_get_or_create(**kwargs)
        epoch_val[0] = "v2_revoked"
        return res

    adapter._get_or_create_session = _bumped_get_or_create  # type: ignore[method-assign]

    bound = BoundExecutionIdentity(
        workspace_id="ws-in",
        user_id="u-in",
        composio_user_id=composio_user_id("ws-in", "u-in"),
        connected_account_id=acc_id,
        toolkit="github",
        external_account_id="gh_composio_101",
        repository_id=31,
        repository_full_name="fixture/repository",
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    tok = _ACTIVE_BOUND_IDENTITY.set(bound)
    try:
        with pytest.raises(ComposioDenied):
            adapter._execute_tool_raw(
                expected_entity=bound.composio_user_id,
                connected_account_id=acc_id,
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok)

    assert state["session_calls"] == []
    assert state["tool_calls"] == []
    assert mgr._cache == {}
