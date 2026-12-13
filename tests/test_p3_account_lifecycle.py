import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet

from foundation.store import AccountOAuthAttempt, SelfServiceConnectionRecord
from tests.test_product_account_oauth import isolated as isolated


def test_cancellation_during_exchange_cannot_publish_ready_result(isolated):
    app, owner, _, browser, base = isolated
    entered, release = Event(), Event()
    calls = []

    def transport(request):
        if request.method == "POST":
            calls.append("exchange")
            entered.set()
            assert release.wait(15), "Cancellation did not release the controlled exchange"
            return httpx.Response(200, json={"access_token": "cancelled-controlled-access", "token_type": "bearer"})
        return httpx.Response(200, json={"id": 101, "login": "cancelled-account"})

    app.state.account_oauth_transport = httpx.MockTransport(transport)
    attempt = owner.post(base + "/account-authorization/github/start").json()
    query = parse_qs(urlsplit(attempt["url"]).query)
    callback = urlsplit(query["redirect_uri"][0]).path
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(browser.get, callback, params={"state": query["state"][0], "code": "controlled-code"})
        try:
            assert entered.wait(15), "Callback never reached the controlled exchange"
            response = owner.post(base + "/account-authorization/attempts/" + attempt["id"] + "/cancel")
            assert response.status_code == 200 and response.json() == {"status": "cancelled"}
        finally:
            release.set()
        assert "did not complete" in result.result(timeout=15).text
    assert calls == ["exchange"]
    complete = owner.post(base + "/account-authorization/attempts/" + attempt["id"] + "/complete")
    assert complete.json() == {"status": "cancelled"}
    assert owner.get(base + "/connections/v31").json()["connections"] == []
    with app.state.database() as db:
        row = db.get(AccountOAuthAttempt, attempt["id"])
        assert row.status == "cancelled" and row.encrypted_payload is None


def authorize(isolated):
    app, owner, _, browser, base = isolated
    calls = {"exchange": 0, "identity": 0}
    def transport(request):
        if request.method == "POST":
            calls["exchange"] += 1
            return httpx.Response(200, json={"access_token": "p3-controlled-access", "refresh_token": "p3-controlled-refresh",
                                              "token_type": "bearer", "expires_in": 3600})
        assert request.url.path == "/user"
        assert request.headers["Authorization"] == "Bearer p3-controlled-access"
        calls["identity"] += 1
        return httpx.Response(200, json={"id": 101, "login": "controlled-account"})
    app.state.account_oauth_transport = httpx.MockTransport(transport)
    start = owner.post(base + "/account-authorization/github/start")
    assert start.status_code == 201
    attempt = start.json()
    query = parse_qs(urlsplit(attempt["url"]).query)
    callback = urlsplit(query["redirect_uri"][0]).path
    with app.state.database() as db:
        pending = db.get(AccountOAuthAttempt, attempt["id"]).encrypted_payload
    assert browser.get(callback, params={"state": query["state"][0], "code": "controlled-one-use-code"}).status_code == 200
    with app.state.database() as db:
        ready = db.get(AccountOAuthAttempt, attempt["id"]).encrypted_payload
    return attempt, query, callback, pending, ready, calls


def test_database_rollback_cannot_reexchange_consumed_authorization(isolated):
    app, owner, _, browser, base = isolated
    attempt, query, callback, pending, _, calls = authorize(isolated)
    with app.state.database.begin() as db:
        row = db.get(AccountOAuthAttempt, attempt["id"])
        row.status, row.encrypted_payload = "pending", pending
    response = browser.get(callback, params={"state": query["state"][0], "code": "controlled-one-use-code"})
    assert "did not complete" in response.text and calls["exchange"] == 1
    assert owner.post(base + "/account-authorization/attempts/" + attempt["id"] + "/complete").json() == {"status": "failed"}
    assert owner.get(base + "/connections/v31").json()["connections"] == []


def test_database_rollback_cannot_relink_consumed_result_or_revoked_secret(isolated, monkeypatch):
    import os
    app, owner, _, _, base = isolated
    attempt, _, _, _, ready, calls = authorize(isolated)
    sealed_payload = Fernet(os.environ["MERCURIVOPS_ENCRYPTION_KEY"].encode()).decrypt(ready.encode()).decode()
    envelope = json.loads(sealed_payload)
    assert envelope["purpose"] == "oauth-result" and "p3-controlled-access" not in sealed_payload
    complete = base + "/account-authorization/attempts/" + attempt["id"] + "/complete"
    assert owner.post(complete).json() == {"status": "connected"}
    connection, = owner.get(base + "/connections/v31").json()["connections"]
    connection_id = connection["connection_id"]
    with app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        snapshot = {key: getattr(row, key) for key in ("status", "connection_json", "revision", "credential_ref")}
    assert owner.post(base + "/connections/v31/" + connection_id + "/revoke").status_code == 200
    with app.state.database.begin() as db:
        auth = db.get(AccountOAuthAttempt, attempt["id"])
        auth.status, auth.encrypted_payload = "ready", ready
        row = db.get(SelfServiceConnectionRecord, connection_id)
        for key, value in snapshot.items():
            setattr(row, key, value)
    before = dict(calls)
    assert owner.post(complete).status_code == 409
    monkeypatch.setattr("foundation.github.available_repositories", lambda _: pytest.fail("Revoked credential reached provider"))
    assert owner.get(base + "/github/repositories").status_code == 409
    assert calls == before
