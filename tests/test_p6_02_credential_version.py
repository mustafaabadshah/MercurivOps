"""P6-02 regression tests: v3 connection credential version lifecycle and broker/DB consistency."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from foundation import app as application
from foundation.store import AuditEvent, Project, SelfServiceConnectionRecord, User
from foundation.v3 import StatefulGitLabHttpHarness, UniversalCredentialBroker
from foundation.v3.connection_broker import SelfServiceConnectionView
from foundation.v3.production_credentials import ProductionCredentialConfig

API = "/api/v1"
PASSWORD = "disposable-p6-02-password"
ORIGIN = {"Origin": application.ORIGIN}
INITIAL_SECRET = "p6-02-disposable-initial-secret"
ROTATED_SECRET = "p6-02-disposable-rotated-secret-2"
ROTATED_SECRET_3 = "p6-02-disposable-rotated-secret-3"
ROTATED_SECRET_4 = "p6-02-disposable-rotated-secret-4"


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
    db_url = f"sqlite:///{(tmp_path / 'p6_02.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        reg = client.post(API + "/auth/register", json={"email": "p6-02@example.test", "password": PASSWORD})
        assert reg.status_code == 201
        wid = client.post(API + "/workspaces", json={"name": "P6-02 Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02 Project", created_at=1, updated_at=1))
            user_id = db.scalar(select(User.id).where(User.identity == "email:p6-02@example.test"))
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            user_id=user_id,
            vault=vault,
            db_url=db_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-02@example.test",
        )


def _create_conn(env, *, provider="jenkins", secret=INITIAL_SECRET, resources=None, **extra):
    body = {
        "provider_id": provider,
        "display_name": "P6-02 connection",
        "ownership_scope": "PERSONAL",
        "auth_strategy": "jenkins_api_token" if provider == "jenkins" else "api_token",
        "resources": resources if resources is not None else ["https://jenkins.example.test/job/core"],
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


def _seed_authentication_required_connection(env, connection_id):
    view = SelfServiceConnectionView(
        connection_id=connection_id, provider_id="jenkins", display_name="Seeded legacy Jenkins",
        owner_id=env.user_id, workspace_id=env.wid, auth_strategy="jenkins_api_token",
        credential_ref=None, credential_version=None, status="AUTHENTICATION_REQUIRED",
        health_status="unknown", revision=1,
    )
    with env.app.state.database.begin() as db:
        db.add(SelfServiceConnectionRecord(
            id=connection_id, workspace_id=env.wid, owner_id=env.user_id, provider_id="jenkins",
            credential_ref=None, status="AUTHENTICATION_REQUIRED", revision=1,
            connection_json=view.model_dump_json(), updated_at=1,
        ))


def _rotate(env, connection_id, secret, **extra):
    body = {"new_secret": secret}
    body.update(extra)
    return env.client.post(f"{env.base}/connections/v31/{connection_id}/rotate", json=body)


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


def _list_item(env, connection_id):
    response = env.client.get(env.base + "/connections/v31")
    assert response.status_code == 200, response.text
    return response, next(item for item in response.json()["connections"] if item["connection_id"] == connection_id)


def test_create_persists_credential_version_in_api_db_list_and_broker(env):
    response = _create_conn(env)
    assert response.status_code == 200, response.text
    assert INITIAL_SECRET not in response.text
    created = response.json()
    connection_id = created["connection_id"]
    assert created["credential_version"] == 1
    assert created["revision"] == 1
    assert created["status"] == "CONNECTED"
    assert created["health_status"] == "healthy"

    state = _state(env, connection_id)
    assert state.view.credential_version == 1
    assert state.view.revision == 1
    assert state.row_revision == 1
    assert state.view.rotation_pending is None
    assert _broker_version(env, connection_id) == 1

    listing, item = _list_item(env, connection_id)
    assert item["credential_version"] == 1
    assert item["revision"] == 1
    assert INITIAL_SECRET not in listing.text


def test_rotate_with_and_without_expected_version_advances_version_and_revision(env):
    connection_id = _create_conn(env).json()["connection_id"]
    broker = _broker(env)

    r1 = _rotate(env, connection_id, ROTATED_SECRET)
    assert r1.status_code == 200, r1.text
    assert ROTATED_SECRET not in r1.text
    assert r1.json() == {
        "connection_id": connection_id, "secret_version": 2,
        "credential_version": 2, "revision": 3,
    }
    state1 = _state(env, connection_id)
    assert state1.row_revision == 3 and state1.view.revision == 3
    assert state1.view.credential_version == 2
    assert state1.view.status == "CONNECTED" and state1.view.health_status == "healthy"
    assert state1.view.rotation_pending is None
    assert _broker_version(env, connection_id, broker=broker) == 2
    handle, secret = broker.resolve_for_execution(
        state1.credential_ref, workspace_id=env.wid, owner_id=state1.owner_id,
        connection_id=connection_id, provider_id="jenkins", expected_version=2,
    )
    assert handle.secret_version == 2 and secret == ROTATED_SECRET

    r2 = _rotate(env, connection_id, ROTATED_SECRET_3, expected_version=2)
    assert r2.status_code == 200, r2.text
    assert r2.json()["secret_version"] == 3 and r2.json()["revision"] == 5
    state2 = _state(env, connection_id)
    assert state2.row_revision == 5 and state2.view.revision == 5
    assert state2.view.credential_version == 3
    assert _broker_version(env, connection_id, broker=broker) == 3

    r3 = _rotate(env, connection_id, ROTATED_SECRET_4, expected_version=3)
    assert r3.status_code == 200, r3.text
    assert r3.json()["secret_version"] == 4 and r3.json()["revision"] == 7
    state3 = _state(env, connection_id)
    assert state3.row_revision == 7 and state3.view.revision == 7
    assert state3.view.credential_version == 4
    assert _broker_version(env, connection_id, broker=broker) == 4

    listing, item = _list_item(env, connection_id)
    assert item["credential_version"] == 4 and item["revision"] == 7
    for value in (INITIAL_SECRET, ROTATED_SECRET, ROTATED_SECRET_3, ROTATED_SECRET_4):
        assert value not in r1.text + r2.text + r3.text + listing.text


def test_stale_expected_version_rejected_without_broker_or_db_change(env):
    connection_id = _create_conn(env).json()["connection_id"]
    assert _rotate(env, connection_id, ROTATED_SECRET, expected_version=1).status_code == 200
    before = _state(env, connection_id)
    broker_before = _broker_version(env, connection_id)

    stale = _rotate(env, connection_id, ROTATED_SECRET_3, expected_version=1)
    assert stale.status_code == 409
    assert stale.status_code < 500
    assert ROTATED_SECRET_3 not in stale.text
    after = _state(env, connection_id)
    assert after.row_revision == before.row_revision == 3
    assert after.view.revision == before.view.revision == 3
    assert after.view.credential_version == before.view.credential_version == 2
    assert after.connection_json == before.connection_json
    assert after.view.rotation_pending is None
    assert _broker_version(env, connection_id) == broker_before == 2


def test_rotate_failures_are_bounded_and_never_leave_connected_lie(env):
    # Missing credential reference
    missing_id = "conn_p6_02_missing_credential"
    _seed_authentication_required_connection(env, missing_id)
    before_missing = _state(env, missing_id)
    assert before_missing.credential_ref is None
    assert before_missing.view.credential_version is None
    assert before_missing.view.status == "AUTHENTICATION_REQUIRED"
    missing = _rotate(env, missing_id, ROTATED_SECRET)
    assert missing.status_code == 409 and missing.status_code < 500
    assert ROTATED_SECRET not in missing.text
    missing_state = _state(env, missing_id)
    assert missing_state.credential_ref is None
    assert missing_state.view.credential_version is None
    assert missing_state.view.status == "AUTHENTICATION_REQUIRED"
    assert missing_state.view.rotation_pending is None

    # Empty secret
    connection_id = _create_conn(env).json()["connection_id"]
    before = _state(env, connection_id)
    empty = _rotate(env, connection_id, "   ")
    assert 400 <= empty.status_code < 500
    after_empty = _state(env, connection_id)
    assert after_empty.connection_json == before.connection_json
    assert after_empty.row_revision == before.row_revision == 1
    assert after_empty.view.rotation_pending is None
    assert _broker_version(env, connection_id) == 1
    assert "   " not in empty.text

    # Revoked broker credential
    revoked_id = _create_conn(env, secret="p6-02-revoked-secret").json()["connection_id"]
    revoked_state = _state(env, revoked_id)
    broker = _broker(env)
    broker.revoke_secret(revoked_state.credential_ref, workspace_id=env.wid, owner_id=revoked_state.owner_id)
    revoked = _rotate(env, revoked_id, "p6-02-new-secret-after-revoke")
    assert 400 <= revoked.status_code < 500
    assert "p6-02-revoked-secret" not in revoked.text and "p6-02-new-secret-after-revoke" not in revoked.text
    after_revoked = _state(env, revoked_id)
    assert after_revoked.view.status != "CONNECTED"
    assert after_revoked.view.status == "DEGRADED"
    assert after_revoked.view.health_status == "degraded"
    assert after_revoked.view.rotation_pending is None
    assert after_revoked.row_revision == 2 and after_revoked.view.revision == 2

    # Recovery quarantine
    quarantined_id = _create_conn(env, secret="p6-02-quarantined-secret").json()["connection_id"]
    broker.advance_recovery_generation(reason="p6-02-test")
    quarantined = _rotate(env, quarantined_id, "p6-02-new-secret-after-quarantine")
    assert 400 <= quarantined.status_code < 500
    after_quarantine = _state(env, quarantined_id)
    assert after_quarantine.view.status != "CONNECTED"
    assert after_quarantine.view.health_status != "healthy"
    assert "p6-02-quarantined-secret" not in quarantined.text
    assert "p6-02-new-secret-after-quarantine" not in quarantined.text


def test_create_db_failure_rolls_back_and_revokes_new_broker_secret(env):
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql(
            "CREATE TRIGGER p602_block_connection_insert BEFORE INSERT ON self_service_connections "
            "WHEN NEW.provider_id = 'jenkins' BEGIN SELECT RAISE(ABORT, 'simulated create DB failure'); END"
        )
    response = _create_conn(env, secret="p6-02-unpersisted-secret")
    assert response.status_code >= 400
    assert "p6-02-unpersisted-secret" not in response.text
    with env.app.state.database() as db:
        assert db.scalars(select(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.provider_id == "jenkins",
        )).all() == []
    records = json.loads((env.vault / "broker_records.json").read_text(encoding="utf-8"))
    stored = [record for record in records.values() if record.get("provider_id") == "jenkins"]
    assert stored and all(record["revoked"] is True for record in stored)
    assert "p6-02-unpersisted-secret" not in (env.vault / "broker_records.json").read_text(encoding="utf-8")
    with env.app.state.database() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.workspace_id == env.wid)).all()
        assert not [e for e in events if e.action == "connection.v31.create.compensation_failed"]
        assert all("p6-02-unpersisted-secret" not in e.detail for e in events)


def test_persistent_final_commit_failure_leaves_pending_degraded_and_blocks_resolution(env, caplog):
    caplog.set_level(logging.DEBUG)
    connection_id = _create_gitlab(env, "glpat-initial-secret").json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-test-token-123")
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql(
            "CREATE TRIGGER p602_block_final_update BEFORE UPDATE ON self_service_connections "
            f"WHEN OLD.id = '{connection_id}' "
            "AND instr(OLD.connection_json, '\"rotation_pending\":{\"expected_version\"') > 0 "
            "AND instr(NEW.connection_json, '\"rotation_pending\":null') > 0 "
            "BEGIN SELECT RAISE(ABORT, 'simulated final commit failure'); END"
        )

    failed = _rotate(env, connection_id, "glpat-test-token-123")
    assert failed.status_code == 503
    assert "glpat-initial-secret" not in failed.text and "glpat-test-token-123" not in failed.text
    state = _state(env, connection_id)
    assert state.view.credential_version == 1
    assert state.row_revision == 2 and state.view.revision == 2
    assert state.view.rotation_pending is not None
    assert state.view.rotation_pending.expected_version == 1
    assert state.view.rotation_pending.rotation_id
    assert state.view.status == "DEGRADED"
    assert state.view.health_status == "degraded"
    assert state.row_status == "DEGRADED"
    assert _broker_version(env, connection_id) == 2

    blocked = env.client.get(f"{env.base}/projects/p1/gitlab/status")
    assert blocked.status_code in (403, 409)
    assert "glpat-test-token-123" not in blocked.text

    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql("DROP TRIGGER p602_block_final_update")

    # Reconciliation on list repairs the pending marker against the authoritative broker version.
    listing, item = _list_item(env, connection_id)
    assert item["credential_version"] == 2
    assert item["revision"] == 3
    assert item["status"] == "CONNECTED"
    assert item["health_status"] == "healthy"
    assert item["rotation_pending"] is None
    repaired = _state(env, connection_id)
    assert repaired.row_revision == 3 and repaired.view.revision == 3
    assert repaired.view.credential_version == 2
    assert repaired.view.rotation_pending is None
    assert _broker_version(env, connection_id) == 2
    assert "glpat-initial-secret" not in listing.text and "glpat-test-token-123" not in listing.text
    assert "glpat-initial-secret" not in caplog.text and "glpat-test-token-123" not in caplog.text


def test_transient_final_commit_failure_recovers_honest_success(env, monkeypatch):
    connection_id = _create_conn(env).json()["connection_id"]
    original_commit = Session.commit
    state = {"failed": False}

    def flaky_commit(self):
        if not state["failed"]:
            dirty_connections = [
                obj for obj in self.dirty
                if isinstance(obj, SelfServiceConnectionRecord)
                and json.loads(obj.connection_json).get("rotation_pending") is None
            ]
            rotate_audit = any(
                getattr(obj, "action", None) == "connection.v31.rotate" for obj in self.new
            )
            if dirty_connections or rotate_audit:
                state["failed"] = True
                raise RuntimeError("simulated transient final commit failure")
        return original_commit(self)

    monkeypatch.setattr(Session, "commit", flaky_commit)
    response = _rotate(env, connection_id, ROTATED_SECRET)
    assert state["failed"] is True
    assert response.status_code == 200, response.text
    assert response.json() == {
        "connection_id": connection_id, "secret_version": 2,
        "credential_version": 2, "revision": 3,
    }
    current = _state(env, connection_id)
    assert current.row_revision == 3 and current.view.revision == 3
    assert current.view.credential_version == 2
    assert current.view.rotation_pending is None
    assert current.view.status == "CONNECTED" and current.view.health_status == "healthy"
    assert _broker_version(env, connection_id) == 2
    assert ROTATED_SECRET not in response.text


def test_generic_resolution_expected_version_mismatch_fails_closed(env):
    created = _create_gitlab(env, "glpat-test-token-123")
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token="glpat-test-token-123")
    ok = env.client.get(f"{env.base}/projects/p1/gitlab/status")
    assert ok.status_code == 200, ok.text

    state = _state(env, connection_id)
    broker = _broker(env)
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret="glpat-external-rotation",
        expected_version=1,
    ) == 2
    mismatched = env.client.get(f"{env.base}/projects/p1/gitlab/status")
    assert mismatched.status_code == 403
    assert "glpat-external-rotation" not in mismatched.text

    # Direct broker expected-version resolution also fails closed for stale view version.
    with pytest.raises(PermissionError):
        broker.resolve_for_execution(
            state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
            connection_id=connection_id, provider_id="gitlab", expected_version=1,
        )


def test_restart_reload_persists_credential_version_and_revision(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app1 = application.create_app(db_url)
    with TestClient(app1, headers=ORIGIN, raise_server_exceptions=False) as client:
        assert client.post(API + "/auth/register", json={"email": "p6-02-restart@example.test", "password": PASSWORD}).status_code == 201
        wid = client.post(API + "/workspaces", json={"name": "P6-02 Restart"}).json()["id"]
        base = f"{API}/workspaces/{wid}"
        created = client.post(base + "/connections/v31", json={
            "provider_id": "jenkins", "display_name": "Restart target", "ownership_scope": "PERSONAL",
            "auth_strategy": "jenkins_api_token", "secret": INITIAL_SECRET,
            "resources": ["https://jenkins.example.test/job/core"],
        })
        assert created.status_code == 200, created.text
        connection_id = created.json()["connection_id"]
        rotated = client.post(f"{base}/connections/v31/{connection_id}/rotate", json={"new_secret": ROTATED_SECRET})
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["secret_version"] == 2 and rotated.json()["revision"] == 3

    app2 = application.create_app(db_url)
    with TestClient(app2, headers=ORIGIN, raise_server_exceptions=False) as client2:
        login = client2.post(API + "/auth/login", json={"email": "p6-02-restart@example.test", "password": PASSWORD})
        assert login.status_code == 200, login.text
        listing = client2.get(f"{API}/workspaces/{wid}/connections/v31")
        assert listing.status_code == 200, listing.text
        item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == connection_id)
        assert item["credential_version"] == 2 and item["revision"] == 3
        assert item["status"] == "CONNECTED" and item["rotation_pending"] is None
        assert INITIAL_SECRET not in listing.text and ROTATED_SECRET not in listing.text
        with app2.state.database() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            assert view.credential_version == 2 and view.revision == 3 and row.revision == 3
            cred_ref, owner_id = row.credential_ref, row.owner_id
        broker = UniversalCredentialBroker(str(vault))
        assert broker.credential_version(
            cred_ref, workspace_id=wid, owner_id=owner_id,
            connection_id=connection_id, provider_id="jenkins",
        ) == 2
        handle, secret = broker.resolve_for_execution(
            cred_ref, workspace_id=wid, owner_id=owner_id,
            connection_id=connection_id, provider_id="jenkins", expected_version=2,
        )
        assert handle.secret_version == 2 and secret == ROTATED_SECRET


class _ManagedKms:
    def __init__(self):
        self._master = AESGCM.generate_key(bit_length=256)

    def wrap_data_key(self, *, key_id: str, aad: bytes):
        dek = AESGCM.generate_key(bit_length=256)
        wrapped = AESGCM(self._master).encrypt(b"\x00" * 12, dek, key_id.encode() + aad)
        return dek, wrapped

    def unwrap_data_key(self, *, key_id: str, wrapped_dek: bytes, aad: bytes):
        return AESGCM(self._master).decrypt(b"\x00" * 12, wrapped_dek, key_id.encode() + aad)


class _ManagedStore:
    def __init__(self):
        self.records = {}

    def put_record(self, cred_ref, record):
        self.records[cred_ref] = dict(record)

    def get_record(self, cred_ref):
        record = self.records.get(cred_ref)
        return dict(record) if record is not None else None

    def cas_rotate_record(self, cred_ref, *, expected_version, new_record):
        current = self.records.get(cred_ref)
        if not current or current["version"] != expected_version:
            raise PermissionError("CAS version conflict")
        self.records[cred_ref] = dict(new_record)

    def revoke_record(self, cred_ref, *, workspace_id, owner_id):
        current = self.records.get(cred_ref)
        if not current:
            raise KeyError("Missing record")
        if current["workspace_id"] != workspace_id or current["owner_id"] != owner_id:
            raise PermissionError("Cross-tenant revoke denied")
        current["revoked"] = True


class _ManagedRecovery:
    def __init__(self):
        self.generation = 1

    def current_generation(self):
        return self.generation

    def advance_generation(self, *, reason, actor):
        self.generation += 1
        return self.generation


def test_managed_envelope_backend_credential_version_contract(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    config = ProductionCredentialConfig(
        backend="managed_envelope_v1",
        kms_key_id="kms-p6-02-test",
        workload_identity="spiffe://mercurivops.internal/ns/test/sa/broker",
        recovery_authority_url="https://recovery.example.test/v1/generation",
        store_mode="managed_secret_service",
    )
    store = _ManagedStore()
    broker = UniversalCredentialBroker(
        production_config=config, managed_protector=_ManagedKms(), managed_store=store,
        recovery_authority=_ManagedRecovery(),
    )
    ref = broker.store_secret(
        workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="jenkins",
        plaintext_secret="managed-disposable-secret-1",
    )
    assert broker.credential_version(
        ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="jenkins",
    ) == 1
    assert broker.rotate_secret(
        ref, workspace_id="w1", owner_id="u1", connection_id="c1",
        new_plaintext_secret="managed-disposable-secret-2", expected_version=1,
    ) == 2
    assert broker.credential_version(
        ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="jenkins",
    ) == 2
    with pytest.raises(PermissionError):
        broker.rotate_secret(
            ref, workspace_id="w1", owner_id="u1", connection_id="c1",
            new_plaintext_secret="managed-disposable-secret-stale", expected_version=1,
        )
    handle, secret = broker.resolve_for_execution(
        ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="jenkins",
        expected_version=2,
    )
    assert handle.secret_version == 2 and secret == "managed-disposable-secret-2"
    with pytest.raises(PermissionError):
        broker.resolve_for_execution(
            ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="jenkins",
            expected_version=1,
        )
    assert "managed-disposable-secret" not in str(store.records)
