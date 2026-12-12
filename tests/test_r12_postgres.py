"""Actual PostgreSQL upgrades, independent API revocation and owner serialization."""

import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from foundation import app as application
from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.identity import digest
from foundation.persistence import PersistenceUnavailable, require_revision, validate_schema
from foundation.store import Base, ExternalIdentity, GraphThread, Member, OrganizationMember, Session, User
from services.migrate_database import upgrade
from tests.test_r11_data_foundation import assert_legacy_history, seed_legacy_history
from tests.test_r11_postgres import context, initialize, result, review_graph, seed
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres


def production_app(monkeypatch, engine):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setattr(application, "ORIGIN", "https://workspace.example.test")
    return application.create_app(engine.url.render_as_string(hide_password=False))


def issue(factory, user):
    raw = secrets.token_urlsafe(32)
    with factory.begin() as db:
        db.add(
            Session(
                id=digest("native-session:" + raw),
                user_id=user,
                expires=int(time.time()) + 600,
                github_token=None,
                auth_method="local",
                created_at=int(time.time()),
            )
        )
    return raw


def test_populated_r11_upgrade_keeps_owners_history_and_unknown_identities(pg):
    engine, _factory = pg
    config = Config()
    config.set_main_option("script_location", str(Path("migrations").resolve()))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "r11_005")
        seed_legacy_history(connection)
        connection.execute(
            text("INSERT INTO sessions(id,user_id,expires) VALUES('historical','legacy-user',2000000000)")
        )
    upgrade(engine)
    upgrade(engine)
    with engine.connect() as connection:
        require_revision(connection)
        validate_schema(connection, Base.metadata)
        assert_legacy_history(connection)
        assert connection.scalar(text("SELECT status FROM users WHERE id='legacy-user'")) == "ACTIVE"
        assert connection.scalar(text("SELECT auth_method FROM sessions WHERE id='historical'")) == "legacy"
        assert connection.scalar(text("SELECT count(*) FROM external_identities")) == 0


def test_identity_uniqueness_and_populated_migration_failure_rollback(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    with factory.begin() as db:
        db.add(ExternalIdentity(id="one", user_id="u1", issuer="https://issuer.test", subject="stable", created_at=1))
    with pytest.raises(IntegrityError), factory.begin() as db:
        db.add(ExternalIdentity(id="two", user_id="u2", issuer="https://issuer.test", subject="stable", created_at=2))
    with factory() as db:
        assert db.scalar(select(ExternalIdentity.user_id).where(ExternalIdentity.id == "one")) == "u1"
        assert db.get(ExternalIdentity, "two") is None
        assert db.get(User, "u2") is not None


def test_revocation_reaches_independent_api_process_and_checkpoint(pg, tmp_path, monkeypatch):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        execution.finish(result(True))
    raw = issue(factory, "u1")
    ready, release = tmp_path / "ready", tmp_path / "release"
    code = """
import os,time
from pathlib import Path
from fastapi.testclient import TestClient
from foundation.app import app
with TestClient(app,base_url='https://api.example.test') as client:
 headers={'Authorization':'Bearer '+os.environ['R12_SESSION']}
 assert client.get('/workspaces/w1/conversations',headers=headers).status_code==200
 Path(os.environ['R12_READY']).touch()
 deadline=time.monotonic()+90
 while not Path(os.environ['R12_RELEASE']).exists() and time.monotonic()<deadline:time.sleep(.1)
 assert Path(os.environ['R12_RELEASE']).exists()
 assert client.get('/me',headers=headers).status_code==200
 assert client.get('/workspaces/w1/conversations',headers=headers).status_code==404
 print('INDEPENDENT_API_REVOCATION_VERIFIED')
"""
    env = {
        **os.environ,
        "MERCURIVOPS_DATABASE": engine.url.render_as_string(hide_password=False),
        "MERCURIVOPS_PERSISTENCE_MODE": "production",
        "MERCURIVOPS_AUTH_METHODS": "local",
        "MERCURIVOPS_WEB_ORIGIN": "https://workspace.example.test",
        "R12_SESSION": raw,
        "R12_READY": str(ready),
        "R12_RELEASE": str(release),
    }
    with subprocess.Popen(
        [sys.executable, "-B", "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        try:
            deadline = time.monotonic() + 90
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            assert ready.exists(), "Independent API did not reach readiness."
            with factory.begin() as db:
                db.get(Member, ("w1", "u1")).status = "REVOKED"
            release.touch()
            output, _error = process.communicate(timeout=90)
            assert process.returncode == 0, "Independent API rejected its revocation oracle."
            assert "INDEPENDENT_API_REVOCATION_VERIFIED" in output
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
    with pytest.raises(TenantCheckpointError), store.execution("thread", context(), resume=True):
        pytest.fail("Revoked membership resumed a checkpoint.")
    with factory() as db:
        assert db.get(GraphThread, "thread").status == "INTERRUPTED"


def test_concurrent_final_owner_removal_serializes(pg, monkeypatch):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    with factory.begin() as db:
        db.add(OrganizationMember(organization_id="o1", user_id="u2", role="owner"))
        db.add(Member(workspace_id="w1", user_id="u2", role="owner"))
    app = production_app(monkeypatch, engine)
    tokens = {user: issue(factory, user) for user in ["u1", "u2"]}
    barrier = Barrier(2)

    def demote(user):
        with TestClient(app, base_url="https://api.example.test") as client:
            barrier.wait(timeout=15)
            return client.put(
                "/workspaces/w1/members/" + user,
                json={"role": "member"},
                headers={"Authorization": "Bearer " + tokens[user]},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(demote, ["u1", "u2"]))
    assert sorted(responses) == [200, 409]
    with factory() as db:
        assert (
            len(
                list(
                    db.scalars(
                        select(Member).where(
                            Member.workspace_id == "w1", Member.role == "owner", Member.status == "ACTIVE"
                        )
                    )
                )
            )
            == 1
        )


def test_production_auth_configuration_fails_closed(pg, monkeypatch):
    engine, _factory = pg
    initialize(engine)
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.delenv("MERCURIVOPS_AUTH_METHODS", raising=False)
    url = engine.url.render_as_string(hide_password=False)
    with pytest.raises(PersistenceUnavailable):
        application.create_app(url)
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setattr(application, "ORIGIN", "http://insecure.example.test")
    with pytest.raises(PersistenceUnavailable):
        application.create_app(url)
    monkeypatch.setattr(application, "ORIGIN", "https://workspace.example.test")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "github")
    with pytest.raises(PersistenceUnavailable):
        application.create_app(url)


def test_account_suspension_invalidates_another_api_instance(pg, monkeypatch):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    token = issue(factory, "u1")
    first = production_app(monkeypatch, engine)
    second = production_app(monkeypatch, engine)
    headers = {"Authorization": "Bearer " + token}
    with TestClient(first, base_url="https://api.example.test") as client:
        assert client.get("/me", headers=headers).status_code == 200
        with factory.begin() as db:
            db.get(User, "u1").status = "SUSPENDED"
        with TestClient(second, base_url="https://api.example.test") as other:
            assert other.get("/me", headers=headers).status_code == 401
        assert client.get("/me", headers=headers).status_code == 401
