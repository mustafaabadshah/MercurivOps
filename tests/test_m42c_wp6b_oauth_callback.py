"""M42-C WP-6B deterministic fixture tests for managed OAuth callback hardening (BLK-10).

All provider interactions use the repository's controlled in-memory Composio
transport. No live network, OAuth, or vendor calls are performed.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import AccountOAuthAttempt, AuditEvent, SelfServiceConnectionRecord, Session
from foundation.v3.composio_adapter import (
    build_stateful_composio_harness,
    register_approved_fixture_transport,
)
from foundation.v3.composio_routes import (
    MANAGED_CALLBACK_PATH,
    ManagedCallbackStateError,
    ManagedCallbackUrlError,
    validate_managed_callback_state,
    validate_managed_callback_url,
)

API = "/api/v1"
PASSWORD = "disposable-m42c-wp6b-password"
ORIGIN = {"Origin": application.ORIGIN}
TRUSTED_API = "http://127.0.0.1:8100"
CALLBACK_URL = TRUSTED_API + MANAGED_CALLBACK_PATH


class _RecordingTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport):
        self.inner = inner
        self.requests: list[dict[str, str]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8") if request.method in {"POST", "PUT", "PATCH"} else ""
        self.requests.append({
            "method": request.method,
            "path": request.url.path,
            "url": str(request.url),
            "body": body,
        })
        return self.inner.handle_request(request)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", TRUSTED_API)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'wp6b.sqlite3').as_posix()}")
    inner, state = build_stateful_composio_harness()
    recorder = register_approved_fixture_transport(_RecordingTransport(inner))
    app.state.composio_transport = recorder

    with TestClient(app, headers=ORIGIN) as owner:
        assert owner.post(
            API + "/auth/register", json={"email": "wp6b@example.test", "password": PASSWORD}
        ).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "WP6B WS"}).json()["id"]
        yield SimpleNamespace(
            app=app, owner=owner, wid=wid, base=f"{API}/workspaces/{wid}",
            state=state, recorder=recorder,
        )


def _create_attempt(env, callback_url: str = CALLBACK_URL):
    return env.owner.post(
        f"{env.base}/managed-integrations/github/connect-link",
        json={"callback_url": callback_url},
    )


def _audit_events(env, action: str) -> list[AuditEvent]:
    with env.app.state.database() as db:
        return list(db.scalars(
            select(AuditEvent)
            .where(AuditEvent.workspace_id == env.wid, AuditEvent.action == action)
            .order_by(AuditEvent.id.asc())
        ).all())


def _attempt(env, attempt_id: str) -> AccountOAuthAttempt | None:
    with env.app.state.database() as db:
        return db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)


def _verify_account_calls(env) -> list[dict[str, str]]:
    return [
        item for item in env.recorder.requests
        if item["method"] == "GET" and "/connected_accounts/" in item["path"]
        and not item["path"].endswith("/connected_accounts/link")
    ]


def test_connect_link_rejects_untrusted_and_ambiguous_callback_urls_before_provider_call(env):
    baseline_requests = len(env.recorder.requests)
    invalid_urls = [
        "https://evil.example.test/api/v1/managed-integrations/callback",  # untrusted origin
        "https://127.0.0.1:8100/api/v1/managed-integrations/callback",  # scheme mismatch
        "javascript:alert(1)",  # unsafe scheme
        "file:///api/v1/managed-integrations/callback",  # unsafe scheme
        "ftp://127.0.0.1:8100/api/v1/managed-integrations/callback",  # unsafe scheme
        "http://127.0.0.1:9999/api/v1/managed-integrations/callback",  # unexpected port
        "http://127.0.0.1/api/v1/managed-integrations/callback",  # missing configured port
        "http://127.0.0.1:08100/api/v1/managed-integrations/callback",  # ambiguous leading-zero port
        "http://127.0.0.1:8100:8100/api/v1/managed-integrations/callback",  # duplicate port
        "http://127.0.0.1:99999/api/v1/managed-integrations/callback",  # out-of-range port
        "http://user@127.0.0.1:8100/api/v1/managed-integrations/callback",  # userinfo
        "http://127.0.0.1:8100\\@evil.example.test/api/v1/managed-integrations/callback",  # backslash
        "http://127.0.0.1:8100 /api/v1/managed-integrations/callback",  # whitespace
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback#fragment",  # fragment
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback?foo=bar",  # unexpected query
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback?attempt_id=mauth_other",  # wrong binding
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback?attempt_id=mauth_a&attempt_id=mauth_b",
        "http://127.0.0.1:8100/api/v1/managed-integrations/other",  # unexpected path
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback/../callback",
        "//127.0.0.1:8100/api/v1/managed-integrations/callback",  # scheme-relative
    ]
    for url in invalid_urls:
        response = _create_attempt(env, url)
        assert response.status_code == 400, f"expected rejection for {url!r}: {response.text}"
    assert len(env.recorder.requests) == baseline_requests, "provider link must not be called for invalid callback URLs"
    denied = _audit_events(env, "managed.auth.denied")
    assert denied and all("callback_url_invalid" in item.detail for item in denied)

    with env.app.state.database() as db:
        assert db.scalars(select(AccountOAuthAttempt)).all() == []

    # Valid configured origin still works and is forwarded to the fixture provider.
    ok = _create_attempt(env, CALLBACK_URL)
    assert ok.status_code == 201, ok.text
    link_requests = [item for item in env.recorder.requests if item["path"].endswith("/connected_accounts/link")]
    assert len(link_requests) == 1
    assert json.loads(link_requests[0]["body"])["callback_url"] == CALLBACK_URL


def test_configured_origin_must_be_explicit_and_https_origin_is_honored(env, monkeypatch):
    monkeypatch.delenv("MERCURIVOPS_PUBLIC_API", raising=False)
    baseline_requests = len(env.recorder.requests)
    missing = _create_attempt(env, CALLBACK_URL)
    assert missing.status_code == 503
    assert len(env.recorder.requests) == baseline_requests

    # Non-loopback HTTP origins are unsafe; HTTPS configured origins work with exact match.
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://workspace.example.test")
    unsafe_http = _create_attempt(env, "http://workspace.example.test/api/v1/managed-integrations/callback")
    assert unsafe_http.status_code == 503
    assert len(env.recorder.requests) == baseline_requests

    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "https://workspace.example.test")
    https_callback = "https://workspace.example.test/api/v1/managed-integrations/callback"
    accepted = _create_attempt(env, https_callback)
    assert accepted.status_code == 201, accepted.text
    attempt_id = accepted.json()["attempt_id"]
    stored = _attempt(env, attempt_id)
    assert stored is not None and stored.callback_uri == https_callback

    # Changing the configured origin after creation rejects the stored callback in defense in depth.
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", TRUSTED_API)
    rejected = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": attempt_id})
    assert rejected.status_code == 400


def test_callback_state_mismatch_rejected_and_supported_unsupported_paths_explicit(env):
    link = _create_attempt(env)
    assert link.status_code == 201, link.text
    attempt_id = link.json()["attempt_id"]
    stored = _attempt(env, attempt_id)
    assert stored is not None

    # Provider contract: fixture link does not supply state. Absence is explicit.
    assert validate_managed_callback_state(stored, None) == "state_unavailable"
    assert validate_managed_callback_state(stored, attempt_id) == "state_verified"
    with pytest.raises(ManagedCallbackStateError):
        validate_managed_callback_state(stored, "wrong-state")
    with pytest.raises(ManagedCallbackStateError):
        validate_managed_callback_state(stored, "")

    baseline_account_gets = len(_verify_account_calls(env))
    mismatch = env.owner.get(
        f"{API}/managed-integrations/callback",
        params={"attempt_id": attempt_id, "state": "attacker-state"},
    )
    assert mismatch.status_code == 400
    after_mismatch = _attempt(env, attempt_id)
    assert after_mismatch is not None
    assert after_mismatch.status == "pending"
    assert after_mismatch.encrypted_payload
    assert len(_verify_account_calls(env)) == baseline_account_gets
    assert any("callback_state_mismatch" in item.detail for item in _audit_events(env, "managed.auth.denied"))

    # Supported path: provider supplies matching state (stored hash is digest(attempt_id)).
    valid = env.owner.get(
        f"{API}/managed-integrations/callback",
        params={"attempt_id": attempt_id, "state": attempt_id},
    )
    assert valid.status_code == 200, valid.text
    connected = _attempt(env, attempt_id)
    assert connected is not None and connected.status == "connected" and connected.encrypted_payload is None
    assert len(_verify_account_calls(env)) == baseline_account_gets + 1

    # Unsupported state path (state omitted) continues to work explicitly with fixture transport.
    link2 = _create_attempt(env)
    assert link2.status_code == 201
    attempt2 = link2.json()["attempt_id"]
    absent = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": attempt2})
    assert absent.status_code == 200, absent.text
    stored2 = _attempt(env, attempt2)
    assert stored2 is not None and stored2.status == "connected"


def test_callback_fails_closed_for_expired_revoked_reused_tampered_and_inactive_session(env):
    # Expired attempt
    link_expired = _create_attempt(env)
    aid_expired = link_expired.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_expired, populate_existing=True)
        row.expires = int(time.time()) - 1
        db.commit()
    expired = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_expired})
    assert expired.status_code == 400
    assert _attempt(env, aid_expired).status == "pending"
    assert _verify_account_calls(env) == []

    # Revoked/cancelled attempt (both explicit cancel status and revoked status fail closed)
    link_revoked = _create_attempt(env)
    aid_revoked = link_revoked.json()["attempt_id"]
    assert env.owner.post(f"{env.base}/managed-integrations/attempts/{aid_revoked}/cancel", json={}).status_code == 200
    cancelled_callback = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_revoked})
    assert cancelled_callback.status_code == 409
    cancelled_again = env.owner.get(
        f"{API}/managed-integrations/callback", params={"attempt_id": aid_revoked, "status": "denied"}
    )
    assert cancelled_again.status_code == 409
    assert _attempt(env, aid_revoked).status == "cancelled"
    assert _verify_account_calls(env) == []

    link_status = _create_attempt(env)
    aid_status = link_status.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_status, populate_existing=True)
        row.status = "revoked"
        db.commit()
    revoked = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_status})
    assert revoked.status_code == 409
    assert any("callback_attempt_revoked" in item.detail for item in _audit_events(env, "managed.auth.denied"))

    # Reused attempt: callback finalizes once; second callback fails closed without another vendor verification.
    link_reuse = _create_attempt(env)
    aid_reuse = link_reuse.json()["attempt_id"]
    first = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_reuse})
    assert first.status_code == 200, first.text
    gets_after_first = len(_verify_account_calls(env))
    completed_before = len(_audit_events(env, "managed.auth.completed"))
    second = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_reuse})
    assert second.status_code == 409
    assert len(_verify_account_calls(env)) == gets_after_first
    assert len(_audit_events(env, "managed.auth.completed")) == completed_before
    assert _attempt(env, aid_reuse).status == "connected"

    # Reuse after explicit complete route also fails closed.
    link_complete = _create_attempt(env)
    aid_complete = link_complete.json()["attempt_id"]
    assert env.owner.post(
        f"{env.base}/managed-integrations/attempts/{aid_complete}/complete"
    ).status_code == 200
    gets_after_complete = len(_verify_account_calls(env))
    reused = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_complete})
    assert reused.status_code == 409
    assert len(_verify_account_calls(env)) == gets_after_complete

    # Tampered stored callback URI (untrusted origin / mismatched attempt query) rejected before finalization.
    link_tampered = _create_attempt(env)
    aid_tampered = link_tampered.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_tampered, populate_existing=True)
        row.callback_uri = "https://evil.example.test/api/v1/managed-integrations/callback"
        db.commit()
    tampered = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_tampered})
    assert tampered.status_code == 400
    assert _attempt(env, aid_tampered).status == "pending"

    link_query = _create_attempt(env)
    aid_query = link_query.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_query, populate_existing=True)
        row.callback_uri = f"{CALLBACK_URL}?attempt_id=mauth_mismatch"
        db.commit()
    query_tampered = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_query})
    assert query_tampered.status_code == 400

    # Complete route also validates the stored callback URI.
    link_complete_tamper = _create_attempt(env)
    assert link_complete_tamper.status_code == 201, link_complete_tamper.text
    aid_complete_tamper = link_complete_tamper.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_complete_tamper, populate_existing=True)
        row.callback_uri = "https://evil.example.test/api/v1/managed-integrations/callback"
        db.commit()
    complete_tampered = env.owner.post(
        f"{env.base}/managed-integrations/attempts/{aid_complete_tamper}/complete"
    )
    assert complete_tampered.status_code == 400

    # Inactive initiating session preserves fail-closed behavior. Run last because it expires
    # the shared authenticated session used by the test client.
    link_session = _create_attempt(env)
    assert link_session.status_code == 201, link_session.text
    aid_session = link_session.json()["attempt_id"]
    with env.app.state.database() as db:
        row = db.get(AccountOAuthAttempt, aid_session, populate_existing=True)
        session = db.get(Session, row.session_id, populate_existing=True)
        session.expires = int(time.time()) - 1
        db.commit()
    inactive = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": aid_session})
    assert inactive.status_code == 400
    assert _attempt(env, aid_session).status == "pending"


def test_valid_deterministic_fixture_callback_flow_creates_connection_only_via_verified_account(env):
    link = _create_attempt(env)
    assert link.status_code == 201, link.text
    payload = link.json()
    attempt_id = payload["attempt_id"]
    assert payload["authorize_url"].startswith("https://backend.composio.dev/connect/")
    assert "attempt_id=" not in CALLBACK_URL  # fixture-only stored bare callback path

    callback = env.owner.get(f"{API}/managed-integrations/callback", params={"attempt_id": attempt_id})
    assert callback.status_code == 200
    assert "Authorization received" in callback.text

    stored = _attempt(env, attempt_id)
    assert stored is not None
    assert stored.status == "connected"
    assert stored.encrypted_payload is None
    assert stored.callback_uri == CALLBACK_URL

    with env.app.state.database() as db:
        connections = db.scalars(
            select(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.workspace_id == env.wid)
        ).all()
        assert len(connections) == 1
        connection = connections[0]
        assert connection.status == "CONNECTED"
        connection_view = json.loads(connection.connection_json)
        assert connection_view["auth_strategy"] == "composio_managed"
        assert connection_view["credential_ref"] == "ca_ctrl_1"

    assert len(_verify_account_calls(env)) == 1
    assert not any("/tools/execute/" in item["path"] for item in env.recorder.requests)
    assert not any(item["method"] == "POST" and item["path"].endswith("/tool_router/session") for item in env.recorder.requests)
    completed = _audit_events(env, "managed.auth.completed")
    assert completed and completed[-1].decision == "allowed"


def test_callback_url_helper_rejects_ambiguous_host_port_and_allows_bound_attempt_query(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    bound = f"{CALLBACK_URL}?attempt_id=mauth_1234567890"
    assert validate_managed_callback_url(bound, attempt_id="mauth_1234567890") == bound
    with pytest.raises(ManagedCallbackUrlError):
        validate_managed_callback_url(bound, attempt_id="mauth_other")
    for bad in (
        "http://127.0.0.1.:8100/api/v1/managed-integrations/callback",
        "http://127.0.0.1%00:8100/api/v1/managed-integrations/callback",
        "http://127.0.0.1:8100?attempt_id=mauth_1234567890",
        "http://127.0.0.1:8100/api/v1/managed-integrations/callback?",
    ):
        with pytest.raises(ManagedCallbackUrlError):
            validate_managed_callback_url(bad, attempt_id="mauth_1234567890")
