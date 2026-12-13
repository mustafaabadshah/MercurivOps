import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import inspect
from test_m63_1_chat_exclusions import _capture

from foundation import app as application
from foundation.store import AccountOAuthAttempt, Base, User, database
from services.migrate_account_authorization import upgrade

PASSWORD = "disposable-account-test-password"
API = "/api/v1"
ORIGIN = {"Origin": application.ORIGIN}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    app = application.create_app(f"sqlite:///{tmp_path / 'connections.sqlite3'}")
    with (TestClient(app, headers=ORIGIN) as owner, TestClient(app, headers=ORIGIN) as other,
          TestClient(app, headers=ORIGIN) as system_browser):
        for actor, email in [(owner, "identity@example.test"), (other, "other@example.test")]:
            assert actor.post(API + "/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
        workspace = owner.post(API + "/workspaces", json={"name": "OAuth evidence"}).json()["id"]
        yield app, owner, other, system_browser, API + "/workspaces/" + workspace


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_callback_owner_pkce_replay_refresh_and_disconnect(isolated, provider, monkeypatch):
    app, owner, other, browser, base = isolated
    root = base + "/account-authorization"
    assert owner.get(root).json() == {"github": True, "gitlab": True}
    start = owner.post(root + f"/{provider}/start")
    assert start.status_code == 201, start.text
    attempt = start.json()
    auth_query = parse_qs(urlsplit(attempt["url"]).query)
    assert "client_secret" not in auth_query and auth_query["code_challenge_method"] == ["S256"]
    callback = urlsplit(auth_query["redirect_uri"][0]).path
    code_path = f"{callback}?state={auth_query['state'][0]}&code=controlled-callback-code"
    with app.state.database() as db:
        stored = db.get(AccountOAuthAttempt, attempt["id"])
        assert stored.state_hash != auth_query["state"][0]
        assert stored.encrypted_payload and stored.encrypted_payload != auth_query["code_challenge"][0]
    counts = {"exchange": 0, "refresh": 0}

    def transport(request):
        path = request.url.path
        if request.method == "POST":
            data = parse_qs(request.content.decode())
            assert data["client_secret"] == ["controlled-client-credential"]
            if data["grant_type"] == ["refresh_token"]:
                counts["refresh"] += 1
                assert data["refresh_token"] == ["controlled-refresh"]
                return httpx.Response(200, json={"access_token": "refreshed-access", "refresh_token": "rotated-refresh",
                                                  "token_type": "bearer", "scope": "read_api", "expires_in": 3600})
            counts["exchange"] += 1
            assert data["code"] == ["controlled-callback-code"]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"][0].encode()).digest()).decode().rstrip("=")
            assert auth_query["code_challenge"] == [challenge]
            return httpx.Response(200, json={"access_token": "initial-access", "refresh_token": "controlled-refresh",
                                              "token_type": "bearer", "scope": "read_api", "expires_in": 1})
        if path.endswith("/user"):
            expected_access = "refreshed-access" if counts["refresh"] else "initial-access"
            assert request.headers["Authorization"] == "Bearer " + expected_access
            return httpx.Response(200, json={"id": 101, "login": "verified-fixture", "username": "verified-fixture"})
        assert request.headers["Authorization"] == "Bearer refreshed-access"
        assert request.url.params["membership"] == "true"
        return httpx.Response(200, json=[{"id": 202, "path_with_namespace": "fixture/web"}])

    app.state.account_oauth_transport = httpx.MockTransport(transport)
    assert browser.get(code_path.replace(f"/{provider}/", "/unknown/")).status_code == 400
    assert browser.get(callback, params={"state": "x" * 43, "code": "controlled-callback-code"}).status_code == 400
    assert counts == {"exchange": 0, "refresh": 0}
    complete = root + f"/attempts/{attempt['id']}/complete"
    assert owner.post(complete).json() == {"status": "pending"}
    assert browser.get(code_path).status_code == 200
    assert browser.get(code_path).status_code == 400
    assert other.post(complete).status_code == 404
    assert owner.get(base + "/connections/v31").json()["connections"] == []
    assert owner.post(complete).json() == {"status": "connected"}
    assert owner.post(complete).json() == {"status": "connected"}
    result = owner.get(base + "/connections/v31")
    assert "initial-access" not in result.text and "controlled-refresh" not in result.text
    connection, = result.json()["connections"]
    assert connection["external_account_id"] == "101" and connection["display_name"] == "verified-fixture"
    assert connection["verified_at"] and "credential_ref" not in connection

    if provider == "github":
        def available(token):
            assert token == "refreshed-access"
            return [{"installation_id": 202, "github_id": 303, "name": "fixture/web"}]

        monkeypatch.setattr(application.github, "available_repositories", available)
        resource = base + "/github/repositories"
    else:
        resource = root + "/gitlab/projects"
    for _ in range(2):
        data = owner.get(resource)
        assert data.status_code == 200 and data.json()[0]["name"] == "fixture/web"
    if provider == "gitlab":
        assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
        discovered = {}
        steps = [
            AIMessage(content="", tool_calls=[{"id": "oauth-discovery", "name": "discover_connector_reads",
                                               "args": {"connector_id": "gitlab-account"}}]),
            AIMessage(content="", tool_calls=[{"id": "oauth-read", "name": "invoke_connector_read", "args": {
                "capability_id": "gitlab.account.projects.list", "schema_version": 1, "arguments": {"limit": 4}}}]),
        ]
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: _capture(steps, discovered))
        response = owner.post(base + "/agent/run", json={"question": "List my GitLab projects"})
        assert response.status_code == 200, response.text
        assert discovered["oauth-discovery"]["capabilities"][0]["capability_id"] == "gitlab.account.projects.list"
        assert "fixture/web" in str(discovered["oauth-read"])
        assert "refreshed-access" not in str(discovered["oauth-read"])
        discovered.clear()
        response = owner.post(base + "/agent/run", json={"question": "List my GitLab projects",
                                                         "exclude_connection_ids": ["gitlab-account"]})
        assert response.status_code == 200, response.text
        assert not discovered["oauth-discovery"]["capabilities"] and "fixture/web" not in str(discovered["oauth-read"])
    assert counts == {"exchange": 1, "refresh": 1}
    connection_url = base + f"/connections/v31/{connection['connection_id']}"
    assert owner.post(connection_url + "/rotate", json={"new_secret": "manual-disposable-credential"}).status_code == 409
    assert owner.post(connection_url + "/revoke").status_code == 200
    assert owner.get(resource).status_code == 409


def test_denial_cancel_and_scope_keep_accounts_unlinked(isolated):
    app, owner, _, browser, base = isolated
    root = base + "/account-authorization"

    for expected in ("cancelled", "denied", "failed"):
        response = owner.post(root + "/gitlab/start")
        assert response.status_code == 201
        attempt = response.json()
        query = parse_qs(urlsplit(attempt["url"]).query)
        callback = urlsplit(query["redirect_uri"][0]).path
        status_path = root + f"/attempts/{attempt['id']}"
        if expected == "cancelled":
            assert owner.post(status_path + "/cancel").json()["status"] == "cancelled"
            assert browser.get(callback, params={"state": query["state"][0], "code": "unused-fixture"}).status_code == 400
        elif expected == "denied":
            assert browser.get(callback, params={"state": query["state"][0], "error": "access_denied"}).status_code == 200
        else:
            app.state.account_oauth_transport = httpx.MockTransport(lambda _: httpx.Response(200, json={
                "access_token": "limited-credential", "token_type": "Bearer", "scope": "openid",
            }))
            assert browser.get(callback, params={"state": query["state"][0], "code": "insufficient-scope"}).status_code == 200
        assert owner.post(status_path + "/complete").json() == {"status": expected}
    assert owner.get(base + "/connections/v31").json()["connections"] == []


def test_additive_oauth_migration_preserves_existing_accounts(tmp_path):
    engine, factory = database(f"sqlite:///{tmp_path / 'upgrade.sqlite3'}")
    tables = [table for table in Base.metadata.sorted_tables if table is not AccountOAuthAttempt.__table__]
    Base.metadata.create_all(engine, tables=tables)
    with factory.begin() as db:
        db.add(User(id="existing", identity="email:existing@example.test", label="Existing user"))
    assert not inspect(engine).has_table(AccountOAuthAttempt.__tablename__)
    assert upgrade(engine) is True
    assert upgrade(engine) is False
    assert inspect(engine).has_table(AccountOAuthAttempt.__tablename__)
    with factory() as db:
        assert db.get(User, "existing").label == "Existing user"
    engine.dispose()
