"""Independent SQLite contracts. These checks do not qualify PostgreSQL."""
import sqlite3

import pytest
from sqlalchemy import create_engine, text

from foundation.persistence import PersistenceUnavailable, require_revision, validate_schema
from foundation.store import Base
from services.development_backup import copy_database


def test_current_populated_schema_validates_and_preserves_data(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "current.sqlite3"))
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.execute(text("INSERT INTO users (id,identity,label,password) VALUES ('u','test:u','Test',NULL)"))
        validate_schema(connection, Base.metadata)
        validate_schema(connection, Base.metadata)
        assert connection.scalar(text("SELECT COUNT(*) FROM users")) == 1
    engine.dispose()


@pytest.mark.parametrize("drift", [
    "CREATE TABLE unexpected (id INTEGER)",
    "ALTER TABLE users ADD COLUMN unexpected VARCHAR",
    "DROP TABLE account_oauth_attempts",
])
def test_drift_rejected(tmp_path, drift):
    engine = create_engine("sqlite:///" + str(tmp_path / "drift.sqlite3"))
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.execute(text(drift))
        with pytest.raises(PersistenceUnavailable):
            validate_schema(connection, Base.metadata)
    engine.dispose()


def test_revision_absence_and_wrong_revision_fail_closed(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "revision.sqlite3"))
    with engine.begin() as connection:
        with pytest.raises(PersistenceUnavailable):
            require_revision(connection)
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR PRIMARY KEY)"))
        connection.execute(text("INSERT INTO alembic_version VALUES ('unknown')"))
        with pytest.raises(PersistenceUnavailable):
            require_revision(connection)
    engine.dispose()


def test_backup_restore_keeps_ownership_and_evidence(tmp_path):
    source = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup.sqlite3"
    restored = tmp_path / "restored.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE evidence (workspace TEXT, owner TEXT, state TEXT, receipt TEXT)")
        connection.executemany("INSERT INTO evidence VALUES (?,?,?,?)", [
            ("w1", "u1", "interrupted", "review required"),
            ("w2", "u2", "verified", "synthetic independent receipt"),
        ])
    original = source.read_bytes()
    copy_database(source, backup)
    copy_database(backup, restored)
    with sqlite3.connect(restored) as connection:
        assert connection.execute("SELECT * FROM evidence ORDER BY workspace").fetchall() == [
            ("w1", "u1", "interrupted", "review required"),
            ("w2", "u2", "verified", "synthetic independent receipt"),
        ]
    assert source.read_bytes() == original
    with pytest.raises(FileExistsError):
        copy_database(source, backup)
    assert source.read_bytes() == original


def test_invalid_backup_removes_only_its_new_destination(tmp_path):
    source = tmp_path / "invalid.sqlite3"
    destination = tmp_path / "new.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE child (id INTEGER REFERENCES parent(id))")
        connection.execute("INSERT INTO child VALUES (1)")
    original = source.read_bytes()
    with pytest.raises(ValueError, match="foreign key"):
        copy_database(source, destination)
    assert not destination.exists()
    assert source.read_bytes() == original


def test_alembic_fresh_and_repeat(tmp_path):
    from foundation.persistence import require_revision
    from services.migrate_database import upgrade
    engine = create_engine("sqlite:///" + str(tmp_path / "fresh.sqlite3"))
    try:
        upgrade(engine)
        upgrade(engine)
        with engine.connect() as connection:
            require_revision(connection)
            validate_schema(connection, Base.metadata)
    finally:
        engine.dispose()


def test_alembic_populated_historical_upgrade(tmp_path):
    import importlib.util
    from pathlib import Path

    from services.migrate_database import upgrade
    spec = importlib.util.spec_from_file_location("old_schema", Path("migrations/versions/r11_001_baseline.py"))
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    engine = create_engine("sqlite:///" + str(tmp_path / "historical.sqlite3"))
    try:
        with engine.begin() as connection:
            revision.baseline_metadata().create_all(connection)
            connection.execute(text("INSERT INTO users (id,identity,label) VALUES ('old','old','Preserved')"))
            seed_legacy_history(connection)
        upgrade(engine)
        with engine.connect() as connection:
            validate_schema(connection, Base.metadata)
            assert connection.scalar(text("SELECT label FROM users WHERE id='old'")) == "Preserved"
            assert_legacy_history(connection)
    finally:
        engine.dispose()


def seed_legacy_history(connection):
    connection.execute(text("INSERT INTO users(id,identity,label) VALUES ('legacy-user','legacy-user','Legacy')"))
    connection.execute(text("INSERT INTO organizations(id,name) VALUES ('legacy-org','Legacy')"))
    connection.execute(text("INSERT INTO workspaces(id,organization_id,name) VALUES ('legacy-ws','legacy-org','Legacy')"))
    connection.execute(text("INSERT INTO organization_members(organization_id,user_id,role) VALUES ('legacy-org','legacy-user','owner')"))
    connection.execute(text("INSERT INTO members(workspace_id,user_id,role) VALUES ('legacy-ws','legacy-user','owner')"))
    connection.execute(text(
        "INSERT INTO conversations(id,workspace_id,user_id,title,updated_at) "
        "VALUES ('legacy-chat','legacy-ws','legacy-user','Saved conversation',1)"
    ))
    connection.execute(text(
        "INSERT INTO chat_messages(workspace_id,user_id,conversation_id,role,text) "
        "VALUES ('legacy-ws','legacy-user','legacy-chat','assistant','Preserved history')"
    ))
    connection.execute(text(
        "INSERT INTO connector_operations(id,workspace_id,project_id,connector_id,instance_id,capability_id,"
        "actor_id,operation_digest,idempotency_key,payload_json,result_json,status,deadline,created_at,updated_at) "
        "VALUES ('legacy-receipt','legacy-ws','synthetic','fixture','fixture','fixture.read','legacy-user',"
        "'old-digest','old-key','{}','{\"observed\":\"original fixture readback\"}','VERIFIED',1,1,1)"
    ))


def assert_legacy_history(connection):
    assert connection.execute(text(
        "SELECT workspace_id,user_id,text FROM chat_messages WHERE conversation_id='legacy-chat'"
    )).one() == ("legacy-ws", "legacy-user", "Preserved history")
    assert connection.scalar(text(
        "SELECT result_json FROM connector_operations WHERE id='legacy-receipt'"
    )) == '{"observed":"original fixture readback"}'


def test_production_runtime_rejects_implicit_development_store(monkeypatch):
    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    with pytest.raises(PersistenceUnavailable, match="durable storage"):
        MercurivOpsAgentRuntime()
