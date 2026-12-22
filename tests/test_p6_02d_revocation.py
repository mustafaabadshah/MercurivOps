"""P6-02D fail-closed revocation protocol regression tests."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from foundation import app as application
from foundation.store import (
    AuditEvent,
    Project,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
)
from foundation.v3 import StatefulGitLabHttpHarness, UniversalCredentialBroker
from foundation.v3.connection_broker import CredentialRotationPending, SelfServiceConnectionView

API = "/api/v1"
PASSWORD = "disposable-p6-02d-password"
ORIGIN = {"Origin": application.ORIGIN}
INITIAL_SECRET = "p6-02d-disposable-initial-secret"
ROTATED_SECRET = "p6-02d-disposable-rotated-secret"
OTHER_SECRET = "p6-02d-other-secret"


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
    db_url = f"sqlite:///{(tmp_path / 'p6_02d.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault, db_url = _configure_env(tmp_path, monkeypatch)
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as owner:
        reg = owner.post(API + "/auth/register", json={"email": "p6-02d-owner@example.test", "password": PASSWORD})
        assert reg.status_code == 201, reg.text
        wid = owner.post(API + "/workspaces", json={"name": "P6-02D Workspace"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="p1", workspace_id=wid, name="P6-02D Project", created_at=1, updated_at=1))
            owner_id = db.scalar(select(User.id).where(User.identity == "email:p6-02d-owner@example.test"))
        yield SimpleNamespace(
            app=app,
            owner=owner,
            client=owner,
            wid=wid,
            owner_id=owner_id,
            vault=vault,
            db_url=db_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-02d-owner@example.test",
        )


def _create_gitlab(env, secret=INITIAL_SECRET):
    return env.owner.post(env.base + "/connections/v31", json={
        "provider_id": "gitlab",
        "display_name": "P6-02D gitlab",
        "ownership_scope": "PROJECT",
        "project_id": "p1",
        "auth_strategy": "api_token",
        "secret": secret,
        "resources": ["acme/platform-api"],
    })


def _revoke(env, connection_id):
    return env.owner.post(f"{env.base}/connections/v31/{connection_id}/revoke")


def _rotate(env, connection_id, secret):
    return env.owner.post(
        f"{env.base}/connections/v31/{connection_id}/rotate", json={"new_secret": secret},
    )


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


def _records(env):
    return json.loads((env.vault / "broker_records.json").read_text(encoding="utf-8"))


def _grant_statuses(env, connection_id):
    with env.app.state.database() as db:
        return list(db.scalars(select(ResourceGrantRecord.status).where(
            ResourceGrantRecord.connection_id == connection_id,
        )))


def _events(env, connection_id, action="connection.v31.revoke"):
    with env.app.state.database() as db:
        return list(db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == action,
            AuditEvent.target == connection_id,
        )))


def _list_item(env, connection_id):
    listing = env.owner.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == connection_id)
    return listing, item


def _patch_zero_revoked_updates(monkeypatch, *, limit=None):
    original_execute = Session.execute
    state = {"blocked": 0}

    class _ZeroRowcount:
        rowcount = 0

    def zero_revoked_execute(self, statement, *args, **kwargs):
        table = getattr(statement, "table", None)
        values = getattr(statement, "_values", None) or {}
        writes_revoked = any(
            (getattr(key, "name", key) == "status")
            and (getattr(value, "value", None) == "REVOKED")
            for key, value in values.items()
        )
        if (getattr(table, "name", None) == "self_service_connections"
                and (getattr(statement, "is_update", False) or statement.__class__.__name__ == "Update")
                and writes_revoked
                and (limit is None or state["blocked"] < limit)):
            state["blocked"] += 1
            return _ZeroRowcount()
        return original_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "execute", zero_revoked_execute)
    return state, original_execute


def test_revoke_happy_path_pending_then_revoked_and_idempotent(env, monkeypatch):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    before = _state(env, connection_id)
    cred_ref = before.credential_ref
    assert before.row_revision == 1 and before.view.revision == 1
    assert before.view.revocation_pending is False
    assert _records(env)[cred_ref]["revoked"] is False

    original_revoke = UniversalCredentialBroker.revoke_secret
    observed = {}

    def observing_revoke(self, ref, **kwargs):
        with env.app.state.database() as check_db:
            row = check_db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            observed.update({
                "row_status": row.status,
                "view_status": view.status,
                "health_status": view.health_status,
                "revocation_pending": view.revocation_pending,
                "rotation_pending": view.rotation_pending,
                "revision": row.revision,
                "view_revision": view.revision,
                "broker_revoked_before": _records(env)[ref]["revoked"],
            })
        return original_revoke(self, ref, **kwargs)

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", observing_revoke)
    response = _revoke(env, connection_id)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "connection_id": connection_id,
        "status": "REVOKED",
        "upstream_revocation": "not_applicable",
    }
    assert INITIAL_SECRET not in response.text
    assert observed == {
        "row_status": "DEGRADED",
        "view_status": "DEGRADED",
        "health_status": "degraded",
        "revocation_pending": True,
        "rotation_pending": None,
        "revision": 2,
        "view_revision": 2,
        "broker_revoked_before": False,
    }
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    events = _events(env, connection_id)
    assert any(e.decision == "allowed" and e.detail == "revoked" for e in events)
    assert all(INITIAL_SECRET not in e.detail for e in events)
    assert INITIAL_SECRET not in (env.vault / "broker_records.json").read_text(encoding="utf-8")

    repeat = _revoke(env, connection_id)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json() == {
        "connection_id": connection_id,
        "status": "REVOKED",
        "upstream_revocation": "not_applicable",
    }
    assert INITIAL_SECRET not in repeat.text
    unchanged = _state(env, connection_id)
    assert unchanged.row_status == "REVOKED" and unchanged.view.status == "REVOKED"
    assert unchanged.view.revocation_pending is False
    assert unchanged.row_revision == 3 and unchanged.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]


def test_revoke_broker_permission_error_leaves_pending_and_retry_finalizes(env, monkeypatch):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token=INITIAL_SECRET)
    initial_status = env.owner.get(f"{env.base}/projects/p1/gitlab/status")
    assert initial_status.status_code == 200, initial_status.text
    original_revoke = UniversalCredentialBroker.revoke_secret

    def denied_revoke(self, *args, **kwargs):
        raise PermissionError("simulated cross-tenant credential revocation denial")

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", denied_revoke)
    response = _revoke(env, connection_id)
    assert response.status_code == 409
    assert INITIAL_SECRET not in response.text

    pending = _state(env, connection_id)
    assert pending.row_status == "DEGRADED"
    assert pending.view.status == "DEGRADED"
    assert pending.view.health_status == "degraded"
    assert pending.view.revocation_pending is True
    assert pending.view.rotation_pending is None
    assert pending.row_status not in {"CONNECTED", "REVOKED"}
    assert pending.view.status not in {"CONNECTED", "REVOKED"}
    assert pending.row_revision == 2 and pending.view.revision == 2
    records = _records(env)
    assert cred_ref in records and records[cred_ref]["revoked"] is False

    events = _events(env, connection_id)
    unconfirmed = [e for e in events if "revocation_unconfirmed:permission" in e.detail]
    assert len(unconfirmed) == 1
    assert unconfirmed[0].decision in {"denied", "unconfirmed"}
    assert all(INITIAL_SECRET not in e.detail for e in events)

    blocked = env.owner.get(f"{env.base}/projects/p1/gitlab/status")
    assert blocked.status_code == 403
    assert INITIAL_SECRET not in blocked.text
    blocked_rotate = _rotate(env, connection_id, ROTATED_SECRET)
    assert blocked_rotate.status_code == 409
    assert ROTATED_SECRET not in blocked_rotate.text
    after_rotate = _state(env, connection_id)
    assert after_rotate.connection_json == pending.connection_json
    assert after_rotate.row_revision == 2
    listing, item = _list_item(env, connection_id)
    assert item["status"] == "DEGRADED" and item["health_status"] == "degraded"
    assert item["revocation_pending"] is True
    assert item["revision"] == 2
    assert INITIAL_SECRET not in listing.text

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", original_revoke)
    retried = _revoke(env, connection_id)
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "REVOKED"
    assert retried.json()["upstream_revocation"] == "not_applicable"
    assert INITIAL_SECRET not in retried.text
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    assert any(e.decision == "allowed" for e in _events(env, connection_id))

    second = _revoke(env, connection_id)
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "REVOKED"
    after_second = _state(env, connection_id)
    assert after_second.row_revision == 3 and after_second.view.revision == 3
    assert after_second.view.revocation_pending is False
    assert _records(env)[cred_ref]["revoked"] is True
    assert all(INITIAL_SECRET not in e.detail for e in _events(env, connection_id))


def test_revoke_broker_keyerror_confirmed_absent_finalizes_revoked(env):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    records = _records(env)
    assert cred_ref in records
    records.pop(cred_ref)
    (env.vault / "broker_records.json").write_text(json.dumps(records), encoding="utf-8")

    response = _revoke(env, connection_id)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "connection_id": connection_id,
        "status": "REVOKED",
        "upstream_revocation": "not_applicable",
    }
    assert INITIAL_SECRET not in response.text
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert cred_ref not in _records(env)
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    events = _events(env, connection_id)
    assert any(e.decision == "allowed" for e in events)
    assert not any("revocation_unconfirmed" in e.detail for e in events)
    assert all(INITIAL_SECRET not in e.detail for e in events)


@pytest.mark.parametrize("exception_type", [OSError, RuntimeError])
def test_revoke_broker_other_exception_leaves_pending_retry_safe(env, monkeypatch, exception_type):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    original_revoke = UniversalCredentialBroker.revoke_secret

    def failing_revoke(self, *args, **kwargs):
        raise exception_type("simulated broker unavailability")

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", failing_revoke)
    response = _revoke(env, connection_id)
    assert response.status_code == 503
    assert INITIAL_SECRET not in response.text
    pending = _state(env, connection_id)
    assert pending.row_status == "DEGRADED"
    assert pending.view.status == "DEGRADED"
    assert pending.view.health_status == "degraded"
    assert pending.view.revocation_pending is True
    assert pending.row_status not in {"CONNECTED", "REVOKED"}
    assert pending.row_revision == 2
    records = _records(env)
    assert cred_ref in records and records[cred_ref]["revoked"] is False
    events = _events(env, connection_id)
    detail = f"revocation_unconfirmed:{exception_type.__name__}"
    assert any(detail in e.detail for e in events)
    assert all(INITIAL_SECRET not in e.detail for e in events)

    monkeypatch.setattr(UniversalCredentialBroker, "revoke_secret", original_revoke)
    retried = _revoke(env, connection_id)
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "REVOKED"
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.revocation_pending is False
    assert final.row_revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]


def test_revoke_final_cas_conflict_after_broker_revocation_retry_safe(env, monkeypatch):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    blocker, original_execute = _patch_zero_revoked_updates(monkeypatch)

    response = _revoke(env, connection_id)
    assert response.status_code == 409
    assert blocker["blocked"] == 3
    assert INITIAL_SECRET not in response.text
    pending = _state(env, connection_id)
    assert pending.row_status == "DEGRADED"
    assert pending.view.status == "DEGRADED"
    assert pending.view.health_status == "degraded"
    assert pending.view.revocation_pending is True
    assert pending.row_status not in {"CONNECTED", "REVOKED"}
    assert pending.view.status not in {"CONNECTED", "REVOKED"}
    assert pending.row_revision == 2 and pending.view.revision == 2
    assert _records(env)[cred_ref]["revoked"] is True
    events = _events(env, connection_id)
    conflicts = [e for e in events if "revocation_finalize_conflict" in e.detail]
    assert len(conflicts) == 1 and conflicts[0].decision == "denied"
    assert not any(e.decision == "allowed" for e in events)
    assert all(INITIAL_SECRET not in e.detail for e in events)
    _, item = _list_item(env, connection_id)
    assert item["status"] == "DEGRADED" and item["health_status"] == "degraded"
    assert item["revocation_pending"] is True
    assert item["revision"] == 2

    monkeypatch.setattr(Session, "execute", original_execute)
    retried = _revoke(env, connection_id)
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "REVOKED"
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    assert any(e.decision == "allowed" for e in _events(env, connection_id))


def test_revoke_final_single_cas_conflict_then_success(env, monkeypatch):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    blocker, _original_execute = _patch_zero_revoked_updates(monkeypatch, limit=1)

    response = _revoke(env, connection_id)
    assert response.status_code == 200, response.text
    assert blocker["blocked"] == 1
    assert response.json()["status"] == "REVOKED"
    assert INITIAL_SECRET not in response.text
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    assert not any("revocation_finalize_conflict" in e.detail for e in _events(env, connection_id))


def test_revoke_final_commit_failure_after_broker_revocation_retry_safe(env):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    cred_ref = _state(env, connection_id).credential_ref
    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql(
            "CREATE TRIGGER p602d_block_final_revoke BEFORE UPDATE ON self_service_connections "
            "WHEN OLD.status = 'DEGRADED' AND NEW.status = 'REVOKED' "
            "BEGIN SELECT RAISE(ABORT, 'simulated final revocation failure'); END"
        )

    response = _revoke(env, connection_id)
    assert response.status_code == 503
    assert INITIAL_SECRET not in response.text
    pending = _state(env, connection_id)
    assert pending.row_status == "DEGRADED"
    assert pending.view.status == "DEGRADED"
    assert pending.view.health_status == "degraded"
    assert pending.view.revocation_pending is True
    assert pending.row_status not in {"CONNECTED", "REVOKED"}
    assert pending.row_revision == 2 and pending.view.revision == 2
    assert _records(env)[cred_ref]["revoked"] is True
    events = _events(env, connection_id)
    assert any("revocation_finalize_conflict" in e.detail for e in events)
    assert not any(e.decision == "allowed" for e in events)
    assert all(INITIAL_SECRET not in e.detail for e in events)

    with env.app.state.database.begin() as db:
        db.connection().exec_driver_sql("DROP TRIGGER p602d_block_final_revoke")
    retried = _revoke(env, connection_id)
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "REVOKED"
    final = _state(env, connection_id)
    assert final.row_status == "REVOKED" and final.view.status == "REVOKED"
    assert final.view.health_status == "revoked"
    assert final.view.revocation_pending is False
    assert final.view.rotation_pending is None
    assert final.row_revision == 3 and final.view.revision == 3
    assert _records(env)[cred_ref]["revoked"] is True
    assert _grant_statuses(env, connection_id) == ["REVOKED"]
    assert any(e.decision == "allowed" for e in _events(env, connection_id))


def test_pending_revocation_is_not_rotation_repairable_and_list_is_degraded(env):
    created = _create_gitlab(env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    state = _state(env, connection_id)
    env.app.state.gitlab_harness = StatefulGitLabHttpHarness(expected_token=OTHER_SECRET)
    broker = UniversalCredentialBroker(str(env.vault))
    assert broker.rotate_secret(
        state.credential_ref, workspace_id=env.wid, owner_id=state.owner_id,
        connection_id=connection_id, new_plaintext_secret=OTHER_SECRET, expected_version=1,
    ) == 2
    with env.app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.rotation_pending = CredentialRotationPending(
            expected_version=1, rotation_id="rot-pending-revocation",
        )
        view.revocation_pending = True
        view.status = "DEGRADED"
        view.health_status = "degraded"
        view.revision = row.revision + 1
        row.status = "DEGRADED"
        row.revision = view.revision
        row.connection_json = view.model_dump_json()
        db.commit()
    before = _state(env, connection_id)
    assert before.row_revision == 2 and before.view.revocation_pending is True

    listing, item = _list_item(env, connection_id)
    assert item["status"] == "DEGRADED" and item["health_status"] == "degraded"
    assert item["revocation_pending"] is True
    assert item["revision"] == 2
    assert INITIAL_SECRET not in listing.text and OTHER_SECRET not in listing.text
    after_list = _state(env, connection_id)
    assert after_list.connection_json == before.connection_json
    assert after_list.row_revision == 2 and after_list.view.revision == 2
    assert after_list.view.revocation_pending is True
    assert after_list.view.rotation_pending is not None

    blocked = env.owner.get(f"{env.base}/projects/p1/gitlab/status")
    assert blocked.status_code == 403
    assert INITIAL_SECRET not in blocked.text and OTHER_SECRET not in blocked.text
    rejected = _rotate(env, connection_id, ROTATED_SECRET)
    assert rejected.status_code == 409
    assert ROTATED_SECRET not in rejected.text
    after_rotate = _state(env, connection_id)
    assert after_rotate.connection_json == before.connection_json
    assert after_rotate.row_revision == 2
