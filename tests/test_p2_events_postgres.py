import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.persistence import PostgresExecutionStore, RecoveryRequired
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.store import AgentRun, GraphRunEvent
from tests.test_p2_discovery import RequestOracleModel
from tests.test_r11_postgres import context, initialize, seed
from tests.test_r11_postgres import pg as pg
from tests.test_r12_postgres import issue, production_app

pytestmark = pytest.mark.postgres


def test_durable_events_reconnect_owned_snapshot_and_no_reexecution(pg, monkeypatch):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    ctx = context()
    ctx.run_control = RunControl()
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    result = runtime.run_turn(question="Explain", thread_id="p2-events", ctx=ctx, chat_model=RequestOracleModel())
    assert result.run_id == ctx.run_control.run_id
    with factory() as db:
        rows = list(db.scalars(select(GraphRunEvent).where(GraphRunEvent.run_id == result.run_id).order_by(GraphRunEvent.sequence)))
        assert [row.kind for row in rows] == ["run_started", "run_completed"]
        assert db.get(AgentRun, result.run_id).status == "COMPLETED"
    app = production_app(monkeypatch, engine)
    token = issue(factory, "u1")
    path = "/api/v1/workspaces/w1/conversations/c1/runs/" + result.run_id
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        first = client.get(path + "/events").json()
        assert first["response"] == "Controlled answer" and first["status"] == "COMPLETED"
        second = client.get(path + "/events", params={"after": first["next_sequence"]}).json()
        assert second["events"] == []
        assert client.post(path + "/cancel").json()["status"] == "COMPLETED"
        assert client.post(path + "/recover").json()["reply_available"]
        assert client.post(path + "/recover").json()["reply_available"]
    outsider = issue(factory, "u2")
    with TestClient(app, headers={"Authorization": "Bearer " + outsider}) as client:
        assert client.get(path + "/events").status_code == 404
        assert client.post(path + "/cancel").status_code == 404
    with factory() as db:
        assert len(list(db.scalars(select(AgentRun)))) == 1


def test_pending_review_cancellation_is_durable_and_resume_denied(pg, monkeypatch):
    from tests.test_r11_postgres import result, review_graph

    engine, factory = pg
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    with store.execution("pending", context()) as execution:
        review_graph(store.checkpointer).invoke({}, {"configurable": {"thread_id": "pending"}})
        execution.finish(result(interrupted=True))
        run_id = execution.run_id
    app = production_app(monkeypatch, engine)
    with TestClient(app, headers={"Authorization": "Bearer " + issue(factory, "u1")}) as client:
        path = "/api/v1/workspaces/w1/conversations/c1/runs/" + run_id
        assert client.post(path + "/cancel").json()["status"] == "CANCELLED"
        assert client.post(path + "/cancel").json()["status"] == "CANCELLED"
    with pytest.raises(RecoveryRequired), store.execution("pending", context(), resume=True):
        pytest.fail("A cancelled review was resumed")
