"""Real graph requests with independent controlled outcomes, not model quality."""
import json
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from foundation.agent_runtime.discovery import ALWAYS_CORE, CORE, DISCOVERY, FRAMEWORK, SEARCHES, ProgressiveTools
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools


class RequestOracleModel(BaseChatModel):
    script: list[AIMessage] = Field(default_factory=list)
    schemas: list[dict[str, Any]] = Field(default_factory=list)
    observations: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "p2-controlled-request-oracle"

    def bind_tools(self, tools, **kwargs):
        bound = type(self)(script=self.script, schemas=[convert_to_openai_tool(item) for item in tools])
        bound.observations = self.observations
        return bound

    def _generate(self, messages, **kwargs):
        last = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
        outputs = [m for m in messages[last + 1:] if isinstance(m, ToolMessage)]
        idx = len(outputs)
        result = self.script[idx] if idx < len(self.script) else AIMessage(content="Controlled answer")
        names = {item["function"]["name"] for item in self.schemas}
        for call in result.tool_calls:
            assert call["name"] in names, "Script attempted a tool whose schema was not disclosed"
        self.observations.append({"names": sorted(names), "bytes": len(json.dumps(self.schemas, ensure_ascii=False).encode()),
                                  "tool_outputs": [str(m.content) for m in outputs]})
        return ChatResult(generations=[ChatGeneration(message=result)])


def call(name, args=None, key="one"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": key}])


def run(tmp_path, script, *, broad=False, ctx=None, name="graph"):
    ctx = ctx or ToolRuntimeContext(workspace_id="p2", actor_role="owner")
    model = RequestOracleModel(script=script)
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / (name + ".sqlite3"))
    result = runtime.run_turn(question="Controlled engineering objective", thread_id=name, ctx=ctx,
                              chat_model=model, harness_profile="BASELINE_LEGACY" if broad else None)
    return result, model.observations, ctx


def test_a_model_that_only_searches_loses_the_search_and_has_to_answer(tmp_path):
    script = [call("discover_agent_tools", {"offset": 4 * i}, key=str(i)) for i in range(SEARCHES)]
    result, observed, _ = run(tmp_path, script)
    assert result.answer == "Controlled answer"
    assert all(DISCOVERY in seen["names"] for seen in observed[:-1]) and DISCOVERY not in observed[-1]["names"]


@pytest.mark.parametrize("script", [
    [],
    [call("inspect_repository_stack")],
    [call("diagnose_ci_iac_k8s")],
    [call("discover_agent_tools", {"names": ["inspect_resource_meter"]}), call("inspect_resource_meter", key="two")],
    [call("inspect_repository_stack"), call("diagnose_ci_iac_k8s", key="two")],
])
def test_progressive_graph_requests_preserve_controlled_tasks(tmp_path, script):
    result, observed, ctx = run(tmp_path, script)
    assert result.answer == "Controlled answer"
    # The pre-existing canonical worktree adds verify_task_evidence to ALWAYS_CORE.
    # Keep the initial request explicitly confined to the bounded core/discovery/framework set.
    canonical_initial = CORE | ALWAYS_CORE | {DISCOVERY} | FRAMEWORK
    assert len(observed[0]["names"]) <= 7
    assert set(observed[0]["names"]) <= canonical_initial
    assert "inspect_resource_meter" not in observed[0]["names"]
    assert len(observed) == len(script) + 1
    if len(script) == 2 and script[0].tool_calls[0]["name"] == "discover_agent_tools":
        assert "inspect_resource_meter" in observed[1]["names"]
        assert "remaining" in observed[-1]["tool_outputs"][-1].lower() or "resource" in observed[-1]["tool_outputs"][-1].lower()
    assert ctx.schema_measurements


def test_actual_model_requests_reduce_payload_against_same_broad_graph(tmp_path):
    _, compact, _ = run(tmp_path, [], name="compact")
    _, broad, _ = run(tmp_path, [], broad=True, name="broad")
    assert compact[0]["bytes"] < broad[0]["bytes"] / 2
    assert len(broad[0]["names"]) >= 59


def test_discovery_is_bounded_paginated_and_current_authority(tmp_path):
    ctx = ToolRuntimeContext(workspace_id="p2")
    registered = build_governed_tools(ctx)
    disclosure = ProgressiveTools(ctx, registered)
    names = set()
    offset = 0
    while offset is not None:
        page = json.loads(disclosure.tool.invoke({"offset": offset}))
        assert len(page["tools"]) <= 4
        names.update(item["name"] for item in page["tools"])
        offset = page["next_offset"]
    assert names == set(registered)
    with pytest.raises(ValueError):
        disclosure.tool.invoke({"names": ["x"] * 5})
    ctx.authority_fn = lambda: False
    with pytest.raises(PermissionError):
        disclosure.tool.invoke({"query": "repository"})


def test_revocation_removes_stale_disclosure_and_call():
    from types import SimpleNamespace

    ctx = ToolRuntimeContext(workspace_id="p2")
    disclosure = ProgressiveTools(ctx, build_governed_tools(ctx))
    disclosure.tool.invoke({"names": ["retrieve_repository_evidence"]})
    ctx.repo_revoked = True
    assert "retrieve_repository_evidence" not in disclosure.available()
    invoked = []
    response = disclosure.wrap_tool_call(SimpleNamespace(tool_call={"name": "retrieve_repository_evidence", "id": "stale"}),
                                         lambda request: invoked.append(request))
    assert not invoked and "blocked" in response.content


def test_native_skill_reader_is_scoped_and_repository_instructions_stay_data(tmp_path):
    script = [call("read_file", {"file_path": "/skills/ci-investigation/SKILL.md"}),
              call("read_file", {"file_path": "/../../AGENTS.md"}, key="two")]
    result, observed, _ = run(tmp_path, script)
    assert result.answer == "Controlled answer"
    assert "grants no access" in observed[1]["tool_outputs"][0]
    assert observed[-1]["tool_outputs"][-1] == "Error: Path traversal not allowed: /../../AGENTS.md"


def test_revoked_connector_discovery_and_invocation_retain_denial_contracts():
    from types import SimpleNamespace

    receipts, invoked = [], []
    ctx = ToolRuntimeContext(workspace_id="p2", audit_fn=lambda name, receipt: receipts.append((name, receipt)))
    ctx.connector_reads["knowledge.evidence.search"] = SimpleNamespace(
        available=lambda: False, operation=SimpleNamespace(contract=SimpleNamespace(mutates_state=False)))
    disclosure = ProgressiveTools(ctx, build_governed_tools(ctx))
    for name, arguments in (("discover_connector_reads", {}),
                            ("invoke_connector_read", {"capability_id": "knowledge.evidence.search", "arguments": {}})):
        response = disclosure.wrap_tool_call(SimpleNamespace(tool_call={"name": name, "args": arguments, "id": name}),
                                             lambda request: invoked.append(request))
        result = json.loads(response.content)
        assert result["status"] == "blocked"
        if name == "discover_connector_reads":
            assert result["capabilities"] == []
    assert not invoked
    assert [name for name, _ in receipts] == ["discover_connector_reads", "knowledge.evidence.search"]
    assert all(not receipt["allowed"] for _, receipt in receipts)


def test_read_file_is_described_and_refused_as_skill_files_only():
    from types import SimpleNamespace

    from langchain_core.messages import ToolMessage
    from langchain_core.tools import tool

    from foundation.agent_runtime.discovery import ProgressiveTools
    from foundation.agent_runtime.tool_adapter import ToolRuntimeContext

    @tool
    def read_file(file_path: str) -> str:
        """Reads any file from the filesystem."""
        return file_path

    middleware = ProgressiveTools(ToolRuntimeContext(workspace_id="w"), {})
    request = SimpleNamespace(tools=[read_file], override=lambda **changes: SimpleNamespace(**changes))
    [offered] = middleware.prepare_model_request(request).tools
    assert "retrieve_repository_evidence" in offered.description and read_file.description.startswith("Reads any file")

    def call(content):
        return middleware.wrap_tool_call(
            SimpleNamespace(tool_call={"name": "read_file", "id": "1", "args": {"file_path": "/README.md"}}),
            lambda _request: ToolMessage(content=content, tool_call_id="1")).content

    assert "retrieve_repository_evidence" in call("Error: permission denied for read on /README.md")
    assert call("skill text") == "skill text"


def test_an_answer_that_saves_nothing_after_approval_is_sent_back_once():
    from types import SimpleNamespace

    def answers(question, waiting=True, wanted=False):
        ctx = ToolRuntimeContext(workspace_id="w", plan_awaiting_changes=waiting, turn_question=question, plan_wanted=wanted)
        middleware, seen = ProgressiveTools(ctx, {}), []
        middleware.filtered_by_context = True

        def request(messages):
            return SimpleNamespace(tools=[SimpleNamespace(name="propose_plan_changes"), SimpleNamespace(name="draft_governed_plan")], messages=messages,
                                   override=lambda messages: request(messages))

        def model(asked):
            seen.append(len(asked.messages))
            assert question in "".join(str(message.content) for message in (asked.messages[-1:] if wanted else asked.messages))
            return SimpleNamespace(result=[AIMessage(content="The plan is ready.")])

        middleware.wrap_model_call(request([HumanMessage(content=question)]), model)
        return seen

    approved = "I approved the plan. Prepare the exact changes for me to review."
    assert answers(approved) == [1, 3]
    assert answers("why this plan?") == [1] and answers(approved, waiting=False) == [1]
    # "Describe each page in the README as a list" was answered in chat, without a plan.
    assert answers("Describe the pages in the README as a list", waiting=False, wanted=True) == [1, 3]


def test_a_waiting_approved_plan_is_not_handed_to_a_helper_that_cannot_save_it():
    from types import SimpleNamespace

    from langchain_core.tools import tool

    from foundation.agent_runtime.discovery import ProgressiveTools
    from foundation.agent_runtime.tool_adapter import ToolRuntimeContext

    @tool
    def task(description: str) -> str:
        """Delegate to a helper."""
        return description

    @tool
    def propose_plan_changes(plan_digest: str) -> str:
        """Save changes."""
        return plan_digest

    def offered(registered):
        request = SimpleNamespace(tools=[task, propose_plan_changes], override=lambda **changes: SimpleNamespace(**changes))
        middleware = ProgressiveTools(ToolRuntimeContext(workspace_id="w"), registered)
        return [item.name for item in middleware.prepare_model_request(request).tools]

    assert offered({"propose_plan_changes": propose_plan_changes}) == ["propose_plan_changes"]
    assert offered({}) == ["task"]
