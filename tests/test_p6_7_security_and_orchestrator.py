"""P6.7 assurance tests: TOCTOU closure, Composio policy alignment, orchestrator delegation, and auditability."""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from foundation import app as application
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.specialists import build_specialist_subagents
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.v3.composio_adapter import (
    _ACTIVE_BOUND_IDENTITY,
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    BoundExecutionIdentity,
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    composio_user_id,
    inspect_composio_tool_policy,
)

API = "/api/v1"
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


def _seeded_adapter():
    transport, state = build_stateful_composio_harness(
        external_account_id="mustafaabadshah",
        display_name="mustafaabadshah",
        repo_full_name=REPO_NAME,
        repository_id=REPO_ID,
        failing_run_id=49274835764,
    )
    entity = composio_user_id("ws-p67", "user-p67")
    state["accounts"]["ca_p67"] = {
        "connected_account_id": "ca_p67",
        "user_id": entity,
        "toolkit": {"slug": "github"},
        "status": "ACTIVE",
        "external_account_id": "mustafaabadshah",
        "display_name": "mustafaabadshah",
        "repositories": [{"repository_id": REPO_ID, "full_name": REPO_NAME}],
    }
    return ComposioSessionAdapter(api_key="controlled-key", transport=transport), state


# ---------------------------------------------------------------------------
# Workstream A: TOCTOU closure tests
# ---------------------------------------------------------------------------

def test_p67_a_toctou_bound_identity_and_canonical_args_enforced():
    adapter, state = _seeded_adapter()

    # 1. Correct identity succeeds and returns canonical repository_id
    res = adapter.execute_governed_tool(
        workspace_id="ws-p67",
        user_id="user-p67",
        connected_account_id="ca_p67",
        tool_slug="GITHUB_GET_A_REPOSITORY",
        arguments={"owner": "MustafaAbadshah", "repo": "MercurivOps-P3L-Staging"},
        authorized_repository_full_name=REPO_NAME,
        expected_repository_id=REPO_ID,
    )
    assert res["repository"] == REPO_NAME
    assert res["repository_id"] == REPO_ID
    # Server-validated canonical target matches authorized repository case-insensitively
    last_call = state["tool_calls"][-1]
    assert f"{last_call['arguments']['owner']}/{last_call['arguments']['repo']}".lower() == REPO_NAME.lower()

    # 2. Direct _execute_tool_raw without BoundExecutionIdentity fails closed pre-HTTP
    before = len(state["tool_calls"])
    with pytest.raises(ComposioDenied):
        adapter._execute_tool_raw(
            expected_entity=composio_user_id("ws-p67", "user-p67"),
            connected_account_id="ca_p67",
            tool_slug="GITHUB_LIST_PULL_REQUESTS",
            arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
        )
    assert len(state["tool_calls"]) == before

    # 3. VERIFY_REPO context cannot execute non-verification tools
    tok_v = _ACTIVE_BOUND_IDENTITY.set("VERIFY_REPO")
    try:
        with pytest.raises(ComposioDenied):
            adapter._execute_tool_raw(
                expected_entity=composio_user_id("ws-p67", "user-p67"),
                connected_account_id="ca_p67",
                tool_slug="GITHUB_LIST_PULL_REQUESTS",
                arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok_v)
    assert len(state["tool_calls"]) == before

    # 4. Final boundary rejects mismatched BoundExecutionIdentity (workspace, account, repo)
    bad_bound = BoundExecutionIdentity(
        workspace_id="ws-other",
        user_id="user-p67",
        composio_user_id=composio_user_id("ws-other", "user-p67"),
        connected_account_id="ca_p67",
        toolkit="github",
        external_account_id="mustafaabadshah",
        repository_id=REPO_ID,
        repository_full_name=REPO_NAME,
        tool_slug="GITHUB_GET_A_REPOSITORY",
    )
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws-p67",
            user_id="user-p67",
            connected_account_id="ca_p67",
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
            authorized_repository_full_name=REPO_NAME,
            expected_repository_id=REPO_ID,
            bound_identity=bad_bound,
        )
    assert len(state["tool_calls"]) == before

    # 5. Final boundary in _execute_tool_raw rejects target swap even with valid-looking BoundExecutionIdentity
    valid_bound = BoundExecutionIdentity(
        workspace_id="ws-p67",
        user_id="user-p67",
        composio_user_id=composio_user_id("ws-p67", "user-p67"),
        connected_account_id="ca_p67",
        toolkit="github",
        external_account_id="mustafaabadshah",
        repository_id=REPO_ID,
        repository_full_name=REPO_NAME,
        tool_slug="GITHUB_LIST_PULL_REQUESTS",
    )
    tok_b = _ACTIVE_BOUND_IDENTITY.set(valid_bound)
    try:
        with pytest.raises(ComposioDenied):
            adapter._execute_tool_raw(
                expected_entity=valid_bound.composio_user_id,
                connected_account_id="ca_p67",
                tool_slug="GITHUB_LIST_PULL_REQUESTS",
                arguments={"owner": "other", "repo": "repo"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(tok_b)
    assert len(state["tool_calls"]) == before


def test_p67_a_denial_produces_audited_event(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'p67_audit.sqlite3').as_posix()}")
    transport, _state = build_stateful_composio_harness(repo_full_name=REPO_NAME, repository_id=REPO_ID)
    app.state.composio_transport = transport

    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        assert client.post(API + "/auth/register", json={"email": "p67@example.test", "password": "p67-password"}).status_code == 201
        wid = client.post(API + "/workspaces", json={"name": "P67 WS"}).json()["id"]

        # Seed active connection & grant
        link = client.post(
            f"{API}/workspaces/{wid}/managed-integrations/github/connect-link",
            json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
        )
        assert link.status_code == 201, link.text
        attempt_id = link.json()["attempt_id"]
        comp = client.post(f"{API}/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/complete")
        assert comp.status_code == 200, comp.text
        cid = comp.json()["connection_id"]
        grant = client.post(
            f"{API}/workspaces/{wid}/managed-integrations/{cid}/repositories/grant",
            json={"repository_full_name": REPO_NAME},
        )
        assert grant.status_code in (200, 201), grant.text
        rid = grant.json()["resource_id"]

        # Attempt blocked write tool -> 403 + managed.tool.denied audit event
        denied = client.post(
            f"{API}/workspaces/{wid}/managed-integrations/{cid}/execute",
            json={"resource_id": rid, "tool_slug": "GITHUB_CREATE_AN_ISSUE", "arguments": {"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"}},
        )
        assert denied.status_code == 403
        events = client.get(f"{API}/workspaces/{wid}/audit").json()
        assert any(e.get("action") == "managed.tool.denied" and e.get("target") == cid for e in events)


# ---------------------------------------------------------------------------
# Workstream B: Composio tool-policy alignment & drift detection
# ---------------------------------------------------------------------------

def test_p67_b_policy_alignment_and_drift_detection():
    adapter, state = _seeded_adapter()

    # Server-side policy is internally aligned
    aligned = inspect_composio_tool_policy(sorted(ALLOWED_GITHUB_READ_TOOLS))
    assert aligned["server_policy_aligned"] is True
    assert aligned["vendor_policy_aligned"] is True
    assert aligned["meta_overlap"] == []

    # Empty vendor restriction list (P6.6 live finding) is flagged as unrestricted
    unrestricted = inspect_composio_tool_policy([])
    assert unrestricted["server_policy_aligned"] is True
    assert unrestricted["vendor_unrestricted"] is True
    assert unrestricted["vendor_policy_aligned"] is False

    # Drift: missing or extra vendor tools detected
    drift = inspect_composio_tool_policy(["GITHUB_GET_A_REPOSITORY", "GITHUB_CREATE_AN_ISSUE"])
    assert drift["vendor_policy_aligned"] is False
    assert "GITHUB_CREATE_AN_ISSUE" in drift["vendor_extra_tools"]
    assert "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" in drift["vendor_missing_tools"]

    # Case / whitespace / alias / meta-tool tricks fail closed pre-vendor
    for bad_slug in [
        "github_get_a_repository",
        "GITHUB_GET_A_REPOSITORY ",
        "GITHUB_CREATE_AN_ISSUE",
        *sorted(EXCLUDED_META_TOOLS),
    ]:
        with pytest.raises(ComposioDenied):
            adapter.execute_governed_tool(
                workspace_id="ws-p67",
                user_id="user-p67",
                connected_account_id="ca_p67",
                tool_slug=bad_slug,
                arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging"},
                authorized_repository_full_name=REPO_NAME,
                expected_repository_id=REPO_ID,
            )
    assert state["tool_calls"] == []


# ---------------------------------------------------------------------------
# Workstream C & D: Real orchestrator delegation, isolation, approval, recovery
# ---------------------------------------------------------------------------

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
