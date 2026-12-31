"""M50 Governed GitHub Engineering, Independent Oracles, Security, Continuity & Evaluation Tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import foundation.app as app_module
from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.routes import github_verification
from foundation.store import GitHubOperationRecord, GitHubProposalRecord
from foundation.trusted_principal import controlled_verified_human_principal
from foundation.v3 import (
    GitHubExecutionEngine,
    StatefulGitHubHarness,
    build_comparison_snapshot,
    build_engineering_graph,
    build_or_refine_requirements_profile,
    classify_workflow_effects,
    compile_engineering_artifacts,
    enumerate_pipeline_candidates,
    evaluate_and_rank_candidates,
    export_m50_handoff,
    export_m51_handoff,
    generate_architecture_candidates,
    issue_github_approval,
    prepare_github_change_proposal,
    triage_workflow_failure,
)
from foundation.v3.comparative_explorer import EngineeringComparisonRequest, select_engineering_alternative
from foundation.v3.github_mutation_gateway import issue_github_mutation_authorization
from foundation.v3.incremental_indexer import IncrementalProjectIndexer
from foundation.v3.mcp_manifest_connector import exchange as mcp_exchange
from tests.eval_harness import EvaluationHarness
from tests.test_m31_deep_agents import ScriptedToolChatModel

# A proposal must say what it changes; the API no longer invents a file.
CHANGE = {".github/workflows/ci.yml": "name: CI\non: [push]\njobs: {}\n"}


def _snap(project_id: str, files: dict[str, str], workspace_id: str = "ws_m50"):
    docs = [{"path": p, "text": t, "sha": hashlib.sha256(t.encode()).hexdigest()[:12]} for p, t in files.items()]
    snap = IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace_id, revision="rev_m50")
    return build_engineering_graph(snap)


def _client(tmp_path: Path, monkeypatch, *, harness: StatefulGitHubHarness | None = None) -> TestClient:
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "m50-webhook-secret")
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'm50.db'}")
    if harness is not None:
        app.state.github_harness = harness
    return TestClient(app)


def _verified_owner(prop, env):
    return controlled_verified_human_principal(
        user_id=env.actor_id,
        workspace_id=prop.workspace_id,
        project_id=prop.project_id,
        role=env.actor_role,
    )


def _lease(eng, prop, env, operation_type: str):
    return issue_github_mutation_authorization(
        eng,
        principal=_verified_owner(prop, env),
        proposal=prop,
        approval=env,
        operation_type=operation_type,
    )


def _bootstrap(client: TestClient, email: str = "owner50@example.com"):
    reg = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert reg.status_code == 201
    csrf = reg.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "M50 Workspace"}).json()["id"]
    proj = client.post(
        f"/workspaces/{ws_id}/projects/onboard-url",
        headers=headers,
        json={"url": "https://github.com/fixture/runtime-manifest"},
    ).json()
    return ws_id, proj["project_id"], headers


def test_m50_m49_residual_handoff_and_mcp_deadline_gates():
    files = {"app.py": "from fastapi import FastAPI\n", "requirements.txt": "fastapi\npytest\n"}
    snap = _snap("proj_res", files)
    prof = build_or_refine_requirements_profile("ws_m50", "proj_res", snap, message="Deploy FastAPI on VPS, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cid = (ev.eligible_ranked + ev.conditional_opportunities)[0]
    from foundation.v3.artifact_compiler import ArtifactCompilationRequest
    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipe, ev,
        request=ArtifactCompilationRequest(workspace_id="ws_m50", project_id="proj_res", candidate_id=cid),
        raw_texts=files,
    )
    cmp_snap = build_comparison_snapshot(
        prof, snap, arch, pipe, ev,
        request=EngineeringComparisonRequest(workspace_id="ws_m50", project_id="proj_res"),
        bundles=[bundle],
    )
    dec = select_engineering_alternative(cmp_snap, candidate_id=cid, actor_id="user_m50")
    cond_handoff = export_m50_handoff(dec, cmp_snap, repository_source_id="src_1", bundle=bundle)
    assert cond_handoff.executable_ready is False and cond_handoff.artifact_bundle_fingerprint

    ready_dec = dec.model_copy(update={"status": "SELECTED"})
    handoff = export_m50_handoff(ready_dec, cmp_snap, repository_source_id="src_1", bundle=bundle)
    assert handoff.executable_ready is True and handoff.artifact_bundle_fingerprint

    # Foreign comparison rejected
    foreign_cmp = cmp_snap.model_copy(update={"workspace_id": "ws_other"})
    with pytest.raises(ValueError, match="mismatch"):
        export_m50_handoff(dec, foreign_cmp, repository_source_id="src_1", bundle=bundle)

    # MCP outer deadline and Emergency Halt enforced
    with pytest.raises(PermissionError, match="Emergency Halt"):
        mcp_exchange(kill_switch_state="HALT")
    with pytest.raises(TimeoutError, match="deadline"):
        mcp_exchange(outer_deadline=0.0)


def test_m50_independent_operational_oracles_and_reconciliation(tmp_path: Path):
    harness = StatefulGitHubHarness()
    eng = GitHubExecutionEngine(harness)
    ci_yml = "name: CI\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: pytest -q\n"
    prop = prepare_github_change_proposal(
        workspace_id="ws_m50", project_id="proj_1", repository_id=harness.repository_id,
        repository_name=harness.full_name, installation_id=harness.installation_id,
        base_branch="main", base_commit=harness.branches["main"],
        target_branch="mercurivops/ci-oracle", proposed_files={".github/workflows/ci.yml": ci_yml},
        provider=harness,
    )
    env = issue_github_approval(
        prop, actor_id="user_1", actor_role="owner",
        approved_operations=["github.branch.create", "github.commit.create", "github.pull.create"],
    )

    oracles: list[dict[str, str]] = []

    # Oracle D: commit approval does NOT authorize workflow dispatch
    with pytest.raises(PermissionError, match="does not authorize"):
        eng.control_workflow(
            action="dispatch", proposal=prop, approval=env, operation_id="op_disp_blocked",
            workflow_id="101", ref="mercurivops/ci-oracle",
        )
    oracles.append({"oracle": "D_separate_dispatch_approval", "status": "PASS"})

    # Prerequisites: commit before branch blocked; PR before commit blocked
    with pytest.raises(ValueError, match="Prerequisite missing"):
        eng.create_commit(
            proposal=prop, approval=env, operation_id="op_cm_early", commit_message="early",
            mutation_authorization=_lease(eng, prop, env, "github.commit.create"),
        )
    with pytest.raises(ValueError, match="Prerequisite missing"):
        eng.create_pull(
            proposal=prop, approval=env, operation_id="op_pr_early", title="early", body="early",
            mutation_authorization=_lease(eng, prop, env, "github.pull.create"),
        )

    # Oracle A: unauthorized extra file tampering caught by independent verification
    br = eng.create_branch(
        proposal=prop, approval=env, operation_id="op_br_1",
        mutation_authorization=_lease(eng, prop, env, "github.branch.create"),
    )
    assert br.verified and br.state == "SUCCEEDED"
    harness.inject_failure = "unauthorized_extra_file"
    cm_tamper = eng.create_commit(
        proposal=prop, approval=env, operation_id="op_cm_tamper", commit_message="tamper test",
        mutation_authorization=_lease(eng, prop, env, "github.commit.create"),
    )
    assert cm_tamper.verified is False and cm_tamper.state == "RECONCILIATION_REQUIRED"
    oracles.append({"oracle": "A_unauthorized_extra_file_detected", "status": "PASS"})

    # Oracle C: lost PR response reconciles without creating duplicate PR
    harness2 = StatefulGitHubHarness()
    eng2 = GitHubExecutionEngine(harness2)
    prop2 = prepare_github_change_proposal(
        workspace_id="ws_m50", project_id="proj_1", repository_id=harness2.repository_id,
        repository_name=harness2.full_name, installation_id=harness2.installation_id,
        base_branch="main", base_commit=harness2.branches["main"],
        target_branch="mercurivops/ci-reconcile", proposed_files={".github/workflows/ci.yml": ci_yml},
        provider=harness2,
    )
    env2 = issue_github_approval(
        prop2, actor_id="user_1", actor_role="owner",
        approved_operations=["github.branch.create", "github.commit.create", "github.pull.create"],
    )
    eng2.create_branch(
        proposal=prop2, approval=env2, operation_id="op_br_2",
        mutation_authorization=_lease(eng2, prop2, env2, "github.branch.create"),
    )
    eng2.create_commit(
        proposal=prop2, approval=env2, operation_id="op_cm_2", commit_message="add ci",
        mutation_authorization=_lease(eng2, prop2, env2, "github.commit.create"),
    )
    harness2.inject_failure = "lost_pr_response"
    pr_rec = eng2.create_pull(
        proposal=prop2, approval=env2, operation_id="op_pr_2", title="Add CI", body="CI",
        mutation_authorization=_lease(eng2, prop2, env2, "github.pull.create"),
    )
    assert pr_rec.verified and pr_rec.operation_state == "SUCCEEDED" and len(harness2.pulls) == 1
    oracles.append({"oracle": "C_lost_pr_response_reconciled", "status": "PASS"})

    # Oracle B: base commit changes after approval -> commit blocked
    harness2.branches[prop2.target_branch] = "deadbeef" * 5
    with pytest.raises(ValueError, match="Base commit changed"):
        eng2.create_commit(
            proposal=prop2, approval=env2, operation_id="op_cm_stale", commit_message="stale",
            mutation_authorization=_lease(eng2, prop2, env2, "github.commit.create"),
        )
    oracles.append({"oracle": "B_base_commit_changed_blocked", "status": "PASS"})

    # Oracle E: failed CI triage keeps confirmed_root_cause=None
    triage = triage_workflow_failure(
        run_id=7001,
        jobs=[{"name": "test", "conclusion": "failure", "failed_step": "Run pytest"}],
        log_excerpt="ModuleNotFoundError: No module named 'fastapi'\n",
        current_workflow_text="pip install -r requirements.txt\npytest -q\n",
    )
    assert triage.confirmed_root_cause is None and triage.failure_category == "dependency_or_import_error"
    oracles.append({"oracle": "E_failed_ci_no_false_confirmation", "status": "PASS"})

    (tmp_path / "independent_operation_oracles.json").write_text(
        json.dumps({"oracles": oracles}, indent=2), encoding="utf-8"
    )


def test_m50_security_and_adversarial_boundaries():
    harness = StatefulGitHubHarness()
    eng = GitHubExecutionEngine(harness)
    ci_yml = "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest -q\n"

    # Unsafe paths and credential leaks rejected
    for bad_path in ("../secrets.txt", ".git/config", ".env", "keys/id_rsa.pem"):
        with pytest.raises(ValueError):
            prepare_github_change_proposal(
                workspace_id="ws_m50", project_id="proj_1", repository_id=harness.repository_id,
                repository_name=harness.full_name, installation_id=harness.installation_id,
                base_branch="main", base_commit=harness.branches["main"],
                target_branch="mercurivops/bad", proposed_files={bad_path: "x"}, provider=harness,
            )
    with pytest.raises(ValueError, match="Credential pattern"):
        prepare_github_change_proposal(
            workspace_id="ws_m50", project_id="proj_1", repository_id=harness.repository_id,
            repository_name=harness.full_name, installation_id=harness.installation_id,
            base_branch="main", base_commit=harness.branches["main"],
            target_branch="mercurivops/bad2", proposed_files={"ci.txt": "ghp_1234567890abcdef123456"}, provider=harness,
        )

    # Consequential workflow effect blocked on dispatch
    deploy_yml = "name: Deploy\non: [workflow_dispatch]\njobs:\n  deploy:\n    runs-on: ubuntu-latest\n    steps:\n      - run: kubectl apply -f k8s/\n"
    assert classify_workflow_effects(deploy_yml)["consequential"] is True
    prop = prepare_github_change_proposal(
        workspace_id="ws_m50", project_id="proj_1", repository_id=harness.repository_id,
        repository_name=harness.full_name, installation_id=harness.installation_id,
        base_branch="main", base_commit=harness.branches["main"],
        target_branch="mercurivops/sec", proposed_files={".github/workflows/deploy.yml": deploy_yml}, provider=harness,
    )
    # Model cannot self-approve
    with pytest.raises(PermissionError, match="self-approve"):
        issue_github_approval(prop, actor_id="agent:deep", actor_role="owner", approved_operations=["github.actions.workflow.dispatch"])

    env = issue_github_approval(prop, actor_id="owner_1", actor_role="owner", approved_operations=["github.actions.workflow.dispatch"])
    with pytest.raises(PermissionError, match="Consequential/deployment"):
        eng.control_workflow(
            action="dispatch", proposal=prop, approval=env, operation_id="op_deploy_blk", workflow_id="101", ref="main",
            mutation_authorization=_lease(eng, prop, env, "github.actions.workflow.dispatch"),
        )

    # Log secret redaction
    harness.logs[99] = "Running with token=ghp_supersecrettoken123456789\n\x00Done\n"
    logs = eng.read_logs(harness.installation_id, harness.repository_id, 99)
    assert "[REDACTED]" in logs.excerpt and "ghp_supersecrettoken" not in logs.excerpt and logs.redacted_count >= 1
    assert ci_yml  # keep reference


def test_m50_api_persistence_webhooks_agent_continuity_and_eval(tmp_path: Path, monkeypatch, runtime_manifest_repository):
    harness = StatefulGitHubHarness()
    with _client(tmp_path, monkeypatch, harness=harness) as client:
        ws_id, proj_id, headers = _bootstrap(client)

        # Create proposal -> verify no mutation yet -> approve -> execute -> replay idempotency
        p_resp = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals",
            headers=headers,
            json={"target_branch": "mercurivops/ci-slice", "proposed_files": CHANGE},
        )
        assert p_resp.status_code == 200
        prop_id = p_resp.json()["proposal_id"]
        empty = client.post(f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals",
                            headers=headers, json={"target_branch": "mercurivops/empty"})
        assert empty.status_code == 409, empty.text
        assert list(harness.branches) == ["main"]

        # Execute without approval -> 409
        assert client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers,
            json={"operation_id": "op_e2e_1"},
        ).status_code == 409

        # Approve & execute
        assert client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/approve",
            headers=headers,
            json={"approved_operations": ["github.branch.create", "github.commit.create", "github.pull.create"]},
        ).status_code == 200
        ex = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers,
            json={"operation_id": "op_e2e_1"},
        )
        assert ex.status_code == 200
        ex_data = ex.json()
        assert ex_data["pull"]["verified"] is True and len(harness.pulls) == 1

        # Replay same operation_id -> no duplicate PR
        ex2 = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers,
            json={"operation_id": "op_e2e_1"},
        )
        assert ex2.status_code == 200 and len(harness.pulls) == 1

        # Logs & M51 handoff
        run_id = list(harness.runs)[-1]
        logs_res = client.get(f"/workspaces/{ws_id}/projects/{proj_id}/github/runs/{run_id}/logs", headers=headers)
        assert logs_res.status_code == 200 and "pytest" in logs_res.json()["logs"]["excerpt"]
        m51 = client.get(f"/workspaces/{ws_id}/projects/{proj_id}/github/m51-handoff", headers=headers)
        assert m51.status_code == 200 and m51.json()["handoff_version"] == "m51.handoff.v1"

        # Webhook signature, duplicate, and inconsistent duplicate check
        payload = json.dumps({"action": "opened", "repository": {"id": harness.repository_id, "full_name": harness.full_name}}).encode()
        sig = "sha256=" + hmac.new(b"m50-webhook-secret", payload, hashlib.sha256).hexdigest()
        assert client.post("/webhooks/github", content=payload, headers={"x-hub-signature-256": "sha256=bad", "x-github-delivery": "del-1", "x-github-event": "pull_request"}).status_code == 403
        assert client.post("/webhooks/github", content=payload, headers={"x-hub-signature-256": sig, "x-github-delivery": "del-1", "x-github-event": "pull_request"}).status_code == 200
        assert client.post("/webhooks/github", content=payload, headers={"x-hub-signature-256": sig, "x-github-delivery": "del-1", "x-github-event": "pull_request"}).json()["duplicate"] is True
        tampered = json.dumps({"action": "closed", "repository": {"id": harness.repository_id}}).encode()
        sig_t = "sha256=" + hmac.new(b"m50-webhook-secret", tampered, hashlib.sha256).hexdigest()
        assert client.post("/webhooks/github", content=tampered, headers={"x-hub-signature-256": sig_t, "x-github-delivery": "del-1", "x-github-event": "pull_request"}).status_code == 409

    # Deep Agents same-thread GitHub continuity
    h_agent = StatefulGitHubHarness()
    eng_agent = GitHubExecutionEngine(h_agent)
    ag_files = {"app.py": "from fastapi import FastAPI\n", "requirements.txt": "fastapi\npytest\n"}
    ag_snap = _snap("proj_ag50", ag_files, workspace_id="ws_ag50")
    ag_prof = build_or_refine_requirements_profile("ws_ag50", "proj_ag50", ag_snap, message="Deploy FastAPI on VPS, avoid Kubernetes.")
    ag_arch = generate_architecture_candidates(ag_prof, ag_snap)
    ag_pipe = enumerate_pipeline_candidates(ag_arch, ag_prof, ag_snap)
    ag_ev = evaluate_and_rank_candidates(ag_prof, ag_snap, ag_arch, ag_pipe)
    ag_cid = (ag_ev.eligible_ranked + ag_ev.conditional_opportunities)[0]
    from foundation.v3.artifact_compiler import ArtifactCompilationRequest
    bundle = compile_engineering_artifacts(
        ag_prof, ag_snap, ag_arch, ag_pipe, ag_ev,
        request=ArtifactCompilationRequest(workspace_id="ws_ag50", project_id="proj_ag50", candidate_id=ag_cid),
        raw_texts=ag_files,
    )
    ctx = ToolRuntimeContext(
        workspace_id="ws_ag50", actor_role="owner", repository_id="proj_ag50",
        artifact_bundle=bundle, github_engine=eng_agent,
        github_installation_id=h_agent.installation_id, github_repo_numeric_id=h_agent.repository_id,
    )
    rt = MercurivOpsAgentRuntime()
    pad = AIMessage(content="")
    m1 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "g1", "name": "inspect_github_repository", "args": {}}]),
        AIMessage(content="", tool_calls=[{"id": "g2", "name": "prepare_github_change_proposal_tool", "args": {"target_branch": "mercurivops/agent-ci"}}]),
        pad,
        AIMessage(content="Prepared GitHub proposal; awaiting owner approval."),
    ])
    out1 = rt.run_turn(question="Inspect repo and prepare CI proposal.", thread_id="thread-m50-1", ctx=ctx, chat_model=m1)
    assert out1.runtime_engine == "deepagents" and ctx.github_proposal is not None

    # Owner approves out-of-band
    ctx.github_approval = issue_github_approval(
        ctx.github_proposal, actor_id="owner_ag", actor_role="owner",
        approved_operations=["github.branch.create", "github.commit.create", "github.pull.create"],
    )
    # Existing read-only Actions run fixture (no mutation occurs)
    h_agent.runs[7001] = {
        "id": 7001, "workflow_id": "101", "name": "CI", "status": "completed",
        "conclusion": "success", "head_branch": "main", "head_sha": h_agent.branches["main"],
        "event": "push", "attempt": 1,
        "html_url": f"https://github.com/{h_agent.full_name}/actions/runs/7001",
    }
    h_agent.jobs[7001] = [{"id": 70011, "name": "build-and-test", "status": "completed", "conclusion": "success", "failed_step": None}]
    h_agent.logs[7001] = "Run pytest -q\n4 passed in 0.42s\n"
    m2 = ScriptedToolChatModel(script=[
        AIMessage(content="", tool_calls=[{"id": "g3", "name": "execute_approved_github_pr", "args": {"operation_id": "op_ag_pr_1"}}]),
        AIMessage(content="", tool_calls=[{"id": "g4", "name": "inspect_github_actions_and_logs", "args": {}}]),
        pad,
        AIMessage(content="Agent GitHub mutation was unavailable; inspect existing Actions run only."),
    ])
    out2 = rt.run_turn(question="Execute approved PR and inspect CI.", thread_id="thread-m50-1", ctx=ctx, chat_model=m2)
    assert out2.runtime_engine == "deepagents"
    assert ctx.github_last_pr is None
    assert set(h_agent.branches) == {"main"} and h_agent.pulls == {}
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in h_agent.requests
    )
    denied = [entry for entry in ctx.tool_log if entry.get("tool") == "execute_approved_github_pr"]
    assert denied and denied[-1]["code"] == "CANONICAL_GITHUB_GATEWAY_REQUIRED"
    assert denied[-1]["mutation_performed"] is False
    inspected = [entry for entry in ctx.tool_log if entry.get("tool") == "inspect_github_actions_and_logs"]
    assert inspected and inspected[-1]["run_id"] == 7001

    # EvaluationHarness summary
    eh = EvaluationHarness([
        "github_proposal_and_diff",
        "github_agent_mutation_denied_by_gateway",
        "github_actions_logs_and_m51_handoff",
    ])
    eh.register("github_proposal_and_diff", lambda: (ctx.github_proposal is not None and bool(ctx.github_proposal.files[0].diff), "proposal diff verified"))
    eh.register("github_agent_mutation_denied_by_gateway", lambda: (ctx.github_last_pr is None and h_agent.pulls == {} and set(h_agent.branches) == {"main"} and any(entry.get("tool") == "execute_approved_github_pr" and entry.get("code") == "CANONICAL_GITHUB_GATEWAY_REQUIRED" for entry in ctx.tool_log), "agent mutation denied; canonical gateway required"))
    eh.register("github_actions_logs_and_m51_handoff", lambda: (any(entry.get("tool") == "inspect_github_actions_and_logs" and entry.get("run_id") == 7001 for entry in ctx.tool_log) and bool(h_agent.runs) and export_m51_handoff(workspace_id="ws_ag50", project_id="proj_ag50").handoff_version == "m51.handoff.v1", "Actions read & M51 handoff verified"))
    summary = eh.run()
    assert summary["passed"] == 3 and summary["failed"] == 0 and summary["not_run"] == 0
    (tmp_path / "github_evaluation.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def test_m50_ci_verdict_is_read_back_for_the_approved_commit_only(tmp_path: Path, monkeypatch):
    harness = StatefulGitHubHarness()
    with _client(tmp_path, monkeypatch, harness=harness) as client:
        ws_id, proj_id, headers = _bootstrap(client)
        base = f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals"
        prop_id = client.post(base, headers=headers, json={"target_branch": "mercurivops/verify", "proposed_files": CHANGE}
                              ).json()["proposal_id"]
        assert client.get(f"{base}/{prop_id}/verification", headers=headers).status_code == 409
        operations = ["github.branch.create", "github.commit.create", "github.pull.create"]
        assert client.post(f"{base}/{prop_id}/approve", headers=headers,
                           json={"approved_operations": operations}).status_code == 200
        executed = client.post(f"{base}/{prop_id}/execute", headers=headers, json={"operation_id": "op_verify"})
        commit = executed.json()["commit"]["commit_sha"]

        def verdict():
            response = client.get(f"{base}/{prop_id}/verification", headers=headers)
            assert response.status_code == 200, response.text
            return response.json()["verdict"]

        harness.runs.clear()
        assert verdict() == "NOT_RUN"
        run = {"id": 9001, "name": "CI", "status": "in_progress", "conclusion": None,
               "head_branch": "mercurivops/verify", "head_sha": commit, "html_url": "https://github.com/x"}
        harness.runs[9001] = run
        assert verdict() == "PENDING"
        run.update(status="completed", conclusion="failure")
        assert verdict() == "FAILED"

        def reason():
            return client.get(f"{base}/{prop_id}/verification", headers=headers).json()["reason"]

        assert reason() == '"CI" did not succeed.'  # nothing ran on the starting commit to compare with
        start = harness.branches[harness.default_branch]
        harness.runs[9000] = {**run, "id": 9000, "head_branch": "main", "head_sha": start}
        assert reason() == '"CI" did not succeed. It was already failing before your change.'
        harness.runs[9000]["conclusion"] = "success"
        assert reason() == '"CI" did not succeed. It passed before your change.'
        del harness.runs[9000]
        run.update(conclusion="success")
        assert verdict() == "VERIFIED"
        next(iter(harness.pulls.values()))["head_sha"] = "f" * 40
        assert verdict() == "DRIFTED"


def test_m50_an_interrupted_opening_is_settled_from_what_github_shows(tmp_path: Path, monkeypatch):
    harness = StatefulGitHubHarness()
    with _client(tmp_path, monkeypatch, harness=harness) as client:
        ws_id, proj_id, headers = _bootstrap(client)
        base = f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals"
        prop_id = client.post(base, headers=headers, json={"target_branch": "mercurivops/cut", "proposed_files": CHANGE}
                              ).json()["proposal_id"]
        operations = ["github.branch.create", "github.commit.create", "github.pull.create"]
        client.post(f"{base}/{prop_id}/approve", headers=headers, json={"approved_operations": operations})
        assert client.post(f"{base}/{prop_id}/execute", headers=headers, json={"operation_id": "op_cut"}).status_code == 200

        def cut_off():
            """What a restart leaves behind: GitHub has the pull request, the database never heard."""
            with client.app.state.database() as db:
                db.query(GitHubOperationRecord).delete()
                db.get(GitHubProposalRecord, prop_id).status = "EXECUTING"
                db.commit()

        def settle():
            response = client.post(f"{base}/{prop_id}/reconcile", headers=headers, json={})
            assert response.status_code == 200, response.text
            return response.json()["status"]

        cut_off()
        writes = (len(harness.branches), len(harness.pulls), len(harness.commits))
        assert settle() == "EXECUTED" and settle() == "EXECUTED"
        assert writes == (len(harness.branches), len(harness.pulls), len(harness.commits))
        assert client.get(f"{base}/{prop_id}/verification", headers=headers).json()["verdict"] == "VERIFIED"

        # A branch holding anything but the approved bytes is never reported as opened.
        cut_off()
        head = harness.branches["mercurivops/cut"]
        path = next(iter(CHANGE))
        good = harness.trees[head][path]
        harness.trees[head][path] = good + "# changed by someone else\n"
        assert settle() == "EXECUTING"  # the approval is still valid, so the first request may yet finish
        # After a restart of the only server nothing can be writing any more, once late writes had time to show up.
        with monkeypatch.context() as restarted:
            restarted.setattr(github_verification, "STARTED", time.time() + 5)
            assert settle() == "EXECUTING"
            restarted.setattr(github_verification, "LAST_WRITE_SECONDS", -10)
            assert settle() == "RECONCILIATION_REQUIRED"
        with client.app.state.database() as db:
            db.get(GitHubProposalRecord, prop_id).status = "EXECUTING"
            db.commit()
        with client.app.state.database() as db:
            row = db.get(GitHubProposalRecord, prop_id)
            approval = json.loads(row.approval_json)
            row.approval_json = json.dumps({**approval, "expires_at": 1})
            db.commit()
        assert settle() == "RECONCILIATION_REQUIRED"
        # The same files come back as a new card to approve, on a branch of their own.
        again = client.post(f"{base}/{prop_id}/update", headers=headers, json={})
        assert again.status_code == 200, again.text
        with client.app.state.database() as db:
            old, fresh = db.get(GitHubProposalRecord, prop_id), db.get(GitHubProposalRecord, again.json()["proposal_id"])
            assert (old.status, fresh.status) == ("SUPERSEDED", "PROPOSED") and fresh.target_branch != old.target_branch
            files = [{item["path"]: item["content"] for item in json.loads(row.proposal_json)["files"]} for row in (old, fresh)]
            assert files[0] == files[1]
            old.status = "RECONCILIATION_REQUIRED"
            db.commit()
        harness.trees[head][path] = good
        assert settle() == "EXECUTED"
