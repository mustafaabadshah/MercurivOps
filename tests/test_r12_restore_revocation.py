"""New R1.2 restore delta: revoked authority must remain revoked after recovery."""

import os
import subprocess
import time

import psycopg
import pytest
from psycopg import sql

from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.authorization import authorize_grant
from foundation.store import GraphThread, Member, ResourceGrantRecord, SelfServiceConnectionRecord, database
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView
from tests.test_r11_postgres import context, initialize, result, review_graph, seed
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres


def test_grant_revocation_and_membership_denial_survive_postgres_restore(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    view = SelfServiceConnectionView(
        connection_id="connection",
        workspace_id="w1",
        owner_id="u1",
        provider_id="fixture",
        display_name="Restore fixture",
        auth_strategy="synthetic",
        status="CONNECTED",
    )
    grant = ResourceGrantView(
        grant_id="restore-grant",
        connection_id="connection",
        workspace_id="w1",
        actor_id="u1",
        provider_id="fixture",
        resource_id="resource",
        permitted_operations=["fixture.read"],
        expires_at=int(time.time()) + 600,
    )
    with factory.begin() as db:
        db.get(SelfServiceConnectionRecord, "connection").connection_json = view.model_dump_json()
        db.add(
            ResourceGrantRecord(
                id=grant.grant_id,
                connection_id="connection",
                workspace_id="w1",
                actor_id="u1",
                resource_id="resource",
                grant_json=grant.model_dump_json(),
                updated_at=1,
            )
        )
    with factory() as stale:
        assert authorize_grant(
            stale, actor_id="u1", workspace_id="w1", connection=view, grant=grant, operation_id="fixture.read"
        )[0]
        with factory.begin() as writer:
            row = writer.get(ResourceGrantRecord, grant.grant_id)
            revoked = ResourceGrantView.model_validate_json(row.grant_json)
            revoked.status = row.status = "REVOKED"
            row.grant_json = revoked.model_dump_json()
        assert not authorize_grant(
            stale, actor_id="u1", workspace_id="w1", connection=view, grant=grant, operation_id="fixture.read"
        )[0]
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        execution.finish(result(True))
    with factory.begin() as db:
        db.get(Member, ("w1", "u1")).status = "REVOKED"
    source = engine.url.database
    assert source.startswith("mvo_r11_")
    restored_name = source + "_r12_restore"
    archive = "/tmp/" + source + "_r12.dump"
    container = os.environ["MERCURIVOPS_TEST_POSTGRES_CONTAINER"]
    username = engine.url.username

    def docker(*args):
        completed = subprocess.run(["docker", "exec", container, *args], capture_output=True, timeout=60)
        assert completed.returncode == 0, "Disposable PostgreSQL backup/restore command failed."

    docker("pg_dump", "-U", username, "-Fc", "-f", archive, source)
    restored, restored_factory = database(engine.url.set(database=restored_name))
    try:
        docker("createdb", "-U", username, restored_name)
        docker("pg_restore", "-U", username, "--exit-on-error", "-d", restored_name, archive)
        with restored_factory() as db:
            assert db.get(ResourceGrantRecord, grant.grant_id).status == "REVOKED"
            assert db.get(Member, ("w1", "u1")).status == "REVOKED"
            assert db.get(GraphThread, "thread").status == "INTERRUPTED"
            assert not authorize_grant(
                db, actor_id="u1", workspace_id="w1", connection=view, grant=grant, operation_id="fixture.read"
            )[0]
        with (
            pytest.raises(TenantCheckpointError),
            PostgresExecutionStore(restored, restored_factory).execution("thread", context(), resume=True),
        ):
            pytest.fail("Restoration revived revoked membership.")
    finally:
        restored.dispose()
        dsn = engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(restored_name)))
        docker("rm", "--", archive)
