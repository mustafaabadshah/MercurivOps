"""M42-C WP-6C deterministic tests for progressive discovery isolation (BLK-11)."""
from __future__ import annotations

import asyncio
import json
import threading

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from foundation.agent_runtime import DEEPAGENTS_AVAILABLE, MercurivOpsAgentRuntime
from foundation.agent_runtime.discovery import (
    ALWAYS_CORE,
    CORE,
    DISCOVERY,
    FRAMEWORK,
    ProgressiveTools,
    invocation_scope,
)
from foundation.agent_runtime.specialists import (
    _ACTIVE_DELEGATED_IDENTITY,
    DelegatedExecutionIdentity,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools


class _Request:
    def __init__(self, tools):
        self.tools = list(tools)

    def override(self, *, tools):
        return _Request(tools)


def _setup():
    ctx = ToolRuntimeContext(workspace_id="wp6c", actor_role="owner")
    registered = build_governed_tools(ctx)
    disclosure = ProgressiveTools(ctx, registered)
    tools = list(registered.values())
    non_core = sorted(
        name for name in registered
        if name not in CORE and name not in ALWAYS_CORE and name not in FRAMEWORK and name != DISCOVERY
    )
    assert len(non_core) >= 2, non_core
    return ctx, registered, disclosure, tools, non_core[0], non_core[1]


def _offered_names(disclosure: ProgressiveTools, tools) -> set[str]:
    prepared = disclosure.prepare_model_request(_Request(tools))
    return {getattr(tool, "name", None) for tool in prepared.tools}


def _identity(delegation_id: str, specialist_name: str = "repository_intelligence") -> DelegatedExecutionIdentity:
    return DelegatedExecutionIdentity(
        tenant_id="wp6c",
        actor_id="user-wp6c",
        parent_run_id="run-wp6c",
        child_task_id=f"task-{delegation_id}",
        delegation_id=delegation_id,
        specialist_name=specialist_name,
        workspace_id="wp6c",
        repository_id=None,
        repository_name=None,
        resource_grant_id=None,
        permitted_tools=frozenset({"retrieve_repository_evidence", "inspect_repository_stack"}),
        approval_scope="read_only",
        policy_constraints=("no_credential_inheritance", "scoped_tools_only"),
        revocation_version=0,
        thread_id="thread-wp6c",
    )


def test_sequential_invocations_never_inherit_previous_disclosure():
    _ctx, _registered, disclosure, tools, tool_a, tool_b = _setup()
    for index in range(20):
        tool_name = tool_a if index % 2 == 0 else tool_b
        other_tool = tool_b if tool_name == tool_a else tool_a
        with invocation_scope():
            # A new invocation starts empty even in the same thread/context.
            assert disclosure.disclosed == []
            if index == 0:
                before = _offered_names(disclosure, tools)
                assert tool_a not in before and tool_b not in before
            payload = json.loads(disclosure.tool.invoke({"names": [tool_name]}))
            assert [item["name"] for item in payload["tools"]] == [tool_name]
            assert disclosure.disclosed == [tool_name]
            after = _offered_names(disclosure, tools)
            assert tool_name in after and other_tool not in after
        # Fallback/root lookup outside the scope cannot see the invocation disclosure.
        assert disclosure.disclosed == []


def test_concurrent_thread_turns_do_not_leak_disclosed_tools():
    _ctx, _registered, disclosure, tools, tool_a, tool_b = _setup()
    barrier = threading.Barrier(2, timeout=10)
    results: dict[str, set[str]] = {}
    errors: list[BaseException] = []

    def worker(label: str, tool_name: str) -> None:
        try:
            with invocation_scope():
                barrier.wait()
                payload = json.loads(disclosure.tool.invoke({"names": [tool_name]}))
                assert [item["name"] for item in payload["tools"]] == [tool_name]
                barrier.wait()
                results[label] = _offered_names(disclosure, tools)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=("a", tool_a)),
        threading.Thread(target=worker, args=("b", tool_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not errors, errors
    assert tool_a in results["a"] and tool_b not in results["a"]
    assert tool_b in results["b"] and tool_a not in results["b"]
    assert disclosure.disclosed == []


def test_concurrent_asyncio_turns_do_not_share_disclosure_state():
    _ctx, _registered, disclosure, tools, tool_a, tool_b = _setup()

    async def worker(tool_name: str) -> set[str]:
        with invocation_scope():
            await asyncio.sleep(0)
            disclosure.tool.invoke({"names": [tool_name]})
            await asyncio.sleep(0)
            return _offered_names(disclosure, tools)

    async def run_both():
        return await asyncio.gather(worker(tool_a), worker(tool_b))

    names_a, names_b = asyncio.run(run_both())
    assert tool_a in names_a and tool_b not in names_a
    assert tool_b in names_b and tool_a not in names_b


def test_concurrent_subagents_never_share_disclosure_state():
    _ctx, _registered, disclosure, tools, tool_a, tool_b = _setup()
    identity_a = _identity("del-wp6c-a", "repository_intelligence")
    identity_b = _identity("del-wp6c-b", "cicd_engineer")

    # Same invocation scope, distinct delegated identities must remain isolated.
    with invocation_scope():
        token = _ACTIVE_DELEGATED_IDENTITY.set(identity_a)
        try:
            disclosure.tool.invoke({"names": [tool_a]})
            assert _offered_names(disclosure, tools) & {tool_a, tool_b} == {tool_a}
        finally:
            _ACTIVE_DELEGATED_IDENTITY.reset(token)

        token = _ACTIVE_DELEGATED_IDENTITY.set(identity_b)
        try:
            assert _offered_names(disclosure, tools) & {tool_a, tool_b} == set()
            disclosure.tool.invoke({"names": [tool_b]})
            assert _offered_names(disclosure, tools) & {tool_a, tool_b} == {tool_b}
        finally:
            _ACTIVE_DELEGATED_IDENTITY.reset(token)

        # Root context sees neither specialist's disclosure.
        assert _offered_names(disclosure, tools) & {tool_a, tool_b} == set()

        token = _ACTIVE_DELEGATED_IDENTITY.set(identity_a)
        try:
            assert _offered_names(disclosure, tools) & {tool_a, tool_b} == {tool_a}
        finally:
            _ACTIVE_DELEGATED_IDENTITY.reset(token)

    # Concurrent threads with distinct delegated identities remain isolated.
    barrier = threading.Barrier(2, timeout=10)
    results: dict[str, set[str]] = {}
    errors: list[BaseException] = []

    def subagent_worker(label: str, identity: DelegatedExecutionIdentity, tool_name: str) -> None:
        try:
            with invocation_scope():
                token = _ACTIVE_DELEGATED_IDENTITY.set(identity)
                try:
                    barrier.wait()
                    disclosure.tool.invoke({"names": [tool_name]})
                    barrier.wait()
                    results[label] = _offered_names(disclosure, tools)
                finally:
                    _ACTIVE_DELEGATED_IDENTITY.reset(token)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [
        threading.Thread(target=subagent_worker, args=("a", identity_a, tool_b)),
        threading.Thread(target=subagent_worker, args=("b", identity_b, tool_a)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not errors, errors
    assert results["a"] & {tool_a, tool_b} == {tool_b}
    assert results["b"] & {tool_a, tool_b} == {tool_a}


def test_discovery_pagination_preserves_previous_page_tools_in_scope():
    _ctx, _registered, disclosure, tools, _tool_a, _tool_b = _setup()
    with invocation_scope():
        first = json.loads(disclosure.tool.invoke({"offset": 0}))
        first_names = [item["name"] for item in first["tools"]]
        assert len(first_names) == 4
        assert first["next_offset"] == 4

        second = json.loads(disclosure.tool.invoke({"offset": first["next_offset"]}))
        second_names = [item["name"] for item in second["tools"]]
        assert second_names
        assert not set(first_names) & set(second_names)
        assert disclosure.disclosed == [*first_names, *second_names]

        offered = _offered_names(disclosure, tools)
        assert set(first_names) <= offered
        assert set(second_names) <= offered

        # Re-requesting the first page does not duplicate or erase disclosure state.
        json.loads(disclosure.tool.invoke({"offset": 0}))
        assert disclosure.disclosed == [*first_names, *second_names]
    assert disclosure.disclosed == []


def test_runtime_invoke_graph_resets_disclosure_scope_between_invocations():
    ctx, _registered, disclosure, _tools, tool_a, tool_b = _setup()
    runtime = MercurivOpsAgentRuntime()
    seen: list[tuple[str, str, list[str]]] = []

    class _ProbeGraph:
        def __init__(self, tool_name: str) -> None:
            self.tool_name = tool_name

        def invoke(self, payload, config=None):
            seen.append(("before", self.tool_name, list(disclosure.disclosed)))
            disclosure.tool.invoke({"names": [self.tool_name]})
            seen.append(("after", self.tool_name, list(disclosure.disclosed)))
            return {"messages": []}

    runtime._invoke_graph(_ProbeGraph(tool_a), {}, {}, ctx)
    runtime._invoke_graph(_ProbeGraph(tool_b), {}, {}, ctx)

    assert seen == [
        ("before", tool_a, []),
        ("after", tool_a, [tool_a]),
        ("before", tool_b, []),
        ("after", tool_b, [tool_b]),
    ]
    assert disclosure.disclosed == []


class _CaptureBox:
    def __init__(self) -> None:
        self.instance: ProgressiveTools | None = None


class _IsolationModel(BaseChatModel):
    observations: list[dict[str, object]] = Field(default_factory=list)
    supervisor_step: list[int] = Field(default_factory=lambda: [0])
    disclosure_box: object = Field(default=None)
    schemas: list[dict[str, object]] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "wp6c-runtime-isolation-oracle"

    def bind_tools(self, tools, **kwargs):
        bound = type(self)(schemas=[convert_to_openai_tool(item) for item in tools])
        bound.observations = self.observations
        bound.supervisor_step = self.supervisor_step
        bound.disclosure_box = self.disclosure_box
        return bound

    def _generate(self, messages, **kwargs):
        names = {item["function"]["name"] for item in self.schemas}
        disclosure = getattr(self.disclosure_box, "instance", None)
        self.observations.append(
            {
                "names": sorted(names),
                "is_supervisor": "task" in names,
                "disclosed": list(disclosure.disclosed) if disclosure is not None else None,
            }
        )
        if "task" in names:
            step = self.supervisor_step[0]
            self.supervisor_step[0] = step + 1
            if step == 0:
                result = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"names": ["inspect_resource_meter"]},
                            "id": "disc_wp6c_1",
                        }
                    ],
                )
            elif step == 1:
                result = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "subagent_type": "repository_intelligence",
                                "description": "Inspect repository evidence for isolation test.",
                            },
                            "id": "task_wp6c_1",
                        }
                    ],
                )
            else:
                result = AIMessage(content="Root final answer after specialist isolation check.")
        else:
            result = AIMessage(content="Specialist repository inspection complete.")
        for call in result.tool_calls:
            assert call["name"] in names, f"Script attempted undisclosed tool {call['name']}"
        return ChatResult(generations=[ChatGeneration(message=result)])


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_actual_runtime_subagent_execution_isolates_disclosed_tools(tmp_path, monkeypatch):
    import foundation.agent_runtime.runtime as runtime_module

    captured = _CaptureBox()

    class _RecordingProgressiveTools(ProgressiveTools):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured.instance = self

    monkeypatch.setattr(runtime_module, "ProgressiveTools", _RecordingProgressiveTools)
    model = _IsolationModel(disclosure_box=captured)
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "isolation.sqlite3")
    ctx = ToolRuntimeContext(workspace_id="wp6c", actor_role="owner")

    result = runtime.run_turn(
        question="Discover a tool and delegate repository inspection to a specialist.",
        thread_id="thread-wp6c-runtime-isolation",
        ctx=ctx,
        chat_model=model,
    )

    assert "repository_intelligence" in result.delegations
    observations = model.observations
    supervisor_observations = [item for item in observations if item["is_supervisor"]]
    specialist_observations = [item for item in observations if not item["is_supervisor"]]
    assert len(supervisor_observations) >= 3
    assert specialist_observations

    # Root discovery is initially absent, becomes available to root, and is not
    # inherited by the delegated specialist model call.
    assert "inspect_resource_meter" not in supervisor_observations[0]["disclosed"]
    assert "inspect_resource_meter" in supervisor_observations[1]["disclosed"]
    assert specialist_observations[0]["disclosed"] == []
    assert "inspect_resource_meter" in supervisor_observations[-1]["disclosed"]
