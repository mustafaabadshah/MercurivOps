"""P6.7 assurance tests: orchestrator delegation, isolation, approval and auditability."""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from foundation import app as application
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.specialists import build_specialist_subagents
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools

ORIGIN = {"Origin": application.ORIGIN}
REPO_NAME = "mustafaabadshah/mercurivops-p3l-staging"
REPO_ID = 1496225052


class _ScriptedToolChatModel(BaseChatModel):
    """Deterministic local chat model returning scripted AIMessages (zero external LLM calls)."""

    responses: list[AIMessage]
    idx: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-p67"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.idx < len(self.responses):
            msg = self.responses[self.idx]
            self.idx += 1
        else:
            msg = AIMessage(content="Completed with verified tool evidence.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_p67_d_orchestrator_delegation_isolation_approval_and_cancellation(tmp_path):
    cp = SqliteCheckpointSaver(tmp_path / "p67_cp.sqlite3")
    runtime = MercurivOpsAgentRuntime(checkpointer=cp)

    audit_log: list[tuple[str, dict[str, Any]]] = []
    ctx = ToolRuntimeContext(
        workspace_id="ws-p67",
        actor_id="user-p67",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        documents=[SimpleNamespace(path="README.md", text="MercurivOps staging repo\n", language="markdown")],
        audit_fn=lambda action, detail: audit_log.append((action, detail)),
        run_control=RunControl(),
    )

    # Verify specialist subagents have strictly bounded tool sets (no execute tool on read-only specialists)
    governed = build_governed_tools(ctx)
    subagents = {sa["name"]: sa for sa in build_specialist_subagents(governed)}
    assert [t.name for t in subagents["repository_intelligence"]["tools"]] == [
        "retrieve_repository_evidence",
        "inspect_repository_stack",
    ]
    assert "execute_governed_plan_step" not in [t.name for t in subagents["repository_intelligence"]["tools"]]

    # D1: Parent supervisor delegates via `task` to repository_intelligence, which calls retrieve_repository_evidence
    model = _ScriptedToolChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{
                    "id": "call_task_1",
                    "name": "task",
                    "args": {"description": "Inspect README.md", "subagent_type": "repository_intelligence"},
                }],
            ),
            AIMessage(
                content="",
                tool_calls=[{
                    "id": "call_read_1",
                    "name": "retrieve_repository_evidence",
                    "args": {"query": "README"},
                }],
            ),
            AIMessage(content="Found README.md in mustafaabadshah/mercurivops-p3l-staging."),
            AIMessage(content="Verified via repository_intelligence: README.md exists."),
        ]
    )
    res = runtime.run_turn(
        question="Inspect README.md using repository_intelligence.",
        thread_id="thread-p67-d1",
        ctx=ctx,
        chat_model=model,
        provider="local",
    )
    assert res.interrupted is False
    assert "repository_intelligence" in res.delegations
    assert any(tc.get("tool_name") == "mercurivops.repository.read" and tc.get("allowed") is True for tc in res.tool_calls), res.tool_calls
    assert "README.md" in res.answer

    # D2: Cross-tenant thread isolation fails closed
    with pytest.raises(PermissionError):
        cp.assert_thread_owner("thread-p67-d1", "ws-other")

    # D7: Plan digest consumption is single-use (no duplicate replay)
    assert cp.try_consume_plan_digest("ws-p67", "digest-123", "thread-p67-d1") is True
    assert cp.try_consume_plan_digest("ws-p67", "digest-123", "thread-p67-d1") is False

    # D8: Revocation & cancellation block execution before provider
    revoked_ctx = ToolRuntimeContext(
        workspace_id="ws-p67",
        actor_id="user-p67",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        repo_revoked=True,
        run_control=RunControl(),
    )
    revoked_tools = build_governed_tools(revoked_ctx)
    blocked = json.loads(revoked_tools["retrieve_repository_evidence"].invoke({"query": "README"}))
    assert blocked.get("status") == "blocked" or "revoked" in json.dumps(blocked).lower()

    # D4: execute_governed_plan_step triggers human-approval interrupt
    exec_ctx = ToolRuntimeContext(
        workspace_id="ws-p67",
        actor_id="user-p67",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        allow_mutation=True,
        run_control=RunControl(),
    )
    approval_model = _ScriptedToolChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{
                    "id": "call_exec_1",
                    "name": "execute_governed_plan_step",
                    "args": {"step": "create_branch", "plan_digest": "digest-999"},
                }],
            ),
        ]
    )
    approval_res = runtime.run_turn(
        question="Execute branch step.",
        thread_id=f"thread-p67-d4-{uuid.uuid4().hex[:6]}",
        ctx=exec_ctx,
        chat_model=approval_model,
        provider="local",
    )
    assert approval_res.interrupted is True
    assert approval_res.tool_calls == []

    # D8: Cancelled RunControl aborts cleanly
    cancelled_ctrl = RunControl()
    cancelled_ctrl.cancelled.set()
    cancel_ctx = ToolRuntimeContext(
        workspace_id="ws-p67",
        actor_id="user-p67",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        run_control=cancelled_ctrl,
    )
    cancel_res = runtime.run_turn(
        question="Should cancel immediately.",
        thread_id="thread-p67-cancel",
        ctx=cancel_ctx,
        chat_model=_ScriptedToolChatModel(responses=[]),
        provider="local",
    )
    assert cancel_res.cancelled is True
