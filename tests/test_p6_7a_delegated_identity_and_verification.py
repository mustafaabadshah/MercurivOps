"""P6.7A regression tests: immutable delegated identity, deterministic result verification, and ContextVar isolation."""
from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.events import RunCancelled, RunControl
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime, verify_orchestrator_results
from foundation.agent_runtime.specialists import (
    _ACTIVE_DELEGATED_IDENTITY,
    DelegatedExecutionIdentity,
    DelegatedIdentityMiddleware,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.v3.composio_adapter import (
    _ACTIVE_BOUND_IDENTITY,
    BoundExecutionIdentity,
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    composio_user_id,
)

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


def test_p67a_delegated_identity_immutability_and_boundary_enforcement(tmp_path):
    audit_log: list[tuple[str, dict[str, Any]]] = []
    ctx = ToolRuntimeContext(
        workspace_id="ws-p67a",
        actor_id="user-p67a",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        documents=[SimpleNamespace(path="README.md", text="MercurivOps staging\n", language="markdown")],
        audit_fn=lambda action, detail: audit_log.append((action, detail)),
        run_control=RunControl(),
    )

    mw = DelegatedIdentityMiddleware(
        ctx=ctx,
        specialist_name="repository_intelligence",
        permitted_tools=frozenset({"retrieve_repository_evidence", "inspect_repository_stack"}),
        approval_scope="read_only",
        parent_run_id="run-parent-1",
        thread_id="thread-p67a-1",
    )
    identity = mw._build_identity("task-child-1")

    # 1. Immutable and credential-free
    with pytest.raises(dataclasses.FrozenInstanceError):
        identity.workspace_id = "ws-other"  # type: ignore[misc]
    serialized = json.dumps(dataclasses.asdict(identity), default=list)
    assert "api_key" not in serialized.lower()
    assert "token" not in serialized.lower()
    assert "secret" not in serialized.lower()

    # 2. Tool escalation rejected at middleware boundary without calling handler
    called = []
    req_escalate = SimpleNamespace(
        tool_call={"id": "tc-1", "name": "execute_governed_plan_step", "args": {"step": "mutate"}}
    )
    msg = mw.wrap_tool_call(req_escalate, lambda r: called.append(r))
    assert called == []
    assert isinstance(msg, ToolMessage)
    assert json.loads(msg.content)["status"] == "blocked"
    assert any(a == "execute_governed_plan_step" and d["allowed"] is False for a, d in audit_log)

    # 3. Cross-workspace / forged delegated identity rejected
    forged = DelegatedExecutionIdentity(
        tenant_id="ws-other",
        actor_id="attacker",
        parent_run_id="run-parent-1",
        child_task_id="task-forged",
        delegation_id="del-forged",
        specialist_name="repository_intelligence",
        workspace_id="ws-other",
        repository_id=str(REPO_ID),
        repository_name=REPO_NAME,
        resource_grant_id=None,
        permitted_tools=frozenset({"retrieve_repository_evidence"}),
        approval_scope="read_only",
        policy_constraints=(),
        revocation_version=0,
        thread_id="thread-p67a-1",
    )
    tok = _ACTIVE_DELEGATED_IDENTITY.set(forged)
    try:
        with pytest.raises(PermissionError):
            mw._validate_parent_state(forged)
    finally:
        _ACTIVE_DELEGATED_IDENTITY.reset(tok)

    # 4. Revocation and parent cancellation propagate to delegated execution
    ctx.repo_revoked = True
    revoked_msg = mw.wrap_tool_call(
        SimpleNamespace(tool_call={"id": "tc-2", "name": "retrieve_repository_evidence", "args": {"query": "README"}}),
        lambda r: called.append(r),
    )
    assert called == []
    assert json.loads(revoked_msg.content)["status"] == "blocked"

    ctx.repo_revoked = False
    ctx.run_control.cancelled.set()
    with pytest.raises(RunCancelled):
        mw.wrap_model_call(SimpleNamespace(), lambda r: called.append(r))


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


def test_p67a_concurrent_bound_identity_isolation_and_exception_cleanup():
    transport, state = build_stateful_composio_harness(
        external_account_id="mustafaabadshah",
        display_name="mustafaabadshah",
        repo_full_name=REPO_NAME,
        repository_id=REPO_ID,
    )
    entity_a = composio_user_id("ws-a", "user-a")
    entity_b = composio_user_id("ws-b", "user-b")
    state["accounts"]["ca_a"] = {
        "connected_account_id": "ca_a",
        "user_id": entity_a,
        "toolkit": {"slug": "github"},
        "status": "ACTIVE",
        "external_account_id": "mustafaabadshah",
        "display_name": "mustafaabadshah",
        "repositories": [{"repository_id": REPO_ID, "full_name": REPO_NAME}],
    }
    state["accounts"]["ca_b"] = {
        "connected_account_id": "ca_b",
        "user_id": entity_b,
        "toolkit": {"slug": "github"},
        "status": "ACTIVE",
        "external_account_id": "mustafaabadshah",
        "display_name": "mustafaabadshah",
        "repositories": [{"repository_id": REPO_ID, "full_name": REPO_NAME}],
    }
    adapter = ComposioSessionAdapter(api_key="controlled-key", transport=transport)

    async def _run_concurrent():
        async def _task(ws: str, uid: str, cid: str):
            bound = BoundExecutionIdentity(
                workspace_id=ws,
                user_id=uid,
                composio_user_id=composio_user_id(ws, uid),
                connected_account_id=cid,
                toolkit="github",
                external_account_id="mustafaabadshah",
                repository_id=REPO_ID,
                repository_full_name=REPO_NAME,
                tool_slug="GITHUB_GET_A_REPOSITORY",
            )
            res = adapter.execute_governed_tool(
                workspace_id=ws,
                user_id=uid,
                connected_account_id=cid,
                tool_slug="GITHUB_GET_A_REPOSITORY",
                arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
                authorized_repository_full_name=REPO_NAME,
                expected_repository_id=REPO_ID,
                bound_identity=bound,
            )
            assert _ACTIVE_BOUND_IDENTITY.get() is None
            return res

        return await asyncio.gather(
            _task("ws-a", "user-a", "ca_a"),
            _task("ws-b", "user-b", "ca_b"),
        )

    r_a, r_b = asyncio.run(_run_concurrent())
    assert r_a["connected_account_id"] == "ca_a"
    assert r_b["connected_account_id"] == "ca_b"
    assert _ACTIVE_BOUND_IDENTITY.get() is None

    # Exception cleanup leaves ContextVar clean
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-a",
            user_id="user-a",
            connected_account_id="ca_a",
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
            authorized_repository_full_name=REPO_NAME,
            expected_repository_id=999999,
        )
    assert _ACTIVE_BOUND_IDENTITY.get() is None
