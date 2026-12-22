"""P6-01 regression tests: legacy SQLite project_sources schema compatibility."""
from __future__ import annotations

import time

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import String, inspect, select, text

from foundation import app as application
from foundation.persistence import PersistenceUnavailable, require_revision, validate_schema
from foundation.store import (
    Base,
    Organization,
    Project,
    ProjectSourceRecord,
    User,
    Workspace,
    database,
    ensure_schema_columns,
)
from services import cloud_worker

LEGACY_PROJECT_SOURCES = """
CREATE TABLE project_sources (
    id VARCHAR PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    workspace_id VARCHAR NOT NULL,
    source_type VARCHAR NOT NULL,
    label VARCHAR NOT NULL,
    provider VARCHAR,
    commit_sha VARCHAR,
    local_grant_id VARCHAR,
    snapshot_json VARCHAR NOT NULL,
    maturity VARCHAR NOT NULL,
    stale BOOLEAN NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

LEGACY_WITHOUT_LOCAL_GRANT = """
CREATE TABLE project_sources (
    id VARCHAR PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    workspace_id VARCHAR NOT NULL,
    source_type VARCHAR NOT NULL,
    label VARCHAR NOT NULL,
    provider VARCHAR,
    commit_sha VARCHAR,
    snapshot_json VARCHAR NOT NULL,
    maturity VARCHAR NOT NULL,
    stale BOOLEAN NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

INSERT_LEGACY_ROW = (
    "INSERT INTO project_sources (id, project_id, workspace_id, source_type, label, provider, commit_sha, "
    "local_grant_id, snapshot_json, maturity, stale, created_at, updated_at) VALUES "
    "('src1','p1','w1','git_repository','legacy/repo','github','" + "a" * 40 + "',NULL,'[]','T3',0,?,?)"
)

INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT = (
    "INSERT INTO project_sources (id, project_id, workspace_id, source_type, label, provider, commit_sha, "
    "snapshot_json, maturity, stale, created_at, updated_at) VALUES "
    "('src1','p1','w1','git_repository','legacy/repo','github','" + "a" * 40 + "','[]','T3',0,?,?)"
)


def _create_legacy_database(url):
    engine, factory = database(url)
    Base.metadata.create_all(engine)
    now = int(time.time())
    with factory.begin() as db:
        db.add(Organization(id="org1", name="Legacy org", kind="PERSONAL"))
        db.flush()
        db.add(User(id="u1", identity="email:legacy@example.test", label="Legacy user"))
        db.flush()
        db.add(Workspace(id="w1", name="Legacy workspace", organization_id="org1"))
        db.flush()
        db.add(Project(id="p1", workspace_id="w1", name="Legacy project", created_at=now, updated_at=now))
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE project_sources")
        conn.exec_driver_sql(LEGACY_PROJECT_SOURCES)
        conn.exec_driver_sql(INSERT_LEGACY_ROW, (now, now))
    return engine, factory


def _project_source_columns(engine):
    return [column["name"] for column in inspect(engine).get_columns("project_sources")]


def test_ensure_schema_columns_upgrades_legacy_project_sources_preserving_rows(tmp_path):
    engine, factory = _create_legacy_database(f"sqlite:///{(tmp_path / 'legacy.sqlite3').as_posix()}")
    try:
        assert "connection_id" not in _project_source_columns(engine)
        assert "resource_id" not in _project_source_columns(engine)
        before_tables = set(inspect(engine).get_table_names())
        with engine.connect() as conn:
            support_before = {
                table: [dict(row) for row in conn.execute(text(f"SELECT * FROM {table}")).mappings()]
                for table in ("organizations", "users", "workspaces", "projects")
            }
            counts_before = {
                table: conn.scalar(text(f"SELECT COUNT(*) FROM {table}"))
                for table in before_tables
            }

        ensure_schema_columns(engine)
        after_first = _project_source_columns(engine)
        ensure_schema_columns(engine)
        after_second = _project_source_columns(engine)

        assert after_first == after_second
        assert after_first.count("connection_id") == 1
        assert after_first.count("resource_id") == 1
        columns = {column["name"]: column for column in inspect(engine).get_columns("project_sources")}
        for name in ("connection_id", "resource_id"):
            assert columns[name]["nullable"] is True
            assert isinstance(columns[name]["type"], String)
        assert set(inspect(engine).get_table_names()) == before_tables
        with engine.connect() as conn:
            support_after = {
                table: [dict(row) for row in conn.execute(text(f"SELECT * FROM {table}")).mappings()]
                for table in ("organizations", "users", "workspaces", "projects")
            }
            counts_after = {
                table: conn.scalar(text(f"SELECT COUNT(*) FROM {table}"))
                for table in before_tables
            }
        assert support_after == support_before
        assert counts_after == counts_before

        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, project_id, workspace_id, source_type, label, provider, commit_sha, "
                "local_grant_id, snapshot_json, maturity, stale, created_at, updated_at, "
                "connection_id, resource_id FROM project_sources WHERE id='src1'"
            )).mappings().one()
        assert dict(row) == {
            "id": "src1",
            "project_id": "p1",
            "workspace_id": "w1",
            "source_type": "git_repository",
            "label": "legacy/repo",
            "provider": "github",
            "commit_sha": "a" * 40,
            "local_grant_id": None,
            "snapshot_json": "[]",
            "maturity": "T3",
            "stale": 0,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "connection_id": None,
            "resource_id": None,
        }
        assert row["created_at"] > 0 and row["created_at"] == row["updated_at"]

        with factory() as db:
            rows = db.scalars(select(ProjectSourceRecord)).all()
            assert [source.id for source in rows] == ["src1"]
            filtered = db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            ).all()
            assert [source.id for source in filtered] == ["src1"]
            assert rows[0].label == "legacy/repo"
            assert rows[0].connection_id is None and rows[0].resource_id is None
    finally:
        engine.dispose()


def test_upgrade_does_not_require_local_directory_grants_table(tmp_path):
    engine, factory = database(f"sqlite:///{(tmp_path / 'minimal.sqlite3').as_posix()}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_PROJECT_SOURCES)
            conn.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(INSERT_LEGACY_ROW, (10, 10))

        ensure_schema_columns(engine)
        ensure_schema_columns(engine)

        assert "local_directory_grants" not in inspect(engine).get_table_names()
        columns = _project_source_columns(engine)
        assert columns.count("connection_id") == 1
        assert columns.count("resource_id") == 1
        assert columns.count("local_grant_id") == 1
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(row) == ("src1", "legacy/repo", None, None, None)
        with factory() as db:
            source = db.scalar(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            )
            assert source.id == "src1" and source.label == "legacy/repo"
    finally:
        engine.dispose()


def test_local_grant_id_compatibility_upgrade_remains_intact(tmp_path):
    engine, factory = database(f"sqlite:///{(tmp_path / 'local-grant.sqlite3').as_posix()}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE project_sources")
            conn.exec_driver_sql(LEGACY_WITHOUT_LOCAL_GRANT)
            conn.exec_driver_sql(INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT, (25, 25))

        ensure_schema_columns(engine)
        ensure_schema_columns(engine)

        columns = _project_source_columns(engine)
        for name in ("local_grant_id", "connection_id", "resource_id"):
            assert columns.count(name) == 1
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(row) == ("src1", "legacy/repo", None, None, None)
        with factory() as db:
            source = db.scalars(select(ProjectSourceRecord)).one()
            assert source.id == "src1" and source.local_grant_id is None
    finally:
        engine.dispose()


def test_create_app_and_prepare_database_upgrade_legacy_sqlite(tmp_path, monkeypatch):
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    url = f"sqlite:///{(tmp_path / 'startup.sqlite3').as_posix()}"
    engine, _ = _create_legacy_database(url)
    engine.dispose()

    app = application.create_app(url)
    with TestClient(app, headers={"Origin": application.ORIGIN}) as client:
        assert client.get("/health").status_code == 200
        app.state.prepare_database()
        app.state.prepare_database()
        with app.state.database() as db:
            columns = [column["name"] for column in inspect(db.get_bind()).get_columns("project_sources")]
            assert columns.count("connection_id") == 1
            assert columns.count("resource_id") == 1
            raw = db.execute(text(
                "SELECT id, label, connection_id, resource_id FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(raw) == ("src1", "legacy/repo", None, None)
            rows = db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            ).all()
            assert [source.id for source in rows] == ["src1"]


def test_cloud_worker_startup_upgrades_legacy_project_sources(tmp_path, monkeypatch):
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    url = f"sqlite:///{(tmp_path / 'worker.sqlite3').as_posix()}"
    engine, _ = database(url)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_PROJECT_SOURCES)
            conn.exec_driver_sql(INSERT_LEGACY_ROW, (5, 5))
    finally:
        engine.dispose()
    started = []

    def verify_schema(worker_app, worker_id, **options):
        assert worker_id == "mage-worker" and options["provider"] == "mage"
        with worker_app.state.database() as db:
            columns = [column["name"] for column in inspect(db.get_bind()).get_columns("project_sources")]
            assert columns.count("connection_id") == 1
            assert columns.count("resource_id") == 1
            raw = db.execute(text(
                "SELECT id, label, connection_id, resource_id FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(raw) == ("src1", "legacy/repo", None, None)
            rows = db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            ).all()
            assert [source.id for source in rows] == ["src1"]
        started.append(worker_id)

    monkeypatch.setattr(cloud_worker, "run_cloud_worker_loop", verify_schema)
    assert cloud_worker.main(["--database-url", url, "--provider", "mage", "--max-polls", "1"]) == 0
    assert started == ["mage-worker"]


def test_legacy_schema_missing_all_source_link_columns_without_grants_table(tmp_path):
    engine, factory = database(f"sqlite:///{(tmp_path / 'all-missing.sqlite3').as_posix()}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_WITHOUT_LOCAL_GRANT)
            conn.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT, (15, 15))

        ensure_schema_columns(engine)
        first = _project_source_columns(engine)
        ensure_schema_columns(engine)
        second = _project_source_columns(engine)

        assert first == second
        for name in ("connection_id", "resource_id", "local_grant_id"):
            assert first.count(name) == 1
        assert "local_directory_grants" not in inspect(engine).get_table_names()
        columns = {column["name"]: column for column in inspect(engine).get_columns("project_sources")}
        for name in ("connection_id", "resource_id", "local_grant_id"):
            assert columns[name]["nullable"] is True
            assert isinstance(columns[name]["type"], String)
        fk_columns = {
            name for fk in inspect(engine).get_foreign_keys("project_sources")
            for name in fk.get("constrained_columns", [])
        }
        assert "local_grant_id" not in fk_columns

        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(row) == ("src1", "legacy/repo", None, None, None)
        with factory() as db:
            rows = db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.local_grant_id.is_(None),
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            ).all()
            assert [source.id for source in rows] == ["src1"]
            assert rows[0].label == "legacy/repo"
    finally:
        engine.dispose()


def test_partial_schema_missing_only_local_grant_id_without_grants_table(tmp_path):
    engine, factory = database(f"sqlite:///{(tmp_path / 'partial.sqlite3').as_posix()}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_WITHOUT_LOCAL_GRANT)
            conn.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql("ALTER TABLE project_sources ADD COLUMN connection_id VARCHAR")
            conn.exec_driver_sql("ALTER TABLE project_sources ADD COLUMN resource_id VARCHAR")
            conn.exec_driver_sql(INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT, (35, 35))
        before = _project_source_columns(engine)
        assert "connection_id" in before and "resource_id" in before
        assert "local_grant_id" not in before

        ensure_schema_columns(engine)
        first = _project_source_columns(engine)
        ensure_schema_columns(engine)
        second = _project_source_columns(engine)

        assert first == second
        assert first.count("connection_id") == 1
        assert first.count("resource_id") == 1
        assert first.count("local_grant_id") == 1
        assert set(first) - set(before) == {"local_grant_id"}
        assert "local_directory_grants" not in inspect(engine).get_table_names()
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(row) == ("src1", "legacy/repo", None, None, None)
        with factory() as db:
            source = db.scalars(select(ProjectSourceRecord)).one()
            assert source.id == "src1"
            assert source.local_grant_id is None
            assert source.connection_id is None and source.resource_id is None
    finally:
        engine.dispose()


def test_startup_order_grants_table_created_after_plain_local_grant_id(tmp_path):
    engine, factory = database(f"sqlite:///{(tmp_path / 'startup-order.sqlite3').as_posix()}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_WITHOUT_LOCAL_GRANT)
            conn.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT, (45, 45))

        ensure_schema_columns(engine)
        assert "local_directory_grants" not in inspect(engine).get_table_names()
        with factory() as db:
            assert [source.id for source in db.scalars(select(ProjectSourceRecord)).all()] == ["src1"]

        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE local_directory_grants (id VARCHAR PRIMARY KEY, workspace_id VARCHAR NOT NULL)"
            )
        ensure_schema_columns(engine)
        ensure_schema_columns(engine)

        columns = _project_source_columns(engine)
        for name in ("connection_id", "resource_id", "local_grant_id"):
            assert columns.count(name) == 1
        assert "local_directory_grants" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(row) == ("src1", "legacy/repo", None, None, None)
        with factory() as db:
            source = db.scalars(
                select(ProjectSourceRecord).where(ProjectSourceRecord.local_grant_id.is_(None))
            ).one()
            assert source.id == "src1" and source.label == "legacy/repo"
    finally:
        engine.dispose()


def test_create_app_prepare_database_minimal_legacy_schema_missing_local_grant(tmp_path, monkeypatch):
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault-minimal"))
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    url = f"sqlite:///{(tmp_path / 'startup-minimal.sqlite3').as_posix()}"
    engine, _ = database(url)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(LEGACY_WITHOUT_LOCAL_GRANT)
            conn.exec_driver_sql(INSERT_LEGACY_ROW_WITHOUT_LOCAL_GRANT, (55, 55))
    finally:
        engine.dispose()

    app = application.create_app(url)
    with TestClient(app, headers={"Origin": application.ORIGIN}) as client:
        assert client.get("/health").status_code == 200
        app.state.prepare_database()
        app.state.prepare_database()
        with app.state.database() as db:
            columns = [column["name"] for column in inspect(db.get_bind()).get_columns("project_sources")]
            for name in ("connection_id", "resource_id", "local_grant_id"):
                assert columns.count(name) == 1
            raw = db.execute(text(
                "SELECT id, label, local_grant_id, connection_id, resource_id "
                "FROM project_sources WHERE id='src1'"
            )).one()
            assert tuple(raw) == ("src1", "legacy/repo", None, None, None)
            rows = db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.local_grant_id.is_(None),
                    ProjectSourceRecord.connection_id.is_(None),
                    ProjectSourceRecord.resource_id.is_(None),
                )
            ).all()
            assert [source.id for source in rows] == ["src1"]


def test_production_mode_rejects_sqlite_and_keeps_strict_validation(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'production.sqlite3').as_posix()}"
    engine, _ = _create_legacy_database(url)
    try:
        with engine.connect() as connection:
            with pytest.raises(PersistenceUnavailable, match="Apply the application schema migrations"):
                require_revision(connection)
            with pytest.raises(PersistenceUnavailable, match="column set is incompatible"):
                validate_schema(connection, Base.metadata)

        monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
        with pytest.raises(PersistenceUnavailable, match="Production persistence requires PostgreSQL"):
            application.create_app(url)
        with pytest.raises(ValueError, match="explicit versioned migrations"):
            ensure_schema_columns(engine)
        columns = set(_project_source_columns(engine))
        assert "connection_id" not in columns and "resource_id" not in columns

        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('p2_002')")
        with engine.connect() as connection:
            with pytest.raises(PersistenceUnavailable, match="revision is incompatible"):
                require_revision(connection)
    finally:
        engine.dispose()
