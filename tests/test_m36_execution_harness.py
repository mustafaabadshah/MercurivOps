from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.v3.execution_workspace import (
    ExecutionWorkspaceError,
    ExecutionWorkspaceManager,
    PatchOperation,
)
from foundation.v3.verification import _dir_hashes, verify_engineering_outcome
from services.local_agent.agent import LocalAgentClient
from services.local_agent.terminal_exec import (
    CommandRequest,
    TerminalExecutionError,
    execute_governed_command,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_durable_operation_dedup_across_restart(tmp_path):
    state_file = tmp_path / "agent.json"
    a1 = LocalAgentClient(state_file=state_file)
    a1.state = {"device_id": "d1", "workspace_id": "ws1", "device_session_token": "tok"}
    res1 = a1._execute_operation(
        {"id": "op-durable-1", "operation_type": "env_inventory", "lease_expires_at": time.time() + 60},
        "normal",
        "ws1",
    )
    assert res1["status"] == "SUCCEEDED"

    # Simulate Local Agent process restart with new instance reading same SQLite ops DB
    a2 = LocalAgentClient(state_file=state_file)
    res2 = a2._execute_operation(
        {"id": "op-durable-1", "operation_type": "unsupported_op", "lease_expires_at": time.time() + 60},
        "normal",
        "ws1",
    )
    assert res2 == res1


def test_execution_workspace_git_worktree_and_patch_engine(tmp_path):
    src = tmp_path / "repo"
    src.mkdir()
    (src / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (src / ".env").write_text("SECRET=should_not_copy\n", encoding="utf-8")

    # Initialize clean git repo (without .env tracked)
    (src / ".gitignore").write_text(".env\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "config", "user.email", "ci@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "config", "user.name", "CI"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "add", "calc.py", ".gitignore"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "commit", "-m", "init"], check=True, capture_output=True)

    mgr = ExecutionWorkspaceManager(base_dir=tmp_path / "exec_base")
    ew = mgr.create_workspace(src, prefer_worktree=True)
    assert ew.mode == "git_worktree"
    assert not (tmp_path / "exec_base" / ew.exec_workspace_id / ".env").exists()

    # Stale hash must be rejected
    with pytest.raises(ExecutionWorkspaceError):
        mgr.apply_patch(
            ew.exec_workspace_id,
            [PatchOperation(path="calc.py", operation="modify", content="x=1\n", expected_base_sha256="wrong")],
        )

    # Traversal & sensitive paths rejected
    with pytest.raises(ExecutionWorkspaceError):
        mgr.apply_patch(ew.exec_workspace_id, [PatchOperation(path="../escape.py", operation="create", content="x=1")])
    with pytest.raises(ExecutionWorkspaceError):
        mgr.apply_patch(ew.exec_workspace_id, [PatchOperation(path=".env", operation="create", content="K=V")])

    # Valid multi-file patch (modify calc.py + create test_calc.py)
    base_hash = hashlib.sha256((src / "calc.py").read_bytes()).hexdigest()
    patched = mgr.apply_patch(
        ew.exec_workspace_id,
        [
            PatchOperation(path="calc.py", operation="modify", content="def add(a, b):\n    return a + b\n", expected_base_sha256=base_hash),
            PatchOperation(path="test_calc.py", operation="create", content="from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"),
        ],
    )
    assert len(patched["changed_files"]) == 2
    assert "+    return a + b" in patched["unified_diff"]
    # Original source untouched
    assert "return a - b" in (src / "calc.py").read_text(encoding="utf-8")

    mgr.cleanup_workspace(ew.exec_workspace_id)


def test_governed_terminal_security_and_independent_verifier(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "check_env.py").write_text("import os\nprint('HAS_GROQ:', 'GROQ_API_KEY' in os.environ)\n", encoding="utf-8")

    with pytest.raises(TerminalExecutionError):
        execute_governed_command(CommandRequest(executable="bash", args=[], cwd=str(ws)), allowed_root=ws)
    with pytest.raises(TerminalExecutionError):
        execute_governed_command(CommandRequest(executable="python", args=["-c", "print(1)"], cwd=str(ws)), allowed_root=ws)
    with pytest.raises(TerminalExecutionError):
        execute_governed_command(CommandRequest(executable="python", args=["a.py;whoami"], cwd=str(ws)), allowed_root=ws)
    with pytest.raises(TerminalExecutionError):
        execute_governed_command(CommandRequest(executable="python", args=["--version"], cwd=str(tmp_path)), allowed_root=ws)

    # Verify secret env scrubbing
    old_val = os.environ.get("GROQ_API_KEY")
    os.environ["GROQ_API_KEY"] = "test-secret-should-be-scrubbed"
    try:
        out = execute_governed_command(CommandRequest(executable="python", args=["check_env.py"], cwd=str(ws)), allowed_root=ws)
        assert out["exit_code"] == 0
        assert "HAS_GROQ: False" in out["stdout"]
    finally:
        if old_val is None:
            os.environ.pop("GROQ_API_KEY", None)
        else:
            os.environ["GROQ_API_KEY"] = old_val

    # Independent verifier rejects exit_code=0 when 0 tests ran
    zero_tests = verify_engineering_outcome(
        approved_files={"a.py"},
        actual_changed_files=["a.py"],
        command_result={"exit_code": 0, "timed_out": False, "stdout": "collected 0 items\n"},
        expect_tests_run=True,
    )
    assert zero_tests["verified"] is False
    assert any("zero tests" in r.lower() for r in zero_tests["reasons"])


def test_multiprocess_corrective_engineering_e2e(tmp_path):
    """End-to-end separate-process corrective engineering loop: fail -> patch -> pytest pass -> verified -> source intact."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_path = tmp_path / "m36_e2e.sqlite3"
    state_file = tmp_path / "agent_state.json"

    src = tmp_path / "buggy_app"
    src.mkdir()
    (src / "app_math.py").write_text("def mul(a, b):\n    return a + b\n", encoding="utf-8")
    (src / "test_app_math.py").write_text("from app_math import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n", encoding="utf-8")
    orig_hashes = _dir_hashes(src)

    env = os.environ.copy()
    env["MERCURIVOPS_DATABASE"] = f"sqlite:///{db_path}"
    env["MERCURIVOPS_ORIGIN"] = app_module.ORIGIN
    env.setdefault("MERCURIVOPS_ENCRYPTION_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "foundation.app:app", "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        ready = any(
            (time.sleep(0.4) or True) and (lambda: _try_ready(base_url))()
            for _ in range(30)
        )
        assert ready

        with httpx.Client(base_url=base_url, headers={"Origin": app_module.ORIGIN}, timeout=10.0) as client:
            reg = client.post("/api/v1/auth/register", json={"email": "m36e2e@example.com", "password": "correct-horse-battery-staple", "name": "M36 E2E"})
            assert reg.status_code in (200, 201)
            ws_id = client.post("/api/v1/workspaces", json={"name": "M36 E2E"}).json()["id"]
            project = "approved-patch-fixture"
            with closing(sqlite3.connect(db_path)) as seed, seed:
                seed.execute(
                    "INSERT INTO projects (id, workspace_id, name, constraints_json, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (project, ws_id, "Approved patch", "{}", 1, 1),
                )

            tok = client.post(f"/api/v1/workspaces/{ws_id}/devices/enroll/start", json={"device_name": "m36-dev"}).json()["enrollment_token"]
            enr_env = env.copy()
            enr_env["MERCURIVOPS_ENROLLMENT_TOKEN"] = tok
            assert subprocess.run(
                [sys.executable, "-m", "cli.mercurivops", "--url", base_url, "agent", "enroll", ws_id, "--state-file", str(state_file)],
                env=enr_env,
                capture_output=True,
                check=True,
            ).returncode == 0
            dev_id = json.loads(state_file.read_text(encoding="utf-8"))["device_id"]

            # 1. Read-only grant must reject mutating operations (403)
            ro_grant = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/grants",
                json={"canonical_root": str(src), "capabilities": ["READ_PROJECT"]},
            ).json()["grant_id"]
            assert client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json={"operation_type": "create_exec_workspace", "grant_id": ro_grant},
            ).status_code == 403

            # 2. Explicitly authorized execution grant
            rw_grant = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/grants",
                json={"canonical_root": str(src), "project_id": project,
                      "capabilities": ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE", "EXECUTE_APPROVED_COMMANDS"]},
            ).json()["grant_id"]

            # Create isolated execution workspace
            op_ew = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json={"operation_type": "create_exec_workspace", "grant_id": rw_grant},
            ).json()["operation_id"]

            worker = LocalAgentClient(
                api_url=base_url, state_file=state_file, allowed_roots=(src,), allow_execution=True, allow_unsandboxed_commands=True,
            )
            worker.poll_once(include_env=False)
            ew_res = client.get(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations/{op_ew}").json()
            assert ew_res["status"] == "SUCCEEDED"
            ew_id = ew_res["result"]["result"]["exec_workspace_id"]

            # Run failing pytest first
            op_fail = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json={"operation_type": "run_command", "grant_id": rw_grant, "payload": {"exec_workspace_id": ew_id, "executable": "pytest", "args": ["-q"]}},
            ).json()["operation_id"]
            worker.poll_once(include_env=False)
            fail_res = client.get(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations/{op_fail}").json()
            assert fail_res["status"] == "FAILED"
            assert fail_res["result"]["result"]["exit_code"] != 0

            # Apply corrective patch
            operations = f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations"
            sdk = f"/api/v1/workspaces/{ws_id}/connectors/invoke"
            request = {"connector_id": "local-agent", "instance_id": dev_id, "project_id": project, "mode": "plan",
                       "capability_id": "local-agent.workspace.patch", "arguments": {
                "workspace_operation_id": op_ew, "idempotency_key": "multiply-fix",
                "edits": [{"path": "app_math.py", "operation": "modify", "expected_base_sha256": orig_hashes["app_math.py"],
                           "content": "def mul(a, b):\n    return a * b\n"}],
            }}
            proposed = client.post(sdk, json=request)
            assert proposed.status_code == 200, proposed.text
            proposal = proposed.json()
            assert proposal["status"] == "PENDING"
            assert proposal["availability"] == "REQUIRES_APPROVAL" and proposal["result"] is None
            op_patch = proposal["operation_id"]
            assert worker.poll_once(include_env=False)["processed"] == []
            approval = {"operation_digest": proposal["operation_digest"]}
            assert client.post(f"{operations}/{op_patch}/approve", json={"operation_digest": "0" * 64}).status_code == 409
            with ThreadPoolExecutor(max_workers=2) as pool:
                votes = list(pool.map(lambda _: client.post(f"{operations}/{op_patch}/approve", json=approval), range(2)))
            approved = votes[0]
            assert all(vote.status_code == 200 and vote.json()["status"] == "QUEUED" for vote in votes)
            assert votes[0].json() == votes[1].json()
            assert client.post(f"{operations}/{op_patch}/approve", json=approval).json() == approved.json()
            agent_proc = subprocess.run(
                [sys.executable, "-m", "services.local_agent.agent", "--api-url", base_url,
                 "--state-file", str(state_file), "--allow-root", str(src), "--allow-execution", "--unsandboxed-commands", "--max-polls", "1"],
                capture_output=True, text=True, timeout=45, env=env,
            )
            assert agent_proc.returncode == 0, agent_proc.stderr
            patch_res = client.get(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations/{op_patch}").json()
            assert patch_res["status"] == "SUCCEEDED", patch_res
            replay = client.post(sdk, json=request).json()
            assert replay["operation_id"] == op_patch and replay["result"] == patch_res["result"]["result"]
            assert worker.poll_once(include_env=False)["processed"] == []
            for change in ({"path": "test_app_math.py"}, {"content": "def mul(a, b):\n    return 0\n"}):
                edited = {**request["arguments"], "edits": [{**request["arguments"]["edits"][0], **change}]}
                assert client.post(sdk, json={**request, "arguments": edited}).status_code == 409

            # Re-run pytest and independently verify
            conversation_id = "a" * 32
            other_conversation_id = "b" * 32
            with closing(sqlite3.connect(db_path)) as seed, seed:
                for saved_id, saved_project in ((conversation_id, project), (other_conversation_id, None)):
                    seed.execute(
                        "INSERT INTO conversations (id, workspace_id, user_id, project_id, title, updated_at) "
                        "SELECT ?, workspace_id, user_id, ?, 'Command fixture', 1 FROM members WHERE workspace_id = ?",
                        (saved_id, saved_project, ws_id),
                    )
            command = {
                "operation_type": "run_command", "grant_id": rw_grant, "conversation_id": conversation_id,
                "payload": {"workspace_operation_id": op_ew, "exec_workspace_id": ew_id,
                            "executable": "pytest", "args": ["-q"]},
            }
            assert client.post(operations, json={**command, "conversation_id": other_conversation_id}).status_code == 404
            assert client.post(operations, json={**command, "grant_id": ro_grant}).status_code == 403
            op_pass = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json=command,
            ).json()["operation_id"]
            worker.poll_once(include_env=False)
            pass_res = client.get(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations/{op_pass}").json()
            assert pass_res["status"] == "SUCCEEDED"
            conversation_commands = f"/api/v1/workspaces/{ws_id}/conversations/{conversation_id}/commands"
            with TestClient(app_module.create_app(f"sqlite:///{db_path}"), base_url=base_url,
                            cookies={app_module.COOKIE: client.cookies[app_module.COOKIE]}) as reopened:
                after_restart = reopened.get(conversation_commands)
                assert after_restart.status_code == 200
                assert after_restart.json() == [pass_res]

            ver = verify_engineering_outcome(
                approved_files={"app_math.py"},
                actual_changed_files=[c["path"] for c in patch_res["result"]["result"]["changed_files"]],
                command_result=pass_res["result"]["result"],
                expect_tests_run=True,
                source_root=src,
                expected_source_hashes=orig_hashes,
            )
            assert ver["verified"] is True
            assert ver["original_preserved"] is True
            result = patch_res["result"]["result"]
            assert "return a * b" in result["unified_diff"]
            assert result["verification"]["source_hashes"] == {"app_math.py": orig_hashes["app_math.py"]}
            data = (Path(ew_res["result"]["result"]["workspace_root"]) / "app_math.py").read_bytes()
            assert result["verification"]["post_hashes"] == {"app_math.py": hashlib.sha256(data).hexdigest()}
            assert client.post(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/grants/{rw_grant}/revoke").status_code == 200
            assert client.get(conversation_commands).json() == []
            assert client.post(sdk, json=request).status_code == 403
            capture = os.environ.get("MERCURIVOPS_M40_5_CAPTURE")
            if capture:
                Path(capture).write_text(json.dumps({
                    "operation_digest": proposal["operation_digest"], "verification": result["verification"],
                    "diff": result["unified_diff"], "original_preserved": ver["original_preserved"],
                    "identical_submission": "same operation", "conflicting_submission": 409,
                    "identical_concurrent_approval": votes[0].json() == votes[1].json(),
                    "worker_subprocess_exit": agent_proc.returncode,
                    "revoked_grant": 403, "end_state": patch_res["status"], "sdk_dispatch": True,
                }, indent=2), encoding="utf-8")
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def _try_ready(base_url: str) -> bool:
    try:
        return httpx.get(f"{base_url}/ready", timeout=1.0).status_code == 200
    except httpx.HTTPError:
        return False
