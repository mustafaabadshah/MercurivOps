"""M63 native authentication: opaque bearer sessions, revocation, conflicts, no cookie reliance."""

from __future__ import annotations

from fastapi.testclient import TestClient

from foundation import app as app_module

PASSWORD = "fixture-native-session-password"


def _app(tmp_path):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'native_auth.sqlite3'}")
    return app, TestClient(app, headers={"Origin": app_module.ORIGIN})


def test_native_session_authenticates_without_cookies(tmp_path):
    client = _app(tmp_path)[1]
    with client:
        assert client.post("/auth/register", json={"email": "native@example.test", "password": PASSWORD}).status_code == 201
        created = client.post("/auth/native-session", json={"email": "native@example.test", "password": PASSWORD})
        assert created.status_code == 200, created.text
        token = created.json()["token"]
        assert token
        headers = {"Authorization": "Bearer " + token}
        # No cookie session needed; bearer authenticates full API surface.
        assert client.get("/me", headers=headers).status_code == 200
        workspaces = client.get("/workspaces", headers=headers)
        assert workspaces.status_code == 200
        assert isinstance(workspaces.json(), list)


def test_native_session_revocation_denies(tmp_path):
    client = _app(tmp_path)[1]
    with client:
        client.post("/auth/register", json={"email": "revoke-native@example.test", "password": PASSWORD})
        token = client.post("/auth/native-session", json={"email": "revoke-native@example.test", "password": PASSWORD}).json()["token"]
        headers = {"Authorization": "Bearer " + token}
        assert client.get("/me", headers=headers).status_code == 200
        assert client.delete("/auth/native-session", headers=headers).status_code == 200
        assert client.get("/me", headers=headers).status_code == 401


def test_expired_native_session_denies(tmp_path):
    app, client = _app(tmp_path)
    with client:
        client.post("/auth/register", json={"email": "expired-native@example.test", "password": PASSWORD})
        token = client.post("/auth/native-session", json={"email": "expired-native@example.test", "password": PASSWORD}).json()["token"]
        from foundation.store import Session

        with app.state.database.begin() as db:
            row = db.get(Session, app_module.native_session_id(token))
            assert row is not None
            row.expires = 1
        assert client.get("/me", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_conflicting_cookie_and_bearer_denied(tmp_path):
    app, client = _app(tmp_path)
    with client:
        client.post("/auth/register", json={"email": "a@example.test", "password": PASSWORD})
        assert client.post("/auth/login", json={"email": "a@example.test", "password": PASSWORD}).status_code == 200
        # second identity's bearer token
        other = TestClient(app, headers={"Origin": app_module.ORIGIN})
        other.post("/auth/register", json={"email": "b@example.test", "password": PASSWORD})
        token_b = other.post("/auth/native-session", json={"email": "b@example.test", "password": PASSWORD}).json()["token"]
        # client has cookie for A; present B's bearer -> conflicting identities -> 401
        assert client.get("/me", headers={"Authorization": "Bearer " + token_b}).status_code == 401


def test_native_session_issuance_not_csrf_blocked(tmp_path):
    app, client = _app(tmp_path)
    with client:
        client.post("/auth/register", json={"email": "csrf@example.test", "password": PASSWORD})
        # No Origin header: native-session endpoint must be exempt (desktop origin differs).
        bare = TestClient(app)
        res = bare.post("/auth/native-session", json={"email": "csrf@example.test", "password": PASSWORD})
        assert res.status_code == 200, res.text


def test_native_registration_isolated_from_web_cookie_session(tmp_path):
    app, client = _app(tmp_path)
    with client:
        native = TestClient(app, headers={"Origin": "http://tauri.localhost"})
        register = native.post("/api/v1/auth/native-session/register", json={
            "email": "native-register@example.test", "password": PASSWORD,
        })
        assert register.status_code == 201
        assert "Set-Cookie" not in register.headers
        token = register.json()["token"]
        assert native.get("/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        native.cookies.set(app_module.COOKIE, token)
        assert native.get("/me").status_code == 401
        assert client.post("/auth/login", json={
            "email": "native-register@example.test", "password": PASSWORD,
        }).status_code == 200
        cookie_token = client.cookies.get(app_module.COOKIE)
        assert native.get("/me", headers={"Authorization": f"Bearer {cookie_token}"}).status_code == 401
        assert client.delete("/auth/native-session").status_code == 400
        assert client.get("/me").status_code == 200


def test_cookie_writes_still_require_web_origin_with_invalid_bearer(tmp_path):
    _app_instance, client = _app(tmp_path)
    with client:
        client.post("/auth/register", json={"email": "web-origin@example.test", "password": PASSWORD})
        result = client.post("/workspaces", json={"name": "Denied"}, headers={
            "Origin": "https://untrusted.example.test", "Authorization": "Bearer invalid",
        })
        assert result.status_code == 403
        assert client.get("/workspaces").json() == []


def test_native_issuance_rejects_untrusted_origin(tmp_path):
    _app_instance, client = _app(tmp_path)
    with client:
        origin = {"Origin": "https://untrusted.example.test"}
        response = client.post("/auth/native-session/register", headers=origin, json={
            "email": "untrusted-origin@example.test", "password": PASSWORD,
        })
        assert response.status_code == 403
        assert "Access-Control-Allow-Origin" not in response.headers
