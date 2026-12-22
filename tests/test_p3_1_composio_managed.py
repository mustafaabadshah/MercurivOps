"""Controlled P3.1 Composio managed integration, in-chat auth interrupt, and resume verification."""
import json

import pytest

from foundation.v3.composio_adapter import (
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    composio_user_id,
)
from tests.test_product_account_oauth import isolated as isolated


def test_composio_adapter_excludes_meta_tools_and_enforces_repo_and_user_identity():
    transport, state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(transport=transport)

    # Meta-tools and non-allowlisted toolkits are blocked
    with pytest.raises(ComposioDenied):
        adapter.create_session(workspace_id="ws1", user_id="u1", toolkits=["slack"])
    with pytest.raises(ComposioDenied):
        adapter.create_session(workspace_id="ws1", user_id="u1", tools_allowlist=["COMPOSIO_MANAGE_CONNECTIONS"])

    sess = adapter.create_session(workspace_id="ws1", user_id="u1")
    assert sess["composio_user_id"] == composio_user_id("ws1", "u1")

    link = adapter.create_connect_link(
        workspace_id="ws1", user_id="u1", toolkit="github", callback_url="http://127.0.0.1:8100/cb"
    )
    acc_id = link["pending_account_id"]

    # Cross-tenant verification is denied
    with pytest.raises(ComposioDenied):
        adapter.verify_connected_account(workspace_id="ws2", user_id="u1", connected_account_id=acc_id)

    # Mismatched repository argument is blocked before calling vendor
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws1",
            user_id="u1",
            connected_account_id=acc_id,
            tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            arguments={"owner": "other", "repo": "secret"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert state["tool_calls"] == []

    # Meta-tool execution is blocked
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws1",
            user_id="u1",
            connected_account_id=acc_id,
            tool_slug="COMPOSIO_RAW_HTTP",
            arguments={},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )


def test_in_chat_auth_interrupt_resume_replay_and_revocation(isolated, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setattr(
        runtime_mod,
        "build_chat_model",
        lambda **_kwargs: BrowserEngineeringModel(script=[]),
    )
    app, owner, other, _browser, base = isolated
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    # Outcome A: Unconnected user asks in Chat -> real LangGraph interrupt() suspends turn, 0 provider calls
    chat_resp = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    assert chat_resp.status_code == 200
    body_text = chat_resp.text
    assert "event: interrupt" in body_text
    assert "AUTH_REQUIRED" in body_text
    assert state["tool_calls"] == []

    conv_id = owner.get(base + "/conversations").json()[0]["id"]
    interrupt_line = next(ln for ln in body_text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
    interrupt_data = json.loads(interrupt_line[6:])
    thread_id = interrupt_data["thread_id"]
    attempt_id = interrupt_data["payload"]["attempt_id"]

    # Outcome E: Cross-tenant / foreign user cannot complete attempt or resume conversation
    assert other.post(f"{base}/managed-integrations/attempts/{attempt_id}/complete").status_code in (403, 404)
    assert other.post(f"{base}/conversations/{conv_id}/resume-managed", json={"thread_id": thread_id}).status_code == 404

    # Owner completes Connect Link; replay is rejected (409)
    comp = owner.post(f"{base}/managed-integrations/attempts/{attempt_id}/complete")
    assert comp.status_code == 200 and comp.json()["status"] == "connected"
    conn_id = comp.json()["connection_id"]
    assert owner.post(f"{base}/managed-integrations/attempts/{attempt_id}/complete").status_code == 409

    # Resuming before granting a repository fails with 409 RESOURCE_GRANT_REQUIRED
    assert owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={"thread_id": thread_id}).status_code == 409

    # Grant repository access and resume the real LangGraph checkpoint
    grant_resp = owner.post(f"{base}/managed-integrations/{conn_id}/repositories/grant", json={
        "repository_full_name": "fixture/repository",
    })
    assert grant_resp.status_code == 201
    assert grant_resp.json()["resource_id"] == "github-repository:managed:31"
    res_id = grant_resp.json()["resource_id"]
    grant_id = grant_resp.json()["grant_id"]
    assert [c["slug"] for c in state["tool_calls"]] == ["GITHUB_GET_A_REPOSITORY"]
    state["tool_calls"].clear()

    resumed = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={
        "thread_id": thread_id,
        "connection_id": conn_id,
        "resource_id": res_id,
    })
    assert resumed.status_code == 200
    data = resumed.json()
    assert data["status"] == "COMPLETED"
    assert "run 842" in data["answer"] and "pytest" in data["answer"]
    assert [c["slug"] for c in state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    ]

    # Outcome B: Already-connected user asks a new question -> runs autonomously without interrupt
    state["tool_calls"].clear()
    chat_connected = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    assert chat_connected.status_code == 200
    assert "event: interrupt" not in chat_connected.text
    assert "pytest" in chat_connected.text
    assert len(state["tool_calls"]) == 4
    assert [c["slug"] for c in state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    ]

    # Outcome D: Revoking the grant blocks subsequent managed tool execution
    assert owner.post(f"{base}/connections/v31/{conn_id}/shares/{grant_id}/revoke").status_code == 200
    blocked = owner.post(f"{base}/managed-integrations/{conn_id}/execute", json={
        "tool_slug": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        "resource_id": res_id,
        "arguments": {"owner": "fixture", "repo": "repository"},
    })
    assert blocked.status_code == 403


def test_cancel_suspended_auth_interrupt_makes_zero_provider_calls(isolated, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setattr(
        runtime_mod,
        "build_chat_model",
        lambda **_kwargs: BrowserEngineeringModel(script=[]),
    )
    app, owner, _other, _browser, base = isolated
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    chat_resp = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    assert "event: interrupt" in chat_resp.text
    conv_id = owner.get(base + "/conversations").json()[0]["id"]
    interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
    thread_id = json.loads(interrupt_line[6:])["thread_id"]

    # Outcome C: Cancel suspended auth checkpoint
    cancelled = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={
        "thread_id": thread_id,
        "cancel": True,
    })
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert state["tool_calls"] == []


def test_upstream_revocation_and_failed_resume_never_replays(isolated, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setenv("COMPOSIO_GITHUB_AUTH_CONFIG_ID", "ac_readonly_test")
    monkeypatch.setattr(runtime_mod, "build_chat_model", lambda **_kwargs: BrowserEngineeringModel(script=[]))
    app, owner, _other, _browser, base = isolated
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    chat_resp = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    assert "event: interrupt" in chat_resp.text
    interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
    interrupt_data = json.loads(interrupt_line[6:])
    attempt_id = interrupt_data["payload"]["attempt_id"]

    comp = owner.post(f"{base}/managed-integrations/attempts/{attempt_id}/complete")
    assert comp.status_code == 200
    conn_id = comp.json()["connection_id"]
    grant = owner.post(f"{base}/managed-integrations/{conn_id}/repositories/grant", json={
        "repository_full_name": "fixture/repository",
    })
    assert grant.status_code == 201

    # Revoking owner connection revokes both local authority and upstream Composio account
    rev = owner.post(f"{base}/connections/v31/{conn_id}/revoke")
    assert rev.status_code == 200
    assert rev.json()["status"] == "REVOKED"
    assert rev.json()["upstream_revocation"] == "revoked"
    assert len(state["revoked_accounts"]) == 1

    # Re-connecting a fresh account and simulating a crash inside resume_turn must move run to FAILED (no replay)
    chat2 = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    conv2 = owner.get(base + "/conversations").json()[0]["id"]
    int2 = json.loads(next(ln for ln in chat2.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)[6:])
    comp2 = owner.post(f"{base}/managed-integrations/attempts/{int2['payload']['attempt_id']}/complete")
    conn2 = comp2.json()["connection_id"]
    grant2 = owner.post(f"{base}/managed-integrations/{conn2}/repositories/grant", json={
        "repository_full_name": "fixture/repository",
    })
    res2 = grant2.json()["resource_id"]

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated mid-resume crash")

    monkeypatch.setattr(runtime_mod.MercurivOpsAgentRuntime, "resume_turn", _boom)
    try:
        owner.post(f"{base}/conversations/{conv2}/resume-managed", json={
            "thread_id": int2["thread_id"],
            "connection_id": conn2,
            "resource_id": res2,
        })
    except RuntimeError:
        pass
    # Must NOT replay after crash (409 because status is FAILED, not INTERRUPTED)
    replay = owner.post(f"{base}/conversations/{conv2}/resume-managed", json={
        "thread_id": int2["thread_id"],
        "connection_id": conn2,
        "resource_id": res2,
    })
    assert replay.status_code == 409
