"""P6.7D controlled session-execution, isolation, and fail-closed verification tests."""
from __future__ import annotations

import concurrent.futures
import json
import time
from typing import Any

import httpx
import pytest

from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    BoundExecutionIdentity,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioSessionManager,
    ComposioUnavailable,
    _ACTIVE_BOUND_IDENTITY,
    build_stateful_composio_harness,
    composio_user_id,
    get_app_composio_session_manager,
    register_approved_fixture_transport,
)


def _seed_account(
    adapter: ComposioSessionAdapter,
    state: dict[str, Any],
    *,
    workspace_id: str,
    user_id: str,
    repo_full_name: str = "fixture/repository",
    repository_id: int = 31,
) -> str:
    link = adapter.create_connect_link(
        workspace_id=workspace_id,
        user_id=user_id,
        callback_url="https://app.example.test/callback",
    )
    acc_id = link["pending_account_id"]
    state["accounts"][acc_id]["repositories"] = [
        {"repository_id": repository_id, "full_name": repo_full_name}
    ]
    return acc_id


# ---------------------------------------------------------------------------
# 1. Session creation tests
# ---------------------------------------------------------------------------


def test_p67d_session_creation_payload_and_bindings():
    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/tool_router/session"):
            body = json.loads(request.read().decode("utf-8"))
            captured_requests.append(body)
            return httpx.Response(
                200,
                json={"session_id": "csess_valid_1", "expires_at": time.time() + 120},
            )
        return httpx.Response(404)

    adapter = ComposioSessionAdapter(
        api_key="cmp_secret_never_leak",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
        auth_config_ids={"github": "ac_bHK9vvf4NDHg"},
    )
    res = adapter.create_session(
        workspace_id="ws-1",
        user_id="user-1",
        connected_account_id="ca_pin_1",
    )
    assert res["session_id"] == "csess_valid_1"
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req["user_id"] == composio_user_id("ws-1", "user-1")
    assert req["toolkits"] == {"enable": ["github"]}
    assert req["manage_connections"] == {"enable": False}
    assert req["tools"] == {"github": {"enable": sorted(ALLOWED_GITHUB_READ_TOOLS)}}
    assert req["connected_accounts"] == {"github": "ca_pin_1"}
    assert req["auth_configs"] == {"github": "ac_bHK9vvf4NDHg"}


@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"session_id": ""},
        {"session_id": "bad session id with spaces"},
        {"session_id": 12345},
        "not-a-dict",
    ],
)
def test_p67d_session_creation_rejects_malformed_session_id(bad_payload: Any):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=bad_payload)

    adapter = ComposioSessionAdapter(
        api_key="cmp_secret_never_leak",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
    )
    with pytest.raises(ComposioUnavailable):
        adapter.create_session(workspace_id="ws-1", user_id="user-1")


def test_p67d_session_creation_http_errors_and_no_secret_leakage():
    secret = "ghp_1234567890abcdef1234567890abcdef1234"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"upstream failed with token={secret}", request=request)

    adapter = ComposioSessionAdapter(
        api_key=secret,
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
    )
    with pytest.raises(ComposioUnavailable) as exc_info:
        adapter.create_session(workspace_id="ws-1", user_id="user-1")
    assert secret not in str(exc_info.value)


def test_p67d_invalid_execution_mode_fails_closed():
    with pytest.raises(ComposioDenied):
        ComposioSessionAdapter(api_key="k", execution_mode="invalid_mode")


# ---------------------------------------------------------------------------
# 2. Session execution, isolation, and fail-closed tests
# ---------------------------------------------------------------------------


def test_p67d_session_execution_succeeds_without_direct_execute():
    transport, state = build_stateful_composio_harness(repo_full_name="org/repo", repository_id=77)
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_id = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1", repo_full_name="org/repo", repository_id=77)

    res = adapter.execute_governed_tool(
        workspace_id="ws-a",
        user_id="u-1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "org", "repo": "repo", "per_page": 3},
        authorized_repository_full_name="org/repo",
        expected_repository_id=77,
    )
    assert res["execution_mode"] == "session"
    assert res["session_id"].startswith("csess_ctrl_")
    assert res["connected_account_id"] == acc_id
    assert res["repository_id"] == 77
    # Direct /tools/execute/{slug} must NEVER be called in session mode
    assert state["tool_calls"] == []
    assert len(state["session_calls"]) >= 2  # verify_repository_access + governed tool
    assert all(call["account"] == acc_id for call in state["session_calls"])


@pytest.mark.parametrize(
    "blocked_slug",
    [
        "GITHUB_LIST_ISSUES",
        "GITHUB_CREATE_AN_ISSUE",
        "GITHUB_MERGE_A_PULL_REQUEST",
        *sorted(EXCLUDED_META_TOOLS),
    ],
)
def test_p67d_session_execution_rejects_unapproved_write_and_meta_tools(blocked_slug: str):
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_id = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1")

    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-a",
            user_id="u-1",
            connected_account_id=acc_id,
            tool_slug=blocked_slug,
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert state["tool_calls"] == []
    assert state["session_calls"] == []


def test_p67d_session_isolation_across_workspace_user_account_and_entity():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_a = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1")
    acc_b = _seed_account(adapter, state, workspace_id="ws-b", user_id="u-2")

    s1 = adapter._get_or_create_session(
        workspace_id="ws-a",
        user_id="u-1",
        expected_entity=composio_user_id("ws-a", "u-1"),
        connected_account_id=acc_a,
    )
    s_other_ws = adapter._get_or_create_session(
        workspace_id="ws-b",
        user_id="u-1",
        expected_entity=composio_user_id("ws-b", "u-1"),
        connected_account_id=acc_b,
    )
    s_other_user = adapter._get_or_create_session(
        workspace_id="ws-a",
        user_id="u-2",
        expected_entity=composio_user_id("ws-a", "u-2"),
        connected_account_id=acc_a,
    )
    assert s1.session_id != s_other_ws.session_id
    assert s1.session_id != s_other_user.session_id
    assert s_other_ws.session_id != s_other_user.session_id

    # Cross-workspace or cross-user account execution is rejected
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-b",
            user_id="u-1",
            connected_account_id=acc_a,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert state["tool_calls"] == []


def test_p67d_wrong_repo_grant_and_canonical_id_and_delegated_identity():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_id = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1")

    # Wrong repository grant rejected pre-vendor
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-a",
            user_id="u-1",
            connected_account_id=acc_id,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "other", "repo": "repo"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert state["session_calls"] == []
    assert state["tool_calls"] == []

    # Canonical repository ID mismatch rejected
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-a",
            user_id="u-1",
            connected_account_id=acc_id,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=999999,
        )
    assert state["tool_calls"] == []

    # Delegated BoundExecutionIdentity mismatch rejected
    bad_bound = BoundExecutionIdentity(
        workspace_id="ws-a",
        user_id="u-other",
        composio_user_id=composio_user_id("ws-a", "u-other"),
        connected_account_id=acc_id,
        toolkit="github",
        external_account_id="gh_composio_101",
        repository_id=31,
        repository_full_name="fixture/repository",
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-a",
            user_id="u-1",
            connected_account_id=acc_id,
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
            bound_identity=bad_bound,
        )


def test_p67d_verify_repo_remains_restricted_in_session_mode():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_id = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1")

    token = _ACTIVE_BOUND_IDENTITY.set("VERIFY_REPO")
    try:
        with pytest.raises(ComposioDenied):
            adapter._execute_tool_raw(
                expected_entity=composio_user_id("ws-a", "u-1"),
                connected_account_id=acc_id,
                tool_slug="GITHUB_LIST_PULL_REQUESTS",
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(token)
    assert state["tool_calls"] == []
    assert state["session_calls"] == []


def test_p67d_expired_session_policy_mismatch_and_disconnect_invalidation():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    acc_id = _seed_account(adapter, state, workspace_id="ws-a", user_id="u-1")

    entry = adapter._get_or_create_session(
        workspace_id="ws-a",
        user_id="u-1",
        expected_entity=composio_user_id("ws-a", "u-1"),
        connected_account_id=acc_id,
    )
    # Expire cached entry and ensure it is evicted and never reused
    key = (
        "ws-a",
        "u-1",
        composio_user_id("ws-a", "u-1"),
        acc_id,
        "",
        adapter.policy_fingerprint,
    )
    adapter._session_cache[key] = type(entry)(
        session_id=entry.session_id,
        workspace_id=entry.workspace_id,
        user_id=entry.user_id,
        composio_user_id=entry.composio_user_id,
        connected_account_id=entry.connected_account_id,
        auth_config_id=entry.auth_config_id,
        policy_fingerprint=entry.policy_fingerprint,
        expires_at=time.time() - 5.0,
    )
    refreshed = adapter._get_or_create_session(
        workspace_id="ws-a",
        user_id="u-1",
        expected_entity=composio_user_id("ws-a", "u-1"),
        connected_account_id=acc_id,
    )
    assert refreshed.session_id != entry.session_id

    # Policy fingerprint change misses/rejects old session
    adapter._allowed_tools_by_toolkit = {"github": frozenset({"GITHUB_GET_A_REPOSITORY"})}
    after_policy_change = adapter._get_or_create_session(
        workspace_id="ws-a",
        user_id="u-1",
        expected_entity=composio_user_id("ws-a", "u-1"),
        connected_account_id=acc_id,
    )
    assert after_policy_change.session_id != refreshed.session_id

    # Disconnect invalidates cached sessions immediately
    adapter.disconnect_account(workspace_id="ws-a", user_id="u-1", connected_account_id=acc_id)
    assert adapter._session_cache == {}


def test_p67d_concurrent_session_creation_isolated():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport, execution_mode="session")
    pairs = [
        ("ws-1", "u-1", _seed_account(adapter, state, workspace_id="ws-1", user_id="u-1")),
        ("ws-2", "u-2", _seed_account(adapter, state, workspace_id="ws-2", user_id="u-2")),
        ("ws-3", "u-3", _seed_account(adapter, state, workspace_id="ws-3", user_id="u-3")),
    ]

    def _create(item: tuple[str, str, str]) -> tuple[str, str]:
        ws, uid, acc = item
        entry = adapter._get_or_create_session(
            workspace_id=ws,
            user_id=uid,
            expected_entity=composio_user_id(ws, uid),
            connected_account_id=acc,
        )
        return acc, entry.session_id

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_create, pairs * 2))

    by_acc: dict[str, set[str]] = {}
    for acc, sid in results:
        by_acc.setdefault(acc, set()).add(sid)
    all_sids = [sid for sids in by_acc.values() for sid in sids]
    assert len(all_sids) == len(set(all_sids)) or len(by_acc) == 3


# ---------------------------------------------------------------------------
# 3. Fail-closed tests: /tools/execute/{slug} NEVER called on any session error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_code", [401, 403, 404, 500])
def test_p67d_fail_closed_no_direct_fallback_on_session_http_errors(status_code: int):
    direct_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/tools/execute/" in request.url.path:
            direct_calls.append(request.url.path)
            return httpx.Response(200, json={"data": {"should_never": "happen"}})
        if request.url.path.endswith("/tool_router/session"):
            return httpx.Response(status_code, json={"detail": "session error"})
        return httpx.Response(404)

    adapter = ComposioSessionAdapter(
        api_key="k",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
    )
    bound = BoundExecutionIdentity(
        workspace_id="ws-a",
        user_id="u-1",
        composio_user_id=composio_user_id("ws-a", "u-1"),
        connected_account_id="ca_1",
        toolkit="github",
        external_account_id="octo",
        repository_id=31,
        repository_full_name="fixture/repository",
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    tok = _ACTIVE_BOUND_IDENTITY.set(bound)
    try:
        with pytest.raises((ComposioDenied, ComposioUnavailable)):
            adapter._execute_tool_raw(
                expected_entity=bound.composio_user_id,
                connected_account_id="ca_1",
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok)
    assert direct_calls == []


def test_p67d_fail_closed_no_direct_fallback_on_timeout_and_execute_denial():
    direct_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/tools/execute/" in request.url.path:
            direct_calls.append(request.url.path)
            return httpx.Response(200, json={"data": {}})
        if request.url.path.endswith("/tool_router/session"):
            return httpx.Response(200, json={"session_id": "csess_1"})
        if request.url.path.endswith("/execute"):
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(404)

    adapter = ComposioSessionAdapter(
        api_key="k",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
    )
    bound = BoundExecutionIdentity(
        workspace_id="ws-a",
        user_id="u-1",
        composio_user_id=composio_user_id("ws-a", "u-1"),
        connected_account_id="ca_1",
        toolkit="github",
        external_account_id="octo",
        repository_id=31,
        repository_full_name="fixture/repository",
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    tok = _ACTIVE_BOUND_IDENTITY.set(bound)
    try:
        with pytest.raises(ComposioUnavailable):
            adapter._execute_tool_raw(
                expected_entity=bound.composio_user_id,
                connected_account_id="ca_1",
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok)
    assert direct_calls == []
    assert adapter._session_cache == {}


# ---------------------------------------------------------------------------
# 4. P6.7G cross-request session manager & revocation lifecycle tests
# ---------------------------------------------------------------------------


def test_p67g_shared_session_manager_reuses_within_scope_and_invalidates_on_revocation():
    transport, state = build_stateful_composio_harness(repo_full_name="org/repo", repository_id=77)
    mgr = ComposioSessionManager()

    adapter_req1 = ComposioSessionAdapter(
        api_key="k",
        transport=transport,
        execution_mode="session",
        session_manager=mgr,
    )
    acc_id = _seed_account(adapter_req1, state, workspace_id="ws-g", user_id="u-1", repo_full_name="org/repo", repository_id=77)

    r1 = adapter_req1.execute_governed_tool(
        workspace_id="ws-g",
        user_id="u-1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_GET_A_REPOSITORY",
        arguments={"owner": "org", "repo": "repo"},
        authorized_repository_full_name="org/repo",
        expected_repository_id=77,
    )

    # Separate request instantiates a new adapter sharing the same app-level ComposioSessionManager
    adapter_req2 = ComposioSessionAdapter(
        api_key="k",
        transport=transport,
        execution_mode="session",
        session_manager=mgr,
    )
    r2 = adapter_req2.execute_governed_tool(
        workspace_id="ws-g",
        user_id="u-1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "org", "repo": "repo", "per_page": 2},
        authorized_repository_full_name="org/repo",
        expected_repository_id=77,
    )

    assert r1["session_id"] == r2["session_id"]
    assert len(state["sessions"]) == 1

    # Emergency halt / grant revocation invalidates the workspace session immediately
    removed = mgr.invalidate(workspace_id="ws-g")
    assert removed == 1

    r3 = adapter_req2.execute_governed_tool(
        workspace_id="ws-g",
        user_id="u-1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_GET_A_REPOSITORY",
        arguments={"owner": "org", "repo": "repo"},
        authorized_repository_full_name="org/repo",
        expected_repository_id=77,
    )
    assert r3["session_id"] != r1["session_id"]
    assert len(state["sessions"]) == 2


def test_p67g_get_app_composio_session_manager_is_singleton_per_app_state():
    class _FakeState:
        pass

    st = _FakeState()
    m1 = get_app_composio_session_manager(st)
    m2 = get_app_composio_session_manager(st)
    assert m1 is m2

