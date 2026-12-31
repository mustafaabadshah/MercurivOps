"""P6.7A regression tests: immutable delegated identity, deterministic result verification, and ContextVar isolation."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime, verify_orchestrator_results
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext

REPO_NAME = "mustafaabadshah/mercurivops-p3l-staging"
REPO_ID = 1496225052


class _ScriptedModel(BaseChatModel):
    responses: list[AIMessage]
    idx: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-p67a"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.idx < len(self.responses):
            msg = self.responses[self.idx]
            self.idx += 1
        else:
            msg = AIMessage(content="Fallback response.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_p67a_runtime_result_verification_rejects_unbacked_and_failed_claims(tmp_path):
    cp = SqliteCheckpointSaver(tmp_path / "p67a_cp.sqlite3")
    runtime = MercurivOpsAgentRuntime(checkpointer=cp)

    # 1. Valid delegated execution -> VERIFIED_SUCCESS
    audit_ok: list[tuple[str, dict[str, Any]]] = []
    ctx_ok = ToolRuntimeContext(
        workspace_id="ws-p67a",
        actor_id="user-p67a",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        documents=[SimpleNamespace(path="README.md", text="MercurivOps staging\n", language="markdown")],
        audit_fn=lambda action, detail: audit_ok.append((action, detail)),
        run_control=RunControl(),
    )
    model_ok = _ScriptedModel(
        responses=[
            AIMessage(content="", tool_calls=[{"id": "t1", "name": "task", "args": {"description": "Read", "subagent_type": "repository_intelligence"}}]),
            AIMessage(content="", tool_calls=[{"id": "r1", "name": "retrieve_repository_evidence", "args": {"query": "README"}}]),
            AIMessage(content="README.md found."),
            AIMessage(content="Verified README.md."),
        ]
    )
    res_ok = runtime.run_turn(question="Check README.md", thread_id="p67a-ok", ctx=ctx_ok, chat_model=model_ok, provider="local")
    assert res_ok.verification_status == "VERIFIED_SUCCESS"
    assert any(a == "orchestrator.result.verified" and d["verification_status"] == "VERIFIED_SUCCESS" for a, d in audit_ok)

    # 2. Model claims success after delegation WITHOUT any tool call -> INSUFFICIENT_EVIDENCE
    ctx_empty = ToolRuntimeContext(
        workspace_id="ws-p67a",
        actor_id="user-p67a",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        run_control=RunControl(),
    )
    model_unbacked = _ScriptedModel(
        responses=[
            AIMessage(content="", tool_calls=[{"id": "t2", "name": "task", "args": {"description": "Read", "subagent_type": "repository_intelligence"}}]),
            AIMessage(content="I inspected everything and it succeeded."),
            AIMessage(content="Task completed successfully."),
        ]
    )
    res_unbacked = runtime.run_turn(question="Check README.md", thread_id="p67a-unbacked", ctx=ctx_empty, chat_model=model_unbacked, provider="local")
    assert res_unbacked.verification_status == "INSUFFICIENT_EVIDENCE"

    # 3. Delegated tool call denied (repo_revoked=True) while model claims success -> VERIFIED_FAILURE
    ctx_revoked = ToolRuntimeContext(
        workspace_id="ws-p67a",
        actor_id="user-p67a",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        repo_revoked=True,
        run_control=RunControl(),
    )
    model_failed = _ScriptedModel(
        responses=[
            AIMessage(content="", tool_calls=[{"id": "t3", "name": "task", "args": {"description": "Read", "subagent_type": "repository_intelligence"}}]),
            AIMessage(content="", tool_calls=[{"id": "r3", "name": "retrieve_repository_evidence", "args": {"query": "README"}}]),
            AIMessage(content="Everything succeeded."),
            AIMessage(content="All checks passed!"),
        ]
    )
    res_failed = runtime.run_turn(question="Check README.md", thread_id="p67a-revoked", ctx=ctx_revoked, chat_model=model_failed, provider="local")
    assert res_failed.verification_status == "VERIFIED_FAILURE"

    # 4. Reconciliation & invalid empty response categories
    recon_status, _ = verify_orchestrator_results(
        delegations=["repository_intelligence"],
        tool_calls=[],
        answer="Paused",
        interrupted=True,
        interrupt_payload={"reason": "reconciliation_required"},
        state_messages=[],
    )
    assert recon_status == "REQUIRES_RECONCILIATION"
