"""Adversarial local identity oracles; synthetic issuer, real RSA verification."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.oidc import IdentityProviderError, OIDCConfig, challenge, sha256
from foundation.store import (
    ExternalIdentity,
    IdentityAudit,
    IdentityLoginAttempt,
    Member,
    OrganizationMember,
    Session,
    User,
)

PASSWORD = "synthetic-r12-local-password"
ORIGIN = "https://workspace.example.test"
ISSUER = "https://issuer.example.test"


@pytest.fixture(scope="module")
def signing():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update(kid="fixture", use="sig", alg="RS256")
    return private, {"keys": [jwk]}


def claims(**overrides):
    current = int(time.time())
    return {
        "iss": ISSUER,
        "sub": "subject-one",
        "aud": "r12-client",
        "iat": current,
        "exp": current + 300,
        "auth_time": current,
        "nonce": "fixture-nonce",
        **overrides,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("iss", "https://attacker.example.test"),
        ("aud", "another-client"),
        ("sub", ""),
        ("exp", 1),
        ("iat", 1),
        ("iat", 9999999999),
        ("nbf", 9999999999),
        ("nonce", "foreign-nonce"),
        ("auth_time", 1),
        ("auth_time", True),
        ("azp", "another-client"),
        ("aud", ["r12-client", "another-client"]),
        ("exp", None),
        ("sub", None),
        ("nonce", None),
        ("auth_time", None),
    ],
)
def test_oidc_claim_validation(signing, field, value):
    private, keys = signing
    payload = claims()
    if value is None:
        payload.pop(field)
    else:
        payload[field] = value
    token = jwt.encode(payload, private, algorithm="RS256", headers={"kid": "fixture"})
    config = OIDCConfig(ISSUER, "r12-client", "https://api.example.test/auth/oidc/callback")
    with pytest.raises(IdentityProviderError):
        config.validate(token, keys, nonce_hash=sha256("fixture-nonce"))


def test_oidc_signature_algorithm_and_jwks_binding(signing):
    private, keys = signing
    config = OIDCConfig(ISSUER, "r12-client", "https://api.example.test/auth/oidc/callback")
    good = jwt.encode(claims(), private, algorithm="RS256", headers={"kid": "fixture"})
    assert config.validate(good, keys, nonce_hash=sha256("fixture-nonce"))["sub"] == "subject-one"
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for token, jwks in [
        (jwt.encode(claims(), attacker, algorithm="RS256", headers={"kid": "fixture"}), keys),
        (
            jwt.encode(claims(), "synthetic-hmac-credential-for-test", algorithm="HS256", headers={"kid": "fixture"}),
            keys,
        ),
        (jwt.encode(claims(), private, algorithm="RS256", headers={"kid": "unknown"}), keys),
        (good, {"keys": keys["keys"] * 2}),
        (
            jwt.encode(
                claims(), private, algorithm="RS256", headers={"kid": "fixture", "jku": "https://attacker.test/keys"}
            ),
            keys,
        ),
    ]:
        with pytest.raises(IdentityProviderError):
            config.validate(token, jwks, nonce_hash=sha256("fixture-nonce"))


@pytest.fixture
def identity_app(tmp_path, monkeypatch, signing):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local,oidc")
    monkeypatch.setenv("MERCURIVOPS_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("MERCURIVOPS_OIDC_CLIENT_ID", "r12-client")
    monkeypatch.setenv("MERCURIVOPS_OIDC_REDIRECT_URI", "https://api.example.test/auth/oidc/callback")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(application, "ORIGIN", ORIGIN)
    app = application.create_app("sqlite:///" + str(tmp_path / "identity.sqlite3"))
    private, keys = signing
    state = {"auth": {}, "subject": "subject-one", "calls": 0, "extra_claims": {}}

    def transport(request):
        assert request.url.host == "issuer.example.test"
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "/authorize",
                    "token_endpoint": ISSUER + "/token",
                    "jwks_uri": ISSUER + "/keys",
                    "response_types_supported": ["code"],
                    "response_modes_supported": ["form_post"],
                    "code_challenge_methods_supported": ["S256"],
                    "id_token_signing_alg_values_supported": ["RS256"],
                    "token_endpoint_auth_methods_supported": ["none"],
                },
            )
        if request.url.path == "/keys":
            return httpx.Response(200, json=keys)
        assert request.method == "POST" and request.url.path == "/token"
        state["calls"] += 1
        form = parse_qs(request.content.decode())
        assert form["redirect_uri"] == ["https://api.example.test/auth/oidc/callback"]
        assert form["client_id"] == ["r12-client"] and form["grant_type"] == ["authorization_code"]
        assert challenge(form["code_verifier"][0]) == state["auth"]["code_challenge"][0]
        payload = claims(
            sub=state["subject"], nonce=state["auth"]["nonce"][0], email="victim@example.test", **state["extra_claims"]
        )
        return httpx.Response(
            200,
            json={
                "id_token": jwt.encode(payload, private, algorithm="RS256", headers={"kid": "fixture"}),
                "access_token": "synthetic-issuer-access-token",
            },
        )

    app.state.identity_transport = httpx.MockTransport(transport)
    with TestClient(
        app, base_url="https://api.example.test", headers={"Origin": ORIGIN}, follow_redirects=False
    ) as client:
        yield app, client, state


def start_oidc(client, state, *, link=False):
    response = client.post("/account/identities/link" if link else "/auth/oidc/start")
    assert response.status_code == 303, response.text
    state["auth"] = parse_qs(urlsplit(response.headers["location"]).query)
    assert state["auth"]["response_mode"] == ["form_post"]
    assert state["auth"]["code_challenge_method"] == ["S256"]
    assert "client_secret" not in state["auth"]
    return {"state": state["auth"]["state"][0], "code": "synthetic-single-use-code"}


def register(client, email="victim@example.test"):
    response = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return client.get("/me").json()["id"]


def test_oidc_login_cookie_binding_replay_and_email_takeover(identity_app):
    app, client, state = identity_app
    victim = register(client)
    assert client.post("/auth/logout").status_code == 200
    form = start_oidc(client, state)
    with TestClient(app, base_url="https://api.example.test", follow_redirects=False) as foreign:
        assert foreign.post("/auth/oidc/callback", data=form).status_code == 400
    assert state["calls"] == 0
    response = client.post("/auth/oidc/callback", data=form)
    assert response.status_code == 303, response.text
    cookie = response.headers.get("set-cookie", "")
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    oidc_user = client.get("/me").json()["id"]
    assert oidc_user != victim
    assert client.post("/auth/oidc/callback", data=form).status_code == 400
    assert state["calls"] == 1
    assert client.post("/auth/logout").status_code == 200
    form = start_oidc(client, state)
    assert client.post("/auth/oidc/callback", data=form).status_code == 303
    assert client.get("/me").json()["id"] == oidc_user
    with app.state.database() as db:
        assert len(list(db.scalars(select(ExternalIdentity)))) == 1
        assert all("synthetic-issuer-access-token" not in row.target for row in db.scalars(select(IdentityAudit)))


def test_explicit_link_unlink_final_method_and_session_revocation(identity_app):
    _app, client, state = identity_app
    user_id = register(client)
    form = start_oidc(client, state, link=True)
    assert client.post("/auth/oidc/callback", data=form).status_code == 303
    assert client.get("/me").json()["id"] == user_id
    identity = client.get("/account/identities").json()[0]["id"]
    native = client.post("/auth/native-session", json={"email": "victim@example.test", "password": PASSWORD}).json()[
        "token"
    ]
    assert client.delete("/account/identities/" + identity).status_code == 200
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer " + native}).status_code == 401
    state["subject"] = "oidc-only"
    form = start_oidc(client, state)
    assert client.post("/auth/oidc/callback", data=form).status_code == 303
    identity = client.get("/account/identities").json()[0]["id"]
    assert client.delete("/account/identities/" + identity).status_code == 409
    assert client.get("/me").status_code == 200


def test_link_rejects_foreign_identity_and_logged_out_initiator(identity_app):
    app, client, state = identity_app
    form = start_oidc(client, state)
    assert client.post("/auth/oidc/callback", data=form).status_code == 303
    original = client.get("/me").json()["id"]
    client.post("/auth/logout")
    attacker = register(client, "attacker@example.test")
    form = start_oidc(client, state, link=True)
    assert client.post("/auth/oidc/callback", data=form).status_code == 409
    with app.state.database() as db:
        assert db.scalar(select(ExternalIdentity.user_id)) == original
    state["subject"] = "another-identity"
    form = start_oidc(client, state, link=True)
    client.post("/auth/logout")
    assert client.post("/auth/oidc/callback", data=form).status_code == 403
    with app.state.database() as db:
        assert not list(db.scalars(select(ExternalIdentity).where(ExternalIdentity.user_id == attacker)))


def test_oidc_expiry_invalid_claims_csrf_and_methods(identity_app):
    app, client, state = identity_app
    assert client.post("/auth/oidc/start", headers={"Origin": "https://attacker.test"}).status_code == 403
    form = start_oidc(client, state)
    with app.state.database.begin() as db:
        db.get(IdentityLoginAttempt, sha256(form["state"])).expires_at = 1
    assert client.post("/auth/oidc/callback", data=form).status_code == 400
    assert state["calls"] == 0
    state["extra_claims"] = {"aud": "untrusted-client"}
    form = start_oidc(client, state)
    assert client.post("/auth/oidc/callback", data=form).status_code == 400
    assert client.get("/me").status_code == 401
    with app.state.database() as db:
        assert not list(db.scalars(select(User)))


def test_account_suspension_membership_and_privilege_escalation(identity_app):
    app, client, _state = identity_app
    user = register(client)
    workspace = client.post("/workspaces", json={"name": "Personal"}).json()["id"]
    root = "/workspaces/" + workspace
    assert client.put(root + "/members/" + user, json={"role": "viewer"}).status_code == 409
    assert client.get("/account/export").json()["full_system_export"] is False
    native = client.post("/auth/native-session", json={"email": "victim@example.test", "password": PASSWORD}).json()[
        "token"
    ]
    assert client.post("/account/status", json={"status": "SUSPENDED"}).json()["data_deleted"] is False
    assert client.get(root + "/conversations").status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer " + native}).status_code == 401
    assert client.post("/auth/login", json={"email": "victim@example.test", "password": PASSWORD}).status_code == 401
    with app.state.database() as db:
        assert db.get(User, user).status == "SUSPENDED"
        assert not list(db.scalars(select(Session).where(Session.user_id == user)))
        assert db.get(Member, (workspace, user)) is not None
        assert list(db.scalars(select(OrganizationMember).where(OrganizationMember.user_id == user)))
