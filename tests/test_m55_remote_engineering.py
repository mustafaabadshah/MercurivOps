"""M55 verification: M53/M54 Local Agent & provenance residuals, SSH security, OpenSSH adapter, and remote engineering."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.app import create_app
from foundation.store import Project, SshProposalRecord
from foundation.v3 import (
    ConnectedDevice,
    DirectoryGrant,
    LiveOpenSSHAdapter,
    SshHostIdentity,
    StatefulSshHarness,
    StatefulToolInstallHarness,
    build_default_capability_registry,
    build_typed_remote_command,
    redact_ssh_output,
    validate_remote_path,
    validate_ssh_destination,
    verify_pinned_host_key,
)
from services.local_agent.agent import LocalAgentClient


def _setup_workspace(app, client: TestClient, email: str, ws_name: str, proj_name: str, *, enroll_device: bool = True) -> tuple[str, str, str | None]:
    r = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert r.status_code in (200, 201), r.text
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    client.headers.update(headers)
    ws = client.post("/workspaces", headers=headers, json={"name": ws_name}).json()
    wid = ws["id"]
    pid = f"proj_{email.split('@')[0]}"
    with app.state.database() as db:
        db.add(Project(id=pid, workspace_id=wid, name=proj_name, created_at=int(time.time()), updated_at=int(time.time())))
        db.commit()
    dev_id = None
    if enroll_device:
        tok_r = client.post(f"/workspaces/{wid}/devices/enroll/start", headers=headers, json={"device_name": "win-dev-box"})
        assert tok_r.status_code == 200, tok_r.text
        enr_r = client.post(
            f"/workspaces/{wid}/devices/enroll/complete",
            headers=headers,
            json={
                "enrollment_token": tok_r.json()["enrollment_token"],
                "display_name": "win-dev-box",
                "os_family": "windows",
                "arch": "AMD64",
                "agent_version": "0.35.0",
                "capabilities": ["env_inventory", "tool_install", "container_op"],
            },
        )
        assert enr_r.status_code == 200, enr_r.text
        dev_id = enr_r.json()["device_id"]
    return wid, pid, dev_id


def test_m53_m54_residual_device_worker_execution_and_server_provenance(tmp_path):
    """Verify M53/M54 residuals: real LocalAgentClient executes container_op & tool_install; server computes provenance."""
    # 1. Real LocalAgentClient device-side execution
    root = tmp_path / "proj_root"
    root.mkdir()
    (root / "Dockerfile").write_text("FROM python:3.12-slim\nUSER app\n", encoding="utf-8")

    agent = LocalAgentClient(
        state_file=tmp_path / "agent_state.json",
        allowed_roots=(root,),
        allow_execution=True,
    )
    agent.state = {"device_id": "dev_local_1", "workspace_id": "ws1"}
    agent.sandbox.enroll_device(
        ConnectedDevice(
            device_id="dev_local_1",
            workspace_id="ws1",
            user_id="u1",
            display_name="win-dev-box",
            hostname="win-dev-box",
            os_family="windows",
            arch="AMD64",
            agent_version="0.35.0",
            status="enrolled",
        )
    )
    agent.sandbox.register_grant(
        DirectoryGrant(
            grant_id="gr_1",
            device_id="dev_local_1",
            workspace_id="ws1",
            canonical_root=str(root),
            expires_at=int(time.time()) + 3600,
            revision=1,
        )
    )
    # Without EXECUTE_APPROVED_COMMANDS -> MUST block
    blocked_res = agent._execute_operation(
        {
            "id": "op_dev_blk",
            "operation_type": "container_op",
            "grant_id": "gr_1",
            "lease_expires_at": time.time() + 120,
            "payload": {"action": "inspect_runtime", "context_path": "."},
        },
        kill_switch_state="normal",
        workspace_id="ws1",
    )
    assert blocked_res["status"] == "BLOCKED"

    # Grant EXECUTE_APPROVED_COMMANDS -> device executes container_op and tool_install
    agent.grant_capabilities["gr_1"] = {"READ_PROJECT", "EXECUTE_APPROVED_COMMANDS"}
    cnt_res = agent._execute_operation(
        {
            "id": "op_dev_cnt",
            "operation_type": "container_op",
            "grant_id": "gr_1",
            "lease_expires_at": time.time() + 120,
            "payload": {"action": "inspect_runtime", "context_path": "."},
        },
        kill_switch_state="normal",
        workspace_id="ws1",
    )
    assert cnt_res["status"] == "SUCCEEDED"
    assert "Dockerfile" in cnt_res["result"]["context_manifest"]

    archive_bytes, real_sha = StatefulToolInstallHarness.build_synthetic_tool_zip(tool_id="opentofu", version="1.8.8")
    tl_res = agent._execute_operation(
        {
            "id": "op_dev_tool",
            "operation_type": "tool_install",
            "grant_id": "gr_1",
            "lease_expires_at": time.time() + 120,
            "payload": {
                "tool_id": "opentofu",
                "exact_version": "1.8.8",
                "expected_sha256": real_sha,
                "archive_hex": archive_bytes.hex(),
                "tools_root": str(tmp_path / "device_tools"),
            },
        },
        kill_switch_state="normal",
        workspace_id="ws1",
    )
    assert tl_res["status"] == "SUCCEEDED"
    assert tl_res["result"]["executed_on_device"] == "dev_local_1"
    assert Path(tl_res["result"]["executable_path"]).is_file()

    # 2. Server-side provenance computation: client cannot self-declare PUBLISHER_SIGNATURE_VERIFIED
    db_path = tmp_path / "m54_prov.sqlite3"
    app = create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    app.state.tool_install_harness = StatefulToolInstallHarness(tools_root=tmp_path / "srv_tools")
    client = TestClient(app)
    wid, pid, dev_id = _setup_workspace(app, client, "m54-prov@example.com", "WS-Prov", "Proj-Prov")
    prop = client.post(
        f"/workspaces/{wid}/projects/{pid}/tools/proposals",
        json={
            "device_id": dev_id,
            "tool_id": "opentofu",
            "exact_version": "1.8.8",
            "strategy": "PORTABLE_BINARY",
            "provenance_status": "PUBLISHER_SIGNATURE_VERIFIED",
        },
    )
    assert prop.status_code == 200
    assert prop.json()["provenance_status"] == "PENDING_ARTIFACT_VERIFICATION"


def test_m55_ssh_security_host_key_path_command_and_openssh_argv(tmp_path):
    """Verify strict host-key verification, destination policy, path/command injection blocks, and OpenSSH flags."""
    pinned = SshHostIdentity(
        host="203.0.113.10", port=22, algorithm="ssh-ed25519",
        fingerprint_sha256="SHA256:TrustedKey123", public_key_line="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITrusted",
    )
    ok, _ = verify_pinned_host_key(pinned=pinned, presented=pinned)
    assert ok is True

    changed = pinned.model_copy(update={"fingerprint_sha256": "SHA256:AttackerKey999"})
    ok_bad, msg_bad = verify_pinned_host_key(pinned=pinned, presented=changed)
    assert ok_bad is False
    assert "CHANGED" in msg_bad

    # Direct backend blocks private/loopback/metadata IPs
    for bad_host in ("127.0.0.1", "localhost", "169.254.169.254", "10.0.0.5", "metadata.google.internal"):
        with pytest.raises(ValueError):
            validate_ssh_destination(bad_host, 22, route="DIRECT_BACKEND")
    # Local Agent route permits private host
    h, p = validate_ssh_destination("10.0.0.5", 22, route="LOCAL_AGENT")
    assert (h, p) == ("10.0.0.5", 22)

    # Path containment & injection blocks
    for bad_path in ("/etc/shadow", "/srv/app/../../etc/passwd", "/srv/app/.ssh/authorized_keys", "foo; rm -rf /"):
        with pytest.raises(ValueError):
            validate_remote_path("/srv/app", bad_path)

    with pytest.raises(ValueError):
        build_typed_remote_command(operation_id="ssh.service.inspect", authorized_root="/srv/app", args={"service_name": "api; id"})
    with pytest.raises(ValueError):
        build_typed_remote_command(operation_id="execute_any_ssh_command", authorized_root="/srv/app", args={})

    # OpenSSH CLI hardened flags
    adapter = LiveOpenSSHAdapter()
    argv = adapter.build_ssh_argv(
        host_identity=pinned,
        username="deploy",
        remote_command="uname -sm && id -un",
        known_hosts_file=tmp_path / "kh",
    )
    assert "StrictHostKeyChecking=yes" in argv
    assert "ForwardAgent=no" in argv
    assert "ForwardX11=no" in argv
    assert "PermitLocalCommand=no" in argv
    assert "ClearAllForwardings=yes" in argv

    # Secret redaction
    raw_out = "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET\n-----END OPENSSH PRIVATE KEY-----\nSSH_PASSPHRASE=abc\n"
    cleaned, count, _ = redact_ssh_output(raw_out)
    assert count >= 2
    assert "SECRET" not in cleaned
    assert "abc" not in cleaned

    # Capability discovery
    reg = build_default_capability_registry()
    assert any(c["capability_id"] == "ssh.environment.discover" for c in reg.discover_compact(technology="ssh"))
    assert any(c["capability_id"] == "ssh.file.write" for c in reg.discover_compact(technology="ssh"))


def test_m55_end_to_end_ssh_connection_inspect_write_revoke_and_reconcile(tmp_path):
    """Full governed SSH vertical slice: pin host key -> inspect -> propose -> approve -> write -> read-back verify -> revoke -> reconcile."""
    db_path = tmp_path / "m55_e2e.sqlite3"
    app = create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    harness = StatefulSshHarness()
    app.state.ssh_harness = harness

    client_a = TestClient(app)
    client_b = TestClient(app)
    wid_a, pid_a, dev_a = _setup_workspace(app, client_a, "owner-ssh-a@example.com", "WS-SSH-A", "Proj-SSH-A")
    _wid_b, _pid_b, _dev_b = _setup_workspace(app, client_b, "owner-ssh-b@example.com", "WS-SSH-B", "Proj-SSH-B")

    # Onboard SSH connection via LOCAL_AGENT route bound to dev_a and pinned host key
    conn_r = client_a.post(
        f"/workspaces/{wid_a}/ssh/connections",
        json={
            "host": harness.host,
            "port": 22,
            "username": harness.username,
            "auth_method": "private_key_brokered",
            "route": "LOCAL_AGENT",
            "device_id": dev_a,
            "authorized_root": "/srv/app",
            "algorithm": "ssh-ed25519",
            "fingerprint_sha256": harness.host_identity.fingerprint_sha256,
            "public_key_line": harness.host_identity.public_key_line,
            "private_key_or_secret": "-----BEGIN OPENSSH PRIVATE KEY-----\nTEST\n-----END OPENSSH PRIVATE KEY-----",
        },
    )
    assert conn_r.status_code == 200, conn_r.text
    cid = conn_r.json()["connection_id"]

    # Bounded read-only inspection + secret-redacted service logs
    env_r = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/inspect",
        json={"connection_id": cid, "operation_id": "ssh.environment.discover"},
    )
    assert env_r.status_code == 200
    assert env_r.json()["environment"]["os"] == "linux"

    svc_r = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/inspect",
        json={"connection_id": cid, "operation_id": "ssh.service.inspect", "args": {"service_name": "mercurivops-api.service"}},
    )
    assert svc_r.status_code == 200
    assert "[REDACTED]" in svc_r.json()["output"]
    assert "super-secret-passphrase-leaked" not in svc_r.json()["output"]

    # Remote write proposal -> unapproved 409 -> approve -> cross-tenant blocked -> execute -> read-back SHA-256 -> replay
    prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals",
        json={"connection_id": cid, "operation_id": "ssh.file.write", "args": {"path": "release.txt", "content": "v1.0.0\n"}},
    ).json()
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_ssh_unapp"},
    ).status_code == 409

    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals/{prop['proposal_id']}/approve").status_code == 200
    assert client_b.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_ssh_cross"},
    ).status_code in (403, 404)

    ex = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_ssh_write_1"},
    )
    assert ex.status_code == 200, ex.text
    expected_sha = hashlib.sha256(b"v1.0.0\n").hexdigest()
    assert ex.json()["verified"] is True
    assert ex.json()["verified_sha256"] == expected_sha
    assert harness.exec_count == 1

    # Replay does not re-execute
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_ssh_write_1"},
    ).status_code == 200
    assert harness.exec_count == 1

    # Crash recovery reconcile on stuck EXECUTING SSH proposal
    with app.state.database() as db:
        row = db.get(SshProposalRecord, prop["proposal_id"])
        row.status = "EXECUTING"
        db.commit()
    rec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_ssh_crash/reconcile",
        json={"provider": "ssh", "proposal_id": prop["proposal_id"]},
    )
    assert rec.status_code == 200
    assert rec.json()["state"] == "SUCCEEDED"

    # Revoking SSH connection blocks subsequent inspect & execute (403)
    assert client_a.post(f"/workspaces/{wid_a}/ssh/connections/{cid}/revoke").status_code == 200
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ssh/inspect",
        json={"connection_id": cid, "operation_id": "ssh.environment.discover"},
    ).status_code == 403

    # M56 handoff
    handoff = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/m56-handoff")
    assert handoff.status_code == 200
    assert handoff.json()["target_milestone"] == "M56"
    assert handoff.json()["iac_operations_implemented"] is False
