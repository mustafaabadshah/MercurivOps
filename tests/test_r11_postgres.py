"""Actual PostgreSQL qualification using dedicated disposable databases."""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import StateGraph
from langgraph.types import Command, interrupt
from psycopg import sql
from sqlalchemy import select, text

from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.persistence import PostgresExecutionStore, RecoveryRequired, ThreadBusy
from foundation.agent_runtime.runtime import AgentTurnResult, MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.persistence import PersistenceUnavailable, require_checkpoint_schema, require_revision, validate_schema
from foundation.store import (
    AgentRun,
    Base,
    Conversation,
    Member,
    Organization,
    OrganizationMember,
    User,
    Workspace,
    database,
)
from services.migrate_database import upgrade

pytestmark = pytest.mark.postgres


@pytest.fixture
def pg():
    url = os.getenv("MERCURIVOPS_TEST_POSTGRES")
    if not url:
        pytest.skip("Requires authorized disposable PostgreSQL.")
    admin, _ = database(url)
    name = "mvo_r11_" + uuid4().hex[:16]
    dsn = admin.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    engine, factory = database(admin.url.set(database=name))
    try:
        yield engine, factory
    finally:
        engine.dispose()
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.dispose()


def initialize(engine):
    upgrade(engine)
    dsn = engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()


def seed(factory):
    with factory.begin() as db:
        db.add_all([User(id=u, identity=u, label=u, password=None) for u in ["u1", "u2"]])
        db.add_all([Organization(id=o, name=o) for o in ["o1", "o2"]])
        db.flush()
        db.add_all([Workspace(id="w1", organization_id="o1", name="w1"),
                    Workspace(id="w2", organization_id="o2", name="w2")])
        db.add_all([OrganizationMember(organization_id="o1", user_id="u1", role="owner"),
                    OrganizationMember(organization_id="o2", user_id="u2", role="owner")])
        db.flush()
        db.add_all([Member(workspace_id="w1", user_id="u1", role="owner"),
                    Member(workspace_id="w2", user_id="u2", role="owner")])
        db.flush()
        db.add(Conversation(id="c1", workspace_id="w1", user_id="u1", title="Controlled recovery", updated_at=1))
        db.flush()
        from foundation.store import ChatMessage, SelfServiceConnectionRecord
        db.add(ChatMessage(workspace_id="w1", user_id="u1", conversation_id="c1",
                           role="user", text="Review synthetic project", repository_id=None))
        db.add(SelfServiceConnectionRecord(
            id="connection", workspace_id="w1", owner_id="u1", provider_id="fixture",
            status="CONNECTED", credential_ref="synthetic-handle-only", connection_json="{}", updated_at=1,
        ))


def context(workspace="w1", user="u1", conversation="c1"):
    return ToolRuntimeContext(workspace_id=workspace, actor_role="owner", actor_id=user, conversation_id=conversation)


def result(interrupted=False):
    return AgentTurnResult(answer="Controlled evidence", thread_id="thread", runtime_engine="deepagents", interrupted=interrupted)


def review_graph(saver):
    def review(state):
        return {"approved": interrupt({"review": "Controlled human decision"})}
    graph = StateGraph(dict)
    graph.add_node("review", review)
    graph.set_entry_point("review")
    graph.set_finish_point("review")
    return graph.compile(checkpointer=saver)


def test_fresh_migrations_repeat_and_constraints(pg):
    engine, factory = pg
    initialize(engine)
    upgrade(engine)
    with engine.connect() as connection:
        require_revision(connection)
        require_checkpoint_schema(connection)
        validate_schema(connection, Base.metadata)
    seed(factory)
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError), factory.begin() as db:
        db.add(Member(workspace_id="w1", user_id="missing", role="owner"))


def test_populated_baseline_upgrade_and_drift(pg):
    from tests.test_r11_data_foundation import assert_legacy_history, seed_legacy_history
    engine, _factory = pg
    path = Path("migrations/versions/r11_001_baseline.py")
    spec = importlib.util.spec_from_file_location("baseline", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    with engine.begin() as connection:
        revision.baseline_metadata().create_all(connection)
        connection.execute(text("INSERT INTO users (id,identity,label) VALUES ('historical','historical','Retained')"))
        seed_legacy_history(connection)
    upgrade(engine)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT label FROM users WHERE id='historical'")) == "Retained"
        require_revision(connection)
        assert_legacy_history(connection)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN unknown_column TEXT"))
    with engine.connect() as connection, pytest.raises(PersistenceUnavailable):
        validate_schema(connection, Base.metadata)


def test_runtime_persists_and_completed_resume_denied(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    runtime = MercurivOpsAgentRuntime(execution_store=store)
    turn = runtime.run_turn(question="Explain the available evidence", thread_id="thread", ctx=context())
    assert turn.answer
    with factory() as db:
        record = db.scalar(select(AgentRun).where(AgentRun.thread_id == "thread"))
        assert record.status == "COMPLETED" and record.user_id == "u1"
        assert record.summary
    with pytest.raises(RecoveryRequired):
        runtime.resume_turn(thread_id="thread", ctx=context())
    with pytest.raises(TenantCheckpointError):
        runtime.run_turn(question="foreign", thread_id="thread", ctx=context("w2", "u2", None))


@pytest.mark.parametrize("field,value", [
    ("actor_id", "u2"), ("conversation_id", None), ("project_id", "different"),
    ("repository_id", "different"),
])
def test_thread_context_cannot_be_substituted(pg, field, value):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        execution.finish(result())
    altered = context()
    setattr(altered, field, value)
    with pytest.raises(TenantCheckpointError), store.execution("thread", altered):
        pytest.fail("Immutable scope was replaced.")


def test_connection_loss_blocks_stale_checkpoint_writes(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with pytest.raises(psycopg.OperationalError):
        with store.execution("thread", context()):
            saver = store.checkpointer
            saver.conn.close()
            saver.put({"configurable": {"thread_id": "thread"}}, empty_checkpoint(), {}, {})


def test_process_lock_and_crash_release(pg, tmp_path):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    ready = tmp_path / "ready"
    code = """
import os,time
from pathlib import Path
from foundation.store import database
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
engine,factory=database(os.environ['R11_CHILD_DB'])
store=PostgresExecutionStore(engine,factory)
with store.execution('thread',ToolRuntimeContext(workspace_id='w1',actor_role='owner',actor_id='u1',conversation_id='c1')):
 Path(os.environ['R11_CHILD_READY']).touch()
 while True:
  time.sleep(1)
"""
    env = {**os.environ, "R11_CHILD_DB": engine.url.render_as_string(hide_password=False),
           "R11_CHILD_READY": str(ready)}
    with (tmp_path / "child-stderr.txt").open("w") as child_stderr, subprocess.Popen(
        [sys.executable, "-B", "-c", code], env=env, stdout=subprocess.DEVNULL, stderr=child_stderr,
    ) as process:
        try:
            # Cold imports under memory pressure are independent of lock safety.
            # Keep the worker alive until termination instead of racing a sleep.
            deadline = time.monotonic() + 90
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            assert ready.exists(), f"Worker did not become ready within 90s (exit={process.poll()}); see child-stderr.txt"
            store = PostgresExecutionStore(engine, factory)
            with pytest.raises(ThreadBusy), store.execution("thread", context()):
                pytest.fail("A second process acquired active execution.")
        finally:
            process.terminate()
            process.wait(timeout=10)
    # The OS termination releases the DB session lock. No checkpoint exists,
    # so safe recovery must request review rather than run the graph again.
    with pytest.raises(RecoveryRequired), store.execution("thread", context(), resume=True):
        pytest.fail("A run without a recovery checkpoint resumed.")


def test_interrupted_checkpoint_resumes_in_another_process(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        state = review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        assert state["__interrupt__"]
        execution.finish(result(True))
    code = """
import os
from foundation.store import database
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.agent_runtime.runtime import AgentTurnResult
from langgraph.graph import StateGraph
from langgraph.types import Command,interrupt
engine,factory=database(os.environ['R11_CHILD_DB'])
store=PostgresExecutionStore(engine,factory)
def review(state): return {'approved':interrupt({'review':'Controlled human decision'})}
with store.execution('thread',ToolRuntimeContext(workspace_id='w1',actor_role='owner',actor_id='u1',conversation_id='c1'),resume=True) as execution:
 graph=StateGraph(dict)
 graph.add_node('review',review)
 graph.set_entry_point('review')
 graph.set_finish_point('review')
 state=graph.compile(checkpointer=store.checkpointer).invoke(Command(resume=True),{'configurable':{'thread_id':'thread'}})
 assert state['approved'] is True
 execution.finish(AgentTurnResult(answer='Reviewed',thread_id='thread',runtime_engine='deepagents'))
engine.dispose()
"""
    child = subprocess.run([sys.executable, "-B", "-c", code], env={
        **os.environ, "R11_CHILD_DB": engine.url.render_as_string(hide_password=False),
    }, capture_output=True, timeout=60)
    assert child.returncode == 0, child.stderr.decode()[-2000:]
    with factory() as db:
        assert sorted(db.scalars(select(AgentRun.status))) == ["COMPLETED", "INTERRUPTED"]


def test_postgres_backup_restore_preserves_checkpoint_and_evidence(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    from foundation.store import ConnectorOperation
    with factory.begin() as db:
        db.add(ConnectorOperation(
            id="receipt", workspace_id="w1", project_id="synthetic", connector_id="fixture",
            instance_id="fixture", capability_id="fixture.read", actor_id="u1",
            operation_digest="fixture-digest", idempotency_key="fixture-key", payload_json="{}",
            result_json='{"observed":"synthetic independent readback"}', status="VERIFIED",
            deadline=1, created_at=1, updated_at=1,
        ))
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        execution.finish(result(True))
    source = engine.url.database
    restored_name = source + "_restore"
    archive = "/tmp/" + source + ".dump"
    assert source.startswith("mvo_r11_")
    container = os.getenv("MERCURIVOPS_TEST_POSTGRES_CONTAINER")
    assert container, "Configure the disposable PostgreSQL container for matching backup tools."
    db_user = engine.url.username
    def docker(*args):
        completed = subprocess.run(["docker", "exec", container, *args],
                                   capture_output=True, timeout=60)
        assert completed.returncode == 0, completed.stderr.decode()[-2000:]
    docker("pg_dump", "-U", db_user, "-Fc", "-f", archive, source)
    docker("createdb", "-U", db_user, restored_name)
    restored, restored_factory = database(engine.url.set(database=restored_name))
    try:
        docker("pg_restore", "-U", db_user, "--exit-on-error", "-d", restored_name, archive)
        with restored.connect() as connection:
            require_revision(connection)
            require_checkpoint_schema(connection)
            assert connection.scalar(text("SELECT COUNT(*) FROM users")) == 2
            assert connection.scalar(text("SELECT COUNT(*) FROM conversations")) == 1
        with restored_factory() as db:
            assert "independent readback" in db.get(ConnectorOperation, "receipt").result_json
            from foundation.store import ChatMessage, SelfServiceConnectionRecord
            assert db.get(SelfServiceConnectionRecord, "connection").credential_ref == "synthetic-handle-only"
            assert db.scalar(select(ChatMessage.text)) == "Review synthetic project"
        recovered = PostgresExecutionStore(restored, restored_factory)
        with pytest.raises(TenantCheckpointError), recovered.execution("thread", context("w2", "u2", None), resume=True):
            pytest.fail("Foreign tenant resumed restored state.")
        with recovered.execution("thread", context(), resume=True) as execution:
            state = review_graph(recovered.checkpointer).invoke(
                Command(resume=True), {"configurable": {"thread_id": "thread"}},
            )
            assert state["approved"] is True
            execution.finish(result())
    finally:
        restored.dispose()
        dsn = engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(restored_name)))
        docker("rm", "--", archive)


def test_production_api_reply_recovery_is_owned_and_idempotent(pg, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from foundation import app as app_module
    from foundation.store import ChatMessage

    engine, factory = pg
    initialize(engine)
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setattr(app_module, "ORIGIN", "https://workspace.example.test")
    api = app_module.create_app(engine.url.render_as_string(hide_password=False))
    with TestClient(api, base_url="https://api.example.test", headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "r11-api@example.test", "password": "controlled-r11-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Controlled"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        base = "/workspaces/" + workspace
        alias = client.post(base + "/chat", json={
            "question": "Attempt an alternate thread", "new_conversation": True,
            "use_agent_runtime": True, "thread_id": "client-controlled-alias",
        })
        assert alias.status_code == 422
        with factory() as db:
            assert db.scalar(select(Conversation.id)) is None
        response = client.post(base + "/chat", json={
            "question": "Explain the available evidence", "new_conversation": True,
            "use_agent_runtime": True, "mode": "ask",
        })
        assert response.status_code == 200
        done = next(json.loads(block.split("data: ", 1)[1]) for block in response.text.split("\n\n")
                    if block.startswith("event: done"))
        conversation = done["conversation_id"]
        route = base + "/conversations/" + conversation
        runs = client.get(route + "/runs").json()
        assert len(runs) == 1 and runs[0]["status"] == "COMPLETED"
        run_id = runs[0]["id"]
        with factory.begin() as db:
            from sqlalchemy import delete
            db.execute(delete(ChatMessage).where(ChatMessage.run_id == run_id))
        recover = route + "/runs/" + run_id + "/recover"
        assert client.post(recover).json() == {"status": "COMPLETED", "reply_available": True}
        assert client.post(recover).json() == {"status": "COMPLETED", "reply_available": True}
        with factory() as db:
            assert len(list(db.scalars(select(ChatMessage).where(ChatMessage.run_id == run_id)))) == 1
        with TestClient(api, base_url="https://api.example.test", headers={"Origin": os.getenv("MERCURIVOPS_DESKTOP_ORIGIN", "http://tauri.localhost")}) as native:
            authenticated = native.post("/auth/native-session", json={
                "email": "r11-api@example.test", "password": "controlled-r11-password",
            })
            assert authenticated.status_code == 200
            bearer = {"Authorization": "Bearer " + authenticated.json()["token"]}
            assert native.get(route + "/runs", headers=bearer).status_code == 200
            assert native.delete("/auth/native-session", headers=bearer).status_code == 200
            assert native.get(route + "/runs", headers=bearer).status_code == 401
        with TestClient(api, base_url="https://api.example.test", headers={"Origin": app_module.ORIGIN}) as foreign:
            assert foreign.post("/auth/register", json={
                "email": "r11-foreign@example.test", "password": "controlled-r11-password",
            }).status_code == 201
            assert foreign.post(recover).status_code == 404
        with engine.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num='incompatible'"))
        assert client.get("/ready").status_code == 503


def test_production_startup_rejects_missing_or_incompatible_storage(pg, monkeypatch):
    from foundation import app as app_module
    engine, _factory = pg
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setattr(app_module, "ORIGIN", "https://workspace.example.test")
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    with pytest.raises(PersistenceUnavailable):
        app_module.create_app()
    with pytest.raises(PersistenceUnavailable):
        app_module.create_app("sqlite:///:memory:")
    with pytest.raises(PersistenceUnavailable):
        app_module.create_app(engine.url.render_as_string(hide_password=False))


def test_migration_rejects_unknown_schema_without_stamping(pg):
    engine, _factory = pg
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)"))
        connection.execute(text("INSERT INTO unrelated VALUES (7)"))
    with pytest.raises(PersistenceUnavailable):
        upgrade(engine)
    from sqlalchemy import inspect
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT id FROM unrelated")) == 7
        assert not inspect(connection).has_table("alembic_version")


def test_simultaneous_migration_processes(pg):
    engine, _factory = pg
    code = """
import os
from foundation.store import database
from services.migrate_database import upgrade
engine,_=database(os.environ['R11_CHILD_DB'])
upgrade(engine)
engine.dispose()
"""
    env = {**os.environ, "R11_CHILD_DB": engine.url.render_as_string(hide_password=False)}
    processes = [subprocess.Popen([sys.executable, "-B", "-c", code], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        for process in processes:
            _, error = process.communicate(timeout=60)
            assert process.returncode == 0, error.decode()[-2000:]
        with engine.connect() as connection:
            require_revision(connection)
            validate_schema(connection, Base.metadata)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def test_deep_agent_approval_interrupt_and_rejection_after_restart(pg):
    from langchain_core.messages import AIMessage

    from tests.test_m31_deep_agents import ScriptedToolChatModel
    engine, factory = pg
    initialize(engine)
    seed(factory)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    model = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{
            "id": "draft", "name": "draft_governed_plan",
            "args": {"objective": "Review a controlled change", "steps_summary": "Inspect only", "risk_level": "R1"},
        }]),
        AIMessage(content="", tool_calls=[{
            "id": "execute", "name": "execute_governed_plan_step",
            "args": {"plan_digest": "unapproved-fixture", "step_summary": "Controlled rejected step"},
        }]),
    ])
    first = runtime.run_turn(question="Review", thread_id="thread", ctx=context(), chat_model=model)
    assert first.interrupted and first.drafted_plans
    recreated = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    second = recreated.resume_turn(thread_id="thread", ctx=context(), decision="reject",
                                  chat_model=ScriptedToolChatModel(script=[AIMessage(content="Rejected safely.")]))
    assert not second.interrupted
    assert not any(call.get("allowed") for call in second.tool_calls)


def test_unowned_checkpoint_cannot_be_adopted_by_supplied_thread_id(pg):
    from foundation.store import GraphThread
    engine, factory = pg
    initialize(engine)
    seed(factory)
    dsn = engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.put({"configurable": {"thread_id": "thread", "checkpoint_ns": ""}}, empty_checkpoint(), {}, {})
    store = PostgresExecutionStore(engine, factory)
    with pytest.raises(RecoveryRequired), store.execution("thread", context()):
        pytest.fail("An unowned checkpoint granted access through a supplied thread ID.")
    with factory() as db:
        assert db.get(GraphThread, "thread") is None
        assert db.scalar(select(AgentRun.id)) is None


def test_narrowed_provider_identifier_is_rejected(pg):
    engine, _factory = pg
    initialize(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE repositories ALTER COLUMN github_id TYPE INTEGER"))
    with engine.connect() as connection, pytest.raises(PersistenceUnavailable):
        validate_schema(connection, Base.metadata)


def test_unexpected_not_null_constraint_is_rejected(pg):
    engine, _factory = pg
    initialize(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE agent_runs ALTER COLUMN user_id SET NOT NULL"))
    with engine.connect() as connection, pytest.raises(PersistenceUnavailable):
        validate_schema(connection, Base.metadata)


def test_narrowed_text_capacity_is_rejected(pg):
    engine, _factory = pg
    initialize(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ALTER COLUMN label TYPE VARCHAR(2)"))
    with engine.connect() as connection, pytest.raises(PersistenceUnavailable):
        validate_schema(connection, Base.metadata)


def test_two_resume_attempts_and_restart_after_claim(pg, tmp_path):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        execution.finish(result(True))
    ready = tmp_path / "resuming"
    code = """
import os,time
from pathlib import Path
from foundation.store import database
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
engine,factory=database(os.environ['R11_CHILD_DB'])
store=PostgresExecutionStore(engine,factory)
with store.execution('thread',ToolRuntimeContext(workspace_id='w1',actor_role='owner',actor_id='u1',conversation_id='c1'),resume=True):
 Path(os.environ['R11_CHILD_READY']).touch()
 time.sleep(45)
"""
    with subprocess.Popen([sys.executable, "-B", "-c", code], env={
        **os.environ, "R11_CHILD_DB": engine.url.render_as_string(hide_password=False),
        "R11_CHILD_READY": str(ready),
    }, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            deadline = time.monotonic() + 30
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            assert ready.exists()
            with pytest.raises(ThreadBusy), store.execution("thread", context(), resume=True):
                pytest.fail("A second resume entered active execution.")
        finally:
            process.terminate()
            process.wait(timeout=10)
    store.reconcile("thread", "w1", "u1", "c1")
    with store.execution("thread", context(), resume=True) as execution:
        state = review_graph(store.checkpointer).invoke(
            Command(resume=True), {"configurable": {"thread_id": "thread"}},
        )
        assert state["approved"] is True
        execution.finish(result())


def test_mid_migration_failure_rolls_back_and_retry_preserves_history(pg, monkeypatch):
    from alembic.operations import Operations
    from sqlalchemy import inspect

    from tests.test_r11_data_foundation import assert_legacy_history, seed_legacy_history
    engine, _factory = pg
    spec = importlib.util.spec_from_file_location("baseline_failure", Path("migrations/versions/r11_001_baseline.py"))
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    with engine.begin() as connection:
        revision.baseline_metadata().create_all(connection)
        seed_legacy_history(connection)
    create_index = Operations.create_index
    def fail_after_ddl(self, name, *args, **kwargs):
        create_index(self, name, *args, **kwargs)
        if name == "ix_agent_runs_thread_id":
            raise RuntimeError("Controlled failure after schema changes")
    with monkeypatch.context() as patch:
        patch.setattr(Operations, "create_index", fail_after_ddl)
        with pytest.raises(RuntimeError, match="Controlled failure"):
            upgrade(engine)
    with engine.connect() as connection:
        assert "user_id" not in {column["name"] for column in inspect(connection).get_columns("agent_runs")}
        assert not inspect(connection).has_table("alembic_version")
        assert_legacy_history(connection)
    upgrade(engine)
    with engine.connect() as connection:
        require_revision(connection)
        assert_legacy_history(connection)


def test_checkpoint_schema_drift_fails_readiness(pg):
    engine, _factory = pg
    initialize(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE checkpoints DROP COLUMN metadata"))
    with engine.connect() as connection, pytest.raises(PersistenceUnavailable):
        require_checkpoint_schema(connection)


def test_stale_attempt_cannot_overwrite_new_generation(pg):
    from foundation.store import GraphThread
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as old:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        old.finish(result(True))
    with store.execution("thread", context(), resume=True) as current:
        review_graph(store.checkpointer).invoke(
            Command(resume=True), {"configurable": {"thread_id": "thread"}},
        )
        current.finish(result())
    with pytest.raises(RecoveryRequired):
        old.finish(result())
    with factory() as db:
        thread = db.get(GraphThread, "thread")
        assert thread.status == "COMPLETED" and thread.active_run_id == current.run_id
        assert db.get(AgentRun, old.run_id).status == "INTERRUPTED"


def test_durable_followup_does_not_duplicate_transcript(pg):
    from langchain_core.messages import AIMessage, HumanMessage

    from tests.test_m31_deep_agents import ScriptedToolChatModel
    engine, factory = pg
    initialize(engine)
    seed(factory)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    runtime.run_turn(question="First question", thread_id="thread", ctx=context(),
                     chat_model=ScriptedToolChatModel(script=[AIMessage(content="First answer")]))
    runtime.run_turn(question="Second question", thread_id="thread", ctx=context(),
                     history=[{"role": "user", "content": "First question"},
                              {"role": "assistant", "content": "First answer"}],
                     chat_model=ScriptedToolChatModel(script=[AIMessage(content="Second answer")]))
    dsn = engine.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
    with PostgresSaver.from_conn_string(dsn) as saver:
        reader = MercurivOpsAgentRuntime(checkpointer=saver)
        graph = reader._compile_agent(context(), chat_model=ScriptedToolChatModel(script=[]))
        state = graph.get_state({"configurable": {"thread_id": "thread"}})
    questions = [message.content for message in state.values["messages"]
                 if isinstance(message, HumanMessage)]
    assert questions == ["First question", "Second question"]


@pytest.mark.parametrize("resume", [False, True])
def test_unrecognized_run_state_requires_review(pg, resume):
    from foundation.store import GraphThread
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("thread", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        execution.finish(result(True))
    with factory.begin() as db:
        db.get(GraphThread, "thread").status = "UNRECOGNIZED"
    with pytest.raises(RecoveryRequired), store.execution("thread", context(), resume=resume):
        pytest.fail("An unrecognized state acquired execution authority.")
