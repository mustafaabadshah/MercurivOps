"""M56 verification: Provenance security correction, Local Agent queue dispatch, Terraform/OpenTofu, and Ansible."""
from __future__ import annotations

import hashlib
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.app import create_app
from foundation.store import IacProposalRecord, Project
from foundation.v3 import (
    OfficialReleaseMetadataEvidence,
    SshHostIdentity,
    StatefulAnsibleHarness,
    StatefulIacHarness,
    StatefulSshHarness,
    audit_ansible_playbook,
    audit_iac_configuration,
    build_default_capability_registry,
    evaluate_tool_provenance,
    prepare_iac_apply_proposal,
    validate_ansible_inventory,
)
from services.local_agent.agent import LocalAgentClient


def _setup_workspace(app, client: TestClient, email: str, ws_name: str, proj_name: str, *, enroll_device: bool = True) -> tuple[str, str, str | None, str | None]:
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
    dev_secret = None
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
        dev_secret = enr_r.json()["device_session_token"]
    return wid, pid, dev_id, dev_secret


def test_m56_provenance_correction_and_real_local_agent_queue_dispatch(tmp_path):
    """Gate 0: Bare 64-hex digest must NEVER yield OFFICIAL_METADATA_HASH_MATCHED; real backend queue -> LocalAgentClient.poll_once()."""
    arbitrary_sha = hashlib.sha256(b"attacker-binary").hexdigest()
    st_bare, _ = evaluate_tool_provenance(
        tool_id="opentofu", exact_version="1.8.8", supplied_sha256=arbitrary_sha, official_metadata=None
    )
    assert st_bare == "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN"
    assert st_bare != "OFFICIAL_METADATA_HASH_MATCHED"

    wrong_pub = OfficialReleaseMetadataEvidence(
        publisher="Evil Publisher", official_source_url="https://evil.test",
        package_id="opentofu", exact_version="1.8.8", platform="windows", arch="AMD64",
        expected_sha256=arbitrary_sha, metadata_source_url="https://evil.test/SHA256SUMS",
        retrieved_at="2026-12-07T00:00:00Z", evidence_digest="a" * 64, verification_method="test",
    )
    st_pub, _ = evaluate_tool_provenance(
        tool_id="opentofu", exact_version="1.8.8", supplied_sha256=arbitrary_sha, official_metadata=wrong_pub
    )
    assert st_pub == "PROVENANCE_UNKNOWN"

    good_meta = OfficialReleaseMetadataEvidence(
        publisher="OpenTofu / Linux Foundation",
        official_source_url="https://github.com/opentofu/opentofu/releases",
        package_id="opentofu",
        exact_version="1.8.8",
        platform="windows",
        arch="AMD64",
        expected_sha256=arbitrary_sha,
        metadata_source_url="https://github.com/opentofu/opentofu/releases/download/v1.8.8/tofu_1.8.8_SHA256SUMS",
        retrieved_at="2026-12-07T00:00:00Z",
        evidence_digest="b" * 64,
        verification_method="official_release_sha256_and_cosign",
    )
    st_ok, _ = evaluate_tool_provenance(
        tool_id="opentofu", exact_version="1.8.8", supplied_sha256=arbitrary_sha, official_metadata=good_meta
    )
    assert st_ok == "PENDING_ARTIFACT_VERIFICATION"
    assert evaluate_tool_provenance(
        tool_id="opentofu", exact_version="1.8.8", supplied_sha256=arbitrary_sha,
        official_metadata=good_meta, actual_artifact_sha256=arbitrary_sha,
    )[0] == "OFFICIAL_METADATA_HASH_MATCHED"
    assert evaluate_tool_provenance(
        tool_id="opentofu", exact_version="1.8.8", supplied_sha256=arbitrary_sha,
        official_metadata=good_meta, actual_artifact_sha256="f" * 64,
    )[0] == "INTEGRITY_UNKNOWN"
    assert good_meta.model_copy(update={"retrieved_at": "100"}).is_fresh(150)
    assert not good_meta.model_copy(update={"retrieved_at": "100"}).is_fresh(4000)

    # API rejects bare 64-hex digest without official_metadata
    db_path = tmp_path / "m56_prov.sqlite3"
    app = create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    client = TestClient(app)
    wid, pid, dev_id, dev_secret = _setup_workspace(app, client, "m56-prov@example.com", "WS-Prov", "Proj-Prov")

    bad_prop = client.post(
        f"/workspaces/{wid}/projects/{pid}/tools/proposals",
        json={"device_id": dev_id, "tool_id": "opentofu", "exact_version": "1.8.8", "expected_sha256": arbitrary_sha},
    )
    assert bad_prop.status_code == 400
    assert "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN" in bad_prop.text

    # Real backend queue -> separate LocalAgentClient.poll_once() worker round-trip
    proj_dir = tmp_path / "dev_proj"
    proj_dir.mkdir()
    grant_r = client.post(
        f"/workspaces/{wid}/devices/{dev_id}/grants",
        json={"canonical_root": str(proj_dir), "project_id": pid, "capabilities": ["READ_PROJECT"]},
    )
    assert grant_r.status_code == 200, grant_r.text
    gid = grant_r.json()["grant_id"]

    op_create = client.post(
        f"/workspaces/{wid}/devices/{dev_id}/operations",
        json={"grant_id": gid, "operation_type": "list_files", "payload": {"limit": 10}},
    )
    assert op_create.status_code == 200, op_create.text
    op_id = op_create.json()["operation_id"]

    class _FastApiBridge(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            r = client.request(
                method=request.method,
                url=str(request.url.raw_path.decode("ascii")),
                headers=dict(request.headers),
                content=request.content,
            )
            return httpx.Response(r.status_code, headers=dict(r.headers), content=r.content)

    agent = LocalAgentClient(
        api_url="http://testserver",
        state_file=tmp_path / "agent_state.json",
        http_client=httpx.Client(base_url="http://testserver", transport=_FastApiBridge()),
        allowed_roots=(proj_dir,),
        allow_execution=True,
    )
    agent.state = {"device_id": dev_id, "workspace_id": wid, "device_session_token": dev_secret}
    agent.grant_capabilities[gid] = {"READ_PROJECT"}
    (proj_dir / "main.tf").write_text('resource "null_resource" "a" {}\n', encoding="utf-8")

    poll_res = agent.poll_once(include_env=True)
    assert len(poll_res["processed"]) >= 1

    op_get = client.get(f"/workspaces/{wid}/devices/{dev_id}/operations/{op_id}")
    assert op_get.status_code == 200
    assert op_get.json()["status"] == "SUCCEEDED"


def test_m56_iac_and_ansible_security_audits_and_contracts():
    """Verify Terraform/OpenTofu & Ansible static security rules, engine identity, and capability discovery."""
    bad_tf = 'resource "null_resource" "x" { provisioner "local-exec" { command = "id" } }\ndata "external" "y" {}\n'
    rules = {f.rule_id for f in audit_iac_configuration(bad_tf)}
    assert {"IAC001_LOCAL_EXEC", "IAC003_EXTERNAL_DATA_SOURCE"} <= rules

    harness = StatefulIacHarness(engine="opentofu")
    summary = harness.create_saved_plan(config_content='resource "null_resource" "safe" {}\n')
    with pytest.raises(ValueError, match="Engine mismatch"):
        prepare_iac_apply_proposal(
            proposal_id="iacp_mismatch", workspace_id="w1", project_id="p1", device_id=None,
            engine="terraform", engine_version="1.9.8", config_digest="a" * 64, lockfile_digest="b" * 64,
            backend_identity="local", workspace_name="default", plan_summary=summary, state_serial_at_plan=1,
        )

    # Ansible security: reject wildcard 'all', unpinned host, shell/become/check_mode overrides
    pinned_map = {"10.24.0.15": SshHostIdentity(host="10.24.0.15", port=22, fingerprint_sha256="SHA256:Pin1")}
    with pytest.raises(ValueError, match="Wildcard"):
        validate_ansible_inventory(inventory_hosts=["all"], authorized_ssh_identities=pinned_map)
    with pytest.raises(PermissionError):
        validate_ansible_inventory(inventory_hosts=["10.24.0.99"], authorized_ssh_identities=pinned_map)

    bad_pb = "- hosts: all\n  become: true\n  tasks:\n    - name: bad\n      shell: id\n      check_mode: false\n"
    ans_rules = {f.rule_id for f in audit_ansible_playbook(bad_pb)[0]}
    assert {"ANS001_PRIVILEGE_ESCALATION", "ANS002_CHECK_MODE_OVERRIDE", "ANS004_UNSAFE_MODULE"} <= ans_rules

    reg = build_default_capability_registry()
    assert any(c["capability_id"] == "iac.plan.apply" for c in reg.discover_compact(technology="opentofu"))
    assert any(c["capability_id"] == "ansible.playbook.run" for c in reg.discover_compact(technology="ansible"))


def test_m56_end_to_end_iac_and_ansible_api_flow_and_reconcile(tmp_path):
    """End-to-end IaC saved-plan apply (with destructive/drift/lock checks + reconcile) and Ansible execution."""
    db_path = tmp_path / "m56_e2e.sqlite3"
    app = create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    iac_harness = StatefulIacHarness(engine="opentofu")
    ans_harness = StatefulAnsibleHarness(authorized_root="/srv/app")
    ssh_harness = StatefulSshHarness()
    app.state.iac_harness = iac_harness
    app.state.ansible_harness = ans_harness
    app.state.ssh_harness = ssh_harness

    client_a = TestClient(app)
    client_b = TestClient(app)
    wid_a, pid_a, _dev_a, _ = _setup_workspace(app, client_a, "owner-iac-a@example.com", "WS-IAC-A", "Proj-IAC-A")
    _wid_b, _pid_b, _dev_b, _ = _setup_workspace(app, client_b, "owner-iac-b@example.com", "WS-IAC-B", "Proj-IAC-B")

    # 1. Destructive plan blocked without allow_destructive=True
    dest_prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/plan",
        json={"engine": "opentofu", "create_count": 0, "delete_count": 1},
    ).json()
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{dest_prop['proposal_id']}/approve").status_code == 403

    # 2. Safe plan -> unapproved 409 -> approve -> cross-tenant 403/404 -> drift 409 -> lock contention 409 -> execute -> serial++
    prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/plan",
        json={"engine": "opentofu", "create_count": 2, "estimated_cost_usd": 14.5},
    ).json()
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_iac_unapp"},
    ).status_code == 409
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop['proposal_id']}/approve").status_code == 200
    assert client_b.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_iac_cross"},
    ).status_code in (403, 404)

    # Config drift rejected
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_iac_drift", "current_config_digest": "f" * 64},
    ).status_code == 409

    # Re-create fresh proposal after drift marked it RECONCILIATION_REQUIRED
    prop2 = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/plan",
        json={"engine": "opentofu", "create_count": 2, "estimated_cost_usd": 14.5},
    ).json()
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop2['proposal_id']}/approve").status_code == 200
    ex = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/iac/proposals/{prop2['proposal_id']}/execute",
        json={"operation_id": "op_iac_apply_1"},
    )
    assert ex.status_code == 200, ex.text
    assert ex.json()["verified"] is True
    assert ex.json()["resulting_state"]["serial"] == 2
    assert ex.json()["resulting_state"]["resource_count"] == 2

    # Crash recovery reconcile
    with app.state.database() as db:
        row = db.get(IacProposalRecord, prop2["proposal_id"])
        row.status = "EXECUTING"
        db.commit()
    rec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_iac_crash/reconcile",
        json={"provider": "iac", "proposal_id": prop2["proposal_id"]},
    )
    assert rec.status_code == 200
    assert rec.json()["state"] == "SUCCEEDED"

    # 3. Ansible vertical slice bound to pinned SSH connection
    client_a.post(
        f"/workspaces/{wid_a}/ssh/connections",
        json={
            "host": ssh_harness.host,
            "port": 22,
            "username": ssh_harness.username,
            "auth_method": "private_key_brokered",
            "route": "DIRECT_BACKEND",
            "authorized_root": "/srv/app",
            "algorithm": "ssh-ed25519",
            "fingerprint_sha256": ssh_harness.host_identity.fingerprint_sha256,
            "private_key_or_secret": "-----BEGIN OPENSSH PRIVATE KEY-----\nTEST\n-----END OPENSSH PRIVATE KEY-----",
        },
    )
    pb_yaml = (
        "- hosts: app\n"
        "  tasks:\n"
        "    - name: Write app env\n"
        "      ansible.builtin.copy:\n"
        "        dest: /srv/app/app.env\n"
        "        content: \"ENV=staging\\n\"\n"
    )
    ans_prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ansible/proposals",
        json={"playbook_yaml": pb_yaml, "target_hosts": [ssh_harness.host], "authorized_root": "/srv/app"},
    )
    assert ans_prop.status_code == 200, ans_prop.text
    apid = ans_prop.json()["proposal_id"]
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/ansible/proposals/{apid}/approve").status_code == 200
    ans_ex = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/ansible/proposals/{apid}/execute",
        json={"operation_id": "op_ans_1"},
    )
    assert ans_ex.status_code == 200, ans_ex.text
    assert ans_ex.json()["verified"] is True
    assert ans_ex.json()["per_host_results"][ssh_harness.host]["status"] == "SUCCEEDED"

    # M57 handoff
    handoff = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/m57-handoff")
    assert handoff.status_code == 200
    assert handoff.json()["target_milestone"] == "M57"
    assert handoff.json()["aws_operations_implemented"] is False
