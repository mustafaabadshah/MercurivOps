"""Explicit, serialized application migrations. Connection URLs are never logged."""
import os
from pathlib import Path

from sqlalchemy import text

from foundation.store import database


def upgrade(engine):
    from alembic import command
    from alembic.config import Config

    if engine.dialect.name not in {"sqlite", "postgresql"}:
        raise ValueError("Unsupported database dialect.")
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            connection.execute(text("SELECT pg_advisory_xact_lock(1731829165, 2)"))
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def main():
    url = os.getenv("MERCURIVOPS_DATABASE")
    if not url:
        raise SystemExit("Set the maintenance database configuration.")
    engine, _ = database(url)
    try:
        upgrade(engine)
        print("Application schema migration completed.")
    except Exception:
        raise SystemExit("Migration failed. Inspect the schema using authorized maintenance tools.") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
