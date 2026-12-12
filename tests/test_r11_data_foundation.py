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


