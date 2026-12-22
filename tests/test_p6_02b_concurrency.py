"""P6-02B concurrency-safe credential version state transition tests.

SQLite tests exercise conditional-update semantics only (SQLite has no row-level
lock semantics). PostgreSQL-marked tests exercise SELECT ... FOR UPDATE and CAS
concurrency against a disposable database.
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from foundation import app as application
from foundation.store import AuditEvent, Project, SelfServiceConnectionRecord, User
from foundation.v3 import StatefulGitLabHttpHarness, UniversalCredentialBroker
from foundation.v3.connection_broker import CredentialRotationPending, SelfServiceConnectionView
from services.migrate_database import upgrade
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg

API = "/api/v1"
PASSWORD = "disposable-p6-02b-password"
ORIGIN = {"Origin": application.ORIGIN}
INITIAL_SECRET = "p6-02b-disposable-initial-secret"
ROTATED_SECRET = "p6-02b-disposable-rotated-secret"
ROTATED_SECRET_2 = "p6-02b-disposable-rotated-secret-2"


def _configure_env(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    vault = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE", "COMPOSIO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    db_url = f"sqlite:///{(tmp_path / 'p6_02b.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        reg = client.post(API + "/auth/register", json={"email": "p6-02b@example.test", "password": PASSWORD})
        assert reg.status_code == 201, reg.text
        wid = client.post(API + "/workspaces", json={"name": "P6-02B Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02B Project", created_at=1, updated_at=1))
            user_id = db.scalar(select(User.id).where(User.identity == "email:p6-02b@example.test"))
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            user_id=user_id,
            vault=vault,
            db_url=db_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-02b@example.test",
        )


@pytest.fixture
def pg_env(pg, tmp_path, monkeypatch):
    engine, _factory = pg
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    vault = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    for key in ("MERCURIVOPS_DATABASE", "COMPOSIO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    app = application.create_app(pg_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        reg = client.post(API + "/auth/register", json={"email": "p6-02b-pg@example.test", "password": PASSWORD})
        assert reg.status_code == 201, reg.text
        wid = client.post(API + "/workspaces", json={"name": "P6-02B PG Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02B PG Project", created_at=1, updated_at=1))
            user_id = db.scalar(select(User.id).where(User.identity == "email:p6-02b-pg@example.test"))
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            user_id=user_id,
            vault=vault,
            db_url=pg_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-02b-pg@example.test",
        )


def _new_client(env):
    client = TestClient(env.app, headers=ORIGIN, raise_server_exceptions=False)
    login = client.post(API + "/auth/login", json={"email": env.email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return client


def _create_conn(env, *, provider="jenkins", secret=INITIAL_SECRET, resources=None, **extra):
    strategy = {
        "jenkins": "jenkins_api_token",
        "github": "github_app",
        "gitlab": "api_token",
        "azure_devops": "api_token",
    }[provider]
    default_resources = {
        "jenkins": ["https://jenkins.example.test/job/core"],
        "github": ["org/repo"],
        "gitlab": ["acme/platform-api"],
        "azure_devops": ["acme/project"],
    }[provider]
    body = {
        "provider_id": provider,
        "display_name": f"P6-02B {provider}",
        "ownership_scope": "PERSONAL",
        "auth_strategy": strategy,
        "resources": resources if resources is not None else default_resources,
    }
    if secret is not None:
        body["secret"] = secret
    body.update(extra)
    return env.client.post(env.base + "/connections/v31", json=body)


def _create_gitlab(env, secret, *, project_id="p1"):
    return _create_conn(
        env, provider="gitlab", secret=secret, resources=["acme/platform-api"],
        project_id=project_id, ownership_scope="PROJECT",
    )


def _rotate(client, base, connection_id, secret, **extra):
    body = {"new_secret": secret}
    body.update(extra)
    return client.post(f"{base}/connections/v31/{connection_id}/rotate", json=body)


def _state(env, connection_id):
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        assert row is not None
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        return SimpleNamespace(
            row_status=row.status,
            row_revision=row.revision,
            credential_ref=row.credential_ref,
            owner_id=row.owner_id,
            provider_id=row.provider_id,
            connection_json=row.connection_json,
            view=view,
        )


def _broker(env):
    return UniversalCredentialBroker(str(env.vault))


def _broker_version(env, connection_id, *, broker=None):
    state = _state(env, connection_id)
    return (broker or _broker(env)).credential_version(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, provider_id=state.provider_id,
    )


def _list_item(client, base, connection_id):
    response = client.get(base + "/connections/v31")
    assert response.status_code == 200, response.text
    return response, next(item for item in response.json()["connections"] if item["connection_id"] == connection_id)


def _seed_connection_row(
    env, connection_id, *, provider_id, auth_strategy, credential_ref,
    status="CONNECTED", health_status="healthy", credential_version=1,
):
    view = SelfServiceConnectionView(
        connection_id=connection_id, provider_id=provider_id, display_name="Seeded",
        owner_id=env.user_id, workspace_id=env.wid, auth_strategy=auth_strategy,
        credential_ref=credential_ref, credential_version=credential_version,
        status=status, health_status=health_status, revision=1,
    )
    with env.app.state.database.begin() as db:
        db.add(SelfServiceConnectionRecord(
            id=connection_id, workspace_id=env.wid, owner_id=env.user_id, provider_id=provider_id,
            credential_ref=credential_ref, status=status, revision=1,
            connection_json=view.model_dump_json(), updated_at=1,
        ))


def _set_pending_marker(
    env, connection_id, *, expected_version, rotation_id,
    previous_status="CONNECTED", previous_health_status="healthy",
):
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.rotation_pending = CredentialRotationPending(
            expected_version=expected_version,
            previous_status=previous_status,
            previous_health_status=previous_health_status,
            rotation_id=rotation_id,
        )
        view.status = "DEGRADED"
        view.health_status = "degraded"
        view.revision = row.revision + 1
        row.status = "DEGRADED"
        row.revision = view.revision
        row.connection_json = view.model_dump_json()
        db.commit()

def _set_raw_pending_marker(
    env, connection_id, *, expected_version, rotation_id=None,
    previous_status="CONNECTED", previous_health_status="healthy",
):
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        payload = json.loads(row.connection_json)
        pending = {
            "expected_version": expected_version,
            "previous_status": previous_status,
            "previous_health_status": previous_health_status,
            "started_at": "2026-12-15T00:00:00+00:00",
        }
        if rotation_id is not None:
            pending["rotation_id"] = rotation_id
        payload["rotation_pending"] = pending
        payload["status"] = "DEGRADED"
        payload["health_status"] = "degraded"
        payload["revision"] = row.revision + 1
        row.status = "DEGRADED"
        row.revision = payload["revision"]
        row.connection_json = json.dumps(payload)
        db.commit()

def test_rotation_eligibility_rejects_revoked_non_broker_and_non_connected(env):
    revoked_id = _create_conn(env).json()["connection_id"]
    revoked = env.client.post(f"{env.base}/connections/v31/{revoked_id}/revoke")
    assert revoked.status_code == 200, revoked.text
    before = _state(env, revoked_id)
    assert before.row_status == "REVOKED" and before.view.status == "REVOKED"
    response = _rotate(env.client, env.base, revoked_id, ROTATED_SECRET)
    assert 400 <= response.status_code < 500
    after = _state(env, revoked_id)
    assert after.connection_json == before.connection_json
    assert after.row_revision == before.row_revision and after.view.status == "REVOKED"
    assert after.view.rotation_pending is None

    seeded = [
        ("conn_composio", "github", "composio_managed", "ca_connected_account"),
        ("conn_oauth", "github", "oauth2_pkce", "cred_oauth_fixture"),
        ("conn_device", "local_agent", "device_enrollment", "cred_device_fixture"),
    ]
    for cid, provider, strategy, cred_ref in seeded:
        _seed_connection_row(env, cid, provider_id=provider, auth_strategy=strategy, credential_ref=cred_ref)
        before = _state(env, cid)
        response = _rotate(env.client, env.base, cid, ROTATED_SECRET)
        assert response.status_code == 409, (cid, response.text)
        after = _state(env, cid)
        assert after.connection_json == before.connection_json
        assert after.row_status == "CONNECTED" and after.view.health_status == "healthy"
        assert after.row_revision == 1 and after.view.rotation_pending is None

    missing_id = "conn_p6_02b_missing_credential"
    _seed_connection_row(
        env, missing_id, provider_id="jenkins", auth_strategy="jenkins_api_token",
        credential_ref=None, status="AUTHENTICATION_REQUIRED", health_status="unknown",
        credential_version=None,
    )
    before_missing = _state(env, missing_id)
    assert before_missing.credential_ref is None
    assert before_missing.view.credential_version is None
    assert before_missing.view.status == "AUTHENTICATION_REQUIRED"
    response = _rotate(env.client, env.base, missing_id, ROTATED_SECRET)
    assert response.status_code == 409
    after_missing = _state(env, missing_id)
    assert after_missing.credential_ref is None
    assert after_missing.connection_json == before_missing.connection_json
    assert after_missing.view.status == "AUTHENTICATION_REQUIRED"

    degraded_id = _create_conn(env).json()["connection_id"]
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, degraded_id)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.status = "DEGRADED"
        view.health_status = "degraded"
        view.revision = row.revision + 1
        row.status = "DEGRADED"
        row.revision = view.revision
        row.connection_json = view.model_dump_json()
        db.commit()
    before_degraded = _state(env, degraded_id)
    response = _rotate(env.client, env.base, degraded_id, ROTATED_SECRET)
    assert response.status_code == 409
    after_degraded = _state(env, degraded_id)
    assert after_degraded.connection_json == before_degraded.connection_json
    assert _broker_version(env, degraded_id) == 1

    pending_id = _create_conn(env).json()["connection_id"]
    _set_pending_marker(env, pending_id, expected_version=1, rotation_id="rot-pending-block")
    before_pending = _state(env, pending_id)
    response = _rotate(env.client, env.base, pending_id, ROTATED_SECRET, expected_version=1)
    assert response.status_code == 409
    after_pending = _state(env, pending_id)
    assert after_pending.connection_json == before_pending.connection_json
    assert after_pending.view.rotation_pending.rotation_id == "rot-pending-block"
    assert _broker_version(env, pending_id) == 1


@pytest.mark.parametrize("provider,strategy", [
    ("github", "github_app"),
    ("gitlab", "api_token"),
    ("jenkins", "jenkins_api_token"),
])
def test_valid_broker_rotation_strategies_allowed(env, provider, strategy):
    created = _create_conn(env, provider=provider)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    rotated = _rotate(env.client, env.base, connection_id, ROTATED_SECRET)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["secret_version"] == 2
    assert rotated.json()["revision"] == 3
    state = _state(env, connection_id)
    assert state.view.auth_strategy == strategy
    assert state.view.status == "CONNECTED" and state.view.health_status == "healthy"
    assert state.row_revision == 3 and state.view.revision == 3
    assert state.view.rotation_pending is None
    assert _broker_version(env, connection_id) == 2


def test_stale_expected_version_rejected_without_broker_or_db_change(env):
    connection_id = _create_conn(env).json()["connection_id"]
    assert _rotate(env.client, env.base, connection_id, ROTATED_SECRET, expected_version=1).status_code == 200
    before = _state(env, connection_id)
    broker_before = _broker_version(env, connection_id)
    stale = _rotate(env.client, env.base, connection_id, ROTATED_SECRET_2, expected_version=1)
    assert stale.status_code == 409
    assert ROTATED_SECRET_2 not in stale.text
    after = _state(env, connection_id)
    assert after.connection_json == before.connection_json
    assert after.row_revision == before.row_revision == 3
    assert _broker_version(env, connection_id) == broker_before == 2


def test_revocation_race_blocks_rotate_finalize_and_preserves_revoked(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    original_rotate = UniversalCredentialBroker.rotate_secret
    entered = threading.Event()
    release = threading.Event()

    def blocked_rotate(self, *args, **kwargs):
        result = original_rotate(self, *args, **kwargs)
        entered.set()
        assert release.wait(30), "rotation release timed out"
        return result

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", blocked_rotate)
    rotation_client = _new_client(env)
    outcome = {}

    def do_rotate():
        try:
            outcome["response"] = _rotate(rotation_client, env.base, connection_id, ROTATED_SECRET)
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=do_rotate, daemon=True)
    thread.start()
    try:
        assert entered.wait(30), "rotate_secret was not reached"
        revoke = env.client.post(f"{env.base}/connections/v31/{connection_id}/revoke")
        assert revoke.status_code == 200, revoke.text
        release.set()
        thread.join(30)
        assert not thread.is_alive()
    finally:
        release.set()
        rotation_client.close()
    assert "error" not in outcome, outcome.get("error")
    response = outcome["response"]
    assert response.status_code == 409
    assert ROTATED_SECRET not in response.text

    state = _state(env, connection_id)
    assert state.row_status == "REVOKED" and state.view.status == "REVOKED"
    assert state.view.health_status == "revoked"
    assert state.view.rotation_pending is None
    assert state.row_revision >= 3 and state.view.revision == state.row_revision
    with pytest.raises(PermissionError):
        _broker_version(env, connection_id)


def test_revocation_while_pending_before_broker_call_leaves_revoked(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    original_rotate = UniversalCredentialBroker.rotate_secret
    entered = threading.Event()
    release = threading.Event()

    def blocked_before(self, cred_ref, *args, **kwargs):
        entered.set()
        assert release.wait(30), "rotation release timed out"
        return original_rotate(self, cred_ref, *args, **kwargs)

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", blocked_before)
    rotation_client = _new_client(env)
    outcome = {}

    def do_rotate():
        try:
            outcome["response"] = _rotate(rotation_client, env.base, connection_id, ROTATED_SECRET)
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=do_rotate, daemon=True)
    thread.start()
    try:
        assert entered.wait(30), "rotate_secret was not reached"
        pending_state = _state(env, connection_id)
        assert pending_state.view.rotation_pending is not None
        assert pending_state.row_status == "DEGRADED"
        revoke = env.client.post(f"{env.base}/connections/v31/{connection_id}/revoke")
        assert revoke.status_code == 200, revoke.text
        release.set()
        thread.join(30)
        assert not thread.is_alive()
    finally:
        release.set()
        rotation_client.close()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"].status_code == 409

    state = _state(env, connection_id)
    assert state.row_status == "REVOKED" and state.view.status == "REVOKED"
    assert state.view.health_status == "revoked"
    assert state.view.rotation_pending is None
    assert state.row_revision >= 3 and state.view.revision == state.row_revision
    with pytest.raises(PermissionError):
        _broker_version(env, connection_id)


def test_revocation_racing_reconciliation_keeps_revoked(env):
    created = _create_gitlab(env, "glpat-initial-secret")
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    state = _state(env, connection_id)
    broker = _broker(env)
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret="glpat-test-token-123", expected_version=1,
    ) == 2
    _set_pending_marker(env, connection_id, expected_version=1, rotation_id="rot-revoke-reconcile")
    before = _state(env, connection_id)
    assert before.row_revision == 2 and before.view.rotation_pending is not None

    revoke = env.client.post(f"{env.base}/connections/v31/{connection_id}/revoke")
    assert revoke.status_code == 200, revoke.text
    revoked = _state(env, connection_id)
    assert revoked.row_status == "REVOKED" and revoked.view.status == "REVOKED"
    assert revoked.view.rotation_pending is None
    assert revoked.view.revocation_pending is False
    assert revoked.row_revision == 4
    with pytest.raises(PermissionError):
        _broker_version(env, connection_id)

    listing, item = _list_item(env.client, env.base, connection_id)
    assert item["status"] == "REVOKED"
    assert item["health_status"] == "revoked"
    assert item["rotation_pending"] is None
    assert item["revocation_pending"] is False
    assert item["revision"] == 4
    after = _state(env, connection_id)
    assert after.row_status == "REVOKED" and after.view.status == "REVOKED"
    assert "glpat-test-token-123" not in listing.text


def test_revoked_terminal_pending_cleared_without_resurrection(env):
    connection_id = _create_conn(env).json()["connection_id"]
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.status = "REVOKED"
        view.health_status = "revoked"
        view.rotation_pending = CredentialRotationPending(
            expected_version=1, previous_status="CONNECTED", previous_health_status="healthy",
            rotation_id="rot-revoked-terminal",
        )
        view.revision = row.revision + 1
        row.status = "REVOKED"
        row.revision = view.revision
        row.connection_json = view.model_dump_json()
        db.commit()
    _, item = _list_item(env.client, env.base, connection_id)
    assert item["status"] == "REVOKED" and item["health_status"] == "revoked"
    assert item["rotation_pending"] is None
    assert item["revision"] == 3
    state = _state(env, connection_id)
    assert state.row_status == "REVOKED" and state.view.status == "REVOKED"
    assert state.view.rotation_pending is None


def test_stale_restore_after_newer_revision_preserved(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    state_before = _state(env, connection_id)

    def stale_restore_rotate(self, cred_ref, *args, **kwargs):
        with env.app.state.database.begin() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            view.status = "CONNECTED"
            view.health_status = "healthy"
            view.credential_version = 1
            view.rotation_pending = None
            view.revision = row.revision + 1
            row.status = "CONNECTED"
            row.revision = view.revision
            row.connection_json = view.model_dump_json()
            db.commit()
        raise RuntimeError("simulated broker failure after newer revision")

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", stale_restore_rotate)
    response = _rotate(env.client, env.base, connection_id, ROTATED_SECRET)
    assert response.status_code == 503
    after = _state(env, connection_id)
    assert after.row_status == "CONNECTED"
    assert after.view.status == "CONNECTED" and after.view.health_status == "healthy"
    assert after.row_revision == 3 and after.view.revision == 3
    assert after.credential_ref == state_before.credential_ref
    with env.app.state.database() as db:
        audit = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.rotate",
            AuditEvent.detail.like("compensation_failed:%"),
        ))
        assert audit is not None

def test_n_plus_2_pending_reconciliation_fails_closed_without_advance(env):
    created = _create_gitlab(env, "glpat-initial-secret")
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-test-token-123")
    state = _state(env, connection_id)
    broker = _broker(env)
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret="glpat-test-token-123", expected_version=1,
    ) == 2
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret="glpat-test-token-456", expected_version=2,
    ) == 3
    _set_pending_marker(env, connection_id, expected_version=1, rotation_id="rot-n-plus-2")
    before = _state(env, connection_id)
    assert before.row_revision == 2 and before.view.credential_version == 1

    _, item = _list_item(env.client, env.base, connection_id)
    assert item["status"] == "DEGRADED" and item["health_status"] == "degraded"
    assert item["credential_version"] == 1
    assert item["rotation_pending"] is not None
    assert item["rotation_pending"]["rotation_id"] == "rot-n-plus-2"
    assert item["revision"] == 2
    mid = _state(env, connection_id)
    assert mid.row_revision == 2 and mid.view.credential_version == 1
    assert mid.view.rotation_pending is not None

    resolved = env.client.get(f"{env.base}/projects/p1/gitlab/status")
    assert resolved.status_code == 403
    assert "glpat-test-token" not in resolved.text and "glpat-initial-secret" not in resolved.text

    rotated = _rotate(env.client, env.base, connection_id, "glpat-test-token-456", expected_version=1)
    assert rotated.status_code == 409
    after = _state(env, connection_id)
    assert after.row_status == "DEGRADED"
    assert after.view.credential_version == 1
    assert after.view.rotation_pending is not None
    assert after.view.rotation_pending.rotation_id == "rot-n-plus-2"
    assert after.row_revision == 2
    assert _broker_version(env, connection_id) == 3


@pytest.mark.parametrize("legacy_rotation_id", [None, ""])
def test_legacy_pending_marker_without_rotation_id_fails_closed(env, legacy_rotation_id):
    created = _create_gitlab(env, "glpat-initial-secret")
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token=ROTATED_SECRET)
    state = _state(env, connection_id)
    broker = _broker(env)
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret=ROTATED_SECRET, expected_version=1,
    ) == 2
    _set_raw_pending_marker(env, connection_id, expected_version=1, rotation_id=legacy_rotation_id)
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        raw_before = row.connection_json
        assert row.revision == 2 and row.status == "DEGRADED"
    _, item = _list_item(env.client, env.base, connection_id)
    assert item["status"] == "DEGRADED" and item["health_status"] == "degraded"
    assert item["credential_version"] == 1
    assert item["rotation_pending"] is not None
    if legacy_rotation_id is None:
        assert "rotation_id" not in item["rotation_pending"]
    else:
        assert item["rotation_pending"]["rotation_id"] == ""
    assert item["revision"] == 2
    resolved = env.client.get(f"{env.base}/projects/p1/gitlab/status")
    assert resolved.status_code == 403
    assert "glpat-initial-secret" not in resolved.text and ROTATED_SECRET not in resolved.text
    rotated = _rotate(env.client, env.base, connection_id, ROTATED_SECRET_2)
    assert rotated.status_code == 409
    assert ROTATED_SECRET_2 not in rotated.text
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        assert row.connection_json == raw_before
        assert row.revision == 2 and row.status == "DEGRADED"
        credential_ref = row.credential_ref
        owner_id = row.owner_id
        provider_id = row.provider_id
    assert broker.credential_version(
        credential_ref, workspace_id=env.wid, owner_id=owner_id,
        connection_id=connection_id, provider_id=provider_id,
    ) == 2


def test_broker_unavailable_reconciliation_degrades_without_connected_lie(env, monkeypatch):
    gitlab_id = _create_gitlab(env, "glpat-initial-secret").json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-test-token-123")
    _set_pending_marker(env, gitlab_id, expected_version=1, rotation_id="rot-broker-down")
    healthy_id = _create_conn(env).json()["connection_id"]

    def unavailable(self, *args, **kwargs):
        raise PermissionError("simulated broker unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(UniversalCredentialBroker, "credential_version", unavailable)
        response = env.client.get(env.base + "/connections/v31")
        assert response.status_code == 200, response.text
        items = {item["connection_id"]: item for item in response.json()["connections"]}
        pending_item = items[gitlab_id]
        assert pending_item["status"] == "DEGRADED"
        assert pending_item["health_status"] == "degraded"
        assert pending_item["rotation_pending"] is not None
        assert pending_item["rotation_pending"]["rotation_id"] == "rot-broker-down"
        healthy_item = items[healthy_id]
        assert healthy_item["status"] == "DEGRADED"
        assert healthy_item["health_status"] == "degraded"
        assert healthy_item["revision"] == 2
        assert "initial-secret" not in response.text and "test-token" not in response.text

        resolved = env.client.get(f"{env.base}/projects/p1/gitlab/status")
        assert resolved.status_code == 403
        assert _rotate(env.client, env.base, gitlab_id, ROTATED_SECRET, expected_version=1).status_code == 409
        assert _rotate(env.client, env.base, healthy_id, ROTATED_SECRET).status_code == 409

    pending_state = _state(env, gitlab_id)
    assert pending_state.row_status == "DEGRADED"
    assert pending_state.view.rotation_pending is not None
    assert pending_state.view.credential_version == 1
    healthy_state = _state(env, healthy_id)
    assert healthy_state.row_status == "DEGRADED"
    assert healthy_state.view.status == "DEGRADED"
    assert healthy_state.view.health_status == "degraded"
    assert healthy_state.row_revision == 2 and healthy_state.view.revision == 2


def test_compensation_failure_leaves_durable_degraded_pending_and_audit(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql(
            "CREATE TRIGGER p602b_block_restore BEFORE UPDATE ON self_service_connections "
            "WHEN OLD.status = 'DEGRADED' AND NEW.status = 'CONNECTED' "
            "BEGIN SELECT RAISE(ABORT, 'simulated restore failure'); END"
        )

    def unable_rotate(self, *args, **kwargs):
        raise RuntimeError("simulated broker unavailable")

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", unable_rotate)
    response = _rotate(env.client, env.base, connection_id, ROTATED_SECRET)
    assert response.status_code == 503
    assert ROTATED_SECRET not in response.text and INITIAL_SECRET not in response.text

    state = _state(env, connection_id)
    assert state.row_status == "DEGRADED"
    assert state.view.status == "DEGRADED" and state.view.health_status == "degraded"
    assert state.row_revision == 2 and state.view.revision == 2
    assert state.view.credential_version == 1
    assert state.view.rotation_pending is not None
    assert state.view.rotation_pending.rotation_id
    assert state.view.rotation_pending.expected_version == 1
    assert _broker_version(env, connection_id) == 1
    with env.app.state.database() as db:
        audit = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.rotate",
            AuditEvent.detail.like("compensation_failed:%"),
        ))
        assert audit is not None
        assert audit.decision == "denied"
        assert state.view.rotation_pending.rotation_id in audit.detail


def test_conditional_update_rowcount_zero_never_reports_success(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    revoke_id = _create_conn(env).json()["connection_id"]
    before = _state(env, connection_id)
    before_revoke = _state(env, revoke_id)
    original_execute = Session.execute
    blocked = {"count": 0}

    class _ZeroRowcount:
        rowcount = 0

    def zero_update_execute(self, statement, *args, **kwargs):
        table = getattr(statement, "table", None)
        if (getattr(table, "name", None) == "self_service_connections"
                and (getattr(statement, "is_update", False)
                     or statement.__class__.__name__ == "Update")):
            blocked["count"] += 1
            return _ZeroRowcount()
        return original_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "execute", zero_update_execute)
    response = _rotate(env.client, env.base, connection_id, ROTATED_SECRET)
    assert response.status_code == 409
    assert blocked["count"] == 1
    after = _state(env, connection_id)
    assert after.connection_json == before.connection_json
    assert after.row_revision == before.row_revision == 1
    assert after.view.rotation_pending is None
    assert _broker_version(env, connection_id) == 1

    revoke = env.client.post(f"{env.base}/connections/v31/{revoke_id}/revoke")
    assert revoke.status_code == 409
    assert blocked["count"] == 4
    after_revoke = _state(env, revoke_id)
    assert after_revoke.connection_json == before_revoke.connection_json
    assert after_revoke.row_status == "CONNECTED"
    assert after_revoke.row_revision == before_revoke.row_revision == 1


def test_rotate_response_lost_after_broker_commit_leaves_pending_and_repairs(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    original_rotate = UniversalCredentialBroker.rotate_secret

    def lost_response(self, *args, **kwargs):
        original_rotate(self, *args, **kwargs)
        raise RuntimeError("simulated lost broker response after commit")

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", lost_response)
    response = _rotate(env.client, env.base, connection_id, ROTATED_SECRET)
    assert response.status_code == 503
    assert ROTATED_SECRET not in response.text
    state = _state(env, connection_id)
    assert state.row_status == "DEGRADED"
    assert state.view.status == "DEGRADED" and state.view.health_status == "degraded"
    assert state.view.credential_version == 1
    assert state.row_revision == 2 and state.view.revision == 2
    assert state.view.rotation_pending is not None
    assert state.view.rotation_pending.expected_version == 1
    assert _broker_version(env, connection_id) == 2

    listing, item = _list_item(env.client, env.base, connection_id)
    assert item["status"] == "CONNECTED" and item["health_status"] == "healthy"
    assert item["credential_version"] == 2 and item["revision"] == 3
    assert item["rotation_pending"] is None
    repaired = _state(env, connection_id)
    assert repaired.row_revision == 3 and repaired.view.revision == 3
    assert repaired.view.credential_version == 2
    assert _broker_version(env, connection_id) == 2
    assert ROTATED_SECRET not in listing.text

def test_process_interruption_pending_n_plus_1_reconciles_forward_after_restart(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app1 = application.create_app(db_url)
    with TestClient(app1, headers=ORIGIN, raise_server_exceptions=False) as client1:
        assert client1.post(API + "/auth/register", json={"email": "p6-02b-crash@example.test", "password": PASSWORD}).status_code == 201
        wid = client1.post(API + "/workspaces", json={"name": "P6-02B Crash"}).json()["id"]
        with app1.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02B Crash Project", created_at=1, updated_at=1))
        base = f"{API}/workspaces/{wid}"
        created = client1.post(base + "/connections/v31", json={
            "provider_id": "gitlab", "display_name": "Crash target", "ownership_scope": "PROJECT",
            "project_id": "p1", "auth_strategy": "api_token", "secret": "glpat-initial-secret",
            "resources": ["acme/platform-api"],
        })
        assert created.status_code == 200, created.text
        connection_id = created.json()["connection_id"]
        with app1.state.database() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id)
            broker = UniversalCredentialBroker(str(vault))
            assert broker.rotate_secret(
                row.credential_ref, workspace_id=wid, owner_id=row.owner_id,
                connection_id=connection_id, new_plaintext_secret="glpat-test-token-123", expected_version=1,
            ) == 2
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            view.rotation_pending = CredentialRotationPending(
                expected_version=1, previous_status="CONNECTED", previous_health_status="healthy",
                rotation_id="rot-crash-forward",
            )
            view.status = "DEGRADED"
            view.health_status = "degraded"
            view.revision = row.revision + 1
            row.status = "DEGRADED"
            row.revision = view.revision
            row.connection_json = view.model_dump_json()
            db.commit()

    app2 = application.create_app(db_url)
    with TestClient(app2, headers=ORIGIN, raise_server_exceptions=False) as client2:
        login = client2.post(API + "/auth/login", json={"email": "p6-02b-crash@example.test", "password": PASSWORD})
        assert login.status_code == 200, login.text
        app2.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-test-token-123")
        base = f"{API}/workspaces/{wid}"
        blocked = client2.get(f"{base}/projects/p1/gitlab/status")
        assert blocked.status_code == 403
        assert "glpat-test-token-123" not in blocked.text and "glpat-initial-secret" not in blocked.text

        listing, item = _list_item(client2, base, connection_id)
        assert item["status"] == "CONNECTED" and item["health_status"] == "healthy"
        assert item["credential_version"] == 2 and item["revision"] == 3
        assert item["rotation_pending"] is None
        assert "glpat-test-token" not in listing.text
        with app2.state.database() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            assert row.revision == 3 and view.revision == 3
            assert view.credential_version == 2 and view.rotation_pending is None
            cred_ref, owner_id = row.credential_ref, row.owner_id
        broker = UniversalCredentialBroker(str(vault))
        assert broker.credential_version(
            cred_ref, workspace_id=wid, owner_id=owner_id,
            connection_id=connection_id, provider_id="gitlab",
        ) == 2
        resolved = client2.get(f"{base}/projects/p1/gitlab/status")
        assert resolved.status_code == 200, resolved.text
        assert "glpat-test-token-123" not in resolved.text


def test_restart_with_pending_rotation_repairs_rollback_and_blocks_until_list(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app1 = application.create_app(db_url)
    with TestClient(app1, headers=ORIGIN, raise_server_exceptions=False) as client1:
        assert client1.post(API + "/auth/register", json={"email": "p6-02b-rollback@example.test", "password": PASSWORD}).status_code == 201
        wid = client1.post(API + "/workspaces", json={"name": "P6-02B Rollback"}).json()["id"]
        with app1.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02B Rollback Project", created_at=1, updated_at=1))
        base = f"{API}/workspaces/{wid}"
        created = client1.post(base + "/connections/v31", json={
            "provider_id": "gitlab", "display_name": "Rollback target", "ownership_scope": "PROJECT",
            "project_id": "p1", "auth_strategy": "api_token", "secret": "glpat-initial-secret",
            "resources": ["acme/platform-api"],
        })
        assert created.status_code == 200, created.text
        connection_id = created.json()["connection_id"]
        _set_pending_marker(
            SimpleNamespace(app=app1, wid=wid), connection_id,
            expected_version=1, rotation_id="rot-crash-rollback",
        )

    app2 = application.create_app(db_url)
    with TestClient(app2, headers=ORIGIN, raise_server_exceptions=False) as client2:
        assert client2.post(API + "/auth/login", json={"email": "p6-02b-rollback@example.test", "password": PASSWORD}).status_code == 200
        app2.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-initial-secret")
        base = f"{API}/workspaces/{wid}"
        blocked = client2.get(f"{base}/projects/p1/gitlab/status")
        assert blocked.status_code == 403
        listing, item = _list_item(client2, base, connection_id)
        assert item["status"] == "CONNECTED" and item["health_status"] == "healthy"
        assert item["credential_version"] == 1 and item["revision"] == 3
        assert item["rotation_pending"] is None
        with app2.state.database() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            assert row.revision == 3 and view.revision == 3
            assert view.credential_version == 1 and view.rotation_pending is None
            cred_ref, owner_id = row.credential_ref, row.owner_id
        broker = UniversalCredentialBroker(str(vault))
        assert broker.credential_version(
            cred_ref, workspace_id=wid, owner_id=owner_id,
            connection_id=connection_id, provider_id="gitlab",
        ) == 1
        resolved = client2.get(f"{base}/projects/p1/gitlab/status")
        assert resolved.status_code == 200, resolved.text
        assert "glpat-initial-secret" not in listing.text and "glpat-initial-secret" not in resolved.text


@pytest.mark.postgres
def test_two_simultaneous_rotations_same_expected_version_postgres(pg_env):
    clients = [_new_client(pg_env), _new_client(pg_env)]
    try:
        for iteration in range(3):
            connection_id = _create_conn(pg_env).json()["connection_id"]
            barrier = threading.Barrier(2)
            results = [None, None]

            def worker(index, *, barrier=barrier, connection_id=connection_id,
                       iteration=iteration, results=results):
                barrier.wait(timeout=30)
                response = _rotate(
                    clients[index], pg_env.base, connection_id,
                    f"p6-02b-concurrent-{iteration}-{index}", expected_version=1,
                )
                results[index] = (response.status_code, response.text)

            threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in (0, 1)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
                assert not thread.is_alive()

            statuses = sorted(code for code, _text in results)
            assert statuses == [200, 409], results
            loser_text = next(text for code, text in results if code == 409)
            for secret in ("p6-02b-concurrent", INITIAL_SECRET):
                assert secret not in loser_text
            state = _state(pg_env, connection_id)
            assert state.row_status == "CONNECTED"
            assert state.view.status == "CONNECTED" and state.view.health_status == "healthy"
            assert state.view.credential_version == 2
            assert state.row_revision == 3 and state.view.revision == 3
            assert state.view.rotation_pending is None
            assert _broker_version(pg_env, connection_id) == 2
    finally:
        for client in clients:
            client.close()


@pytest.mark.postgres
def test_revocation_race_blocks_rotate_finalize_postgres(pg_env, monkeypatch):
    connection_id = _create_conn(pg_env).json()["connection_id"]
    original_rotate = UniversalCredentialBroker.rotate_secret
    entered = threading.Event()
    release = threading.Event()

    def blocked_rotate(self, *args, **kwargs):
        result = original_rotate(self, *args, **kwargs)
        entered.set()
        assert release.wait(30), "rotation release timed out"
        return result

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", blocked_rotate)
    rotation_client = _new_client(pg_env)
    outcome = {}

    def do_rotate():
        try:
            outcome["response"] = _rotate(rotation_client, pg_env.base, connection_id, ROTATED_SECRET)
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=do_rotate, daemon=True)
    thread.start()
    try:
        assert entered.wait(30), "rotate_secret was not reached"
        revoke = pg_env.client.post(f"{pg_env.base}/connections/v31/{connection_id}/revoke")
        assert revoke.status_code == 200, revoke.text
        release.set()
        thread.join(30)
        assert not thread.is_alive()
    finally:
        release.set()
        rotation_client.close()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["response"].status_code == 409
    assert ROTATED_SECRET not in outcome["response"].text
    state = _state(pg_env, connection_id)
    assert state.row_status == "REVOKED" and state.view.status == "REVOKED"
    assert state.view.health_status == "revoked"
    assert state.view.rotation_pending is None
    assert state.row_revision >= 3 and state.view.revision == state.row_revision
    with pytest.raises(PermissionError):
        _broker_version(pg_env, connection_id)
