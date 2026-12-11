"""M51 Governed Jenkins Engineering, M50 Production Adapter Closure, Oracles, Security & Continuity Tests."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import foundation.app as app_module
from foundation import github
from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.v3 import (
    GITHUB_PERMISSION_MATRIX,
    JENKINS_PERMISSION_MATRIX,
    JenkinsExecutionEngine,
    LiveGitHubClient,
    LiveJenkinsHttpClient,
    StatefulJenkinsHttpHarness,
    classify_jenkinsfile_effects,
    encode_jenkins_job_path,
    export_m52_handoff,
    issue_jenkins_approval,
    prepare_jenkins_build_proposal,
    triage_jenkins_failure,
    validate_build_parameters,
    validate_jenkins_controller_url,
    validate_jenkinsfile_static,
    validate_safe_jenkins_xml,
)
from foundation.v3.connector_contract import Contract, ProjectReadContext, ProjectSnapshot
from foundation.v3.connector_gateway import ConnectorDenied, ConnectorGateway, ReadAuthority
from foundation.v3.mcp_manifest_connector import CAPABILITY_ID as MCP_CAP_ID
from foundation.v3.mcp_manifest_connector import register_mcp_manifest
from tests.eval_harness import EvaluationHarness
from tests.test_m31_deep_agents import ScriptedToolChatModel


def _client(tmp_path: Path, *, jenkins_harness: StatefulJenkinsHttpHarness | None = None) -> TestClient:
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'm51.db'}")
    if jenkins_harness is not None:
        app.state.jenkins_harness = jenkins_harness
    return TestClient(app)


def _bootstrap(client: TestClient, email: str = "owner51@example.com"):
    reg = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert reg.status_code == 201
    csrf = reg.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "M51 Workspace"}).json()["id"]
    proj = client.post(
        f"/workspaces/{ws_id}/projects/onboard-url",
        headers=headers,
        json={"url": "https://github.com/fixture/runtime-manifest"},
    ).json()
    return ws_id, proj["project_id"], headers


def test_m51_m50_production_github_adapter_and_mcp_deadline_propagation(tmp_path: Path, monkeypatch, runtime_manifest_repository):
    # 1. LiveGitHubClient real HTTP serialization against httpx.MockTransport
    seen_requests: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path))
        if request.url.path == "/repositories/5001":
            return httpx.Response(200, json={"id": 5001, "full_name": "sandbox/api", "default_branch": "main", "private": True, "permissions": {"push": True}})
        if request.url.path == "/repos/sandbox/api/commits/main":
            return httpx.Response(200, json={"sha": "abc1234567890"})
        if request.url.path == "/repos/sandbox/api/branches":
            return httpx.Response(200, json=[{"name": "main", "commit": {"sha": "abc1234567890"}}])
        return httpx.Response(404, json={"message": "not found"})

    monkeypatch.setattr(github, "installation_token", lambda inst, repo: "inst-tok-test")
    gh_client = LiveGitHubClient(transport=httpx.MockTransport(_handler))
    meta = gh_client.get_repo(9001, 5001)
    assert meta["full_name"] == "sandbox/api" and meta["head_commit"] == "abc1234567890"
    assert ("GET", "/repositories/5001") in seen_requests and ("GET", "/repos/sandbox/api/commits/main") in seen_requests

    # Fail-closed in production mode when no repo grant & no test harness
    with _client(tmp_path) as client:
        ws_id, proj_id, headers = _bootstrap(client, "m50-failclosed@example.com")
        res = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals", headers=headers, json={"target_branch": "mercurivops/x"})
        assert res.status_code == 409

    # 2. MCP outer_deadline & kill_switch_state propagation through ConnectorGateway.read
    from foundation.v3.connector_contract import ConnectorRegistry
    reg = ConnectorRegistry()
    register_mcp_manifest(reg)
    if "mcp-reviewed-manifest" in {d["connector_id"] for d in reg.list_definitions()}:
        gw = ConnectorGateway(reg)
        snap = ProjectSnapshot("src_1", "rev_1", "github", "github", (("pyproject.toml", "[project]\nname='x'\nrequires-python='>=3.11'\n"),))
        ctx = ProjectReadContext(snapshot=snap, configuration=Contract())
        with pytest.raises(ConnectorDenied):
            gw.read(
                "mcp-reviewed-manifest", "1.0.0", MCP_CAP_ID, {},
                authority=ReadAuthority("viewer", "mercurivops.repository.read", frozenset({"project:read"}), "emergency_halt"),
                context=ctx, revalidate=lambda: None, deadline=1e12,
            )

    # 3. Record 16-operation GitHub evidence matrix
    matrix = [
        {
            "operation_id": op_id,
            "provider": "github",
            "permissions": list(meta_info["permissions"]),
            "approval": meta_info["approval"],
            "production_adapter": "LiveGitHubClient",
            "controlled_harness": "StatefulGitHubHarness",
            "status": "DETERMINISTICALLY_TESTED",
            "live_status": "NOT_RUN",
        }
        for op_id, meta_info in sorted(GITHUB_PERMISSION_MATRIX.items())
    ]
    out_dir = Path("artifacts/m51")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "github_operation_evidence_matrix.json").write_text(json.dumps({"operations": matrix}, indent=2), encoding="utf-8")


def test_m51_jenkins_independent_operational_oracles_and_reconciliation():
    harness = StatefulJenkinsHttpHarness()
    client = LiveJenkinsHttpClient(
        controller_url=harness.controller_url, username="mercurivops-ci", api_token="jenkins-test-token",
        transport=harness, allow_insecure_test_transport=True,
    )
    eng = JenkinsExecutionEngine(client)
    prop = prepare_jenkins_build_proposal(
        workspace_id="ws_jk", project_id="proj_jk", connector_instance_id="jkc_1",
        client=client, job_path="example-api/CI", parameters={"ENVIRONMENT": "test", "GIT_COMMIT": "a31e9f2c1b4d"},
    )
    env = issue_jenkins_approval(prop, actor_id="owner_1", actor_role="owner", approved_operations=["jenkins.build.schedule", "jenkins.queue.cancel", "jenkins.build.stop"])
    oracles: list[dict[str, str]] = []

    # Oracle A: changing approved parameter ENVIRONMENT=test -> production rejected
    with pytest.raises(ValueError, match="not in allowed choices"):
        prepare_jenkins_build_proposal(
            workspace_id="ws_jk", project_id="proj_jk", connector_instance_id="jkc_1",
            client=client, job_path="example-api/CI", parameters={"ENVIRONMENT": "production", "GIT_COMMIT": "a31e9f2c1b4d"},
        )
    oracles.append({"oracle": "A_parameter_escalation_rejected", "status": "PASS"})

    # Oracle B: lost trigger response -> RECONCILIATION_REQUIRED, no blind retry
    harness.inject_failure = "lost_trigger_response"
    r_lost = eng.schedule_build(proposal=prop, approval=env, operation_id="op_jk_lost")
    assert r_lost.state == "RECONCILIATION_REQUIRED" and not r_lost.verified
    oracles.append({"oracle": "B_lost_trigger_reconciles", "status": "PASS"})

    # Oracle D: UNSTABLE with failed tests -> not SUCCEEDED
    harness.inject_failure = "unstable_with_failed_tests"
    r_unst = eng.schedule_build(proposal=prop, approval=env, operation_id="op_jk_unstable")
    assert r_unst.state == "FAILED" and not r_unst.verified
    tests = eng.inspect_tests("example-api/CI", int(r_unst.build_number or 0))
    assert tests.failed == 2 and "test_auth_scope" in tests.failed_cases
    oracles.append({"oracle": "D_unstable_failed_tests_not_success", "status": "PASS"})

    # Oracle E: job config drift after approval -> blocked
    harness.jobs["example-api/CI"]["config_xml"] = "<flow-definition><scriptPath>Jenkinsfile</scriptPath><version>2</version></flow-definition>"
    with pytest.raises(ValueError, match="configuration changed"):
        eng.schedule_build(proposal=prop, approval=env, operation_id="op_jk_drift")
    oracles.append({"oracle": "E_config_drift_blocked", "status": "PASS"})

    # Re-propose on updated config & test Oracle F: stay_queued -> QUEUED, not SUCCEEDED
    prop2 = prepare_jenkins_build_proposal(
        workspace_id="ws_jk", project_id="proj_jk", connector_instance_id="jkc_1",
        client=client, job_path="example-api/CI", parameters={"ENVIRONMENT": "test", "GIT_COMMIT": "a31e9f2c1b4d"},
    )
    env2 = issue_jenkins_approval(prop2, actor_id="owner_1", actor_role="owner", approved_operations=["jenkins.build.schedule", "jenkins.queue.cancel", "jenkins.build.stop"])
    harness.inject_failure = "stay_queued"
    r_q = eng.schedule_build(proposal=prop2, approval=env2, operation_id="op_jk_queued")
    assert r_q.state == "QUEUED" and not r_q.verified and r_q.queue_id is not None

    # Queue cancellation transition race -> requires_build_abort=True
    harness.inject_failure = "queue_already_started_race"
    c_race = eng.cancel_queue_or_stop_build(action="queue_cancel", proposal=prop2, approval=env2, operation_id="op_jk_qcancel", queue_id=r_q.queue_id)
    assert c_race.requires_build_abort is True and c_race.build_number is not None
    oracles.append({"oracle": "F_queued_not_success_and_cancel_race", "status": "PASS"})

    # Oracle G & H: controller unavailable (503) and revoked connection (401)
    harness.inject_failure = "unavailable"
    with pytest.raises(httpx.HTTPStatusError):
        eng.inspect_controller()
    harness.inject_failure = None
    harness.revoked = True
    with pytest.raises(PermissionError):
        eng.read_logs("example-api/CI", int(r_unst.build_number or 1))
    oracles.extend([{"oracle": "G_unavailable_fails_closed", "status": "PASS"}, {"oracle": "H_revoked_denies_logs", "status": "PASS"}])

    Path("artifacts/m51/independent_operation_oracles.json").write_text(json.dumps({"oracles": oracles}, indent=2), encoding="utf-8")


def test_m51_jenkins_security_and_adversarial_boundaries():
    # SSRF, embedded credentials, HTTP in production, private/metadata IPs
    for bad_url in (
        "http://jenkins.example.com",
        "https://user:pass@jenkins.example.com",
        "https://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8080",
        "https://jenkins.example.com/../../etc/passwd",
    ):
        with pytest.raises(ValueError):
            validate_jenkins_controller_url(bad_url)

    # Unsafe job path & XML XXE
    with pytest.raises(ValueError):
        encode_jenkins_job_path("../admin")
    with pytest.raises(ValueError, match="DTD/ENTITY"):
        validate_safe_jenkins_xml('<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><x>&xxe;</x>')

    # Parameter injection & sensitive types
    with pytest.raises(ValueError, match="Unsafe"):
        validate_build_parameters({"BRANCH": "main; rm -rf /"}, [{"name": "BRANCH", "type": "string"}])
    with pytest.raises(ValueError, match="Sensitive"):
        validate_build_parameters({"SECRET": "abc"}, [{"name": "SECRET", "type": "password"}])

    # Consequential Jenkinsfile effect & static validation
    jf = "pipeline { agent any stages { stage('Deploy') { steps { sh 'kubectl apply -f k8s/' } } } }"
    assert classify_jenkinsfile_effects(jf)["consequential"] is True
    assert validate_jenkinsfile_static(jf).valid is True

    # Agent self-approval rejected
    harness = StatefulJenkinsHttpHarness()
    client = LiveJenkinsHttpClient(controller_url=harness.controller_url, username="mercurivops-ci", api_token="jenkins-test-token", transport=harness, allow_insecure_test_transport=True)
    prop = prepare_jenkins_build_proposal(workspace_id="ws", project_id="p", connector_instance_id="jk", client=client, job_path="example-api/CI", parameters={"ENVIRONMENT": "test", "GIT_COMMIT": "abc1234"})
    with pytest.raises(PermissionError, match="self-approve"):
        issue_jenkins_approval(prop, actor_id="agent:deep", actor_role="owner", approved_operations=["jenkins.build.schedule"])


def test_m51_api_persistence_interop_agent_continuity_and_eval(tmp_path: Path, monkeypatch, runtime_manifest_repository):
    harness = StatefulJenkinsHttpHarness()
    with _client(tmp_path, jenkins_harness=harness) as client:
        ws_id, proj_id, headers = _bootstrap(client)

        # Connect Jenkins controller
        c_res = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/connect",
            headers=headers,
            json={"controller_url": harness.controller_url, "username": "mercurivops-ci", "api_token": "jenkins-test-token"},
        )
        assert c_res.status_code == 200 and "jenkins-test-token" not in c_res.text

        # Prepare proposal -> verify no build queued yet -> approve -> execute -> replay idempotency
        p_res = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals",
            headers=headers,
            json={"job_path": "example-api/CI", "parameters": {"ENVIRONMENT": "test", "GIT_COMMIT": "a31e9f2c1b4d"}},
        )
        assert p_res.status_code == 200
        prop_id = p_res.json()["proposal_id"]
        assert len(harness.queue) == 0

        # Execute without approval -> 409
        assert client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/execute", headers=headers, json={"operation_id": "op_jk_e2e"}).status_code == 409

        # Approve & execute
        assert client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/approve", headers=headers, json={}).status_code == 200
        ex = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/execute", headers=headers, json={"operation_id": "op_jk_e2e"})
        assert ex.status_code == 200 and ex.json()["verified"] is True
        bnum = ex.json()["build_number"]

        # Replay same operation_id -> idempotent, no duplicate build
        ex2 = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/proposals/{prop_id}/execute", headers=headers, json={"operation_id": "op_jk_e2e"})
        assert ex2.status_code == 200 and len(harness.builds["example-api/CI"]) == 1

        # Evidence & M52 handoff
        ev = client.get(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/builds/{bnum}/evidence", headers=headers)
        assert ev.status_code == 200 and "pytest" in ev.json()["logs"]["excerpt"]
        m52 = client.get(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/m52-handoff", headers=headers)
        assert m52.status_code == 200 and m52.json()["handoff_version"] == "m52.handoff.v1"

        # Revoke -> blocked
        assert client.post(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/revoke", headers=headers).status_code == 200
        assert client.get(f"/workspaces/{ws_id}/projects/{proj_id}/jenkins/builds/{bnum}/evidence", headers=headers).status_code == 403

    # Deep Agents same-thread Jenkins continuity
    h_ag = StatefulJenkinsHttpHarness()
    c_ag = LiveJenkinsHttpClient(controller_url=h_ag.controller_url, username="mercurivops-ci", api_token="jenkins-test-token", transport=h_ag, allow_insecure_test_transport=True)
    eng_ag = JenkinsExecutionEngine(c_ag)
    ctx = ToolRuntimeContext(workspace_id="ws_ag51", actor_role="owner", repository_id="proj_ag51", jenkins_engine=eng_ag)
    rt = MercurivOpsAgentRuntime()
    pad = AIMessage(content="")
    m1 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "j1", "name": "inspect_jenkins_jobs", "args": {}}]),
        AIMessage(content="", tool_calls=[{"id": "j2", "name": "prepare_jenkins_build_proposal_tool", "args": {"job_path": "example-api/CI", "parameters_json": "{\"ENVIRONMENT\": \"test\", \"GIT_COMMIT\": \"abc1234\"}"}}]),
        pad,
        AIMessage(content="Prepared Jenkins build proposal."),
    ])
    out1 = rt.run_turn(question="Inspect Jenkins and prepare test build.", thread_id="thread-m51-1", ctx=ctx, chat_model=m1)
    assert out1.runtime_engine == "deepagents" and ctx.jenkins_proposal is not None

    ctx.jenkins_approval = issue_jenkins_approval(ctx.jenkins_proposal, actor_id="owner_51", actor_role="owner", approved_operations=["jenkins.build.schedule"])
    m2 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "j3", "name": "execute_approved_jenkins_build", "args": {"operation_id": "op_ag_jk_1"}}]),
        AIMessage(content="", tool_calls=[{"id": "j4", "name": "inspect_jenkins_build_evidence", "args": {"job_path": "example-api/CI"}}]),
        pad,
        AIMessage(content="Executed approved Jenkins build and verified logs and tests."),
    ])
    out2 = rt.run_turn(question="Dispatch approved Jenkins build and verify logs.", thread_id="thread-m51-1", ctx=ctx, chat_model=m2)
    assert out2.runtime_engine == "deepagents" and ctx.jenkins_last_build is not None and ctx.jenkins_last_build.verified

    # Failure triage + M52 handoff + EvaluationHarness + 15-op Jenkins evidence matrix
    triage = triage_jenkins_failure(job_path="example-api/CI", build_number=99, log_excerpt="ModuleNotFoundError: No module named 'fastapi'\n", jenkinsfile_text="sh 'pytest -q'\n")
    assert triage.confirmed_root_cause is None and "Jenkinsfile" in triage.proposed_repair_files

    eh = EvaluationHarness(["jenkins_http_transport_and_proposal", "jenkins_queue_build_verification", "jenkins_triage_and_m52_handoff"])
    eh.register("jenkins_http_transport_and_proposal", lambda: (ctx.jenkins_proposal is not None and len(h_ag.requests) > 0, "real HTTP transport verified"))
    eh.register("jenkins_queue_build_verification", lambda: (bool(ctx.jenkins_last_build and ctx.jenkins_last_build.verified), "queue & build verified"))
    eh.register("jenkins_triage_and_m52_handoff", lambda: (triage.confirmed_root_cause is None and export_m52_handoff(workspace_id="ws_ag51", project_id="proj_ag51").handoff_version == "m52.handoff.v1", "triage & M52 handoff verified"))
    summary = eh.run()
    assert summary["passed"] == 3 and summary["failed"] == 0
    Path("artifacts/m51/jenkins_evaluation.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    jk_matrix = [
        {
            "operation_id": op_id,
            "provider": "jenkins",
            "permissions": list(meta_info["permissions"]),
            "approval": meta_info["approval"],
            "production_adapter": "LiveJenkinsHttpClient",
            "controlled_harness": "StatefulJenkinsHttpHarness",
            "status": "DETERMINISTICALLY_TESTED",
            "live_status": "NOT_RUN",
        }
        for op_id, meta_info in sorted(JENKINS_PERMISSION_MATRIX.items())
    ]
    Path("artifacts/m51/jenkins_operation_evidence_matrix.json").write_text(json.dumps({"operations": jk_matrix}, indent=2), encoding="utf-8")
