from __future__ import annotations

import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation import phase4_operate
from foundation.agent_runtime import DEEPAGENTS_AVAILABLE
from foundation.agent_runtime.checkpointer import (
    SqliteCheckpointSaver,
    TenantCheckpointError,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext


def test_ssrf_blocks_ipv4_mapped_ipv6_and_metadata():
    with pytest.raises(ValueError):
        phase4_operate.run_smoke_check("https://[::ffff:127.0.0.1]/health")
    with pytest.raises(ValueError):
        phase4_operate.run_smoke_check("https://[::ffff:169.254.169.254]/latest/meta-data/")
    with pytest.raises(ValueError):
        phase4_operate.run_smoke_check("https://user:pass@example.com/health")


def test_cross_tenant_checkpoint_isolation(tmp_path):
    db_file = tmp_path / "tenant_ckpt.sqlite3"
    saver = SqliteCheckpointSaver(db_file)
    saver.bind_thread_owner("thread-ws1", "ws-1")
    saver.assert_thread_owner("thread-ws1", "ws-1")
    with pytest.raises(TenantCheckpointError):
        saver.assert_thread_owner("thread-ws1", "ws-2")
    with pytest.raises(TenantCheckpointError):
        saver.bind_thread_owner("thread-ws1", "ws-2")


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_real_subprocess_checkpoint_recovery(tmp_path):
    """Verify thread ownership and checkpoint persistence across actual OS subprocess restarts."""
    db_file = tmp_path / "proc_restart.sqlite3"
    code_write = (
        "from foundation.agent_runtime import MercurivOpsAgentRuntime; "
        "from foundation.agent_runtime.tool_adapter import ToolRuntimeContext; "
        "from types import SimpleNamespace; "
        f"rt = MercurivOpsAgentRuntime(checkpoint_db_path={str(db_file)!r}); "
        "ctx = ToolRuntimeContext(workspace_id='ws-sub', documents=[SimpleNamespace(path='README.md', text='MercurivOps')]); "
        "res = rt.run_turn(question='Inspect README', thread_id='subproc-thread-1', ctx=ctx); "
        "assert res.runtime_engine == 'deepagents' and len(res.tool_calls) == 1"
    )
    p1 = subprocess.run([sys.executable, "-c", code_write], capture_output=True, text=True, check=False)
    assert p1.returncode == 0, p1.stderr

    code_read = (
        "from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver, TenantCheckpointError\n"
        f"s = SqliteCheckpointSaver({str(db_file)!r})\n"
        "s.assert_thread_owner('subproc-thread-1', 'ws-sub')\n"
        "assert 'subproc-thread-1' in s.storage\n"
        "try:\n"
        "    s.assert_thread_owner('subproc-thread-1', 'ws-other')\n"
        "    raise AssertionError('Expected TenantCheckpointError')\n"
        "except TenantCheckpointError:\n"
        "    pass"
    )
    p2 = subprocess.run([sys.executable, "-c", code_read], capture_output=True, text=True, check=False)
    assert p2.returncode == 0, p2.stderr


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_ask_mode_routes_through_deep_agents_without_mutation(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'ask_mode.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "ask@example.com", "password": "correct-horse-battery-staple", "name": "Ask Owner"},
        )
        assert reg.status_code in (200, 201)
        ws_id = client.post("/workspaces", json={"name": "Ask Lab"}).json()["id"]
        assert client.put(f"/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200

        # Ask mode with use_agent_runtime=False still uses Deep Agents if explicitly requested or repo-scoped,
        # and read-only ask mode blocks mutations.
        res = client.post(
            f"/workspaces/{ws_id}/chat",
            json={"question": "Analyze workspace", "mode": "ask", "use_agent_runtime": True},
        )
        assert res.status_code == 200
        assert '"runtime_engine": "deepagents"' in res.text
        assert "event: done" in res.text

        # /health/runtime reports deepagents availability cleanly without secrets
        ready = client.get("/health/runtime").json()
        assert ready["status"] == "ready"
        assert ready["deepagents_available"] is True
        assert ready["runtime_engine"] == "deepagents"


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_mutation_blocked_in_readonly_mode_and_approval_replay_blocked():
    ctx = ToolRuntimeContext(
        workspace_id="ws1",
        actor_role="owner",
        allow_mutation=False,
        approved_plan_digests={"digest-1"},
    )
    from foundation.agent_runtime.tool_adapter import build_governed_tools

    tools_map = build_governed_tools(ctx)
    blocked = tools_map["execute_governed_plan_step"].invoke(
        {"plan_digest": "digest-1", "step_summary": "Mutate branch", "dry_run": False}
    )
    assert "blocked" in blocked
    assert "read-only" in blocked

    # Approved plan execution requires an atomic consumption callback; without one it fails closed.
    no_callback_ctx = ToolRuntimeContext(
        workspace_id="ws1",
        actor_role="owner",
        allow_mutation=True,
        approved_plan_digests={"digest-1"},
    )
    no_callback_tools = build_governed_tools(no_callback_ctx)
    missing = no_callback_tools["execute_governed_plan_step"].invoke(
        {"plan_digest": "digest-1", "step_summary": "Mutate branch", "dry_run": False}
    )
    assert "consumption callback is unavailable" in missing.lower()

    # Now allow mutation once with atomic consumption, then replay must be blocked.
    consumed: set[str] = set()

    def consume_once(digest: str) -> bool:
        if digest in consumed:
            return False
        consumed.add(digest)
        return True

    ctx_mut = ToolRuntimeContext(
        workspace_id="ws1",
        actor_role="owner",
        allow_mutation=True,
        approved_plan_digests={"digest-1"},
        consume_plan_fn=consume_once,
    )
    tools_mut = build_governed_tools(ctx_mut)
    first = tools_mut["execute_governed_plan_step"].invoke(
        {"plan_digest": "digest-1", "step_summary": "Mutate branch", "dry_run": False}
    )
    assert '"status": "approval_consumed_execution_not_performed"' in first
    assert '"execution_performed": false' in first
    assert '"write_execution_enabled": false' in first
    replay = tools_mut["execute_governed_plan_step"].invoke(
        {"plan_digest": "digest-1", "step_summary": "Replay branch", "dry_run": False}
    )
    assert "replay blocked" in replay.lower()
