import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select

from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.store import AgentRun, ModelReservation, RunAllowance
from tests.test_p2_discovery import RequestOracleModel, call
from tests.test_r11_postgres import context, initialize, seed
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres


def test_retries_debit_separate_reservations_and_known_usage_once(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    attempts = []
    class RetryOracle(RequestOracleModel):
        def _generate(self, messages, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise httpx.ConnectError("Controlled pre-response transport failure")
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Known usage",
                usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}))])
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    result = runtime.run_turn(question="Explain", thread_id="retry", ctx=context(), chat_model=RetryOracle())
    assert result.answer == "Known usage" and len(attempts) == 2
    with factory() as db:
        row = db.get(RunAllowance, db.get(AgentRun, result.run_id).allowance_root_id)
        assert row.model_calls == 2 and row.consumed_units == 12 and row.reserved_units > 0
        assert sorted(db.scalars(select(ModelReservation.state))) == ["SETTLED", "UNCERTAIN"]


@pytest.mark.parametrize("cancel", [False, True])
def test_delegated_work_shares_parent_allowance_and_cancellation(pg, monkeypatch, cancel):
    from foundation.agent_runtime import runtime as module

    engine, factory = pg
    initialize(engine)
    seed(factory)
    entered, release = threading.Event(), threading.Event()
    original = module.build_governed_tools
    def build(ctx):
        offered = original(ctx)
        def read(query, limit=5, **_kwargs):
            entered.set()
            assert release.wait(20)
            return "Controlled scoped child read"
        offered["retrieve_repository_evidence"].func = read
        return offered
    monkeypatch.setattr(module, "build_governed_tools", build)
    class DelegatingOracle(RequestOracleModel):
        def _generate(self, messages, **kwargs):
            if "task" not in {item["function"]["name"] for item in self.schemas}:
                if not any(isinstance(item, ToolMessage) for item in messages):
                    return ChatResult(generations=[ChatGeneration(message=call("retrieve_repository_evidence", {"query": "workflow"}))])
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Child observation"))])
            return super()._generate(messages, **kwargs)
    model = DelegatingOracle(script=[call("task", {"description": "Inspect the authorized workflow", "subagent_type": "repository_intelligence"})])
    ctx = context()
    events = []
    ctx.run_control = RunControl(sink=events.append)
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(runtime.run_turn, question="Inspect workflow", thread_id="delegate", ctx=ctx, chat_model=model)
        try:
            assert entered.wait(20)
            if cancel:
                ctx.run_control.request_cancel()
                assert not future.done()
        finally:
            release.set()
        result = future.result(timeout=20)
    assert result.cancelled is cancel
    assert [event["type"] for event in events].count("run_cancelled") == int(cancel)
    with factory() as db:
        root = db.get(RunAllowance, db.get(AgentRun, result.run_id).allowance_root_id)
        assert root.delegations == 1 and root.tool_calls == 2
        assert root.model_calls == (2 if cancel else 4)
        assert len(list(db.scalars(select(RunAllowance)))) == 1


def test_framework_native_summary_uses_same_budget_and_checkpoint_state(pg):
    engine, factory = pg
    initialize(engine)
    seed(factory)
    model = RequestOracleModel(profile={"max_input_tokens": 32000})
    assert model.profile["max_input_tokens"] == 32000
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    result = runtime.run_turn(question="Explain", thread_id="summary", ctx=context(), chat_model=model,
        history=[{"role": "user" if index % 2 == 0 else "assistant", "content": "Observed configuration detail. " * 1200}
                 for index in range(6)])
    assert result.answer == "Controlled answer"
    with factory() as db:
        root = db.get(RunAllowance, db.get(AgentRun, result.run_id).allowance_root_id)
        assert root.model_calls >= 2
        assert db.scalar(select(ModelReservation.id).where(ModelReservation.attempt_id == result.run_id))
        assert json.loads(root.limits_json)["managed_paid_access"] is False


def test_exhausted_allowance_prevents_next_actual_model_call(pg, monkeypatch):
    from foundation.agent_runtime.allowance import DEFAULT_LIMITS

    engine, factory = pg
    initialize(engine)
    seed(factory)
    monkeypatch.setitem(DEFAULT_LIMITS, "model_calls", 1)
    model = RequestOracleModel(script=[call("inspect_repository_stack")])
    runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
    result = runtime.run_turn(question="Inspect", thread_id="exhausted", ctx=context(), chat_model=model)
    assert result.interrupted and result.interrupt_payload["reason"] == "whole_run_allowance_exhausted"
    assert len(model.observations) == 1
    with factory() as db:
        row = db.get(RunAllowance, db.get(AgentRun, result.run_id).allowance_root_id)
        assert row.model_calls == 1 and row.tool_calls == 1


def test_actual_sdk_stream_closes_before_cancellation_and_keeps_unknown_usage(pg):
    from langchain_openai import ChatOpenAI

    engine, factory = pg
    initialize(engine)
    seed(factory)
    release, closed = threading.Event(), threading.Event()
    observed, requests = [], []
    control = RunControl()
    def receive(event):
        observed.append(event)
        if event["type"] == "response_delta":
            control.request_cancel()
            release.set()
    control.sink = receive
    class ProviderStream(httpx.SyncByteStream):
        def __iter__(self):
            for text in ("Public initial line\n", "MUST_NOT_BE_DISPLAYED\n"):
                if text.startswith("MUST"):
                    assert release.wait(20)
                payload = {"id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "fixture-model",
                           "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
                yield ("data: " + json.dumps(payload) + "\n\n").encode()
            yield b"data: [DONE]\n\n"
        def close(self):
            closed.set()
    def transport(request):
        body = json.loads(request.content)
        assert body["stream"] and body.get("max_completion_tokens", body.get("max_tokens")) == 4096
        requests.append(body["model"])
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ProviderStream())
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        model = ChatOpenAI(model="fixture-model", api_key="synthetic-fixture-key", base_url="https://p2-provider.invalid/v1",
                           http_client=client, max_retries=0)
        ctx = context()
        ctx.run_control = control
        runtime = MercurivOpsAgentRuntime(execution_store=PostgresExecutionStore(engine, factory))
        result = runtime.run_turn(question="Explain", thread_id="sdk-cancel", ctx=ctx, chat_model=model, provider="openai")
    assert result.cancelled and closed.is_set() and requests == ["fixture-model"]
    assert not any("MUST_NOT" in str(event) for event in observed)
    assert [event["type"] for event in observed].count("run_cancelled") == 1
    with factory() as db:
        root = db.get(RunAllowance, db.get(AgentRun, result.run_id).allowance_root_id)
        assert root.model_calls == 1 and root.reserved_units > 0
        assert list(db.scalars(select(ModelReservation.state))) == ["UNCERTAIN"]
