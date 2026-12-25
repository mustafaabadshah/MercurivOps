import threading
from concurrent.futures import ThreadPoolExecutor

from foundation.agent_runtime.events import RunControl, stream_call
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from tests.test_p2_discovery import RequestOracleModel, call


def test_live_tool_event_precedes_independent_completion_barrier(tmp_path, monkeypatch):
    from foundation.agent_runtime import runtime as module

    entered, release = threading.Event(), threading.Event()
    original = module.build_governed_tools
    def build(ctx):
        tools = original(ctx)
        def slow(query, limit=5, **_kwargs):
            entered.set()
            assert release.wait(10)
            return '{"observed":"read completed"}'
        tools["retrieve_repository_evidence"].func = slow
        return tools
    monkeypatch.setattr(module, "build_governed_tools", build)
    events = []
    control = RunControl(sink=events.append)
    ctx = ToolRuntimeContext(workspace_id="events", run_control=control)
    model = RequestOracleModel(script=[call("retrieve_repository_evidence", {"query": "workflow"})])
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "events.sqlite3")
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(runtime.run_turn, question="Inspect", thread_id="live", ctx=ctx, chat_model=model)
        try:
            assert entered.wait(10)
            assert not result.done()
            assert [event["type"] for event in events] == ["run_started", "tool_started"]
        finally:
            release.set()
        assert result.result(timeout=10).answer == "Controlled answer"
    assert [e["type"] for e in events] == ["run_started", "tool_started", "tool_completed", "run_completed"]
    assert events[1]["payload"]["call_id"] == events[2]["payload"]["call_id"]
    assert [e["sequence"] for e in events] == list(range(1, 5))


def test_cancellation_waits_for_read_handler_and_prevents_next_model(tmp_path, monkeypatch):
    from foundation.agent_runtime import runtime as module

    entered, release = threading.Event(), threading.Event()
    original = module.build_governed_tools
    def build(ctx):
        tools = original(ctx)
        def slow(query, limit=5, **_kwargs):
            entered.set()
            assert release.wait(10)
            return "Completed read only"
        tools["retrieve_repository_evidence"].func = slow
        return tools
    monkeypatch.setattr(module, "build_governed_tools", build)
    events = []
    control = RunControl(sink=events.append)
    ctx = ToolRuntimeContext(workspace_id="events", run_control=control)
    model = RequestOracleModel(script=[call("retrieve_repository_evidence", {"query": "read"})])
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "cancel.sqlite3")
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(runtime.run_turn, question="Inspect", thread_id="cancel", ctx=ctx, chat_model=model)
        try:
            assert entered.wait(10)
            control.request_cancel()
            assert not future.done()
            assert not any(e["type"] == "run_cancelled" for e in events)
        finally:
            release.set()
        assert future.result(timeout=10).cancelled
    assert len(model.observations) == 1
    assert events[-1]["type"] == "run_cancelled"


def test_detached_consumer_does_not_cancel_or_grow_delivery_queue():
    release, complete = threading.Event(), threading.Event()
    control = RunControl()
    def work():
        control.emit("run_started", {})
        assert release.wait(5)
        for _ in range(200):
            control.emit("tool_completed", {"name": "controlled"})
        complete.set()
        return "result"
    iterator = stream_call(work, control, lambda event: event)
    assert next(iterator)["type"] == "run_started"
    iterator.close()
    release.set()
    assert complete.wait(5) and not control.cancelled.is_set()


def test_split_credentials_and_private_content_never_enter_public_delta():
    events = []
    control = RunControl(sink=events.append)
    control.delta("Useful line\n")
    control.delta("sk-")
    control.delta("abcdefghijklmnop\n")
    control.delta("Final line")
    control.flush_text()
    assert [e["payload"]["text"] for e in events] == ["Useful line\n", "[Sensitive output withheld]", "Final line"]


def test_generation_cancellation_closes_provider_consumer_before_confirmation(tmp_path):
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    release, closed = threading.Event(), threading.Event()
    events = []
    control = RunControl()
    def observe(event):
        events.append(event)
        if event["type"] == "response_delta":
            control.request_cancel()
            release.set()
    control.sink = observe
    class StreamingOracle(RequestOracleModel):
        def _stream(self, messages, **kwargs):
            try:
                yield ChatGenerationChunk(message=AIMessageChunk(content="First observable line\n"))
                assert release.wait(10)
                yield ChatGenerationChunk(message=AIMessageChunk(content="Must not be displayed\n"))
            finally:
                closed.set()
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "generation.sqlite3")
    result = runtime.run_turn(question="Explain", thread_id="generation", chat_model=StreamingOracle(),
                              ctx=ToolRuntimeContext(workspace_id="events", run_control=control))
    assert result.cancelled and closed.is_set()
    assert any(e["type"] == "response_delta" for e in events)
    assert not any("Must not" in str(e) for e in events)
    assert events[-1]["type"] == "run_cancelled"


def test_canonical_answer_excludes_private_reasoning_blocks(tmp_path):
    from langchain_core.messages import AIMessage

    model = RequestOracleModel(script=[AIMessage(content=[{"type": "thinking", "thinking": "PRIVATE_REASONING_FIXTURE"},
                                                        {"type": "text", "text": "Public evidence summary"}])])
    result = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "private.sqlite3").run_turn(
        question="Explain", thread_id="private", ctx=ToolRuntimeContext(workspace_id="events"), chat_model=model)
    assert result.answer == "Public evidence summary"
