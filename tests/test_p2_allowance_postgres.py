import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langgraph.types import Command
from sqlalchemy import select

from foundation.agent_runtime.allowance import AllowanceExceeded
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.store import AgentRun, ModelReservation, RunAllowance
from tests.test_p2_discovery import RequestOracleModel
from tests.test_r11_postgres import context, initialize, result, review_graph, seed
from tests.test_r11_postgres import pg as pg
from tests.test_r12_postgres import issue, production_app

pytestmark = pytest.mark.postgres
IDENTITY = {"requested_provider": "fixture", "requested_model": "fixture-model",
            "effective_provider": "fixture", "effective_model": "fixture-model"}


def test_resume_retains_consumption_unknown_reservations_and_exhaustion(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    first = context()
    with store.execution("allowance", first) as execution:
        old = first.allowance
        with factory.begin() as db:
            row = db.get(RunAllowance, old.root_id)
            limits = json.loads(row.limits_json)
            limits["model_calls"] = 2
            row.limits_json = json.dumps(limits)
        reservation = old.reserve(10, IDENTITY)
        assert old.settle(reservation, {"input_tokens": 3, "output_tokens": 2}) == "SETTLED"
        assert old.settle(reservation, {"input_tokens": 999, "output_tokens": 999}) == "SETTLED"
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "allowance"}})
        execution.finish(result(interrupted=True))
    second = context()
    with store.execution("allowance", second, resume=True) as execution:
        assert second.allowance.root_id == old.root_id
        uncertain = second.allowance.reserve(20, IDENTITY)
        assert second.allowance.settle(uncertain) == "UNCERTAIN"
        with pytest.raises(AllowanceExceeded):
            second.allowance.reserve(1, IDENTITY)
        with pytest.raises(AllowanceExceeded):
            old.reserve(1, IDENTITY)
        review_graph(store.checkpointer).invoke(Command(resume=True), {"configurable": {"thread_id": "allowance"}})
        execution.finish(result())
    with factory() as db:
        row = db.get(RunAllowance, old.root_id)
        assert (row.model_calls, row.consumed_units, row.reserved_units) == (2, 5, 4116)
        assert len(list(db.scalars(select(ModelReservation)))) == 2
        assert db.get(ModelReservation, reservation).actual_input == 3


def test_real_graph_reserves_and_missing_usage_is_not_zero(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    value = runtime.run_turn(question="Explain", thread_id="model", ctx=context(), chat_model=RequestOracleModel())
    with factory() as db:
        run = db.get(AgentRun, value.run_id)
        row = db.get(RunAllowance, run.allowance_root_id)
        reservations = list(db.scalars(select(ModelReservation)))
        assert row.model_calls == 1 and row.reserved_units > 4096 and row.consumed_units == 0
        assert [r.state for r in reservations] == ["UNCERTAIN"]


def test_configured_estimates_and_actual_billing_remain_distinct(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    ctx = context()
    with store.execution("money", ctx) as execution:
        with factory.begin() as db:
            row = db.get(RunAllowance, ctx.allowance.root_id)
            limits = json.loads(row.limits_json)
            limits.update(money_limit_micros=2, pricing=None)
            row.limits_json = json.dumps(limits)
        with pytest.raises(AllowanceExceeded):
            ctx.allowance.reserve(10, IDENTITY)
        with factory.begin() as db:
            row = db.get(RunAllowance, ctx.allowance.root_id)
            limits["pricing"] = {"version": "SYNTHETIC_TEST_PRICE", "provider": "fixture", "model": "fixture-model",
                                 "input_micros_per_million": 1000, "output_micros_per_million": 1000}
            row.limits_json = json.dumps(limits)
        with pytest.raises(AllowanceExceeded):
            ctx.allowance.reserve(10, IDENTITY)
        with factory.begin() as db:
            db.get(RunAllowance, ctx.allowance.root_id).limits_json = json.dumps({**limits, "money_limit_micros": 20})
        request = ctx.allowance.reserve(10, IDENTITY)
        ctx.allowance.settle(request, {"input_tokens": 2, "output_tokens": 2})
        execution.finish(result())
    with factory() as db:
        row = db.get(RunAllowance, ctx.allowance.root_id)
        assert row.reserved_cost_micros == 0 and row.estimated_cost_micros == 1


def test_overrun_is_recorded_and_denies_further_requests(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store, ctx = PostgresExecutionStore(engine, factory), context()
    with store.execution("overrun", ctx) as execution:
        reservation = ctx.allowance.reserve(1, IDENTITY)
        assert ctx.allowance.settle(reservation, {"input_tokens": 100000, "output_tokens": 1}) == "OVERRUN"
        with pytest.raises(AllowanceExceeded):
            ctx.allowance.reserve(1, IDENTITY)
        execution.finish(result())


def test_allowance_api_is_owned_and_unknown_cost_is_not_zero_billing(pg, monkeypatch):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    value = runtime.run_turn(question="Explain", thread_id="owned", ctx=context(), chat_model=RequestOracleModel())
    app = production_app(monkeypatch, engine)
    path = "/api/v1/workspaces/w1/conversations/c1/runs/" + value.run_id + "/allowance"
    with TestClient(app, headers={"Authorization": "Bearer " + issue(factory, "u1")}) as client:
        response = client.get(path)
        assert response.status_code == 200
        body = response.json()
        assert body["model_calls"] == 1 and body["reserved_capacity_units"] > 0
        assert body["estimated_cost_micros"] is None and body["actual_billing"] == "NOT_AVAILABLE"
        assert not body["managed_paid_access"]
        assert client.put(path, json={"capacity_units": 9999999}).status_code == 405
    with TestClient(app, headers={"Authorization": "Bearer " + issue(factory, "u2")}) as client:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("operation", ["reserve", "settle"])
def test_independent_processes_cannot_double_spend_or_settle(pg, tmp_path, operation):
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    engine, factory = pg
    initialize(engine)
    seed(factory)
    store, ctx = PostgresExecutionStore(engine, factory), context()
    children = []
    with store.execution("parallel", ctx) as execution:
        with factory.begin() as db:
            row = db.get(RunAllowance, ctx.allowance.root_id)
            limits = json.loads(row.limits_json)
            limits.update(model_calls=1, capacity_units=5000)
            row.limits_json = json.dumps(limits)
        reservation = ctx.allowance.reserve(100, IDENTITY) if operation == "settle" else ""
        program = r'''
import json, os, sys, time
from pathlib import Path
from foundation.store import database
from foundation.agent_runtime.allowance import DurableAllowance, AllowanceExceeded
engine,factory=database(os.environ['P2_DATABASE_URL'])
root,attempt,generation,folder,index,operation,reservation=sys.argv[1:]
allowance=DurableAllowance(factory,root,attempt,thread_id='parallel',generation=int(generation),expected_role='owner')
Path(folder,index+'.ready').touch()
deadline=time.monotonic()+40
while not Path(folder,'go').exists():
 if time.monotonic()>deadline: raise TimeoutError('Parent barrier missing')
 time.sleep(.02)
try:
 if operation=='reserve':
  allowance.reserve(100,{'effective_provider':'fixture','effective_model':'fixture-model'})
  print('ADMITTED',flush=True)
 else:
  print(allowance.settle(reservation,{'input_tokens':7,'output_tokens':5}),flush=True)
except AllowanceExceeded:
 if operation!='reserve': raise
 print('DENIED',flush=True)
finally: engine.dispose()
'''
        environment = {**os.environ, "P2_DATABASE_URL": engine.url.render_as_string(hide_password=False), "PYTHONPATH": str(Path.cwd())}
        try:
            for index in range(2):
                children.append(subprocess.Popen([sys.executable, "-B", "-c", program, ctx.allowance.root_id,
                    execution.run_id, str(execution.generation), str(tmp_path), str(index), operation, reservation],
                    env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            deadline = time.monotonic() + 40
            while not all((tmp_path / (str(index) + ".ready")).exists() for index in range(2)):
                assert time.monotonic() < deadline, "Independent budget processes failed to reach their barrier"
                time.sleep(.05)
            (tmp_path / "go").touch()
            statuses = []
            for child in children:
                stdout, stderr = child.communicate(timeout=40)
                assert child.returncode == 0, stderr[-1500:]
                statuses.append(stdout.strip())
            assert sorted(statuses) == (["ADMITTED", "DENIED"] if operation == "reserve" else ["SETTLED", "SETTLED"])
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
        execution.finish(result())
    with factory() as db:
        row = db.get(RunAllowance, ctx.allowance.root_id)
        assert row.model_calls == 1
        assert (row.consumed_units, row.reserved_units) == ((0, 4196) if operation == "reserve" else (12, 0))


def test_stale_generation_cannot_refund_unknown_consumption(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    store, first = PostgresExecutionStore(engine, factory), context()
    with store.execution("stale", first) as execution:
        old = first.allowance
        reservation = old.reserve(100, IDENTITY)
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "stale"}})
        execution.finish(result(interrupted=True))
    with store.execution("stale", context(), resume=True) as execution:
        with pytest.raises(AllowanceExceeded):
            old.settle(reservation, {"input_tokens": 0, "output_tokens": 0})
        with factory() as db:
            assert db.get(ModelReservation, reservation).state == "UNCERTAIN"
            assert db.get(RunAllowance, old.root_id).reserved_units == 4196
        execution.finish(result())


def test_direct_api_and_explicit_fallback_share_one_durable_allowance(pg, monkeypatch):
    from foundation import models
    from foundation.agent_runtime import runtime as agent_runtime
    from tests.m41_chat_fixture import ScriptedReplyChatModel

    engine, factory = pg
    initialize(engine)
    seed(factory)
    calls = []

    def builder(*, provider="local", model=None, api_key=None, **_settings):
        calls.append(model)
        if model == "fixture-primary":
            return ScriptedReplyChatModel(
                model_name="fixture-primary",
                fail=True, fail_kind="provider_error",
                fail_message="Controlled primary failure before output",
            )
        assert model == "fixture-fallback"
        return ScriptedReplyChatModel(model_name="fixture-fallback", answer="Controlled fallback answer.")

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", builder)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    app = production_app(monkeypatch, engine)
    with TestClient(app, headers={"Authorization": "Bearer " + issue(factory, "u1")}) as client:
        base = "/api/v1/workspaces/w1"
        assert client.put(base + "/model", json={"provider": "openai", "model": "fixture-primary",
            "key": "fixture-primary-key"}).status_code == 200
        assert client.put(base + "/model", json={"provider": "openai", "model": "fixture-fallback",
            "key": "fixture-fallback-key"}).status_code == 200
        assert client.put(base + "/routes", json={"routes": [{"task_type": "chat", "provider": "openai",
            "model": "fixture-primary", "fallback_provider": "openai", "fallback_model": "fixture-fallback"}]}).status_code == 200
        reply = client.post(base + "/chat", json={"question": "Hello", "new_conversation": True, "mode": "ask", "task_type": "chat"})
        assert reply.status_code == 200 and "Controlled fallback answer." in reply.text
        assert '"fallback_used": true' in reply.text
        assert calls == ["fixture-primary", "fixture-fallback"]
        conversation = client.get(base + "/conversations").json()[0]["id"]
        runs = client.get(base + "/conversations/" + conversation + "/runs").json()
        assert len(runs) == 1 and runs[0]["status"] == "COMPLETED"
        ledger = client.get(base + "/conversations/" + conversation + "/runs/" + runs[0]["id"] + "/allowance").json()
        assert ledger["model_calls"] == 2 and ledger["reserved_capacity_units"] > 0
        assert client.post(base + "/conversations/" + conversation + "/runs/" + runs[0]["id"] + "/recover").json()["reply_available"]
    with factory() as db:
        assert len(list(db.scalars(select(RunAllowance)))) == 1
        rows = list(db.scalars(select(ModelReservation).order_by(ModelReservation.created_at, ModelReservation.id)))
        assert len(rows) == 2 and all(row.state == "UNCERTAIN" for row in rows)
        identities = [json.loads(row.identity_json) for row in rows]
        assert {identity["effective_model"] for identity in identities} == {"fixture-primary", "fixture-fallback"}
        assert all(identity["requested_model"] == "fixture-primary" for identity in identities)
