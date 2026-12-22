"""M42-C WP-6A fail-closed live execution mode and session dispatch tests."""
from __future__ import annotations

import httpx
import pytest

import foundation.app as application
from foundation.v3.composio_adapter import (
    LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED,
    LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING,
    LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    build_stateful_composio_harness,
    register_approved_fixture_transport,
    validate_managed_execution_startup,
)


class _RecordingTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.methods_and_paths: list[tuple[str, str]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.methods_and_paths.append((request.method, request.url.path))
        return self.inner.handle_request(request)


def _forbidden_http(*args, **kwargs):
    raise AssertionError("live HTTP client must not be constructed while fail-closed gate is active")


def test_validate_managed_execution_startup_live_requires_explicit_session():
    for environ in (
        {},
        {"COMPOSIO_API_KEY": "k"},
        {"COMPOSIO_EXECUTION_MODE": ""},
        {"COMPOSIO_EXECUTION_MODE": "direct"},
        {"COMPOSIO_EXECUTION_MODE": "invalid"},
    ):
        with pytest.raises(ComposioDenied):
            validate_managed_execution_startup(production=False, environ=environ, live=True)

    accepted = validate_managed_execution_startup(
        production=False,
        environ={"COMPOSIO_EXECUTION_MODE": "session"},
        live=True,
    )
    assert accepted.execution_mode == "session"
    assert accepted.explicitly_configured is True
    assert accepted.invalid_mode is False
    assert accepted.production is False

    accepted_prod = validate_managed_execution_startup(
        production=True,
        environ={"COMPOSIO_EXECUTION_MODE": " SESSION ", "COMPOSIO_API_KEY": "k"},
        live=True,
    )
    assert accepted_prod.execution_mode == "session"
    assert accepted_prod.production_guard_active is True


def test_live_adapter_unset_and_direct_modes_fail_closed_before_http(monkeypatch):
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.setattr(httpx, "Client", _forbidden_http)

    adapter = ComposioSessionAdapter(api_key="live-key", transport=None)
    assert adapter.live_boundary is True
    assert adapter.execution_mode == "direct"
    preflight = adapter.inspect_live_qualification_preflight()
    assert preflight["live_qualification_permitted"] is False
    assert preflight["execution_mode_live_permitted"] is False
    assert LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED in preflight["blocked_codes"]
    with pytest.raises(ComposioDenied) as exc:
        adapter.create_session(workspace_id="ws_1", user_id="user_1")
    assert "COMPOSIO_EXECUTION_MODE=session" in str(exc.value)
    with pytest.raises(ComposioDenied):
        adapter._client()

    direct = ComposioSessionAdapter(api_key="live-key", transport=None, execution_mode="direct")
    assert direct.live_boundary is True
    with pytest.raises(ComposioDenied):
        direct.create_session(workspace_id="ws_1", user_id="user_1")

    with pytest.raises(ComposioDenied):
        ComposioSessionAdapter(api_key="live-key", transport=None, execution_mode="not-a-mode")


def test_live_adapter_no_key_preserves_unconfigured_unavailable_boundary(monkeypatch):
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.setattr(httpx, "Client", _forbidden_http)

    adapter = ComposioSessionAdapter(transport=None)
    with pytest.raises(ComposioUnavailable):
        adapter.create_session(workspace_id="ws_1", user_id="user_1")


def test_live_adapter_explicit_session_passes_mode_gate_and_fails_on_unproven_boundaries(monkeypatch):
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.setattr(httpx, "Client", _forbidden_http)

    adapter = ComposioSessionAdapter(api_key="live-key", transport=None, execution_mode="session")
    preflight = adapter.inspect_live_qualification_preflight()
    assert preflight["execution_mode_live_permitted"] is True
    assert preflight["live_qualification_permitted"] is False
    assert LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED not in preflight["blocked_codes"]
    assert LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING in preflight["blocked_codes"]
    assert LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED in preflight["blocked_codes"]

    with pytest.raises(ComposioDenied) as exc:
        adapter.create_session(workspace_id="ws_1", user_id="user_1")
    assert LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED in str(exc.value)

    with pytest.raises(ComposioDenied) as exc_binding:
        adapter.execute_governed_tool(
            workspace_id="ws_1",
            user_id="user_1",
            connected_account_id="ca_live_fixture",
            tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            arguments={"owner": "org", "repo": "repo", "per_page": 3},
            authorized_repository_full_name="org/repo",
            expected_repository_id=77,
        )
    assert LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING in str(exc_binding.value)


def test_session_execution_path_never_dispatches_direct_tools_execute(monkeypatch):
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    inner_transport, state = build_stateful_composio_harness(
        repo_full_name="org/repo", repository_id=77
    )
    recorder = register_approved_fixture_transport(_RecordingTransport(inner_transport))
    adapter = ComposioSessionAdapter(api_key="k", transport=recorder, execution_mode="session")
    # Fixture transport remains intentionally scoped and never a live boundary.
    assert adapter.live_boundary is False
    assert adapter.execution_mode == "session"

    link = adapter.create_connect_link(
        workspace_id="ws-a",
        user_id="u-1",
        callback_url="https://app.example.test/callback",
    )
    acc_id = link["pending_account_id"]
    state["accounts"][acc_id]["repositories"] = [
        {"repository_id": 77, "full_name": "org/repo"}
    ]

    result = adapter.execute_governed_tool(
        workspace_id="ws-a",
        user_id="u-1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "org", "repo": "repo", "per_page": 3},
        authorized_repository_full_name="org/repo",
        expected_repository_id=77,
    )
    assert result["execution_mode"] == "session"
    assert result["session_id"].startswith("csess_ctrl_")
    assert state["tool_calls"] == []

    paths = [path for _method, path in recorder.methods_and_paths]
    assert any(path.endswith("/tool_router/session") for path in paths)
    assert any("/tool_router/session/" in path and path.endswith("/execute") for path in paths)
    assert not any("/tools/execute/" in path for path in paths)


def test_fixture_transport_default_mode_remains_explicitly_scoped(monkeypatch):
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    transport, _state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(api_key="k", transport=transport)
    assert adapter.live_boundary is False
    assert adapter.execution_mode == "direct"
    preflight = adapter.inspect_live_qualification_preflight()
    assert preflight["live_boundary"] is False
    assert preflight["execution_mode_live_permitted"] is True
    assert preflight["live_qualification_permitted"] is False


@pytest.mark.parametrize(
    ("persistence", "expected_scope"),
    (("production", "production"), ("local", "live_execution")),
)
@pytest.mark.parametrize(
    ("mode", "expected_reason"),
    (
        (None, "direct_execution_blocked"),
        ("direct", "direct_execution_blocked"),
        ("invalid-mode", "invalid_execution_mode"),
    ),
)
def test_create_app_live_api_key_rejects_missing_direct_or_invalid_mode_before_database(
    tmp_path,
    monkeypatch,
    persistence,
    expected_scope,
    mode,
    expected_reason,
):
    if persistence == "production":
        monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
        monkeypatch.setenv("MERCURIVOPS_DATABASE", f"sqlite:///{(tmp_path / 'prod-live.sqlite3').as_posix()}")
    else:
        monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
        monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.setenv("COMPOSIO_API_KEY", "controlled-live-key")
    monkeypatch.delenv("COMPOSIO_BREAK_GLASS_DIRECT_ACK", raising=False)
    if mode is None:
        monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    else:
        monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", mode)

    def fail_database(url=None):
        raise AssertionError("database must not be opened when live startup guard rejects")

    monkeypatch.setattr(application, "database", fail_database)
    with pytest.raises(application.PersistenceUnavailable) as exc:
        application.create_app()
    assert expected_reason in str(exc.value)
    assert expected_scope in str(exc.value)
    assert "controlled-live-key" not in str(exc.value)


def test_create_app_live_api_key_accepts_explicit_session_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.setenv("COMPOSIO_API_KEY", "controlled-live-key")
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    monkeypatch.delenv("COMPOSIO_BREAK_GLASS_DIRECT_ACK", raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'live-session.sqlite3').as_posix()}")
    assert app.state.managed_execution_mode == "session"
    assert app.state.managed_execution_configured is True
    assert app.state.managed_execution_startup.invalid_mode is False
