"""P6.7L production guardrails, observability, audit closure, and fail-closed decision tests."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.store import AuditEvent
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    BREAK_GLASS_ACK_ENV,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    build_stateful_composio_harness,
    composio_policy_fingerprint,
    composio_user_id,
    effective_execution_mode_label,
    get_app_composio_session_manager,
    register_approved_fixture_transport,
    validate_managed_execution_startup,
)
from foundation.v3.managed_observability import ManagedExecutionMetrics, get_app_managed_metrics

API = "/api/v1"
PASSWORD = "disposable-p6-7l-password"
ORIGIN = {"Origin": application.ORIGIN}


@pytest.fixture
def managed_env(tmp_path, monkeypatch):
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
    monkeypatch.delenv(BREAK_GLASS_ACK_ENV, raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'p6_7l.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport

    with TestClient(app, headers=ORIGIN) as owner:
        assert owner.post(
            API + "/auth/register", json={"email": "p67l@example.test", "password": PASSWORD}
        ).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "P6-7L Guardrail Workspace"}).json()["id"]
        yield SimpleNamespace(app=app, owner=owner, wid=wid, base=f"{API}/workspaces/{wid}", state=state)


def _connect_and_grant(client: TestClient, base: str) -> tuple[str, str]:
    link = client.post(
        f"{base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link.status_code == 201, link.text
    comp = client.post(f"{base}/managed-integrations/attempts/{link.json()['attempt_id']}/complete")
    assert comp.status_code == 200, comp.text
    conn_id = comp.json()["connection_id"]
    grant = client.post(
        f"{base}/managed-integrations/{conn_id}/repositories/grant",
        json={"repository_full_name": "fixture/repository"},
    )
    assert grant.status_code == 201, grant.text
    return conn_id, grant.json()["resource_id"]


def _audit_events(app, wid: str, action: str | None = None) -> list[AuditEvent]:
    with app.state.database() as db:
        query = select(AuditEvent).where(AuditEvent.workspace_id == wid)
        if action is not None:
            query = query.where(AuditEvent.action == action)
        return list(db.scalars(query.order_by(AuditEvent.id.asc())).all())


# ---------------------------------------------------------------------------
# F1 — Production startup guard and startup logging
# ---------------------------------------------------------------------------

def test_p67l_startup_guard_matrix():
    blocked = {"COMPOSIO_API_KEY": "controlled-key", "COMPOSIO_EXECUTION_MODE": "direct"}
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(production=True, environ=blocked)
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(production=True, environ={"COMPOSIO_API_KEY": "controlled-key"})
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(production=True, environ={"COMPOSIO_EXECUTION_MODE": "direct"})
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(production=True, environ={"COMPOSIO_EXECUTION_MODE": "bogus"})

    nonprod_invalid = validate_managed_execution_startup(production=False, environ={"COMPOSIO_EXECUTION_MODE": "bogus"})
    assert nonprod_invalid.execution_mode == "invalid"
    assert nonprod_invalid.invalid_mode is True
    assert nonprod_invalid.production_guard_active is False

    session_state = validate_managed_execution_startup(
        production=True,
        environ={"COMPOSIO_API_KEY": "controlled-key", "COMPOSIO_EXECUTION_MODE": "session"},
    )
    assert session_state.execution_mode == "session"
    assert session_state.production_guard_active is True
    assert session_state.invalid_mode is False

    unset_no_key = validate_managed_execution_startup(production=True, environ={})
    assert unset_no_key.execution_mode == "direct"
    assert unset_no_key.composio_configured is False

    ack_state = validate_managed_execution_startup(
        production=True,
        environ={**blocked, BREAK_GLASS_ACK_ENV: "INC-4242 / break glass!"},
    )
    assert ack_state.execution_mode == "direct"
    assert ack_state.production_guard_active is True
    assert ack_state.break_glass_ack.startswith("INC-4242")
    assert "!" not in ack_state.break_glass_ack


def test_p67l_effective_mode_label_never_raises(monkeypatch):
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "not-a-valid-mode")
    assert effective_execution_mode_label() == "invalid"
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "SESSION")
    assert effective_execution_mode_label() == "session"


def test_p67l_create_app_production_blocks_direct_before_database(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "direct")
    monkeypatch.setenv("COMPOSIO_API_KEY", "controlled-prod-secret-value")
    monkeypatch.setenv("MERCURIVOPS_DATABASE", f"sqlite:///{(tmp_path / 'prod.sqlite3').as_posix()}")
    monkeypatch.delenv(BREAK_GLASS_ACK_ENV, raising=False)

    def fail_database(url=None):
        raise AssertionError("database must not be opened when the production guard rejects")

    monkeypatch.setattr(application, "database", fail_database)
    with caplog.at_level(logging.CRITICAL, logger=application.logger.name):
        with pytest.raises(application.PersistenceUnavailable) as exc:
            application.create_app()
    assert "direct_execution_blocked" in str(exc.value)
    assert "controlled-prod-secret-value" not in caplog.text
    assert "controlled-prod-secret-value" not in str(exc.value)
    assert "managed_execution_startup_blocked" in caplog.text


def test_p67l_create_app_production_blocks_invalid_mode(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "invalid-mode-value")
    monkeypatch.setenv("MERCURIVOPS_DATABASE", f"sqlite:///{(tmp_path / 'prod-invalid.sqlite3').as_posix()}")

    def fail_database(url=None):
        raise AssertionError("database must not be opened when the production guard rejects")

    monkeypatch.setattr(application, "database", fail_database)
    with caplog.at_level(logging.CRITICAL, logger=application.logger.name):
        with pytest.raises(application.PersistenceUnavailable) as exc:
            application.create_app()
    assert "invalid_execution_mode" in str(exc.value)
    assert "managed_execution_startup_blocked" in caplog.text


def test_p67l_create_app_production_guard_allows_session_and_unset_no_key(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv(BREAK_GLASS_ACK_ENV, raising=False)
    monkeypatch.setenv("MERCURIVOPS_DATABASE", f"sqlite:///{(tmp_path / 'prod-postgres-check.sqlite3').as_posix()}")

    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    with caplog.at_level(logging.CRITICAL, logger=application.logger.name):
        with pytest.raises(application.PersistenceUnavailable) as exc:
            application.create_app()
    assert "PostgreSQL" in str(exc.value)
    assert "managed_execution_startup_blocked" not in caplog.text

    caplog.clear()
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    with caplog.at_level(logging.CRITICAL, logger=application.logger.name):
        with pytest.raises(application.PersistenceUnavailable) as exc:
            application.create_app()
    assert "PostgreSQL" in str(exc.value)
    assert "managed_execution_startup_blocked" not in caplog.text


def test_p67l_startup_log_is_structured_without_secrets(tmp_path, monkeypatch, caplog):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    monkeypatch.setenv("COMPOSIO_API_KEY", "controlled-startup-secret-value")
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv(BREAK_GLASS_ACK_ENV, raising=False)

    with caplog.at_level(logging.INFO, logger=application.logger.name):
        app = application.create_app(f"sqlite:///{(tmp_path / 'startup-log.sqlite3').as_posix()}")
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith("managed_execution_startup ")]
    assert messages
    payload = json.loads(messages[-1].split(" ", 1)[1])
    assert payload["mode"] == "session"
    assert payload["configured"] is True
    assert payload["production_guard_active"] is False
    assert "controlled-startup-secret-value" not in messages[-1]
    assert app.state.managed_execution_mode == "session"
    assert app.state.managed_execution_configured is True
    assert app.state.managed_execution_startup.invalid_mode is False


def test_p67l_adapter_defense_in_depth_production_direct_guard(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "direct")
    monkeypatch.setenv("COMPOSIO_API_KEY", "controlled-adapter-secret")
    monkeypatch.delenv(BREAK_GLASS_ACK_ENV, raising=False)
    metrics = ManagedExecutionMetrics()
    events: list[dict] = []
    metrics.add_alert_sink(events.append)
    transport, _state = build_stateful_composio_harness()

    with pytest.raises(ComposioDenied):
        ComposioSessionAdapter(transport=transport, metrics=metrics)
    assert any(event["code"] == "managed_direct_mode_blocked" for event in events)
    assert "controlled-adapter-secret" not in json.dumps(events)

    monkeypatch.setenv(BREAK_GLASS_ACK_ENV, "INC-7777")
    adapter = ComposioSessionAdapter(transport=transport, metrics=metrics)
    assert adapter.execution_mode == "direct"


# ---------------------------------------------------------------------------
# F2 — Invalid-mode denial does not re-instantiate failing adapter
# ---------------------------------------------------------------------------

def test_p67l_invalid_mode_denial_returns_403_with_audit_and_no_vendor_call(managed_env, monkeypatch):
    conn_id, res_id = _connect_and_grant(managed_env.owner, managed_env.base)
    session_calls_before = len(managed_env.state["session_calls"])

    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "corrupted-mode")
    response = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/{conn_id}/execute",
        json={
            "tool_slug": "GITHUB_GET_A_REPOSITORY",
            "resource_id": res_id,
            "arguments": {"owner": "fixture", "repo": "repository"},
        },
    )
    assert response.status_code == 403, response.text
    assert len(managed_env.state["session_calls"]) == session_calls_before
    assert managed_env.state["tool_calls"] == []

    events = _audit_events(managed_env.app, managed_env.wid, "managed.tool.denied")
    assert events
    latest = events[-1]
    assert latest.target == conn_id
    assert latest.decision == "denied"
    assert latest.detail.startswith("GITHUB_GET_A_REPOSITORY|mode=invalid")

    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value(
        "mercurivops_managed_tool_denials_total", tool="GITHUB_GET_A_REPOSITORY", mode="invalid"
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="invalid", outcome="denied",
    ) == 1


# ---------------------------------------------------------------------------
# F3 — JSON agent routes remain fail-closed (no managed callbacks)
# ---------------------------------------------------------------------------

def test_p67l_json_agent_routes_and_governed_tools_exclude_managed_callbacks(managed_env, monkeypatch):
    plain_tools = build_governed_tools(ToolRuntimeContext(workspace_id=managed_env.wid))
    assert "invoke_managed_tool" not in plain_tools

    assert managed_env.owner.put(
        f"{managed_env.base}/model", json={"provider": "local"}
    ).status_code == 200
    monkeypatch.setattr(application, "DEEPAGENTS_AVAILABLE", True)
    captured: dict[str, ToolRuntimeContext] = {}

    def fake_run_turn(self, *, question, thread_id, ctx, provider, model, api_key=None, **kwargs):
        captured["run"] = ctx
        return SimpleNamespace(
            thread_id=thread_id, runtime_engine="deepagents", run_id="run-f3", cancelled=False,
            answer="ok", interrupted=False, interrupt_payload=None, tool_calls=[],
            delegations=[], drafted_plans=[], status_events=[],
        )

    def fake_resume_turn(self, *, thread_id, ctx, decision=None, provider=None, model=None,
                         api_key=None, **kwargs):
        captured["resume"] = ctx
        return SimpleNamespace(
            thread_id=thread_id, runtime_engine="deepagents", run_id="run-f3", cancelled=False,
            answer="ok", interrupted=False, tool_calls=[], status_events=[],
        )

    monkeypatch.setattr(application.MercurivOpsAgentRuntime, "run_turn", fake_run_turn)
    monkeypatch.setattr(application.MercurivOpsAgentRuntime, "resume_turn", fake_resume_turn)

    run_res = managed_env.owner.post(
        f"{managed_env.base}/agent/run",
        json={"question": "Check readiness", "thread_id": "f3-thread"},
    )
    assert run_res.status_code == 200, run_res.text
    run_ctx = captured["run"]
    assert run_ctx.managed_execute_fn is None
    assert run_ctx.managed_auth_fn is None
    assert run_ctx.managed_discovery_fn is None
    assert "invoke_managed_tool" not in build_governed_tools(run_ctx)

    resume_res = managed_env.owner.post(
        f"{managed_env.base}/agent/resume",
        json={"thread_id": "f3-thread"},
    )
    assert resume_res.status_code == 200, resume_res.text
    resume_ctx = captured["resume"]
    assert resume_ctx.managed_execute_fn is None
    assert resume_ctx.managed_auth_fn is None
    assert resume_ctx.managed_discovery_fn is None
    assert "invoke_managed_tool" not in build_governed_tools(resume_ctx)
    assert managed_env.state["tool_calls"] == []


# ---------------------------------------------------------------------------
# F4 — Metrics, runtime diagnostics, and alerts
# ---------------------------------------------------------------------------

def test_p67l_session_reuse_metrics_health_and_prometheus_endpoint(managed_env):
    conn_id, res_id = _connect_and_grant(managed_env.owner, managed_env.base)
    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value("mercurivops_managed_session_creations_total", outcome="created") == 1
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="session", outcome="executed",
    ) == 1

    executed = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/{conn_id}/execute",
        json={
            "tool_slug": "GITHUB_GET_A_REPOSITORY",
            "resource_id": res_id,
            "arguments": {"owner": "fixture", "repo": "repository"},
        },
    )
    assert executed.status_code == 200, executed.text
    session_id = executed.json()["session_id"]
    assert session_id.startswith("csess_ctrl_")
    assert managed_env.state["tool_calls"] == []
    assert len(managed_env.state["session_calls"]) == 3
    # The grant commit changes the authorization-state epoch, so the first post-grant
    # execution creates a fresh session; subsequent calls reuse it across requests.
    assert metrics.counter_value("mercurivops_managed_session_creations_total", outcome="created") == 2
    assert metrics.counter_value("mercurivops_managed_session_reuse_total", outcome="hit") >= 1
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="session", outcome="executed",
    ) == 2

    executed_again = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/{conn_id}/execute",
        json={
            "tool_slug": "GITHUB_GET_A_REPOSITORY",
            "resource_id": res_id,
            "arguments": {"owner": "fixture", "repo": "repository"},
        },
    )
    assert executed_again.status_code == 200, executed_again.text
    assert executed_again.json()["session_id"] == session_id
    assert metrics.counter_value("mercurivops_managed_session_creations_total", outcome="created") == 2
    assert metrics.counter_value("mercurivops_managed_session_reuse_total", outcome="hit") >= 3
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="session", outcome="executed",
    ) == 3
    assert metrics.counter_value(
        "mercurivops_managed_vendor_tool_requests_total", outcome="success", mode="session"
    ) == 5
    assert len(managed_env.state["session_calls"]) == 5

    runtime = managed_env.owner.get("/health/runtime")
    assert runtime.status_code == 200
    managed = runtime.json()["managed_execution"]
    assert managed["mode"] == "session"
    assert managed["configured"] is True
    assert managed["production_guarded"] is False
    assert managed["break_glass_direct"] is False
    assert managed["invalid_mode"] is False
    assert managed["session_cache_entries"] == 1
    assert managed["policy_fingerprint"] == composio_policy_fingerprint({"github": ALLOWED_GITHUB_READ_TOOLS})
    assert isinstance(managed["metrics"]["counters"], list)
    assert session_id not in runtime.text

    prom = managed_env.owner.get("/metrics")
    assert prom.status_code == 200
    assert prom.headers["content-type"].startswith("text/plain")
    assert "mercurivops_managed_tool_executions_total" in prom.text
    assert 'mercurivops_managed_execution_mode{mode="session"} 1' in prom.text
    assert "mercurivops_managed_execution_configured 1" in prom.text
    assert "mercurivops_managed_session_cache_entries 1" in prom.text
    assert session_id not in prom.text
    assert PASSWORD not in prom.text


def test_p67l_vendor_allowlist_rejection_emits_alert_and_metrics(caplog):
    metrics = ManagedExecutionMetrics()
    events: list[dict] = []
    metrics.add_alert_sink(events.append)
    calls = {"execute": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and "/connected_accounts/" in path:
            return httpx.Response(200, json={
                "connected_account_id": "acc_alert",
                "user_id": composio_user_id("ws-alert", "u-alert"),
                "toolkit": "github",
                "status": "ACTIVE",
                "external_account_id": "gh_alert",
                "display_name": "alert-fixture",
            })
        if request.method == "POST" and path.endswith("/tool_router/session"):
            return httpx.Response(200, json={"session_id": "csess_alert_1"})
        if request.method == "POST" and "/tool_router/session/" in path and path.endswith("/execute"):
            calls["execute"] += 1
            if calls["execute"] == 1:
                return httpx.Response(200, json={"data": {"id": 31, "full_name": "fixture/repository"}})
            return httpx.Response(400, json={"detail": "ToolNotInEnabledList", "code": 4310})
        return httpx.Response(404, json={"detail": "unexpected"})

    adapter = ComposioSessionAdapter(
        api_key="controlled-api-key-not-real",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
        state_epoch_fn=lambda _ws, _acc: "epoch-alert",
        metrics=metrics,
    )
    with caplog.at_level(logging.WARNING, logger="mercurivops.managed_execution"):
        with pytest.raises(ComposioDenied):
            adapter.execute_governed_tool(
                workspace_id="ws-alert",
                user_id="u-alert",
                connected_account_id="acc_alert",
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "fixture", "repo": "repository"},
                authorized_repository_full_name="fixture/repository",
                expected_repository_id=31,
            )
    assert any(event["code"] == "managed_vendor_tool_allowlist_rejection" for event in events)
    assert metrics.counter_value(
        "mercurivops_managed_alerts_total",
        code="managed_vendor_tool_allowlist_rejection", severity="warning",
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_vendor_tool_requests_total", outcome="denied", mode="session"
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_vendor_tool_requests_total", outcome="success", mode="session"
    ) == 1
    assert metrics.counter_value("mercurivops_managed_session_reuse_total", outcome="hit") >= 1
    assert metrics.counter_value(
        "mercurivops_managed_session_evictions_total", reason="vendor_denied"
    ) == 1
    assert "managed_execution_alert" in caplog.text
    assert "managed_vendor_tool_allowlist_rejection" in caplog.text
    assert "controlled-api-key-not-real" not in caplog.text


def test_p67l_db_failure_emits_alert_and_counter(monkeypatch):
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    metrics = ManagedExecutionMetrics()
    events: list[dict] = []
    metrics.add_alert_sink(events.append)

    def failing_epoch(_ws: str, _acc: str) -> str:
        raise ComposioUnavailable("authorization state unavailable")

    adapter = ComposioSessionAdapter(
        api_key="controlled-key",
        transport=register_approved_fixture_transport(httpx.MockTransport(lambda _request: httpx.Response(500))),
        execution_mode="session",
        state_epoch_fn=failing_epoch,
        metrics=metrics,
    )
    with pytest.raises(ComposioUnavailable):
        adapter._get_or_create_session(
            workspace_id="ws-db",
            user_id="u-db",
            expected_entity=composio_user_id("ws-db", "u-db"),
            connected_account_id="acc-db",
            toolkit="github",
        )
    assert metrics.counter_value("mercurivops_managed_db_fail_closed_total", outcome="unavailable") == 1
    assert any(
        event["code"] == "managed_authorization_state_unavailable" and event["severity"] == "error"
        for event in events
    )


# ---------------------------------------------------------------------------
# F6 — Managed auth, repository verification, and execution audit coverage
# ---------------------------------------------------------------------------

def test_p67l_auth_denial_and_success_audit_with_chain_verification(managed_env):
    link = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link.status_code == 201, link.text
    attempt_id = link.json()["attempt_id"]
    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="requested", outcome="allowed", purpose="in_chat_auth") == 1

    acc_id = next(iter(managed_env.state["accounts"]))
    managed_env.state["accounts"][acc_id]["status"] = "INACTIVE"
    denied = managed_env.owner.post(f"{managed_env.base}/managed-integrations/attempts/{attempt_id}/complete")
    assert denied.status_code == 403, denied.text
    denied_events = _audit_events(managed_env.app, managed_env.wid, "managed.auth.denied")
    assert denied_events
    assert denied_events[-1].target == attempt_id
    assert denied_events[-1].decision == "denied"
    assert "account_verification_denied" in denied_events[-1].detail
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="completed", outcome="denied", purpose="in_chat_auth") == 1

    managed_env.state["accounts"][acc_id]["status"] = "ACTIVE"
    completed = managed_env.owner.post(f"{managed_env.base}/managed-integrations/attempts/{attempt_id}/complete")
    assert completed.status_code == 200, completed.text
    completed_events = _audit_events(managed_env.app, managed_env.wid, "managed.auth.completed")
    assert completed_events and completed_events[-1].decision == "allowed"
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="completed", outcome="allowed", purpose="in_chat_auth") == 1

    verified = managed_env.owner.get(f"{managed_env.base}/audit/verify")
    assert verified.status_code == 200
    assert verified.json()["valid"] is True


def test_p67l_auth_cancel_callback_and_unavailable_audit(managed_env):
    metrics = get_app_managed_metrics(managed_env.app.state)
    link1 = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link1.status_code == 201
    attempt1 = link1.json()["attempt_id"]
    cancel = managed_env.owner.post(f"{managed_env.base}/managed-integrations/attempts/{attempt1}/cancel", json={})
    assert cancel.status_code == 200 and cancel.json()["status"] == "cancelled"
    cancel_events = _audit_events(managed_env.app, managed_env.wid, "managed.auth.cancelled")
    assert cancel_events and "user_cancelled" in cancel_events[-1].detail
    assert cancel_events[-1].decision == "denied"

    link2 = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link2.status_code == 201
    attempt2 = link2.json()["attempt_id"]
    callback = managed_env.owner.get(
        f"{API}/managed-integrations/callback", params={"attempt_id": attempt2, "status": "denied"}
    )
    assert callback.status_code == 200
    cancel_events = _audit_events(managed_env.app, managed_env.wid, "managed.auth.cancelled")
    assert any("callback_status_denied" in event.detail for event in cancel_events)
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="cancelled", outcome="denied", purpose="in_chat_auth") >= 2

    link3 = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert link3.status_code == 201
    attempt3 = link3.json()["attempt_id"]
    original_transport = managed_env.app.state.composio_transport
    managed_env.app.state.composio_transport = register_approved_fixture_transport(
        httpx.MockTransport(
            lambda _request: httpx.Response(503, json={"detail": "vendor unavailable"})
        )
    )
    unavailable = managed_env.owner.post(f"{managed_env.base}/managed-integrations/attempts/{attempt3}/complete")
    assert unavailable.status_code == 503, unavailable.text
    unavailable_events = _audit_events(managed_env.app, managed_env.wid, "managed.auth.unavailable")
    assert unavailable_events
    assert unavailable_events[-1].target == attempt3
    assert "account_verification_unavailable" in unavailable_events[-1].detail
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="completed", outcome="unavailable", purpose="in_chat_auth") == 1

    failed_link = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/github/connect-link",
        json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
    )
    assert failed_link.status_code == 503, failed_link.text
    create_unavailable = _audit_events(managed_env.app, managed_env.wid, "managed.auth.unavailable")
    assert any("connect_link_unavailable" in event.detail for event in create_unavailable)
    assert metrics.counter_value("mercurivops_managed_auth_events_total", event="requested", outcome="unavailable", purpose="in_chat_auth") == 1
    managed_env.app.state.composio_transport = original_transport

    verified = managed_env.owner.get(f"{managed_env.base}/audit/verify")
    assert verified.status_code == 200
    assert verified.json()["valid"] is True


def test_p67l_grant_verification_audit_records_session_and_purpose(managed_env):
    conn_id, res_id = _connect_and_grant(managed_env.owner, managed_env.base)
    events = _audit_events(managed_env.app, managed_env.wid, "managed.tool.executed")
    verification = [e for e in events if "purpose=repository_verification" in e.detail]
    assert verification, [e.detail for e in events]
    detail = verification[-1].detail
    assert detail.startswith("GITHUB_GET_A_REPOSITORY|mode=session|session=csess_ctrl_")
    assert verification[-1].target == conn_id
    assert verification[-1].decision == "allowed"
    assert res_id.startswith("github-repository:managed:")

    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value(
        "mercurivops_managed_repository_grant_events_total", event="verification", outcome="allowed"
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_repository_grant_events_total", event="grant", outcome="granted"
    ) == 1


def test_p67l_execution_denial_audit_includes_session_and_zero_direct_fallback(managed_env):
    conn_id, res_id = _connect_and_grant(managed_env.owner, managed_env.base)
    session_id = next(iter(get_app_composio_session_manager(managed_env.app.state)._cache.values())).session_id
    acc_id = next(iter(managed_env.state["accounts"]))
    managed_env.state["accounts"][acc_id]["repositories"] = []

    denied = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/{conn_id}/execute",
        json={
            "tool_slug": "GITHUB_GET_A_REPOSITORY",
            "resource_id": res_id,
            "arguments": {"owner": "fixture", "repo": "repository"},
        },
    )
    assert denied.status_code == 403, denied.text
    assert managed_env.state["tool_calls"] == []
    assert get_app_composio_session_manager(managed_env.app.state)._cache == {}

    events = _audit_events(managed_env.app, managed_env.wid, "managed.tool.denied")
    assert events
    latest = events[-1]
    assert latest.target == conn_id
    assert latest.decision == "denied"
    session_id_used = f"csess_ctrl_{len(managed_env.state['sessions'])}"
    assert latest.detail == f"GITHUB_GET_A_REPOSITORY|mode=session|session={session_id_used}"

    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value(
        "mercurivops_managed_tool_denials_total", tool="GITHUB_GET_A_REPOSITORY", mode="session"
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="session", outcome="denied",
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_session_evictions_total", reason="vendor_denied"
    ) == 1

    verified = managed_env.owner.get(f"{managed_env.base}/audit/verify")
    assert verified.status_code == 200
    assert verified.json()["valid"] is True


def test_p67l_execution_unavailable_audit_and_zero_direct_fallback(managed_env):
    conn_id, res_id = _connect_and_grant(managed_env.owner, managed_env.base)
    managed_env.app.state.composio_transport = register_approved_fixture_transport(
        httpx.MockTransport(
            lambda _request: httpx.Response(503, json={"detail": "vendor unavailable"})
        )
    )
    unavailable = managed_env.owner.post(
        f"{managed_env.base}/managed-integrations/{conn_id}/execute",
        json={
            "tool_slug": "GITHUB_GET_A_REPOSITORY",
            "resource_id": res_id,
            "arguments": {"owner": "fixture", "repo": "repository"},
        },
    )
    assert unavailable.status_code == 503, unavailable.text
    assert managed_env.state["tool_calls"] == []

    events = _audit_events(managed_env.app, managed_env.wid, "managed.tool.unavailable")
    assert events
    latest = events[-1]
    assert latest.target == conn_id
    assert latest.decision == "unavailable"
    assert latest.detail.startswith("GITHUB_GET_A_REPOSITORY|mode=session")
    assert "reason=" in latest.detail

    metrics = get_app_managed_metrics(managed_env.app.state)
    assert metrics.counter_value(
        "mercurivops_managed_tool_unavailable_total", tool="GITHUB_GET_A_REPOSITORY", mode="session"
    ) == 1
    assert metrics.counter_value(
        "mercurivops_managed_tool_executions_total",
        tool="GITHUB_GET_A_REPOSITORY", mode="session", outcome="unavailable",
    ) == 1
