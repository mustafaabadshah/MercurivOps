"""Persistence mode and schema checks shared by startup and migration tooling."""
import os

from sqlalchemy import BigInteger, SmallInteger, String, inspect, text

SCHEMA_REVISION = "wp10_001"


class PersistenceUnavailable(RuntimeError):
    pass


def persistence_mode():
    mode = os.getenv("MERCURIVOPS_PERSISTENCE_MODE", "development")
    if mode not in {"development", "test", "production"}:
        raise PersistenceUnavailable("Select a supported persistence mode.")
    return mode


def require_revision(connection):
    if not inspect(connection).has_table("alembic_version"):
        raise PersistenceUnavailable("Apply the application schema migrations before startup.")
    revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if revisions != [SCHEMA_REVISION]:
        raise PersistenceUnavailable("The application schema revision is incompatible.")


def require_checkpoint_schema(connection):
    from langgraph.checkpoint.postgres import PostgresSaver
    snapshot = inspect(connection)
    if not all(snapshot.has_table(table) for table in (
        "checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations",
    )):
        raise PersistenceUnavailable("Initialize checkpoint storage through maintenance.")
    version = connection.scalar(text("SELECT MAX(v) FROM checkpoint_migrations"))
    if version != len(PostgresSaver.MIGRATIONS) - 1:
        raise PersistenceUnavailable("Checkpoint storage requires migration.")
    required = {
        "checkpoints": {"thread_id", "checkpoint_ns", "checkpoint_id", "parent_checkpoint_id", "checkpoint", "metadata"},
        "checkpoint_blobs": {"thread_id", "checkpoint_ns", "channel", "version", "type", "blob"},
        "checkpoint_writes": {"thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx", "channel", "type", "blob", "task_path"},
    }
    for table, columns in required.items():
        if not columns.issubset({column["name"] for column in snapshot.get_columns(table)}):
            raise PersistenceUnavailable("Checkpoint storage is incompatible.")


def validate_schema(connection, metadata):
    """Reject structural drift before adopting an existing application schema."""
    actual = inspect(connection)
    expected = set(metadata.tables)
    present = set(actual.get_table_names())
    auxiliary = {
        "alembic_version", "schema_revisions", "agent_checkpoints", "plan_consumptions",
        "checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations",
    }
    if present - expected - auxiliary or expected - present:
        raise PersistenceUnavailable("The database has an unrecognized table set.")
    for table in metadata.sorted_tables:
        columns = {column["name"]: column for column in actual.get_columns(table.name)}
        if set(columns) != set(table.columns.keys()):
            raise PersistenceUnavailable("The database column set is incompatible.")
        for column in table.columns:
            stored = columns[column.name]
            if column.type._type_affinity is not stored["type"]._type_affinity:
                raise PersistenceUnavailable("The database column type is incompatible.")
            if isinstance(column.type, BigInteger) and not isinstance(stored["type"], BigInteger):
                raise PersistenceUnavailable("The database integer range is incompatible.")
            if isinstance(stored["type"], SmallInteger) and not isinstance(column.type, SmallInteger):
                raise PersistenceUnavailable("The database integer range is incompatible.")
            if isinstance(column.type, String) and stored["type"].length is not None and (
                column.type.length is None or stored["type"].length < column.type.length
            ):
                raise PersistenceUnavailable("The database text capacity is incompatible.")
            if column.nullable != stored["nullable"] and not column.primary_key:
                raise PersistenceUnavailable("The database column nullability is incompatible.")
        primary = set(actual.get_pk_constraint(table.name)["constrained_columns"])
        if primary != {column.name for column in table.primary_key}:
            raise PersistenceUnavailable("The database primary key is incompatible.")
        expected_fk = {
            (tuple(c.name for c in fk.columns), tuple(e.target_fullname for e in fk.elements))
            for fk in table.foreign_key_constraints
        }
        actual_fk = {
            (tuple(fk["constrained_columns"]),
             tuple(fk["referred_table"] + "." + c for c in fk["referred_columns"]))
            for fk in actual.get_foreign_keys(table.name)
        }
        if not expected_fk.issubset(actual_fk):
            raise PersistenceUnavailable("The database foreign key constraints are incompatible.")
        expected_unique = {
            tuple(c.name for c in constraint.columns)
            for constraint in table.constraints if constraint.__class__.__name__ == "UniqueConstraint"
        }
        actual_unique = {tuple(c["column_names"]) for c in actual.get_unique_constraints(table.name)}
        actual_unique.update(tuple(i["column_names"]) for i in actual.get_indexes(table.name) if i["unique"])
        if not expected_unique.issubset(actual_unique):
            raise PersistenceUnavailable("The database uniqueness constraints are incompatible.")
