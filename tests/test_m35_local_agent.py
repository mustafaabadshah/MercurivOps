from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time

import httpx
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from services.local_agent.agent import LocalAgentClient
from services.local_agent.env_inventory import collect_environment_inventory


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_environment_inventory_allowlist_and_unsupported():
    inv = collect_environment_inventory(include_tools=("python", "git", "rm_rf_evil"))
    by_tool = {t["tool"]: t for t in inv["tools"]}
    assert by_tool["python"]["status"] == "AVAILABLE"
    assert by_tool["rm_rf_evil"]["status"] == "UNSUPPORTED"
    assert inv["cpu_count"] >= 1


def test_enrollment_replay_cross_workspace_and_halt_security(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'm35_sec.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "m35sec@example.com", "password": "correct-horse-battery-staple", "name": "M35 Sec"},
        )
        assert reg.status_code in (200, 201)
        ws1 = client.post("/workspaces", json={"name": "WS1"}).json()["id"]
        assert client.put(f"/workspaces/{ws1}/model", json={"provider": "local"}).status_code == 200
        ws2 = client.post("/workspaces", json={"name": "WS2"}).json()["id"]
        assert client.put(f"/workspaces/{ws2}/model", json={"provider": "local"}).status_code == 200

        start = client.post(f"/workspaces/{ws1}/devices/enroll/start", json={"device_name": "dev-a"}).json()
        tok = start["enrollment_token"]

        # Cross-workspace enrollment must fail
        cross = client.post(
            f"/workspaces/{ws2}/devices/enroll/complete",
            json={"enrollment_token": tok, "display_name": "dev-a", "os_family": "windows", "arch": "amd64", "agent_version": "0.35.0", "capabilities": []},
        )
        assert cross.status_code == 401

        # First valid completion succeeds
        ok = client.post(
            f"/workspaces/{ws1}/devices/enroll/complete",
            json={"enrollment_token": tok, "display_name": "dev-a", "os_family": "windows", "arch": "amd64", "agent_version": "0.35.0", "capabilities": ["read_file"]},
        )
        assert ok.status_code == 200
        dev_id = ok.json()["device_id"]

        # Replay of consumed token fails with 409
        replay = client.post(
            f"/workspaces/{ws1}/devices/enroll/complete",
            json={"enrollment_token": tok, "display_name": "dev-a", "os_family": "windows", "arch": "amd64", "agent_version": "0.35.0", "capabilities": []},
        )
        assert replay.status_code == 409

        # Forged bearer token on heartbeat rejected
        bad_hb = client.post(f"/devices/{dev_id}/heartbeat", headers={"Authorization": "Bearer forged-tok"}, json={})
        assert bad_hb.status_code == 401

        # Emergency halt blocks queueing local operations
        assert client.put(f"/workspaces/{ws1}/control", json={"kill_switch_state": "emergency_halt", "max_autonomy": "L0"}).status_code == 200
        halted_op = client.post(f"/workspaces/{ws1}/devices/{dev_id}/operations", json={"operation_type": "env_inventory"})
        assert halted_op.status_code == 423


def test_local_agent_duplicate_and_expired_lease_handling(tmp_path):
    agent = LocalAgentClient(state_file=tmp_path / "agent.json")
    agent.state = {"device_id": "d1", "workspace_id": "ws1", "device_session_token": "tok"}
    expired = agent._execute_operation(
        {"id": "op-exp", "operation_type": "env_inventory", "lease_expires_at": time.time() - 10},
        "normal",
        "ws1",
    )
    assert expired["status"] == "EXPIRED"

    first = agent._execute_operation(
        {"id": "op-dup", "operation_type": "env_inventory", "lease_expires_at": time.time() + 60},
        "normal",
        "ws1",
    )
    assert first["status"] == "SUCCEEDED"
    # Mutating operation_type on duplicate ID must return cached first result without re-running
    second = agent._execute_operation(
        {"id": "op-dup", "operation_type": "unsupported_write", "lease_expires_at": time.time() + 60},
        "normal",
        "ws1",
    )
    assert second == first


def test_deep_agent_local_environment_tool():
    ctx_ok = ToolRuntimeContext(
        workspace_id="ws1",
        local_devices=[{"id": "d1", "display_name": "win-laptop", "status": "online", "environment": {"os": "windows"}}],
    )
    res_ok = json.loads(build_governed_tools(ctx_ok)["discover_local_environment"].invoke({}))
    assert res_ok["status"] == "ok"
    assert res_ok["devices"][0]["display_name"] == "win-laptop"

    ctx_halt = ToolRuntimeContext(workspace_id="ws1", kill_switch_state="emergency_halt")
    res_halt = json.loads(build_governed_tools(ctx_halt)["discover_local_environment"].invoke({}))
    assert res_halt["status"] == "blocked"


def test_multiprocess_local_agent_e2e_lifecycle(tmp_path):
    """Run real uvicorn control plane and standalone Local Agent in separate OS processes."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_path = tmp_path / "m35_e2e.sqlite3"
    state_file = tmp_path / "local-agent-state.json"

    proj_dir = tmp_path / "demo_local_app"
    proj_dir.mkdir()
    (proj_dir / "README.md").write_text("# Local Demo App\n", encoding="utf-8")
    (proj_dir / "Dockerfile").write_text("FROM python:3.12-slim\nUSER app\n", encoding="utf-8")
    (proj_dir / "requirements.txt").write_text("fastapi\npytest\n", encoding="utf-8")
    (proj_dir / ".env").write_text("SECRET_KEY=do_not_leak\n", encoding="utf-8")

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
        # Wait for /ready
        ready = False
        for _ in range(30):
            try:
                if httpx.get(f"{base_url}/ready", timeout=1.0).status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        assert ready, "Control plane subprocess did not become ready"

        with httpx.Client(base_url=base_url, headers={"Origin": app_module.ORIGIN}, timeout=10.0) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "e2e@example.com", "password": "correct-horse-battery-staple", "name": "E2E Owner"},
            )
            assert reg.status_code in (200, 201)
            ws_id = client.post("/api/v1/workspaces", json={"name": "M35 E2E"}).json()["id"]
            assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200

            start_res = client.post(f"/api/v1/workspaces/{ws_id}/devices/enroll/start", json={"device_name": "win-e2e"}).json()
            enroll_env = env.copy()
            enroll_env["MERCURIVOPS_ENROLLMENT_TOKEN"] = start_res["enrollment_token"]

            # Subprocess 2: enroll via CLI
            cli_enr = subprocess.run(
                [sys.executable, "-m", "cli.mercurivops", "--url", base_url, "agent", "enroll", ws_id, "--name", "win-e2e", "--state-file", str(state_file)],
                env=enroll_env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert cli_enr.returncode == 0, cli_enr.stderr
            dev_id = json.loads(cli_enr.stdout)["device_id"]

            # Grant directory and queue snapshot operation
            grant_id = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/grants",
                json={"canonical_root": str(proj_dir)},
            ).json()["grant_id"]
            op_id = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json={"operation_type": "snapshot", "grant_id": grant_id},
            ).json()["operation_id"]

            # Subprocess 3: standalone Local Agent polls once and uploads snapshot + env inventory
            worker = subprocess.run(
                [sys.executable, "-m", "services.local_agent.agent", "--api-url", base_url, "--state-file", str(state_file),
                 "--allow-root", str(proj_dir), "--max-polls", "1"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert worker.returncode == 0, worker.stderr

            op_state = client.get(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations/{op_id}").json()
            assert op_state["status"] == "SUCCEEDED"
            snap_paths = [item["path"] for item in op_state["result"]["result"]["snapshot"]]
            assert "Dockerfile" in snap_paths
            assert ".env" not in snap_paths

            # Verify local project persisted and usable in chat
            projs = client.get(f"/api/v1/workspaces/{ws_id}/projects").json()
            local_proj = next(p for p in projs if p["name"].startswith("local:"))
            chat_res = client.post(
                f"/api/v1/workspaces/{ws_id}/chat",
                json={"question": "Analyze local Dockerfile and installed tools", "project_id": local_proj["id"], "mode": "ask"},
            )
            assert chat_res.status_code == 200
            assert "Dockerfile" in chat_res.text

            # Revoke grant and verify new operation rejected
            assert client.post(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/grants/{grant_id}/revoke").status_code == 200
            blocked_op = client.post(
                f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/operations",
                json={"operation_type": "snapshot", "grant_id": grant_id},
            )
            assert blocked_op.status_code == 409

            # Revoke device and verify worker heartbeat fails with 401
            assert client.post(f"/api/v1/workspaces/{ws_id}/devices/{dev_id}/revoke").status_code == 200
            worker2 = subprocess.run(
                [sys.executable, "-m", "services.local_agent.agent", "--api-url", base_url, "--state-file", str(state_file), "--max-polls", "1"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert worker2.returncode != 0
    finally:
        proc.terminate()
        proc.wait(timeout=5)
