"""Prepare and clean an isolated PostgreSQL database for P7.3 closure validation.

Usage (from repository root, with MERCURIVOPS_TEST_POSTGRES set):
    python tests/p7_3_closure_prep.py prepare <fixture_dir>
    python tests/p7_3_closure_prep.py cleanup <database_name>

`prepare` creates a disposable database using the `mvo_p73_closure_` prefix,
applies all current migrations, initializes the LangGraph checkpoint schema,
creates a small local git fixture repository, and prints JSON containing
connection details. Connection details are written only to stdout and must not
be persisted in reports or artifacts.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DB_PREFIX = "mvo_p73_closure_"
BUGGY_CALCULATOR = "def multiply(a, b):\n    return a + b\n"
TEST_CALCULATOR = (
    "from calculator import multiply\n"
    "\n"
    "\n"
    "def test_multiply():\n"
    "    assert multiply(3, 4) == 12\n"
)


def _force_remove(func, path, _exc):
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    func(path)


def _make_git_repo(repo: Path) -> str:
    if repo.exists():
        shutil.rmtree(repo, onexc=_force_remove)
    repo.mkdir(parents=True)
    (repo / "calculator.py").write_bytes(BUGGY_CALCULATOR.encode("utf-8"))
    (repo / "test_calculator.py").write_bytes(TEST_CALCULATOR.encode("utf-8"))
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "p73-closure@example.test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "P7.3 Closure Fixture"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial fixture"],
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def prepare(fixture_dir: Path) -> None:
    import psycopg
    from cryptography.fernet import Fernet
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg import sql as psql_sql
    from sqlalchemy import text

    from foundation.store import database
    from services.migrate_database import upgrade

    admin_url = os.environ.get("MERCURIVOPS_TEST_POSTGRES", "")
    if not admin_url:
        raise RuntimeError("MERCURIVOPS_TEST_POSTGRES is required.")
    admin, _ = database(admin_url)
    db_name = DB_PREFIX + uuid4().hex[:16]
    admin_dsn = admin.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1
    )
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(
            psql_sql.SQL("CREATE DATABASE {}").format(psql_sql.Identifier(db_name))
        )
    target_url = admin.url.set(database=db_name).render_as_string(hide_password=False)
    admin.dispose()
    engine, _factory = database(target_url)
    try:
        upgrade(engine)
        dsn = target_url.replace("postgresql+psycopg://", "postgresql://", 1)
        with PostgresSaver.from_conn_string(dsn) as saver:
            saver.setup()
        with engine.connect() as connection:
            revisions = list(
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars().all()
            )
            pg_version = connection.execute(text("SELECT version()")).scalar_one()
    finally:
        engine.dispose()

    fixture_dir.mkdir(parents=True, exist_ok=True)
    repo = fixture_dir / "repo"
    workspace_base = fixture_dir / "work"
    if workspace_base.exists():
        shutil.rmtree(workspace_base)
    workspace_base.mkdir(parents=True, exist_ok=True)
    head = _make_git_repo(repo)
    print(
        json.dumps(
            {
                "db_name": db_name,
                "database_url": target_url,
                "source_root": str(repo),
                "workspace_base": str(workspace_base),
                "head": head,
                "encryption_key": Fernet.generate_key().decode(),
                "schema_revisions": revisions,
                "pg_version": pg_version,
            }
        )
    )


def cleanup(db_name: str) -> None:
    import psycopg
    from psycopg import sql as psql_sql

    from foundation.store import database

    admin_url = os.environ.get("MERCURIVOPS_TEST_POSTGRES", "")
    if not admin_url:
        raise RuntimeError("MERCURIVOPS_TEST_POSTGRES is required.")
    if not db_name.startswith(DB_PREFIX):
        raise RuntimeError("Refusing to drop a database outside the P7.3 closure prefix.")
    admin, _ = database(admin_url)
    admin_dsn = admin.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1
    )
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            exists = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)
            ).fetchone()
            if exists:
                connection.execute(
                    psql_sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        psql_sql.Identifier(db_name)
                    )
                )
    finally:
        admin.dispose()
    print(json.dumps({"dropped": db_name}))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in {"prepare", "cleanup"}:
        raise SystemExit(
            "Usage: p7_3_closure_prep.py prepare <fixture_dir> | cleanup <database_name>"
        )
    if sys.argv[1] == "prepare":
        prepare(Path(sys.argv[2]).resolve())
    else:
        cleanup(sys.argv[2])
