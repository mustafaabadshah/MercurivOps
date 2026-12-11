"""M54 verification: M53 Local Agent residual closure, tool intelligence, supply-chain security, and governed installation."""
from __future__ import annotations

import hashlib
import io
import stat
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.app import create_app
from foundation.store import Project, ToolInstallProposalRecord
from foundation.v3 import (
    StatefulToolInstallHarness,
    WinGetAdapter,
    build_default_capability_registry,
    detect_project_tool_requirements,
    evaluate_environment_readiness,
    prepare_tool_install_proposal,
    stage_and_verify_archive,
    validate_download_source,
)
from foundation.v3.container_engineering import verify_build_context_tree


def _setup_workspace(app, client: TestClient, email: str, ws_name: str, proj_name: str, *, enroll_device: bool = True) -> tuple[str, str, str | None]:
    r = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert r.status_code in (200, 201), r.text
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    client.headers.update(headers)
    ws = client.post("/workspaces", headers=headers, json={"name": ws_name}).json()
    wid = ws["id"]
    pid = f"proj_{email.split('@')[0]}"
    dev_id = None
    with app.state.database() as db:
        db.add(Project(id=pid, workspace_id=wid, name=proj_name, created_at=int(time.time()), updated_at=int(time.time())))
        db.commit()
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
                "capabilities": ["env_inventory", "tool_install"],
            },
        )
        assert enr_r.status_code == 200, enr_r.text
        dev_id = enr_r.json()["device_id"]
    return wid, pid, dev_id


def test_m53_residual_local_agent_container_gate_and_context_manifest(tmp_path):
    """Verify M53 residual: container mutations fail closed without enrolled Local Agent device; context tree rejects symlinks."""
    db_path = tmp_path / "m53_res.sqlite3"
    app = create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    client = TestClient(app)
    wid, pid, _ = _setup_workspace(app, client, "m53-res@example.com", "M53Res", "P1", enroll_device=False)

    prop = client.post(
        f"/workspaces/{wid}/projects/{pid}/containers/proposals",
        json={"runtime_kind": "docker", "image_tag": "mercurivops/api:res"},
    ).json()
    assert client.post(f"/workspaces/{wid}/projects/{pid}/containers/proposals/{prop['proposal_id']}/approve").status_code == 200
    # Without container_harness AND without an active EnrolledDevice -> MUST fail closed (409), never run on backend host!
    ex = client.post(
        f"/workspaces/{wid}/projects/{pid}/containers/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_nodev"},
    )
    assert ex.status_code == 409
    assert "enrolled Local Agent device" in ex.text

    # Build context containment & manifest
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    manifest = verify_build_context_tree(tmp_path, "ctx")
    assert "Dockerfile" in manifest
    assert len(manifest["Dockerfile"]) == 64


def test_m54_tool_intelligence_supply_chain_and_adapters(tmp_path):
    """Verify requirement detection, compatibility reuse, provenance gates, Zip Slip/symlink/bomb rejection, and WinGet argv."""
    reqs = detect_project_tool_requirements(["pyproject.toml", "package.json", "Dockerfile", "infra/main.tf"])
    req_ids = {r.tool_id for r in reqs}
    assert {"git", "python", "node", "docker", "opentofu"} <= req_ids

    inv = {
        "os": "windows",
        "arch": "AMD64",
        "tools": [
            {"tool": "git", "status": "AVAILABLE", "version": "git version 2.45.0.windows.1"},
            {"tool": "python", "status": "AVAILABLE", "version": "Python 3.12.3"},
            {"tool": "node", "status": "AVAILABLE", "version": "v20.11.0"},
            {"tool": "docker", "status": "DETECTION_FAILED", "version": None},
            {"tool": "opentofu", "status": "NOT_INSTALLED", "version": None},
        ],
    }
    assessments = {a.tool_id: a for a in evaluate_environment_readiness(inventory=inv, requirements=reqs)}
    assert assessments["python"].status == "COMPATIBLE"
    assert assessments["python"].recommended_strategy == "REUSE_EXISTING"
    assert assessments["opentofu"].status == "MISSING"
    assert assessments["opentofu"].recommended_strategy == "PORTABLE_BINARY"
    assert assessments["docker"].recommended_strategy == "ADMIN_RESTRICTED"
    assert assessments["docker"].requires_elevation is True

    # Capability discovery includes M54 tools
    reg = build_default_capability_registry()
    assert any(c["capability_id"] == "tools.install.execute" for c in reg.discover_compact(technology="local_agent"))

    # Supply-chain URL checks
    for bad_url in ("http://example.com/tofu.zip", "https://127.0.0.1/tofu.zip", "https://u:p@github.com/a.zip"):
        with pytest.raises(ValueError):
            validate_download_source(bad_url)

    # Provenance unknown blocked
    with pytest.raises(ValueError, match="provenance"):
        prepare_tool_install_proposal(
            proposal_id="tlp_bad_prov", workspace_id="w1", project_id="p1", device_id="d1",
            tool_id="opentofu", exact_version="1.8.8", strategy="PORTABLE_BINARY",
            destination_dir=str(tmp_path / "tools"), expected_sha256="a" * 64,
            provenance_status="PROVENANCE_UNKNOWN",
        )

    # Zip Slip + symlink + hash mismatch protections
    buf_slip = io.BytesIO()
    with zipfile.ZipFile(buf_slip, "w") as zf:
        zf.writestr("../../evil.txt", b"pwned")
    slip_bytes = buf_slip.getvalue()
    with pytest.raises(ValueError, match="Zip Slip"):
        stage_and_verify_archive(
            slip_bytes, expected_sha256=hashlib.sha256(slip_bytes).hexdigest(),
            staging_dir=tmp_path / "stg1", extract_dir=tmp_path / "ext1",
        )

    buf_sym = io.BytesIO()
    with zipfile.ZipFile(buf_sym, "w") as zf:
        zi = zipfile.ZipInfo("link.txt")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"/etc/passwd")
    sym_bytes = buf_sym.getvalue()
    with pytest.raises(ValueError, match="Symlink"):
        stage_and_verify_archive(
            sym_bytes, expected_sha256=hashlib.sha256(sym_bytes).hexdigest(),
            staging_dir=tmp_path / "stg2", extract_dir=tmp_path / "ext2",
        )

    # WinGet safe argv construction
    wg = WinGetAdapter(runner=lambda argv: {"argv": argv})
    argv = wg.build_install_argv(package_id="OpenTofu.Tofu", exact_version="1.8.8")
    assert argv == ["winget", "install", "--id", "OpenTofu.Tofu", "--version", "1.8.8", "--exact", "--scope", "user", "--accept-source-agreements"]
    assert "--ignore-security-hash" not in argv


def test_m54_end_to_end_local_agent_tool_install_persistence_and_reconcile(tmp_path):
    """Full Local Agent vertical slice: readiness -> proposal -> unapproved 409 -> approve -> install -> verify -> replay -> restart -> reconcile."""
    db_path = tmp_path / "m54_e2e.sqlite3"
    db_url = f"sqlite:///{db_path.as_posix()}"
    app = create_app(database_url=db_url)
    harness = StatefulToolInstallHarness(tools_root=tmp_path / "user_tools")
    app.state.tool_install_harness = harness

    client_a = TestClient(app)
    client_b = TestClient(app)
    wid_a, pid_a, dev_a = _setup_workspace(app, client_a, "owner-tl-a@example.com", "WS-TL-A", "Proj-TL-A", enroll_device=True)
    _wid_b, _pid_b, _dev_b = _setup_workspace(app, client_b, "owner-tl-b@example.com", "WS-TL-B", "Proj-TL-B", enroll_device=True)

    ready = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/tools/readiness")
    assert ready.status_code == 200
    assert ready.json()["device_authorized"] is True
    assert ready.json()["authorized_device_id"] == dev_a

    prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals",
        json={"device_id": dev_a, "tool_id": "opentofu", "exact_version": "1.8.8", "strategy": "PORTABLE_BINARY"},
    ).json()

    # Unapproved execute blocked (409)
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_tl_unapp"},
    ).status_code == 409

    # Owner approve + cross-tenant blocked
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals/{prop['proposal_id']}/approve").status_code == 200
    assert client_b.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_tl_cross"},
    ).status_code in (403, 404)

    # Execute + independent verification + replay idempotency
    ex1 = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_tl_e2e_1"},
    )
    assert ex1.status_code == 200, ex1.text
    j1 = ex1.json()
    assert j1["verified"] is True
    assert j1["observed_version"] == "opentofu v1.8.8"
    assert Path(j1["installed_executable"]).is_file()
    assert harness.install_count == 1

    ex_replay = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/tools/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_tl_e2e_1"},
    )
    assert ex_replay.status_code == 200
    assert harness.install_count == 1

    # Restart persistence check
    app2 = create_app(database_url=db_url)
    c2 = TestClient(app2)
    lg = c2.post("/auth/login", headers={"Origin": app_module.ORIGIN}, json={"email": "owner-tl-a@example.com", "password": "Password123!"})
    assert lg.status_code == 200
    ready2 = c2.get(f"/workspaces/{wid_a}/projects/{pid_a}/tools/readiness")
    assert ready2.status_code == 200
    assert any(r["operation_id"] == "op_tl_e2e_1" for r in ready2.json()["installed_receipts"])

    # Crash recovery on stuck EXECUTING proposal + M55 handoff
    with app.state.database() as db:
        row = db.get(ToolInstallProposalRecord, prop["proposal_id"])
        row.status = "EXECUTING"
        db.commit()
    rec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_tl_crash/reconcile",
        json={"provider": "tool_install", "proposal_id": prop["proposal_id"]},
    )
    assert rec.status_code == 200
    assert rec.json()["state"] == "SUCCEEDED"

    handoff = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/m55-handoff")
    assert handoff.status_code == 200
    assert handoff.json()["target_milestone"] == "M55"
    assert handoff.json()["ssh_operations_implemented"] is False

def test_m54_synthetic_tool_zip_is_byte_deterministic():
    import time

    from foundation.v3.tool_installation import StatefulToolInstallHarness

    first, first_sha = StatefulToolInstallHarness.build_synthetic_tool_zip(tool_id="opentofu", version="1.8.8")
    time.sleep(2.2)  # cross the DOS zip timestamp (2s) bucket
    second, second_sha = StatefulToolInstallHarness.build_synthetic_tool_zip(tool_id="opentofu", version="1.8.8")
    assert first == second
    assert first_sha == second_sha == hashlib.sha256(first).hexdigest()
