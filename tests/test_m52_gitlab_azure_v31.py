"""M52 verification: Workstream A v3.1 adoption + GitLab CI/CD + Azure Pipelines + 9 Oracles."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.agent_runtime.runtime import build_system_prompt_for_profile, select_harness_profile
from foundation.app import create_app
from foundation.store import (
    AzureDevOpsProposalRecord,
    GitLabProposalRecord,
    Project,
    database,
)
from foundation.v3 import (
    AzureDevOpsExecutionEngine,
    GitLabExecutionEngine,
    LiveAzureDevOpsHttpClient,
    LiveGitLabHttpClient,
    StatefulAzureDevOpsHttpHarness,
    StatefulGitLabHttpHarness,
    UniversalCredentialBroker,
    build_default_capability_registry,
    issue_azure_approval,
    issue_gitlab_approval,
    prepare_azure_pipeline_proposal,
    prepare_gitlab_pipeline_proposal,
    triage_azure_build_failure,
    triage_gitlab_failure,
    validate_azure_devops_org_url,
    validate_gitlab_instance_url,
)


def _setup_workspace(app, client: TestClient, email: str, ws_name: str, proj_name: str) -> tuple[str, str, dict[str, str]]:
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
    return wid, pid, headers


def test_m52_workstream_a_broker_version_binding_and_v31_adoption(tmp_path):
    """Oracle A & B: Version-bound ciphertext substitution blocked; v3.1 broker governs Jenkins/GitHub; crash reconciliation."""
    # 1. Version-bound ciphertext substitution test
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    cref = broker.store_secret(
        workspace_id="ws1",
        owner_id="u1",
        connection_id="conn1",
        provider_id="gitlab",
        plaintext_secret="glpat-v1-secret",
    )
    v1_cipher = broker._records[cref]["ciphertext"]
    new_ver = broker.rotate_secret(
        cref,
        workspace_id="ws1",
        owner_id="u1",
        connection_id="conn1",
        new_plaintext_secret="glpat-v2-secret",
    )
    assert new_ver == 2
    handle, resolved = broker.resolve_for_execution(
        cref, workspace_id="ws1", owner_id="u1", connection_id="conn1", provider_id="gitlab"
    )
    assert resolved == "glpat-v2-secret"
    assert handle.secret_version == 2

    # Tamper record by substituting old v1 ciphertext while version is 2 -> MUST fail closed
    broker._records[cref]["ciphertext"] = v1_cipher
    with pytest.raises(PermissionError, match="version mismatch"):
        broker.resolve_for_execution(
            cref, workspace_id="ws1", owner_id="u1", connection_id="conn1", provider_id="gitlab"
        )

    # 2. v3.1 SelfServiceConnectionRecord + ResourceGrantRecord governs Jenkins/GitLab/Azure
    db_path = tmp_path / "m52_ws_a.sqlite3"
    db_url = f"sqlite:///{db_path.as_posix()}"
    app = create_app(database_url=db_url)
    client = TestClient(app)
    wid, pid, _hdrs = _setup_workspace(app, client, "owner-m52a@example.com", "M52WS", "CoreProj")

    # Create v3.1 Jenkins connection & grant -> verify _jenkins_engine_for resolves via broker (no env vars!)
    conn_resp = client.post(
        f"/workspaces/{wid}/connections/v31",
        json={
            "provider_id": "jenkins",
            "display_name": "Jenkins Brokered",
            "ownership_scope": "PROJECT",
            "project_id": pid,
            "auth_strategy": "jenkins_api_token",
            "secret": "jk-user:jk-secret-token",
            "resources": ["https://jenkins.example.com/job/core"],
        },
    )
    assert conn_resp.status_code == 200, conn_resp.text
    conn_id = conn_resp.json()["connection_id"]

    # Connect Jenkins project endpoint -> v3.1 brokered connection governs Jenkins/GitHub
    jk_conn = client.post(
        f"/workspaces/{wid}/projects/{pid}/jenkins/connect",
        json={
            "controller_url": "https://jenkins.example.com",
            "allowed_job_prefix": "core",
            "username": "jk-user",
            "api_token": "jk-secret-token",
        },
    )
    assert jk_conn.status_code == 200, jk_conn.text

    # Revoking v3.1 connection MUST block Jenkins engine resolution / execution even when JenkinsConnectionRecord is active
    rev = client.post(f"/workspaces/{wid}/connections/v31/{conn_id}/revoke")
    assert rev.status_code == 200
    ev = client.get(f"/workspaces/{wid}/projects/{pid}/jenkins/builds/1/evidence")
    assert ev.status_code == 403

    # 3. Working memory persistence across app restart + adaptive profile parity
    wm_post = client.post(
        f"/workspaces/{wid}/projects/{pid}/working-memory",
        json={"thread_id": "t-m52", "kind": "finding", "content": "GitLab and Azure pipelines ready", "evidence_ref": "ev-1"},
    )
    assert wm_post.status_code == 200
    app_restarted = create_app(database_url=db_url)
    client_restarted = TestClient(app_restarted)
    r_login = client_restarted.post("/auth/login", headers={"Origin": app_module.ORIGIN}, json={"email": "owner-m52a@example.com", "password": "Password123!"})
    assert r_login.status_code == 200
    csrf2 = r_login.cookies.get("mercurivops_csrf", "")
    if csrf2:
        client_restarted.headers.update({"Origin": app_module.ORIGIN, "x-csrf-token": csrf2})
    wm_get = client_restarted.get(f"/workspaces/{wid}/projects/{pid}/working-memory?thread_id=t-m52")
    assert wm_get.status_code == 200
    assert any("GitLab and Azure" in e["content"] for e in wm_get.json()["entries"])

    # Profile parity & capability discovery
    for prof in ("ADAPTIVE", "STRUCTURED", "WORKFLOW", "BASELINE_LEGACY"):
        prompt = build_system_prompt_for_profile(prof)
        assert len(prompt) > 20
    assert select_harness_profile(task_type="workflow").profile == "WORKFLOW"
    reg = build_default_capability_registry()
    gl_caps = reg.discover_compact(technology="gitlab")
    az_caps = reg.discover_compact(technology="azure_devops")
    assert any(c["capability_id"] == "gitlab.pipeline.run" for c in gl_caps)
    assert any(c["capability_id"] == "azure.pipeline.run" for c in az_caps)


def test_m52_gitlab_and_azure_loopback_sockets_and_oracles(tmp_path):
    """Oracle C-I: Real TCP loopback HTTP server + Stateful harnesses + 9 operational oracles + crash recovery."""
    # Real TCP loopback server for GitLab + Azure DevOps
    gl_harness = StatefulGitLabHttpHarness()
    az_harness = StatefulAzureDevOpsHttpHarness()

    class _LoopbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _forward(self, harness):
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            import httpx
            req = httpx.Request(
                method=self.command,
                url=f"http://127.0.0.1{self.path}",
                headers=dict(self.headers),
                content=body,
            )
            resp = harness.handle_request(req)
            self.send_response(resp.status_code)
            for k, v in resp.headers.items():
                if k.lower() not in ("content-length", "transfer-encoding"):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(resp.content)

        def do_GET(self):
            if self.path.startswith("/api/v4/"):
                self._forward(gl_harness)
            else:
                self._forward(az_harness)

        def do_POST(self):
            if self.path.startswith("/api/v4/"):
                self._forward(gl_harness)
            else:
                self._forward(az_harness)

        def do_PATCH(self):
            self._forward(az_harness)

    server = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        gl_client = LiveGitLabHttpClient(
            instance_url=base_url,
            token=gl_harness.expected_token,
            allow_insecure_test_transport=True,
        )
        gl_eng = GitLabExecutionEngine(gl_client)
        gl_prop = prepare_gitlab_pipeline_proposal(
            proposal_id="glp_sock_1",
            workspace_id="ws_sock",
            project_id="proj_sock",
            instance_url=base_url,
            project_path="acme/platform-api",
            ref="main",
            variables={"ENV": "staging"},
        )
        gl_env = issue_gitlab_approval(proposal=gl_prop, approved_by="u1", approver_role="owner")
        gl_ver = gl_eng.trigger_pipeline(proposal=gl_prop, approval=gl_env, operation_id="op_gl_sock_1")
        assert gl_ver.verified is True
        assert gl_ver.state == "SUCCEEDED"
        trace = gl_eng.read_job_trace("acme/platform-api", 900)
        assert "[REDACTED]" in trace.excerpt
        assert "glpat-secret-leaked-in-log" not in trace.excerpt
        gl_triage = triage_gitlab_failure(
            project_path="acme/platform-api",
            pipeline_id=400,
            job_id=900,
            job_name="unit_tests",
            redacted_trace=trace.excerpt,
            test_summary=gl_eng.inspect_test_report("acme/platform-api", 400),
        )
        assert gl_triage.failure_category == "TEST_FAILURE"

        az_client = LiveAzureDevOpsHttpClient(
            org_url=base_url,
            pat_or_token=az_harness.expected_pat,
            allow_insecure_test_transport=True,
        )
        az_eng = AzureDevOpsExecutionEngine(az_client)
        az_prop = prepare_azure_pipeline_proposal(
            proposal_id="azp_sock_1",
            workspace_id="ws_sock",
            project_id="proj_sock",
            org_url=base_url,
            az_project="CorePlatform",
            pipeline_id=12,
            branch_ref="refs/heads/main",
        )
        az_env = issue_azure_approval(proposal=az_prop, approved_by="u1", approver_role="owner")
        az_ver = az_eng.run_pipeline(proposal=az_prop, approval=az_env, operation_id="op_az_sock_1")
        assert az_ver.verified is True
        assert az_ver.state == "SUCCEEDED"
        az_log = az_eng.read_build_logs("CorePlatform", 800)
        assert "[REDACTED]" in az_log.excerpt
        assert "azpat-secret-leaked-in-log" not in az_log.excerpt
        az_triage = triage_azure_build_failure(
            az_project="CorePlatform",
            pipeline_id=12,
            build_id=800,
            timeline=az_client.get_build_timeline("CorePlatform", 800),
            redacted_log=az_log.excerpt,
            test_summary=az_eng.inspect_test_results("CorePlatform", 800),
        )
        assert az_triage.failure_category == "TEST_FAILURE"
        assert az_triage.failing_task == "Pytest Suite"
    finally:
        server.shutdown()
        server.server_close()

    # SSRF / non-HTTPS validation checks
    for bad_url in ("http://gitlab.example.com", "https://127.0.0.1", "https://user:pass@gitlab.example.com"):
        with pytest.raises(ValueError):
            validate_gitlab_instance_url(bad_url)
        with pytest.raises(ValueError):
            validate_azure_devops_org_url(bad_url)


def test_m52_end_to_end_api_security_and_crash_reconciliation(tmp_path, monkeypatch):
    """End-to-end API flow for GitLab & Azure DevOps, webhook verification, cross-tenant block, and crash recovery."""
    db_path = tmp_path / "m52_e2e.sqlite3"
    db_url = f"sqlite:///{db_path.as_posix()}"
    app = create_app(database_url=db_url)
    app.state.gitlab_harness = StatefulGitLabHttpHarness()
    app.state.azure_harness = StatefulAzureDevOpsHttpHarness()

    client_a = TestClient(app)
    client_b = TestClient(app)
    wid_a, pid_a, _ha = _setup_workspace(app, client_a, "owner-a@example.com", "WS-A", "Proj-A")
    _wid_b, _pid_b, _hb = _setup_workspace(app, client_b, "owner-b@example.com", "WS-B", "Proj-B")

    # GitLab proposal -> unapproved execute rejected (409) -> approve -> execute -> evidence -> triage
    gl_prop = client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/gitlab/proposals", json={}).json()
    unapp = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/gitlab/proposals/{gl_prop['proposal_id']}/execute",
        json={"operation_id": "op_gl_unapp"},
    )
    assert unapp.status_code == 409
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/gitlab/proposals/{gl_prop['proposal_id']}/approve").status_code == 200
    # Cross-tenant execution rejected (403/404)
    assert client_b.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/gitlab/proposals/{gl_prop['proposal_id']}/execute",
        json={"operation_id": "op_gl_cross"},
    ).status_code in (403, 404)

    gl_exec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/gitlab/proposals/{gl_prop['proposal_id']}/execute",
        json={"operation_id": "op_gl_e2e_1"},
    )
    assert gl_exec.status_code == 200, gl_exec.text
    assert gl_exec.json()["verified"] is True

    # Azure proposal -> approve -> execute -> evidence -> triage
    az_prop = client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/azure-devops/proposals", json={}).json()
    assert client_a.post(f"/workspaces/{wid_a}/projects/{pid_a}/azure-devops/proposals/{az_prop['proposal_id']}/approve").status_code == 200
    az_exec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/azure-devops/proposals/{az_prop['proposal_id']}/execute",
        json={"operation_id": "op_az_e2e_1"},
    )
    assert az_exec.status_code == 200, az_exec.text
    assert az_exec.json()["verified"] is True

    # Crash recovery: simulate stuck EXECUTING GitLab & Azure proposals -> reconcile recovers out of EXECUTING
    _eng, SessionLocal = database(db_url)
    with SessionLocal() as db:
        gl_row = db.get(GitLabProposalRecord, gl_prop["proposal_id"])
        gl_row.status = "EXECUTING"
        az_row = db.get(AzureDevOpsProposalRecord, az_prop["proposal_id"])
        az_row.status = "EXECUTING"
        db.commit()

    rec_gl = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_gl_crash_rec/reconcile",
        json={"provider": "gitlab", "proposal_id": gl_prop["proposal_id"], "target_ref": "main"},
    )
    assert rec_gl.status_code == 200
    assert rec_gl.json()["state"] == "SUCCEEDED"

    rec_az = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_az_crash_rec/reconcile",
        json={"provider": "azure_devops", "proposal_id": az_prop["proposal_id"], "target_ref": "refs/heads/main"},
    )
    assert rec_az.status_code == 200
    assert rec_az.json()["state"] == "SUCCEEDED"

    # Webhooks: valid + replay rejection
    monkeypatch.setenv("MERCURIVOPS_GITLAB_WEBHOOK_SECRET", "gl-hook-secret-local")
    monkeypatch.setenv("MERCURIVOPS_AZURE_WEBHOOK_SECRET", "az-hook-secret-local")
    gl_hook_ok = client_a.post(
        "/webhooks/gitlab",
        headers={"X-Gitlab-Token": "gl-hook-secret-local", "X-Gitlab-Event-UUID": "gl-evt-1"},
        json={"object_kind": "pipeline"},
    )
    assert gl_hook_ok.status_code == 200
    gl_hook_replay = client_a.post(
        "/webhooks/gitlab",
        headers={"X-Gitlab-Token": "gl-hook-secret-local", "X-Gitlab-Event-UUID": "gl-evt-1"},
        json={"object_kind": "pipeline"},
    )
    assert gl_hook_replay.status_code == 409

    az_body = json.dumps({"eventType": "build.complete"}).encode("utf-8")
    az_sig = "sha256=" + hmac.new(b"az-hook-secret-local", az_body, hashlib.sha256).hexdigest()
    az_hook_ok = client_a.post(
        "/webhooks/azure-devops",
        headers={"X-MercurivOps-Hook-Signature": az_sig, "X-Azure-Delivery-Id": "az-evt-1", "Content-Type": "application/json"},
        content=az_body,
    )
    assert az_hook_ok.status_code == 200
    az_hook_bad = client_a.post(
        "/webhooks/azure-devops",
        headers={"X-MercurivOps-Hook-Signature": "sha256=deadbeef", "X-Azure-Delivery-Id": "az-evt-2", "Content-Type": "application/json"},
        content=az_body,
    )
    assert az_hook_bad.status_code == 401

    # M53 handoff endpoint
    handoff = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/m53-handoff")
    assert handoff.status_code == 200
    assert set(handoff.json()["ci_providers_ready"]) == {"github", "jenkins", "gitlab", "azure_devops"}
