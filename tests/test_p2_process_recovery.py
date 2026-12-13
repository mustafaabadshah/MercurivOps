import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from langgraph.types import Command
from sqlalchemy import select

from foundation.agent_runtime.allowance import AllowanceExceeded, DirectExecution
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.store import AgentRun, ModelReservation, RunAllowance
from tests.test_r11_postgres import context, initialize, result, review_graph, seed
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres


def test_process_death_preserves_usage_and_checkpoint_resume_allowance(pg, tmp_path):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    ready = tmp_path / "child-ready.json"
    program = r'''
import json,os,sys,time
from pathlib import Path
from foundation.store import database
from foundation.agent_runtime.persistence import PostgresExecutionStore
from tests.test_r11_postgres import context,review_graph
engine,factory=database(os.environ['P2_DATABASE_URL'])
store=PostgresExecutionStore(engine,factory)
ctx=context()
with store.execution('crashed',ctx) as execution:
 first=ctx.allowance.reserve(100,{'effective_provider':'fixture','effective_model':'fixture-model'})
 ctx.allowance.settle(first,{'input_tokens':7,'output_tokens':3})
 second=ctx.allowance.reserve(100,{'effective_provider':'fixture','effective_model':'fixture-model'})
 review_graph(store.checkpointer).invoke({},{'configurable':{'thread_id':'crashed'}})
 Path(sys.argv[1]).write_text(json.dumps({'root':ctx.allowance.root_id,'attempt':execution.run_id,'unknown':second}))
 while True: time.sleep(1)
'''
    environment = {**os.environ, "P2_DATABASE_URL": engine.url.render_as_string(hide_password=False), "PYTHONPATH": str(Path.cwd())}
    child = subprocess.Popen([sys.executable, "-B", "-c", program, str(ready)], env=environment,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 40
        while not ready.exists():
            assert child.poll() is None and time.monotonic() < deadline, "Budget child did not establish its checkpoint"
            time.sleep(.05)
        saved = json.loads(ready.read_text())
        child.kill()
        child.wait(timeout=10)
        store = PostgresExecutionStore(engine, factory)
        store.reconcile("crashed", "w1", "u1", "c1")
        with factory() as db:
            assert db.get(AgentRun, saved["attempt"]).status == "UNKNOWN"
            assert db.get(ModelReservation, saved["unknown"]).state == "UNCERTAIN"
        ctx = context()
        with store.execution("crashed", ctx, resume=True) as execution:
            assert ctx.allowance.root_id == saved["root"]
            with factory() as db:
                row = db.get(RunAllowance, saved["root"])
                assert (row.consumed_units, row.reserved_units, row.model_calls) == (10, 4196, 2)
            state = review_graph(store.checkpointer).invoke(Command(resume=True), {"configurable": {"thread_id": "crashed"}})
            assert state["approved"] is True
            execution.finish(result())
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        child.communicate(timeout=10)


def test_direct_owned_session_loss_reconciles_unknown_without_refund(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    control = RunControl()
    direct = DirectExecution(factory, control, workspace_id="w1", user_id="u1", conversation_id="c1", role="owner",
                             durable=True, postgres_dsn=store.dsn)
    try:
        reservation = direct.allowance.reserve(100, {"effective_provider": "fixture", "effective_model": "fixture-model"})
        store.reconcile_direct(control.run_id, "w1", "u1", "c1")
        with factory() as db:
            assert db.get(AgentRun, control.run_id).status == "ACTIVE"
        direct.close()
        store.reconcile_direct(control.run_id, "w1", "u1", "c1")
        with factory() as db:
            assert db.get(AgentRun, control.run_id).status == "UNKNOWN"
            assert db.get(ModelReservation, reservation).state == "UNCERTAIN"
            assert db.get(RunAllowance, control.run_id).reserved_units == 4196
            assert len(list(db.scalars(select(AgentRun)))) == 1
        with pytest.raises(AllowanceExceeded):
            direct.allowance.settle(reservation, {"input_tokens": 0, "output_tokens": 0})
    finally:
        direct.close()
