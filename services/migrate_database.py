"""Explicit, serialized application migrations. Connection URLs are never logged."""
import os
from pathlib import Path

from sqlalchemy import inspect, text

from foundation.persistence import SCHEMA_REVISION, validate_schema
from foundation.store import Base, database


def upgrade(engine):
    from alembic import command
    from alembic.config import Config

    if engine.dialect.name not in {"sqlite", "postgresql"}:
        raise ValueError("Unsupported database dialect.")
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    with engine.connect() as connection:
        sqlite = engine.dialect.name == "sqlite"
        if sqlite:
            # SQLite table rebuilds require disabling FK enforcement outside the
            # transaction. The exclusive writer transaction and final FK check
            # prevent a partially migrated or invalid database from committing.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        try:
            with connection.begin():
                if sqlite:
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                else:
                    connection.execute(text("SET LOCAL lock_timeout = '10s'"))
                    connection.execute(text("SELECT pg_advisory_xact_lock(1731829165, 2)"))
                config.attributes["connection"] = connection
                tables = set(inspect(connection).get_table_names())
                if "alembic_version" not in tables and "graph_threads" in tables:
                    validate_schema(connection, Base.metadata)
                    command.stamp(config, SCHEMA_REVISION)
                else:
                    command.upgrade(config, "head")
                validate_schema(connection, Base.metadata)
                if sqlite and connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                    raise ValueError("Migration contains invalid foreign key references.")
        finally:
            if sqlite:
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()


def main():
    url = os.getenv("MERCURIVOPS_DATABASE")
    if not url:
        raise SystemExit("Set the maintenance database configuration.")
    engine, _ = database(url)
    try:
        upgrade(engine)
        if engine.dialect.name == "postgresql":
            from langgraph.checkpoint.postgres import PostgresSaver
            with PostgresSaver.from_conn_string(
                engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
            ) as saver:
                if not saver.conn.execute("SELECT pg_try_advisory_lock(1731829165, 3)").fetchone()["pg_try_advisory_lock"]:
                    raise ValueError("Checkpoint maintenance is already running.")
                saver.setup()
        print("Application schema migration completed.")
    except Exception:
        raise SystemExit("Migration failed. Inspect the schema using authorized maintenance tools.") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
