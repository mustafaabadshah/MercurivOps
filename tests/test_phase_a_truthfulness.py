from __future__ import annotations

from types import SimpleNamespace

import sqlalchemy as sa

from foundation import models
from foundation.store import Base, ensure_schema_columns


def test_retrieve_returns_score_and_drops_zero_score_fallback() -> None:
    docs = [
        SimpleNamespace(path="README.md", text="Hello world intro document"),
        SimpleNamespace(path="app/auth.py", text="def verify_jwt_token(tok):\n    return True\n"),
    ]
    hits = models.retrieve("verify_jwt_token", docs, limit=5)
    assert len(hits) == 1
    assert hits[0]["path"] == "app/auth.py"
    assert isinstance(hits[0]["score"], int) and hits[0]["score"] > 0

    empty = models.retrieve("completely_unrelated_xyzzy_token", docs, limit=5)
    assert empty == []


def test_retrieve_finds_symbol_past_excerpt_limit() -> None:
    padding = "# filler line\n" * 250  # > 3000 chars
    source = padding + "def deep_deploy_validator():\n    return True\n"
    docs = [SimpleNamespace(path="deploy/check.py", text=source)]
    hits = models.retrieve("deep_deploy_validator", docs, limit=5)
    assert len(hits) == 1
    assert hits[0]["path"] == "deploy/check.py"
    assert "deep_deploy_validator" in hits[0]["symbols"]
    assert hits[0]["score"] >= 8


def test_ensure_schema_columns_parity_for_legacy_tables(tmp_path) -> None:
    db_file = tmp_path / "phase_a_legacy.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """
            CREATE TABLE self_service_connections (
                id VARCHAR PRIMARY KEY,
                workspace_id VARCHAR NOT NULL,
                owner_id VARCHAR NOT NULL,
                provider_id VARCHAR NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE engineering_workflow_runs (
                id VARCHAR PRIMARY KEY,
                workspace_id VARCHAR NOT NULL,
                project_id VARCHAR NOT NULL,
                repository_record_id VARCHAR NOT NULL,
                github_repository_id BIGINT NOT NULL,
                installation_id BIGINT NOT NULL,
                repository_full_name VARCHAR NOT NULL,
                created_by VARCHAR NOT NULL,
                created_by_role VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                objective VARCHAR NOT NULL,
                request_json VARCHAR NOT NULL DEFAULT '{}',
                result_json VARCHAR,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE conversation_workflow_links (
                id VARCHAR PRIMARY KEY,
                workspace_id VARCHAR NOT NULL,
                conversation_id VARCHAR NOT NULL,
                user_message_id VARCHAR,
                workflow_id VARCHAR NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
    ensure_schema_columns(engine)
    insp = sa.inspect(engine)
    for table_name in ("self_service_connections", "engineering_workflow_runs"):
        actual = {c["name"] for c in insp.get_columns(table_name)}
        expected = {c.name for c in Base.metadata.tables[table_name].columns}
        assert expected <= actual, f"{table_name} missing columns: {expected - actual}"
    indexes = {idx["name"] for idx in insp.get_indexes("conversation_workflow_links")}
    assert "ix_conv_wf_links_conv_created" in indexes
    engine.dispose()
