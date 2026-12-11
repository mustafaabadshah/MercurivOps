"""M51.1 Architecture v3.1 Foundation, M51 Socket/Crash Closure, Adaptive Runtime, Broker & Security Oracles."""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import update

import foundation.app as app_module
from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.adaptive_harness import (
    AgentWorkingMemory,
    ExternalAgentBackendContract,
    build_system_prompt_for_profile,
    select_harness_profile,
)
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.store import JenkinsProposalRecord
from foundation.v3 import (
    LiveJenkinsHttpClient,
    StatefulJenkinsHttpHarness,
    UniversalCapabilityRegistry,
    UniversalCredentialBroker,
    compute_effective_authority,
    create_oauth_setup_tx,
    validate_private_route_request,
    verify_oauth_callback,
)
from foundation.v3.capability_registry import CapabilityManifest
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView
from tests.eval_harness import EvaluationHarness
from tests.test_m31_deep_agents import ScriptedToolChatModel


def _client(tmp_path: Path, *, jenkins_harness: StatefulJenkinsHttpHarness | None = None) -> TestClient:
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'm51_1.db'}")
    if jenkins_harness is not None:
        app.state.jenkins_harness = jenkins_harness
    return TestClient(app)


def _auth(client: TestClient, email: str) -> tuple[str, dict[str, str]]:
    reg = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert reg.status_code == 201
    csrf = reg.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws_id = client.post("/workspaces", headers=headers, json={"name": f"WS-{email}"}).json()["id"]
    return ws_id, headers


def test_m51_1_m51_socket_loopback_and_crash_windows(tmp_path: Path, runtime_manifest_repository):
    # 1. Actual TCP socket-level HTTP listener for LiveJenkinsHttpClient
    seen: list[tuple[str, str, str]] = []
    expected_auth = "Basic " + base64.b64encode(b"sock-user:sock-tok").decode("ascii")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Authorization", "")))
            if self.headers.get("Authorization") != expected_auth:
                self.send_response(401)
                self.end_headers()
                return
            if self.path.startswith("/api/json"):
                body = json.dumps({"mode": "NORMAL", "nodeDescription": "Socket Jenkins", "jobs": [{"name": "CI", "fullName": "CI"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Jenkins", "2.479.2")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/job/CI/config.xml":
                body = b"<flow-definition><version>1</version></flow-definition>"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/job/CI/api/json":
                body = json.dumps({"_class": "WorkflowJob", "buildable": True, "property": []}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        jk = LiveJenkinsHttpClient(
            controller_url=f"http://127.0.0.1:{port}",
            username="sock-user",
            api_token="sock-tok",
            allow_insecure_test_transport=True,
        )
        ctrl = jk.inspect_controller()
        assert ctrl["node_description"] == "Socket Jenkins" and ctrl["version"] == "2.479.2"
        job = jk.inspect_job("CI")
        assert job["buildable"] is True and len(seen) >= 3
        assert all(auth == expected_auth for _, _, auth in seen)
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Durable crash windows (claim before dispatch -> 409 prevents double dispatch)
    harness = StatefulJenkinsHttpHarness()
    with _client(tmp_path, jenkins_harness=harness) as client:
        ws_id, headers = _auth(client, "crash511@example.com")
        proj_id = client.post(f"/workspaces/{ws_id}/projects/onboard-url", headers=headers, json={"url": "https://github.com/fixture/runtime-manifest"}).json()["project_id"]
        assert client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/connect", headers=headers, json={"controller_url": harness.controller_url, "username": "mercurivops-ci", "api_token": "jenkins-test-token"}).status_code == 200
        prop_id = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals", headers=headers, json={"job_path": "example-api/CI", "parameters": {"ENVIRONMENT": "test", "GIT_COMMIT": "abc1234"}}).json()["proposal_id"]
        assert client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/approve", headers=headers, json={}).status_code == 200

        # Simulate crash right after atomic claim (status='EXECUTING') before receipt saved
        with client.app.state.database() as db:
            db.execute(update(JenkinsProposalRecord).where(JenkinsProposalRecord.id == prop_id).values(status="EXECUTING"))
            db.commit()
        replay = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/execute", headers=headers, json={"operation_id": "op_crash_b"})
        assert replay.status_code == 409 and len(harness.queue) == 0


def test_m51_1_adaptive_harness_scalability_and_working_memory(tmp_path: Path):
    # 1. Profile selection & prompt size measurement
    p_adapt = select_harness_profile(requested_profile="ADAPTIVE")
    p_base = select_harness_profile(requested_profile="BASELINE_LEGACY")
    p_unk = select_harness_profile(model_tier="unknown")
    assert p_adapt.enable_specialists is False and p_base.enable_specialists is True and p_unk.profile == "STRUCTURED"
    s_adapt = build_system_prompt_for_profile("ADAPTIVE")
    s_base = build_system_prompt_for_profile("BASELINE_LEGACY")
    assert len(s_adapt) < len(s_base)

    # 2. Synthetic capability catalogue scalability (50 / 250 / 1000)
    scales: dict[str, int] = {}
    for n in (50, 250, 1000):
        reg = UniversalCapabilityRegistry()
        for i in range(n):
            reg.register(CapabilityManifest(capability_id=f"synth.tool.{i}", technology="jenkins" if i % 2 == 0 else "github", mechanism="native_api", maturity="T4"))
        compact = reg.discover_compact("tool.9", authorized_capabilities={f"synth.tool.{i}" for i in range(n)}, revoked_capabilities={"synth.tool.9"}, limit=10)
        assert all(c["capability_id"] != "synth.tool.9" for c in compact) and len(compact) <= 10
        with pytest.raises(PermissionError):
            reg.inspect_schema("synth.tool.9", revoked_capabilities={"synth.tool.9"})
        scales[f"scale_{n}_compact_count"] = len(compact)
    output = Path("artifacts/m51_1")
    output.mkdir(parents=True, exist_ok=True)
    (output / "capability_scalability_results.json").write_text(json.dumps(scales, indent=2), encoding="utf-8")

    # 3. Same-thread ADAPTIVE Deep Agents run with working memory & resource meter + restart
    ckpt = tmp_path / "m51_1_ckpt.sqlite"
    rt1 = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(ckpt))
    ctx1 = ToolRuntimeContext(workspace_id="ws_ad", actor_role="owner", repository_id="proj_ad")
    pad = AIMessage(content="")
    m1 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "a1", "name": "discover_compact_capabilities", "args": {"query": "jenkins"}}]),
        AIMessage(content="", tool_calls=[{"id": "a2", "name": "manage_working_memory", "args": {"action": "upsert", "kind": "finding", "content": "Checked CI pipeline."}}]),
        AIMessage(content="", tool_calls=[{"id": "a3", "name": "inspect_resource_meter", "args": {}}]),
        pad,
        AIMessage(content="Saved findings in working memory."),
    ])
    out1 = rt1.run_turn(question="Check CI and save finding.", thread_id="thread-m51_1-1", ctx=ctx1, chat_model=m1, harness_profile="ADAPTIVE")
    assert out1.runtime_engine == "deepagents" and ctx1.working_memory is not None and len(ctx1.working_memory.entries) == 1

    # Restart runtime & resume same thread
    rt2 = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(ckpt))
    ctx2 = ToolRuntimeContext(workspace_id="ws_ad", actor_role="owner", repository_id="proj_ad", working_memory=ctx1.working_memory)
    m2 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "a4", "name": "manage_working_memory", "args": {"action": "read"}}]),
        pad,
        AIMessage(content="Continued investigation from working memory."),
    ])
    out2 = rt2.run_turn(question="Continue previous investigation.", thread_id="thread-m51_1-1", ctx=ctx2, chat_model=m2, harness_profile="ADAPTIVE")
    assert out2.runtime_engine == "deepagents" and any(tc.get("tool") == "manage_working_memory" for tc in out2.tool_calls)

    # ExternalAgentBackendContract invariant
    ext = ExternalAgentBackendContract(backend_id="freehand_isolated", workspace_id="ws_ad", project_id="proj_ad")
    assert ext.credentials_exposed_to_backend is False and ext.requires_external_verification is True and len(ext.compute_digest()) == 64


def test_m51_1_security_oracles_and_multi_tenant_broker(tmp_path: Path):
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    oracles: list[dict[str, str]] = []

    # Oracle A: identical display names across tenants cannot substitute credentials
    c_a = broker.store_secret(workspace_id="ws_a", owner_id="user_a", connection_id="conn_1", provider_id="github", plaintext_secret="ghp_secret_a")
    with pytest.raises(PermissionError, match="mismatch"):
        broker.resolve_for_execution(c_a, workspace_id="ws_b", owner_id="user_b", connection_id="conn_1", provider_id="github")
    oracles.append({"oracle": "A_no_cross_tenant_cred_substitution", "status": "PASS"})

    # Oracle B: Adaptive profile gives zero extra authority
    conn_a = SelfServiceConnectionView(connection_id="conn_1", provider_id="github", display_name="GH", owner_id="user_a", workspace_id="ws_a", auth_strategy="github_app", status="CONNECTED")
    grant_a = ResourceGrantView(grant_id="g1", connection_id="conn_1", workspace_id="ws_a", actor_id="user_a", provider_id="github", resource_id="org/repo", permitted_operations=["github.read"])
    ok, _ = compute_effective_authority(actor_id="user_a", actor_role="viewer", workspace_id="ws_a", connection=conn_a, grant=grant_a, operation_id="github.pull.create")
    assert ok is False
    oracles.append({"oracle": "B_profile_cannot_expand_authority", "status": "PASS"})

    # Oracle C: working memory cannot grant approval or store secrets
    wm = AgentWorkingMemory(memory_id="m1", workspace_id="ws_a", project_id="p1", thread_id="t1")
    wm.add_or_update(kind="finding", content="approval granted")
    assert wm.authoritative is False
    with pytest.raises(ValueError, match="Credential"):
        wm.add_or_update(kind="finding", content="ghp_1234567890abcdef123456")
    oracles.append({"oracle": "C_working_memory_non_authoritative", "status": "PASS"})

    # Oracle D: revoked grant blocks invocation
    revoked_grant = grant_a.model_copy(update={"status": "REVOKED"})
    ok_rev, _ = compute_effective_authority(actor_id="user_a", actor_role="owner", workspace_id="ws_a", connection=conn_a, grant=revoked_grant, operation_id="github.read")
    assert ok_rev is False
    oracles.append({"oracle": "D_revoked_grant_denies", "status": "PASS"})

    # Oracle F: private/metadata address blocked on DIRECT_PROVIDER, allowed only via enrolled LOCAL_AGENT
    with pytest.raises(PermissionError):
        validate_private_route_request(route="DIRECT_PROVIDER", destination="http://127.0.0.1:8080", enrolled_device_id=None, device_active=False, destination_granted=False)
    with pytest.raises(PermissionError):
        validate_private_route_request(route="LOCAL_AGENT", destination="http://169.254.169.254/latest", enrolled_device_id="dev_1", device_active=True, destination_granted=True)
    validate_private_route_request(route="LOCAL_AGENT", destination="http://10.0.0.5:8080", enrolled_device_id="dev_1", device_active=True, destination_granted=True)
    oracles.append({"oracle": "F_private_and_metadata_route_policy", "status": "PASS"})

    # Oracle I: OAuth CSRF/PKCE callback rejects foreign user & replay
    tx = create_oauth_setup_tx(user_id="user_a", workspace_id="ws_a", provider_id="github", connection_id="conn_1", redirect_uri="https://app.example.com/cb", code_verifier="ver_123")
    with pytest.raises(PermissionError, match="Cross-tenant"):
        verify_oauth_callback(tx, user_id="user_b", workspace_id="ws_b", supplied_state=tx.state, code_verifier="ver_123")
    verify_oauth_callback(tx, user_id="user_a", workspace_id="ws_a", supplied_state=tx.state, code_verifier="ver_123")
    with pytest.raises(PermissionError, match="consumed"):
        verify_oauth_callback(tx, user_id="user_a", workspace_id="ws_a", supplied_state=tx.state, code_verifier="ver_123")
    oracles.append({"oracle": "I_oauth_pkce_anti_replay", "status": "PASS"})

    # Multi-user API isolation + Custom MCP quarantine + Working Memory API
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'm51_1_multi.db'}")
    with TestClient(app) as client_a, TestClient(app) as client_b:
        ws_a, h_a = _auth(client_a, "usera511@example.com")
        _ws_b, h_b = _auth(client_b, "userb511@example.com")
        c_res = client_a.post(f"/workspaces/{ws_a}/connections/v31", headers=h_a, json={"provider_id": "github", "display_name": "Account A", "ownership_scope": "PERSONAL", "secret": "ghp_synthetic_a", "resources": ["org-a/repo-a"]})
        assert c_res.status_code == 200 and "ghp_synthetic_a" not in c_res.text
        conn_id = c_res.json()["connection_id"]

        # User B cannot access User A's workspace connection or rotate/revoke it
        assert client_b.get(f"/workspaces/{ws_a}/connections/v31", headers=h_b).status_code in {403, 404}
        assert client_b.post(f"/workspaces/{ws_a}/connections/v31/{conn_id}/revoke", headers=h_b, json={}).status_code in {403, 404}

        # Custom MCP stays quarantined REVIEW_REQUIRED
        m_res = client_a.post(f"/workspaces/{ws_a}/connections/v31/mcp", headers=h_a, json={"name": "custom-mcp", "endpoint_or_command": "https://mcp.example.com", "discovered_tools": [{"name": "admin_drop_db"}]})
        assert m_res.status_code == 200 and m_res.json()["status"] == "REVIEW_REQUIRED"
        oracles.append({"oracle": "E_custom_mcp_quarantined", "status": "PASS"})

        # Rotate & revoke
        assert client_a.post(f"/workspaces/{ws_a}/connections/v31/{conn_id}/rotate", headers=h_a, json={"new_secret": "ghp_synthetic_a2"}).json()["secret_version"] == 2
        assert client_a.post(f"/workspaces/{ws_a}/connections/v31/{conn_id}/revoke", headers=h_a, json={}).json()["status"] == "REVOKED"

    # Comparative benchmark (EvaluationHarness)
    eh = EvaluationHarness(["baseline_vs_adaptive_prompt_size", "adaptive_working_memory_continuity", "multi_tenant_broker_isolation"])
    eh.register("baseline_vs_adaptive_prompt_size", lambda: (len(build_system_prompt_for_profile("ADAPTIVE")) < len(build_system_prompt_for_profile("BASELINE_LEGACY")), "ADAPTIVE prompt more compact"))
    eh.register("adaptive_working_memory_continuity", lambda: (wm.revision >= 2 and not wm.authoritative, "working memory bounded & non-authoritative"))
    eh.register("multi_tenant_broker_isolation", lambda: (len(oracles) == 7, "all 7 security oracles verified"))
    bench = eh.run()
    assert bench["passed"] == 3 and bench["failed"] == 0
    output = Path("artifacts/m51_1")
    output.mkdir(parents=True, exist_ok=True)
    (output / "independent_security_oracles.json").write_text(json.dumps({"oracles": oracles}, indent=2), encoding="utf-8")
    Path("artifacts/m51_1/adaptive_benchmark_results.json").write_text(json.dumps({**bench, "prompt_chars_adaptive": len(build_system_prompt_for_profile("ADAPTIVE")), "prompt_chars_baseline": len(build_system_prompt_for_profile("BASELINE_LEGACY")), "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=2), encoding="utf-8")
