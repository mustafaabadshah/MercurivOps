"""Apply the additive account-authorization schema revision to an existing database."""

import os

from sqlalchemy import Column, MetaData, String, Table, inspect, select, text

from foundation.store import AccountOAuthAttempt, database

REVISION = "20261212_account_authorization_v1"
_revisions = Table("schema_revisions", MetaData(), Column("revision", String(100), primary_key=True))


def upgrade(engine) -> bool:
    from foundation.persistence import persistence_mode
    if persistence_mode() == "production":
        raise ValueError("Use the versioned application migration command in production.")
    if engine.dialect.name not in {"sqlite", "postgresql"}:
        raise ValueError("Account authorization migrations support SQLite and PostgreSQL.")
    target = AccountOAuthAttempt.__table__
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            connection.execute(text("SELECT pg_advisory_xact_lock(1731829165, 1)"))
        snapshot = inspect(connection)
        if not all(snapshot.has_table(table) for table in ("users", "workspaces")):
            raise ValueError("Initialize the MercurivOps core database before applying this revision.")
        _revisions.create(connection, checkfirst=True)
        target.create(connection, checkfirst=True)
        actual = {column["name"] for column in inspect(connection).get_columns(target.name)}
        if not set(target.columns.keys()).issubset(actual):
            raise ValueError("Repair the incompatible account authorization schema before applying this revision.")
        if connection.scalar(select(_revisions.c.revision).where(_revisions.c.revision == REVISION)):
            return False
        connection.execute(_revisions.insert().values(revision=REVISION))
        return True


def main():
    url = os.getenv("MERCURIVOPS_DATABASE")
    if not url:
        raise SystemExit("Set MERCURIVOPS_DATABASE to the database selected for maintenance.")
    engine, _ = database(url)
    try:
        applied = upgrade(engine)
        print(f"{REVISION} {'applied' if applied else 'already applied'}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
