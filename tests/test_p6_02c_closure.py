"""P6-02C closure tests: durable creation compensation, reconciliation, legacy rotation_id fail-closed, and restore broker-version hardening."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from foundation import app as application
from foundation.store import (
    AuditEvent,
    Member,
    OrganizationMember,
    Project,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
)
from foundation.v3 import StatefulGitLabHttpHarness, UniversalCredentialBroker
from foundation.v3.connection_broker import CredentialRotationPending, SelfServiceConnectionView

API = "/api/v1"
PASSWORD = "disposable-p6-02c-password"
ORIGIN = {"Origin": application.ORIGIN}
INITIAL_SECRET = "p6-02c-disposable-initial-secret"
ROTATED_SECRET = "p6-02c-disposable-rotated-secret"
ROTATED_SECRET_2 = "p6-02c-disposable-rotated-secret-2"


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
    db_url = f"sqlite:///{(tmp_path / 'p6_02c.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner:
        reg = owner.post(API + "/auth/register", json={"email": "p6-02c-owner@example.test", "password": PASSWORD})
        assert reg.status_code == 201, reg.text
        wid = owner.post(API + "/workspaces", json={"name": "P6-02C Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            organization_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == wid))
            owner_id = db.scalar(select(User.id).where(User.identity == "email:p6-02c-owner@example.test"))
            db.add(Project(id="p1", workspace_id=wid, name="P6-02C Project", created_at=1, updated_at=1))
        yield SimpleNamespace(
            app=app,
            owner=owner,
            client=owner,
            wid=wid,
            owner_id=owner_id,
            organization_id=organization_id,
            vault=vault,
            db_url=db_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-02c-owner@example.test",
        )


def _new_user(env, email, *, role=None):
    client = TestClient(env.app, headers=ORIGIN, raise_server_exceptions=False)
    reg = client.post(API + "/auth/register", json={"email": email, "password": PASSWORD})
    assert reg.status_code == 201, reg.text
    with env.app.state.database.begin() as db:
        user_id = db.scalar(select(User.id).where(User.identity == f"email:{email}"))
        if role is not None:
            db.add(Member(workspace_id=env.wid, user_id=user_id, role=role))
            db.add(OrganizationMember(
                organization_id=env.organization_id, user_id=user_id, role=role,
            ))
    return client, user_id


def _create_jenkins(env, secret=INITIAL_SECRET, *, client=None):
    return (client or env.owner).post(env.base + "/connections/v31", json={
        "provider_id": "jenkins",
        "display_name": "P6-02C jenkins",
        "ownership_scope": "PERSONAL",
        "auth_strategy": "jenkins_api_token",
        "secret": secret,
        "resources": ["https://jenkins.example.test/job/core"],
    })


def _create_gitlab(env, secret=INITIAL_SECRET):
    return env.owner.post(env.base + "/connections/v31", json={
        "provider_id": "gitlab",
        "display_name": "P6-02C gitlab",
        "ownership_scope": "PROJECT",
        "project_id": "p1",
        "auth_strategy": "api_token",
        "secret": secret,
        "resources": ["acme/platform-api"],
    })


def _rotate(env, connection_id, secret, **extra):
    body = {"new_secret": secret}
    body.update(extra)
    return env.owner.post(f"{env.base}/connections/v31/{connection_id}/rotate", json=body)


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


def _broker_version(env, connection_id):
    state = _state(env, connection_id)
    return _broker(env).credential_version(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, provider_id=state.provider_id,
    )


def _set_pending_marker(env, connection_id, *, expected_version, rotation_id,
                        previous_status="CONNECTED", previous_health_status="healthy"):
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


def _records(env):
    return json.loads((env.vault / "broker_records.json").read_text(encoding="utf-8"))


def test_rotation_pending_rotation_id_is_required_and_non_empty():
    with pytest.raises(ValidationError):
        CredentialRotationPending(expected_version=1)
    with pytest.raises(ValidationError):
        CredentialRotationPending(expected_version=1, rotation_id="")
    pending = CredentialRotationPending(expected_version=1, rotation_id="rot-real-token")
    assert pending.rotation_id == "rot-real-token"


def test_pending_rotation_recovery_operation_semantics(env):
    created = _create_gitlab(env, INITIAL_SECRET)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token=INITIAL_SECRET)
    _set_pending_marker(env, connection_id, expected_version=1, rotation_id="rot-operation-semantics")
    before = _state(env, connection_id)
    assert before.row_status == "DEGRADED" and before.view.rotation_pending is not None

    blocked = env.owner.get(f"{env.base}/projects/p1/gitlab/status")
    assert blocked.status_code == 403
    after_resolution = _state(env, connection_id)
    assert after_resolution.connection_json == before.connection_json
    assert after_resolution.view.rotation_pending is not None

    rejected = _rotate(env, connection_id, ROTATED_SECRET)
    assert rejected.status_code == 409
    assert ROTATED_SECRET not in rejected.text
    after_rotate = _state(env, connection_id)
    assert after_rotate.connection_json == before.connection_json
    assert after_rotate.view.rotation_pending.rotation_id == "rot-operation-semantics"

    listing = env.owner.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == connection_id)
    assert item["status"] == "CONNECTED" and item["health_status"] == "healthy"
    assert item["credential_version"] == 1 and item["revision"] == 3
    assert item["rotation_pending"] is None
    repaired = _state(env, connection_id)
    assert repaired.row_revision == 3 and repaired.view.revision == 3
    assert repaired.view.status == "CONNECTED" and repaired.view.health_status == "healthy"
    assert repaired.view.rotation_pending is None
    assert INITIAL_SECRET not in listing.text and ROTATED_SECRET not in listing.text
    resolved = env.owner.get(f"{env.base}/projects/p1/gitlab/status")
    assert resolved.status_code == 200, resolved.text


@pytest.mark.parametrize("failure_mode", ["credential_version", "db_insert"])
def test_create_compensation_failure_is_durable_and_reconcile_is_idempotent(
    env, monkeypatch, failure_mode, caplog,
):
    caplog.set_level(logging.DEBUG)
    if failure_mode == "db_insert":
        with env.app.state.database.begin() as db:
            db.connection().exec_driver_sql(
                "CREATE TRIGGER p602c_block_insert BEFORE INSERT ON self_service_connections "
                "WHEN NEW.provider_id = 'jenkins' BEGIN SELECT RAISE(ABORT, 'simulated create DB failure'); END"
            )
    original_revoke = UniversalCredentialBroker.revoke_secret
    original_version = UniversalCredentialBroker.credential_version

    def failing_revoke(self, *args, **kwargs):
        raise OSError("simulated compensation revoke failure")

    if failure_mode == "credential_version":
        def failing_version(self, *args, **kwargs):
            raise PermissionError("simulated credential version failure")
        monkeypatch.setattr(UniversalCredentialBroker, "credential_version", failing_version)
    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", failing_revoke)

    secret = f"p6-02c-unpersisted-secret-{failure_mode}"
    response = _create_jenkins(env, secret=secret)
    assert response.status_code >= 400
    assert secret not in response.text

    with env.app.state.database() as db:
        assert db.scalars(select(SelfServiceConnectionRecord)).all() == []
        assert db.scalars(select(ResourceGrantRecord)).all() == []
        events = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.create.compensation_failed",
        )).all()
        assert len(events) == 1
        event = events[0]
        detail = json.loads(event.detail)
        connection_id = detail["connection_id"]
        credential_ref = detail["credential_ref"]
        assert event.target == connection_id
        assert credential_ref.startswith("cred_")
        assert detail["provider_id"] == "jenkins"
        assert detail["workspace_id"] == env.wid
        assert detail["owner_id"] == env.owner_id
        assert detail["reason"]
        assert secret not in event.detail
        all_details = "\n".join(e.detail for e in db.scalars(select(AuditEvent)).all())
        assert secret not in all_details

    records = _records(env)
    assert credential_ref in records and records[credential_ref]["revoked"] is False
    assert secret not in (env.vault / "broker_records.json").read_text(encoding="utf-8")

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", original_revoke)
    if failure_mode == "credential_version":
        monkeypatch.setattr(UniversalCredentialBroker, "credential_version", original_version)

    member, _member_id = _new_user(env, f"p6-02c-member-{failure_mode}@example.test", role="member")
    outsider, _outsider_id = _new_user(env, f"p6-02c-outsider-{failure_mode}@example.test")
    admin, _admin_id = _new_user(env, f"p6-02c-admin-{failure_mode}@example.test", role="admin")
    try:
        denied_member = member.post(env.base + "/connections/v31/compensation/reconcile")
        assert denied_member.status_code == 403
        denied_outsider = outsider.post(env.base + "/connections/v31/compensation/reconcile")
        assert denied_outsider.status_code in (403, 404)
        assert _records(env)[credential_ref]["revoked"] is False

        reconciled = env.owner.post(env.base + "/connections/v31/compensation/reconcile")
        assert reconciled.status_code == 200, reconciled.text
        body = reconciled.json()
        assert connection_id in body["revoked"]
        assert body["counts"]["revoked"] == 1
        assert credential_ref not in reconciled.text and secret not in reconciled.text
        assert _records(env)[credential_ref]["revoked"] is True

        with env.app.state.database() as db:
            reconciled_events = db.scalars(select(AuditEvent).where(
                AuditEvent.workspace_id == env.wid,
                AuditEvent.action == "connection.v31.create.compensation_reconciled",
            )).all()
            assert len(reconciled_events) == 1
            reconciled_detail = json.loads(reconciled_events[0].detail)
            assert reconciled_events[0].target == connection_id
            assert reconciled_detail["credential_ref"] == credential_ref
            assert reconciled_detail["outcome"] == "revoked"
            assert secret not in reconciled_events[0].detail

        repeat = admin.post(env.base + "/connections/v31/compensation/reconcile")
        assert repeat.status_code == 200, repeat.text
        repeat_body = repeat.json()
        assert connection_id in repeat_body["already_reconciled"]
        assert repeat_body["revoked"] == []
        assert repeat_body["counts"]["revoked"] == 0
        assert connection_id not in repeat_body["failed"]
        assert secret not in repeat.text
        with env.app.state.database() as db:
            assert len(db.scalars(select(AuditEvent).where(
                AuditEvent.workspace_id == env.wid,
                AuditEvent.action == "connection.v31.create.compensation_reconciled",
            )).all()) == 1
    finally:
        member.close()
        outsider.close()
        admin.close()
    assert secret not in caplog.text


def test_reconcile_skips_live_connection_and_revokes_after_removal(env, monkeypatch):
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql(
            "CREATE TRIGGER p602c_block_insert_live BEFORE INSERT ON self_service_connections "
            "WHEN NEW.provider_id = 'jenkins' BEGIN SELECT RAISE(ABORT, 'simulated create DB failure'); END"
        )
    original_revoke = UniversalCredentialBroker.revoke_secret

    def failing_revoke(self, *args, **kwargs):
        raise OSError("simulated compensation revoke failure")

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", failing_revoke)
    secret = "p6-02c-live-skip-secret"
    failed = _create_jenkins(env, secret=secret)
    assert failed.status_code >= 400 and secret not in failed.text
    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", original_revoke)
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql("DROP TRIGGER p602c_block_insert_live")
        event = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.create.compensation_failed",
        ))
        assert event is not None
        detail = json.loads(event.detail)
        connection_id = detail["connection_id"]
        credential_ref = detail["credential_ref"]
        view = SelfServiceConnectionView(
            connection_id=connection_id, provider_id="jenkins", display_name="Live seeded",
            owner_id=env.owner_id, workspace_id=env.wid, auth_strategy="jenkins_api_token",
            credential_ref=credential_ref, credential_version=1,
            status="CONNECTED", health_status="healthy", revision=1,
        )
        db.add(SelfServiceConnectionRecord(
            id=connection_id, workspace_id=env.wid, owner_id=env.owner_id, provider_id="jenkins",
            credential_ref=credential_ref, status="CONNECTED", revision=1,
            connection_json=view.model_dump_json(), updated_at=1,
        ))
    skipped = env.owner.post(env.base + "/connections/v31/compensation/reconcile")
    assert skipped.status_code == 200, skipped.text
    skipped_body = skipped.json()
    assert connection_id in skipped_body["skipped_live_connection"]
    assert skipped_body["revoked"] == []
    assert _records(env)[credential_ref]["revoked"] is False
    assert secret not in skipped.text
    with env.app.state.database() as db:
        assert db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.create.compensation_reconciled",
        )).all() == []

    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        db.delete(row)
    removed = env.owner.post(env.base + "/connections/v31/compensation/reconcile")
    assert removed.status_code == 200, removed.text
    body = removed.json()
    assert connection_id in body["revoked"]
    assert _records(env)[credential_ref]["revoked"] is True
    with env.app.state.database() as db:
        reconciled_events = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.create.compensation_reconciled",
        )).all()
        assert len(reconciled_events) == 1
        reconciled_detail = json.loads(reconciled_events[0].detail)
        assert reconciled_detail["credential_ref"] == credential_ref
        assert reconciled_detail["outcome"] == "revoked"


def test_restore_succeeds_when_fresh_broker_confirmation_matches(env, monkeypatch):
    created = _create_jenkins(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    def failing_rotate(self, *args, **kwargs):
        raise RuntimeError("simulated broker unavailable without mutation")

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", failing_rotate)
    response = _rotate(env, connection_id, ROTATED_SECRET)
    assert response.status_code == 503
    assert ROTATED_SECRET not in response.text and INITIAL_SECRET not in response.text
    state = _state(env, connection_id)
    assert state.row_status == "CONNECTED"
    assert state.view.status == "CONNECTED" and state.view.health_status == "healthy"
    assert state.view.rotation_pending is None
    assert state.view.credential_version == 1
    assert state.row_revision == 3 and state.view.revision == 3
    assert _broker_version(env, connection_id) == 1
    with env.app.state.database() as db:
        assert db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.rotate",
            AuditEvent.detail.like("compensation_failed:%"),
        )).all() == []


def test_restore_refuses_on_fresh_broker_version_race_and_list_repairs_rollback(env, monkeypatch):
    created = _create_jenkins(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    original_rotate = UniversalCredentialBroker.rotate_secret
    original_version = UniversalCredentialBroker.credential_version
    calls = {"flag": False, "after": 0}

    def failing_rotate(self, *args, **kwargs):
        calls["flag"] = True
        raise RuntimeError("simulated broker unavailable without mutation")

    def racing_version(self, *args, **kwargs):
        if not calls["flag"]:
            return original_version(self, *args, **kwargs)
        calls["after"] += 1
        if calls["after"] == 1:
            return 1
        return 2

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", failing_rotate)
    monkeypatch.setattr(UniversalCredentialBroker, "credential_version", racing_version)
    response = _rotate(env, connection_id, ROTATED_SECRET)
    assert response.status_code == 503
    assert calls["after"] >= 2
    assert ROTATED_SECRET not in response.text

    state = _state(env, connection_id)
    assert state.row_status == "DEGRADED"
    assert state.view.status == "DEGRADED" and state.view.health_status == "degraded"
    assert state.view.credential_version == 1
    assert state.view.rotation_pending is not None
    rotation_id = state.view.rotation_pending.rotation_id
    assert rotation_id
    assert state.view.rotation_pending.expected_version == 1
    assert state.row_revision == 2 and state.view.revision == 2
    with env.app.state.database() as db:
        audit = db.scalar(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.rotate",
            AuditEvent.detail.like("compensation_failed:%"),
        ))
        assert audit is not None
        assert audit.decision == "denied"
        assert rotation_id in audit.detail

    monkeypatch.setattr(UniversalCredentialBroker, "credential_version", original_version)
    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", original_rotate)
    assert _broker_version(env, connection_id) == 1

    listing = env.owner.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == connection_id)
    assert item["status"] == "CONNECTED" and item["health_status"] == "healthy"
    assert item["credential_version"] == 1 and item["rotation_pending"] is None
    assert item["revision"] == 3
    assert INITIAL_SECRET not in listing.text and ROTATED_SECRET not in listing.text
    repaired = _state(env, connection_id)
    assert repaired.row_revision == 3 and repaired.view.revision == 3
    assert repaired.view.status == "CONNECTED" and repaired.view.health_status == "healthy"
    assert repaired.view.rotation_pending is None
    assert repaired.view.credential_version == 1
    assert _broker_version(env, connection_id) == 1
