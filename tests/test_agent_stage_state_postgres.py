"""PostgreSQL verification for tenant-owned durable agent stage state.

Exercises ScopedPostgresSaver stage-state persistence, atomic ownership checks,
cross-process restart recovery, completed-stage handoff reuse and stale-state
cleanup using disposable PostgreSQL databases and deterministic scripted models.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from psycopg import sql
from psycopg.rows import dict_row
from pydantic import Field
from sqlalchemy import select

from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.persistence import PostgresExecutionStore, ScopedPostgresSaver
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.store import AgentRun, GraphThread, database
from services.migrate_database import upgrade
from tests.test_r11_postgres import context, result, review_graph, seed

pytestmark = pytest.mark.postgres

HANDOFF = "REPOSITORY HANDOFF: containerized streamlit app with Dockerfile and requirements.txt; coverage complete."
SUBAGENT_CALLS: list[str] = []


@pytest.fixture
def pg():
    url = os.getenv("MERCURIVOPS_TEST_POSTGRES")
    if not url:
        pytest.skip("Requires authorized disposable PostgreSQL.")
    admin, _ = database(url)
    name = "mvo_r26_" + uuid4().hex[:16]
    dsn = admin.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1,
    )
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


def _initialize(engine):
    upgrade(engine)
    from langgraph.checkpoint.postgres import PostgresSaver

    dsn = engine.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1,
    )
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()


class _StageRecoveryModel(BaseChatModel):
    """Deterministic supervisor/subagent model driving stage recovery scenarios."""

    mode: str = "initial"
    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-stage-recovery"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _StageRecoveryModel:
        names = []
        for tool in tools:
            name = getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None)
            if name:
                names.append(str(name))
        return type(self)(mode=self.mode, bound_tool_names=names)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.mode == "exploding":
            raise AssertionError("Model must not be invoked when resume is unauthorized.")
        if "task" not in self.bound_tool_names:
            SUBAGENT_CALLS.append(self.mode)
            if not any(isinstance(message, ToolMessage) for message in messages):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                    "id": f"{self.mode}-sub-stack", "name": "inspect_repository_stack", "args": {},
                }]))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=HANDOFF))])
        tool_ids: set[str] = set()
        for message in messages:
            if isinstance(message, AIMessage):
                for tool_call in getattr(message, "tool_calls", []) or []:
                    tool_ids.add(str(tool_call.get("id")))
        if self.mode == "initial":
            if "initial-task-repo" not in tool_ids:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                    "id": "initial-task-repo", "name": "task",
                    "args": {"description": "Inspect repository", "subagent_type": "repository_intelligence"},
                }]))])
            if "initial-draft" not in tool_ids:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                    "id": "initial-draft", "name": "draft_governed_plan",
                    "args": {
                        "objective": "Review a controlled change",
                        "steps_summary": "1. Inspect only\n2. Verify manually",
                        "risk_level": "R1",
                    },
                }]))])
            if "initial-execute" not in tool_ids:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                    "id": "initial-execute", "name": "execute_governed_plan_step",
                    "args": {"plan_digest": "unapproved-fixture", "step_summary": "Controlled rejected step"},
                }]))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Plan drafted."))])

        if "resume-task-repo" not in tool_ids:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                "id": "resume-task-repo", "name": "task",
                "args": {
                    "description": "Reuse completed repository findings",
                    "subagent_type": "repository_intelligence",
                },
            }]))])
        if "resume-stack" not in tool_ids:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
                "id": "resume-stack", "name": "inspect_repository_stack", "args": {},
            }]))])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content="Resumed from checkpointed evidence; no deployment, write, branch, commit, or pull request was executed.",
        ))])


def _stage_row(engine, thread_id="thread"):
    dsn = engine.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1,
    )
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as connection:
        return connection.execute(
            "SELECT workspace_id, payload_json FROM agent_stage_state WHERE thread_id=%s",
            (thread_id,),
        ).fetchone()


def test_stage_state_round_trip_ownership_and_atomic_conflict(pg):
    engine, factory = pg
    _initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    state1 = {
        "version": 1, "interrupted": False, "completed_stages": ["repository_intelligence"],
        "completed_handoffs": {"repository_intelligence": {"handoff": "first", "evidence_refs": []}},
    }
    state2 = {
        "version": 1, "interrupted": True, "interrupted_stage": "solution_architect",
        "completed_stages": ["repository_intelligence"], "incomplete_stages": ["solution_architect"],
        "completed_handoffs": {"repository_intelligence": {"handoff": "second", "evidence_refs": []}},
        "stages": [{"name": "repository_intelligence", "status": "completed", "has_handoff": True}],
    }

    with store.execution("thread", context()) as execution:
        saver = store.checkpointer
        assert saver.load_stage_state("thread", "w1") is None
        saver.save_stage_state("thread", "w1", state1)
        assert saver.load_stage_state("thread", "w1") == state1
        saver.save_stage_state("thread", "w1", state2)
        assert saver.load_stage_state("thread", "w1") == state2
        with pytest.raises(TenantCheckpointError):
            saver.save_stage_state("thread", "w2", state1)
        with pytest.raises(TenantCheckpointError):
            saver.load_stage_state("thread", "w2")
        with pytest.raises(TenantCheckpointError):
            saver.save_stage_state("absent", "w1", state1)
        execution.finish(result())

    # A fresh connection and saver see the persisted state (process restart).
    with psycopg.connect(store.dsn, autocommit=True, row_factory=dict_row) as connection:
        fresh = ScopedPostgresSaver(connection, "thread", "w1")
        assert fresh.load_stage_state("thread", "w1") == state2
        row = connection.execute(
            "SELECT workspace_id FROM agent_stage_state WHERE thread_id=%s", ("thread",),
        ).fetchone()
        assert row["workspace_id"] == "w1"

        # Missing thread ownership never creates a stage row.
        absent = ScopedPostgresSaver(connection, "absent", "w1")
        with pytest.raises(TenantCheckpointError):
            absent.load_stage_state("absent", "w1")
        with pytest.raises(TenantCheckpointError):
            absent.save_stage_state("absent", "w1", state1)
        assert connection.execute(
            "SELECT COUNT(*) AS count FROM agent_stage_state WHERE thread_id=%s", ("absent",),
        ).fetchone()["count"] == 0

        # A saver bound to another tenant cannot read or overwrite the state.
        wrong = ScopedPostgresSaver(connection, "thread", "w2")
        with pytest.raises(TenantCheckpointError):
            wrong.load_stage_state("thread", "w2")
        with pytest.raises(TenantCheckpointError):
            wrong.save_stage_state("thread", "w2", {"tampered": True})
        assert fresh.load_stage_state("thread", "w1") == state2

        # An empty payload clears the logical state (matches SQLite semantics).
        fresh.save_stage_state("thread", "w1", {})
        assert fresh.load_stage_state("thread", "w1") is None
        fresh.save_stage_state("thread", "w1", state2)

        # Corrupted row ownership is rejected atomically and leaves the payload intact.
        connection.execute(
            "UPDATE agent_stage_state SET workspace_id=%s WHERE thread_id=%s", ("w2", "thread"),
        )
        before = connection.execute(
            "SELECT payload_json FROM agent_stage_state WHERE thread_id=%s", ("thread",),
        ).fetchone()["payload_json"]
        with pytest.raises(TenantCheckpointError):
            fresh.load_stage_state("thread", "w1")
        with pytest.raises(TenantCheckpointError):
            fresh.save_stage_state("thread", "w1", {"tampered": True})
        after = connection.execute(
            "SELECT workspace_id, payload_json FROM agent_stage_state WHERE thread_id=%s", ("thread",),
        ).fetchone()
        assert after["workspace_id"] == "w2"
        assert after["payload_json"] == before


def test_stage_state_survives_process_restart_and_interrupted_graph_resume(pg):
    engine, factory = pg
    _initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    persisted = {
        "version": 1, "repository": "", "commit_sha": "", "interrupted": True,
        "interrupted_stage": None, "interrupted_reason": "awaiting approval",
        "verification_status": "PARTIAL_COMPLETION",
        "completed_stages": ["repository_intelligence"], "incomplete_stages": [],
        "completed_handoffs": {
            "repository_intelligence": {"handoff": HANDOFF, "evidence_refs": [{"type": "repository_inventory"}]},
        },
        "stages": [{"name": "repository_intelligence", "status": "completed", "has_handoff": True}],
        "repository_inventory": {}, "repository_stack": None, "query_cache": {},
        "evidence_receipts": [], "delegation_records": [],
    }
    with store.execution("thread", context()) as execution:
        state = review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "thread"}})
        assert state["__interrupt__"]
        store.checkpointer.save_stage_state("thread", "w1", persisted)
        execution.finish(result(True))

    code = """
import json, os
from langgraph.graph import StateGraph
from langgraph.types import Command, interrupt
from foundation.store import database
from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.persistence import PostgresExecutionStore, ScopedPostgresSaver
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.agent_runtime.runtime import AgentTurnResult
engine, factory = database(os.environ['R11_CHILD_DB'])
store = PostgresExecutionStore(engine, factory)
ctx = ToolRuntimeContext(workspace_id='w1', actor_role='owner', actor_id='u1', conversation_id='c1')
with store.execution('thread', ctx, resume=True) as execution:
    saver = store.checkpointer
    loaded = saver.load_stage_state('thread', 'w1')
    assert loaded and loaded['completed_stages'] == ['repository_intelligence']
    assert 'REPOSITORY HANDOFF' in loaded['completed_handoffs']['repository_intelligence']['handoff']
    wrong = ScopedPostgresSaver(saver.conn, 'thread', 'w2')
    try:
        wrong.load_stage_state('thread', 'w2')
        raise AssertionError('Foreign tenant loaded stage state.')
    except TenantCheckpointError:
        pass
    try:
        wrong.save_stage_state('thread', 'w2', {'tampered': True})
        raise AssertionError('Foreign tenant overwrote stage state.')
    except TenantCheckpointError:
        pass
    loaded['resumed_marker'] = 'child-process'
    saver.save_stage_state('thread', 'w1', loaded)
    def review(state):
        return {'approved': interrupt({'review': 'Controlled human decision'})}
    graph = StateGraph(dict)
    graph.add_node('review', review)
    graph.set_entry_point('review')
    graph.set_finish_point('review')
    state = graph.compile(checkpointer=saver).invoke(
        Command(resume=True), {'configurable': {'thread_id': 'thread'}},
    )
    assert state['approved'] is True
    execution.finish(AgentTurnResult(answer='Reviewed', thread_id='thread', runtime_engine='deepagents'))
engine.dispose()
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", code],
        env={**os.environ, "R11_CHILD_DB": engine.url.render_as_string(hide_password=False)},
        capture_output=True, timeout=90,
    )
    assert child.returncode == 0, child.stderr.decode()[-2000:]

    row = _stage_row(engine)
    assert row is not None and row["workspace_id"] == "w1"
    loaded = json.loads(row["payload_json"])
    assert loaded["resumed_marker"] == "child-process"
    assert loaded["completed_handoffs"]["repository_intelligence"]["handoff"] == HANDOFF
    assert "tampered" not in loaded
    with factory() as db:
        assert sorted(db.scalars(select(AgentRun.status))) == ["COMPLETED", "INTERRUPTED"]
        assert db.get(GraphThread, "thread").status == "COMPLETED"


def test_runtime_interrupt_restart_reuse_failed_resume_and_stale_state_cleanup(pg):
    engine, factory = pg
    SUBAGENT_CALLS.clear()
    _initialize(engine)
    seed(factory)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    first = runtime.run_turn(
        question="Inspect the repository and prepare a controlled plan review.",
        thread_id="thread",
        ctx=context(),
        chat_model=_StageRecoveryModel(mode="initial"),
    )
    assert first.interrupted is True
    assert first.drafted_plans
    assert first.verification_status == "PARTIAL_COMPLETION"
    assert SUBAGENT_CALLS == ["initial", "initial"]
    assert first.usage_summary["completed_stages"] == ["repository_intelligence"]
    assert first.usage_summary["incomplete_stages"] == []

    raw_row = _stage_row(engine)
    assert raw_row is not None and raw_row["workspace_id"] == "w1"
    persisted = json.loads(raw_row["payload_json"])
    assert persisted["interrupted"] is True
    assert persisted["completed_stages"] == ["repository_intelligence"]
    assert persisted["completed_handoffs"]["repository_intelligence"]["handoff"] == HANDOFF
    assert any(stage["name"] == "repository_intelligence" and stage["status"] == "completed"
               for stage in persisted["stages"])
    assert persisted["evidence_receipts"]
    assert SUBAGENT_CALLS == ["initial", "initial"]

    with factory() as db:
        assert db.get(GraphThread, "thread").status == "INTERRUPTED"

    # Failed resumes: foreign tenant and lost authority are rejected before any model or state change.
    recreated = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    with pytest.raises(TenantCheckpointError):
        recreated.resume_turn(
            thread_id="thread", ctx=context("w2", "u2", None), decision="reject",
            chat_model=_StageRecoveryModel(mode="exploding"),
        )
    blocked_ctx = context()
    blocked_ctx.authority_fn = lambda: False
    with pytest.raises(TenantCheckpointError):
        recreated.resume_turn(
            thread_id="thread", ctx=blocked_ctx, decision="reject",
            chat_model=_StageRecoveryModel(mode="exploding"),
        )
    unchanged = _stage_row(engine)
    assert unchanged == raw_row
    assert SUBAGENT_CALLS == ["initial", "initial"]
    with factory() as db:
        assert db.get(GraphThread, "thread").status == "INTERRUPTED"
        assert sorted(db.scalars(select(AgentRun.status))) == ["INTERRUPTED"]

    # Valid resume after restart: cached handoff is reused, no subagent call repeats,
    # and a fully verified completion clears stale stage state.
    resumed_runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    resumed = resumed_runtime.resume_turn(
        thread_id="thread", ctx=context(), decision="reject",
        chat_model=_StageRecoveryModel(mode="resume"),
    )
    assert resumed.interrupted is False
    assert resumed.verification_status == "VERIFIED_SUCCESS"
    assert resumed.usage_summary["reused_delegations"] == 1
    assert "repository_intelligence" in resumed.delegations
    assert SUBAGENT_CALLS == ["initial", "initial"], "completed specialist work must not be repeated on resume"
    assert not resumed.delegation_records, "cached reuse must not record a new delegation execution"

    with factory() as db:
        assert db.get(GraphThread, "thread").status == "COMPLETED"
        assert sorted(db.scalars(select(AgentRun.status))) == ["COMPLETED", "INTERRUPTED"]

    cleared_row = _stage_row(engine)
    assert cleared_row is not None and cleared_row["workspace_id"] == "w1"
    cleared = json.loads(cleared_row["payload_json"])
    assert cleared["completed_handoffs"] == {}
    assert cleared["completed_stages"] == []
    assert cleared["stages"] == []
    assert cleared["interrupted"] is False
    assert cleared["verification_status"] == "VERIFIED_SUCCESS"

    # The cleared state is readable by a fresh connection and no longer owns a handoff.
    dsn = PostgresExecutionStore(engine, factory).dsn
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as connection:
        fresh = ScopedPostgresSaver(connection, "thread", "w1")
        fresh_state = fresh.load_stage_state("thread", "w1")
        assert fresh_state is not None and fresh_state["completed_handoffs"] == {}
        assert connection.execute(
            "SELECT workspace_id FROM agent_stage_state WHERE thread_id=%s", ("thread",),
        ).fetchone()["workspace_id"] == "w1"


def test_budget_paused_thread_accepts_the_resume_message(pg, monkeypatch):
    """A budget pause has no graph interrupt, so the next chat turn must be admitted."""
    from foundation.agent_runtime import runtime as runtime_module
    from foundation.agent_runtime.persistence import PostgresExecutionStore, RecoveryRequired
    from foundation.store import GraphThread
    from tests.test_agent_stage_budget_and_resumability import _ScriptedChatModel
    from tests.test_r11_postgres import context, initialize, seed

    engine, factory = pg
    initialize(engine)
    seed(factory)
    original = runtime_module.TurnBudget
    monkeypatch.setattr(runtime_module, "TurnBudget", lambda *a, **k: original(*a, **{**k, "model_calls": 0}))
    runtime = runtime_module.MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))

    def turn(question):
        return runtime.run_turn(question=question, thread_id="thread", ctx=context(), chat_model=_ScriptedChatModel(responses=[]))

    assert turn("Plan a deployment").interrupted is True
    with factory() as db:
        assert db.get(GraphThread, "thread").status == "INTERRUPTED"
    with pytest.raises(RecoveryRequired), runtime.execution_store.execution("thread", context(), resume=True):
        pass
    monkeypatch.setattr(runtime_module, "TurnBudget", original)
    resumed = turn("Resume from the interrupted stage")
    assert resumed.interrupted is False
    with factory() as db:
        assert db.get(GraphThread, "thread").status == "COMPLETED"
