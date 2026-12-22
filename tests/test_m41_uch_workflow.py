"""M41 UCH workflow tests: governed P7 CI investigation from chat (offline fixture).

Verifies the UCH-4 boundary end to end: chat tool -> existing workflow
integration -> six read-only managed GitHub tools / M50 log evidence ->
validated diagnosis/correction -> decision-only plan -> explicit approval with
execution and GitHub writes remaining disabled.
"""

from __future__ import annotations

import json

import pytest
from m41_uch_fixture import (
    CI_QUESTION,
    MANAGED_GITHUB_READ_SLUGS,
    RAW_LOG_SECRET,
    WRITE_OPS,
    checks_by_name,
    create_project,
    find_runtime_event,
    get_run_events,
    make_m41_env,
    new_client,
    register,
    restart_app,
    run_chat,
    runtime_types,
    seed_managed_project,
)
from pydantic import ValidationError

FAILED_RUN_ID = 9_007_199_254_741_001
JOB_ID = 9_007_199_254_742_001
CONTRACT_VERSION = "m41.chat.v1"


def _run_ci_chat(env, client, *, email: str):
    owner = register(client, email=email, workspace_name="UCH4 Workflow")
    wid, uid = owner["workspace_id"], owner["user_id"]
    pid = create_project(client, wid, "UCH4 Project")
    seed = seed_managed_project(
        env.app, workspace_id=wid, project_id=pid, user_id=uid, env=env
    )
    result = run_chat(
        client,
        wid,
        {
            "question": CI_QUESTION,
            "project_id": pid,
            "new_conversation": True,
            "mode": "ask",
        },
    )
    return owner, wid, uid, pid, seed, result


def _assert_no_writes(env, *, proposer_calls: int = 1):
    harness = env.harness
    ops = [entry.get("op") for entry in harness.requests]
    assert not (set(ops) & WRITE_OPS), f"unexpected harness write ops: {ops}"
    assert list(harness.branches.keys()) == ["main"]
    assert harness.pulls == {}
    assert len(harness.commits) == 1
    assert harness.revoked is False
    for call in env.state["session_calls"]:
        assert call["slug"] in MANAGED_GITHUB_READ_SLUGS, call["slug"]
    for call in env.state["tool_calls"]:
        assert call["slug"] in MANAGED_GITHUB_READ_SLUGS, call["slug"]
    assert len(env.proposer.calls) == proposer_calls
    return ops


def _assert_no_secret_in_db(env):
    from foundation.store import (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowAuditEventRecord,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
    )

    models = (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowAuditEventRecord,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
    )
    with env.app.state.database() as db:
        for model in models:
            for row in db.query(model).all():
                blob = json.dumps(
                    {col.name: getattr(row, col.name) for col in model.__table__.columns},
                    default=str,
                )
                assert RAW_LOG_SECRET not in blob, f"secret leaked into {model.__tablename__}"


def test_uch4_chat_ci_workflow_end_to_end_read_only(tmp_path, monkeypatch):
    from foundation.store import (
        AgentRun,
        ChatMessage,
        EngineeringWorkflowAuditEventRecord,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
    )

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        owner, wid, _uid, pid, _seed, result = _run_ci_chat(
            env, client, email="uch4-full@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["errors"] == []
        meta = result["meta"]
        assert meta["contract_version"] == CONTRACT_VERSION
        assert meta["status"] == "COMPLETED"
        assert meta["runtime_engine"] == "deepagents"
        assert meta["model_mode"] == "local_evidence"
        assert meta["verification_status"] == "VERIFIED_SUCCESS", meta.get("verification_reasons")
        assert result["done"]["status"] == "COMPLETED"
        assert meta["delegations"] == ["cicd_engineer"]
        assert meta["delegation_records"], "expected persisted delegation trace records"
        assert any(
            "cicd_engineer" in json.dumps(record, default=str)
            for record in meta["delegation_records"]
        )
        assert len(meta["workflow_results"]) == 1
        assert len(meta["drafted_plans"]) == 1
        wf = meta["workflow_results"][0]
        # SSE workflow events are bounded/sanitized by chat_contract.sanitize_payload;
        # authoritative identifiers and digests must match the meta payload.
        assert len(result["workflow_results"]) == 1
        sse_wf = result["workflow_results"][0]
        for key in (
            "workflow_id",
            "status",
            "plan_id",
            "plan_revision",
            "plan_digest",
            "decision_only",
            "execution_permitted",
            "write_execution_enabled",
        ):
            assert sse_wf[key] == wf[key], key
        assert RAW_LOG_SECRET not in json.dumps(sse_wf, default=str)
        assert result["plans"] == meta["drafted_plans"]
        assert result["verification"]["status"] == "VERIFIED_SUCCESS"

        checks = checks_by_name(meta["verification_checks"])
        for required in (
            "repository_identity",
            "commit_sha",
            "workflow_run_id",
            "job_id",
            "failing_step",
            "log_evidence",
            "diagnosis_validated",
            "correction_validation",
            "no_external_write",
        ):
            assert required in checks, f"missing verification check {required}: {sorted(checks)}"
            assert checks[required]["status"] == "pass", checks[required]
        assert "fail" not in {c["status"] for c in meta["verification_checks"]}
        assert meta["unverified_claims"] == []

        # Runtime event contract and ordering across supervisor/specialist/workflow/plan/verification.
        types = runtime_types(result)
        for expected_type in (
            "run_started",
            "tool_started",
            "tool_completed",
            "delegation_started",
            "delegation_completed",
            "workflow_started",
            "workflow_investigation_result",
            "plan_created",
            "plan_approval_required",
            "verification_started",
            "verification_completed",
            "run_completed",
        ):
            assert expected_type in types, f"missing runtime event {expected_type}: {types}"

        started_names = [
            str((item.get("payload") or {}).get("name"))
            for item in result["runtime_events"]
            if item.get("type") == "tool_started"
        ]
        assert "discover_agent_tools" in started_names, started_names
        assert "discover_capabilities" in started_names, started_names
        assert "task" in started_names, started_names
        assert "run_ci_investigation_workflow" in started_names, started_names
        assert "verify_task_evidence" in started_names, started_names

        def idx(kind: str) -> int:
            return types.index(kind)

        assert idx("run_started") < idx("delegation_started") < idx("workflow_started")
        assert idx("workflow_started") < idx("workflow_investigation_result") < idx("plan_created")
        assert idx("plan_created") < idx("plan_approval_required") < idx("verification_started")
        assert idx("verification_started") < idx("verification_completed") < idx("run_completed")
        for item in result["runtime_events"]:
            assert item["contract_version"] == CONTRACT_VERSION
            assert item["run_id"] == meta["run_id"]
        workflow_started_event = find_runtime_event(result, "workflow_started")
        assert workflow_started_event is not None
        assert workflow_started_event["payload"]["workflow_id"] == wf["workflow_id"]

        # Normalized workflow receipt fields and no-write boundary.
        assert str(wf["workflow_id"]).startswith("wfp_")
        assert wf["status"] == "AWAITING_APPROVAL"
        assert wf["project_id"] == pid
        assert wf["decision_only"] is True
        assert wf["execution_permitted"] is False
        assert wf["write_execution_enabled"] is False
        assert wf["write_execution"] == {
            "enabled": False,
            "reason": "P7_1_WRITE_EXECUTION_DISABLED",
        }
        assert wf["repository"]["full_name"] == env.harness.full_name
        assert wf["repository"]["base_commit"] == env.head
        assert wf["diagnosis"]["root_cause"]
        assert "multiply" in wf["diagnosis"]["root_cause"]
        assert wf["proposed_correction"]["unexecuted"] is True
        assert wf["proposed_correction"]["write_execution_enabled"] is False
        assert wf["proposed_correction"]["proposed_edits"]
        validation = wf["validation"]
        assert str(validation["patch"].get("status") or validation["patch_status"]).lower() == "validated"
        assert validation["diagnosis"]["validated"] is True
        assert validation["diagnosis"]["diagnosis_digest"]
        assert wf["diagnosis"]["validation"]["validated"] is True
        assert wf["plan_id"]
        assert isinstance(wf["plan_revision"], int) and wf["plan_revision"] >= 1
        assert wf["plan_digest"]
        blob = json.dumps(wf, default=str)
        assert str(FAILED_RUN_ID) in blob
        assert str(JOB_ID) in blob
        assert "Run pytest" in blob
        assert "FAILED test_calculator.py::test_multiply" in blob
        assert "[REDACTED]" in blob
        assert RAW_LOG_SECRET not in blob
        assert "CAPABILITY_GAP_CI_JOB_LOGS" in blob
        assert wf["evidence"]["source"] == "composio_managed_github_read_only"
        assert wf["evidence"]["log_retrieval_source"] == "m50_github_engine"
        assert wf["evidence"]["log_available"] is True
        assert wf["evidence"]["log_excerpt"]
        assert "[REDACTED]" in wf["evidence"]["log_excerpt"]
        assert wf["evidence"]["provenance"]
        assert wf["approval"] is None
        model_auth = wf.get("model_authorization")
        if isinstance(model_auth, dict):
            assert model_auth.get("live_calls") is False

        draft = meta["drafted_plans"][0]
        assert draft["plan_id"] == wf["plan_id"]
        assert draft["revision"] == wf["plan_revision"]
        assert draft["digest"] == wf["plan_digest"]
        assert draft["workflow_id"] == wf["workflow_id"]
        assert draft["decision_only"] is True
        assert draft["execution_permitted"] is False
        assert draft["write_execution_enabled"] is False
        assert draft["source"] == "run_ci_investigation_workflow"
        assert wf["workflow_id"] in draft["summary"] or draft["summary"]

        # Final answer is grounded, honest about local mode and the no-write boundary.
        answer = result["answer"]
        assert "Local evidence mode (deterministic; no external LLM key configured)." in answer
        assert env.harness.full_name in answer
        assert env.head[:12] in answer
        assert str(FAILED_RUN_ID) in answer
        assert str(JOB_ID) in answer
        assert "Run pytest" in answer
        assert "Diagnosis" in answer and "multiply" in answer
        assert "Proposed correction (not executed):" in answer
        assert "Isolated validation: validated (write_execution_enabled=false)." in answer
        assert f"Plan id={wf['plan_id']} revision={wf['plan_revision']} digest={wf['plan_digest']}" in answer
        assert "decision-only review; execution_permitted=false." in answer
        assert "Next action: review the decision-only plan in chat." in answer
        assert "No branch, pull request, or repository write was attempted" in answer
        assert "P7_1_WRITE_EXECUTION_DISABLED" in answer
        assert "Evidence provenance:" in answer
        assert RAW_LOG_SECRET not in answer
        assert RAW_LOG_SECRET not in result["raw_json"]

        # Read-only invariants: six-tool allowlist only, M50 read_logs used, no writes.
        ops = _assert_no_writes(env, proposer_calls=1)
        assert "read_logs" in ops
        slugs = {call["slug"] for call in env.state["session_calls"]}
        assert slugs, "expected managed read tool calls"
        assert {
            "GITHUB_GET_A_REPOSITORY",
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
            "GITHUB_GET_A_COMMIT",
            "GITHUB_GET_REPOSITORY_CONTENT",
        } <= slugs
        assert len(env.proposer.calls) == 1
        provenance = result["meta"]["provenance"]
        assert provenance["commit_sha"] == env.head
        assert provenance["grounded"] is True

        # Durable persistence: workflow row, idempotency key, ordered trace, provenance.
        with env.app.state.database() as db:
            workflow_rows = list(db.query(EngineeringWorkflowRunRecord).all())
            assert len(workflow_rows) == 1
            row = workflow_rows[0]
            assert row.id == wf["workflow_id"]
            assert row.status == "AWAITING_APPROVAL"
            assert row.idempotency_key is not None
            assert row.idempotency_key.startswith("chat-")
            assert len(row.idempotency_key) == 5 + 48
            assert workflow_started_event["payload"]["idempotency_key"] == row.idempotency_key
            audit_rows = list(
                db.query(EngineeringWorkflowAuditEventRecord)
                .filter(EngineeringWorkflowAuditEventRecord.workflow_id == row.id)
                .order_by(EngineeringWorkflowAuditEventRecord.sequence.asc())
            )
            assert [a.sequence for a in audit_rows] == list(range(1, len(audit_rows) + 1))

            run_row = db.get(AgentRun, meta["run_id"])
            assert run_row is not None
            assert run_row.status == "COMPLETED"
            stored_result = json.loads(run_row.result_json)
            assert stored_result["contract_version"] == CONTRACT_VERSION
            assert stored_result["verification_status"] == "VERIFIED_SUCCESS"
            assert len(stored_result["workflow_results"]) == 1
            assert stored_result["workflow_results"][0]["workflow_id"] == wf["workflow_id"]
            assert len(stored_result["drafted_plans"]) == 1
            assert stored_result["delegations"] == ["cicd_engineer"]

            messages = list(
                db.query(ChatMessage)
                .filter(ChatMessage.conversation_id == meta["conversation_id"])
                .order_by(ChatMessage.id)
            )
            assert [m.role for m in messages] == ["user", "assistant"]
            assert messages[1].text == answer
            assert messages[1].commit_sha == env.head
            msg_prov = json.loads(messages[1].provenance_json)
            assert msg_prov["commit_sha"] == env.head

            graph_events = list(
                db.query(GraphRunEvent)
                .filter(GraphRunEvent.run_id == meta["run_id"])
                .order_by(GraphRunEvent.sequence)
            )
            assert graph_events
            assert RAW_LOG_SECRET not in "".join(e.payload_json or "" for e in graph_events)

        _assert_no_secret_in_db(env)

        # Workflow list/detail API surfaces preserve contract, gaps and audit chain validity.
        listed = client.get(f"/api/v1/workspaces/{wid}/projects/{pid}/workflows")
        assert listed.status_code == 200, listed.text
        listed_body = listed.json()
        assert len(listed_body["workflows"]) == 1
        assert listed_body["workflows"][0]["workflow_id"] == wf["workflow_id"]
        assert listed_body["write_execution"]["enabled"] is False
        detail_resp = client.get(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf['workflow_id']}"
        )
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["contract_version"] == "p7.3"
        assert detail["status"] == "AWAITING_APPROVAL"
        assert detail["write_execution_enabled"] is False
        assert detail["audit"]["chain_valid"] is True
        assert detail["audit"]["workspace_chain_valid"] is True
        sequences = [item["sequence"] for item in detail["audit_history"]]
        assert sequences == list(range(1, len(sequences) + 1))
        assert RAW_LOG_SECRET not in detail_resp.text

        audit_verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert audit_verify.status_code == 200, audit_verify.text
        assert audit_verify.json()["valid"] is True

        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]

    # Reload/restart: durable events reconstruct the workflow trace and result.
    restart_app(env)
    with new_client(env) as reloaded:
        from m41_uch_fixture import login_and_workspace

        login_and_workspace(
            reloaded, email=owner["email"], password=owner["password"], workspace_id=wid
        )
        ev = get_run_events(reloaded, wid, conv_id, run_id, after=0)
        assert ev.status_code == 200, ev.text
        payload = ev.json()
        assert payload["contract_version"] == CONTRACT_VERSION
        assert payload["status"] == "COMPLETED"
        assert payload["verification_status"] == "VERIFIED_SUCCESS"
        assert len(payload["workflow_results"]) == 1
        assert payload["workflow_results"][0]["workflow_id"] == wf["workflow_id"]
        assert len(payload["drafted_plans"]) == 1
        event_types = [item["type"] for item in payload["events"]]
        assert "auth_required" not in event_types
        assert "workflow_investigation_result" in event_types
        assert "plan_approval_required" in event_types
        assert all(item["contract_version"] == CONTRACT_VERSION for item in payload["events"])
        reloaded_detail = reloaded.get(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf['workflow_id']}"
        )
        assert reloaded_detail.status_code == 200
        assert reloaded_detail.json()["audit"]["chain_valid"] is True


def test_uch4_decision_only_approval_and_no_execute_boundary(tmp_path, monkeypatch):
    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        _owner, wid, _uid, pid, _seed, result = _run_ci_chat(
            env, client, email="uch4-approve@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["meta"]["verification_status"] == "VERIFIED_SUCCESS"
        wf = result["meta"]["workflow_results"][0]
        wf_id = wf["workflow_id"]
        base = f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf_id}"

        # Unknown execution-style fields are rejected by the strict request schema.
        extra = client.post(
            base + "/approve",
            json={"plan_id": wf["plan_id"], "plan_revision": wf["plan_revision"],
                  "plan_digest": wf["plan_digest"], "execute": True},
        )
        assert extra.status_code == 422, extra.text

        # Non-empty execution operations conflict with diagnosis-only scope.
        mismatch = client.post(
            base + "/approve",
            json={
                "plan_id": wf["plan_id"],
                "plan_revision": wf["plan_revision"],
                "plan_digest": wf["plan_digest"],
                "approved_operations": ["create_branch"],
            },
        )
        assert mismatch.status_code == 409, mismatch.text
        assert mismatch.json().get("code") == "APPROVAL_SCOPE_MISMATCH"

        # Plan binding must match the immutable revision/digest persisted by the workflow.
        stale = client.post(
            base + "/approve",
            json={
                "plan_id": wf["plan_id"],
                "plan_revision": wf["plan_revision"],
                "plan_digest": "0" * 64,
            },
        )
        assert stale.status_code == 409, stale.text
        still = client.get(base)
        assert still.status_code == 200
        assert still.json()["status"] == "AWAITING_APPROVAL"

        approved = client.post(
            base + "/approve",
            json={
                "plan_id": wf["plan_id"],
                "plan_revision": wf["plan_revision"],
                "plan_digest": wf["plan_digest"],
                "reason": "operator reviewed decision-only plan",
            },
        )
        assert approved.status_code == 200, approved.text
        view = approved.json()
        assert view["status"] == "APPROVED"
        approval = view["approval"]
        assert approval is not None
        assert approval["decision"] == "APPROVED"
        assert approval["decision_scope"] == "proposal_review_only"
        assert approval["approval_binds_plan"] is True
        assert isinstance(approval["approved_operations"], list)
        assert approval["execution_permitted"] is False
        assert approval["write_execution_enabled"] is False
        assert approval["plan_id"] == wf["plan_id"]
        assert approval["plan_revision"] == wf["plan_revision"]
        assert approval["plan_digest"] == wf["plan_digest"]
        assert approval["approval_digest"]
        assert view["approval_digest"] == approval["approval_digest"]
        assert view["write_execution_enabled"] is False
        assert view["write_execution"] == {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"}
        assert view["audit"]["chain_valid"] is True
        assert view["audit_history"][-1]["stage"] == "human_approval_recorded"
        assert view["audit_history"][-1]["status"] == "APPROVED"
        assert view["audit_history"][-1]["detail"]["execution_permitted"] is False
        assert view["audit_history"][-1]["detail"]["write_execution_enabled"] is False
        assert RAW_LOG_SECRET not in approved.text

        # Repeated decision is rejected; the workflow remains approved, not executed.
        repeat = client.post(base + "/approve", json={"reason": "duplicate"})
        assert repeat.status_code == 409, repeat.text
        assert repeat.json().get("code") == "WORKFLOW_NOT_APPROVABLE"

        # No execute endpoint exists and no GitHub writes were attempted.
        execute = client.post(base + "/execute", json={})
        assert execute.status_code in (404, 405), execute.text
        _assert_no_writes(env, proposer_calls=1)
        with env.app.state.database() as db:
            from foundation.store import EngineeringWorkflowRunRecord

            rows = list(db.query(EngineeringWorkflowRunRecord).all())
            assert len(rows) == 1
            assert rows[0].status == "APPROVED"
            assert rows[0].approval_digest == approval["approval_digest"]
        audit_verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert audit_verify.status_code == 200
        assert audit_verify.json()["valid"] is True
        _assert_no_secret_in_db(env)


def test_uch4_governed_tool_rejects_blocked_inputs_and_builds_deterministic_idempotency():
    from foundation.agent_runtime.events import RunControl
    from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools

    captured: list[dict] = []

    class _Stop(Exception):
        status_code = 400
        code = "TEST_STOP"
        message = "stub stop"

    def stub_ci(payload):
        captured.append(dict(payload))
        raise _Stop()

    ctx = ToolRuntimeContext(
        workspace_id="ws_tool",
        project_id="proj_tool",
        conversation_id="conv_tool",
        workflow_project_id="proj_tool",
        workflow_repository_id="repo_tool",
        repository_id="repo_tool",
        repository_name="sandbox/example-api",
        ci_investigation_fn=stub_ci,
        run_control=RunControl(run_id="run_tool"),
    )
    tools = build_governed_tools(ctx)
    assert "run_ci_investigation_workflow" in tools
    tool = tools["run_ci_investigation_workflow"]

    # Emergency halt blocks before any CI callback execution.
    ctx.kill_switch_state = "emergency_halt"
    blocked = json.loads(tool.invoke({"objective": "Investigate failing CI"}))
    assert blocked["status"] == "blocked"
    assert blocked["code"] == "KILL_SWITCH_ACTIVE"
    assert blocked["decision_only"] is True
    assert blocked["execution_permitted"] is False
    assert blocked["write_execution_enabled"] is False
    assert captured == []
    assert ctx.tool_log[-1]["allowed"] is False

    ctx.kill_switch_state = "normal"

    # Pinned repository mismatch is rejected before workflow creation.
    mismatch = json.loads(
        tool.invoke({"objective": "Investigate failing CI", "repository_id": "other_repo"})
    )
    assert mismatch["status"] == "blocked"
    assert mismatch["code"] == "REPOSITORY_CONTEXT_MISMATCH"
    assert captured == []

    # Whitespace-only objective is rejected; strict schema rejects unknown arguments.
    blank = json.loads(tool.invoke({"objective": "   "}))
    assert blank["status"] == "blocked"
    assert blank["code"] == "INVALID_OBJECTIVE"
    assert captured == []
    with pytest.raises(ValidationError) as extra_exc:
        tool.invoke({"objective": "Investigate failing CI", "unexpected_field": "nope"})
    assert "extra" in str(extra_exc.value).lower()
    with pytest.raises(ValidationError):
        tool.invoke({"objective": "Investigate failing CI", "evidence_paths": ["../escape.py"]})

    # Callback payload: deterministic chat-prefixed idempotency key + normalized paths.
    first = json.loads(
        tool.invoke(
            {
                "objective": "Investigate failing CI",
                "run_id": str(FAILED_RUN_ID),
                "base_branch": " main ",
                "evidence_paths": ["  src\\app.py  "],
            }
        )
    )
    assert first["status"] == "blocked"
    assert len(captured) == 1
    payload = captured[0]
    assert payload["project_id"] == "proj_tool"
    assert payload["repository_id"] == "repo_tool"
    assert payload["run_id"] == str(FAILED_RUN_ID)
    assert payload["base_branch"] == "main"
    assert payload["evidence_paths"] == ["src/app.py"]
    key = payload["idempotency_key"]
    assert key.startswith("chat-") and len(key) == 5 + 48
    assert all(ch in "0123456789abcdef" for ch in key[5:])

    second = json.loads(
        tool.invoke(
            {
                "objective": "Investigate failing CI",
                "run_id": str(FAILED_RUN_ID),
                "base_branch": "main",
                "evidence_paths": ["src/app.py"],
            }
        )
    )
    assert second["status"] == "blocked"
    assert captured[1]["idempotency_key"] == key
    assert captured[1]["evidence_paths"] == ["src/app.py"]

    no_paths = json.loads(tool.invoke({"objective": "Different objective"}))
    assert no_paths["status"] == "blocked"
    assert captured[2]["evidence_paths"] is None
    assert captured[2]["base_branch"] is None
    assert captured[2]["idempotency_key"] != key


def test_uch4_proposer_failure_fails_closed_without_plan_or_claims(tmp_path, monkeypatch):
    env = make_m41_env(tmp_path, monkeypatch)
    env.control["fail_next"] = True
    with new_client(env) as client:
        _owner, wid, _uid, pid, _seed, result = _run_ci_chat(
            env, client, email="uch4-fail@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["errors"] == []
        meta = result["meta"]
        assert meta["verification_status"] != "VERIFIED_SUCCESS"
        assert meta["verification_status"] in {
            "VERIFIED_FAILURE",
            "PARTIAL_COMPLETION",
            "INSUFFICIENT_EVIDENCE",
            "REJECTED_INVALID",
        }
        assert meta["drafted_plans"] == []
        assert result["plans"] == []
        # The failed workflow never yields a completed workflow receipt or plan draft.
        assert meta["workflow_results"] == []
        types = runtime_types(result)
        assert "workflow_failed" in types, types
        assert "plan_created" not in types
        assert "plan_approval_required" not in types
        answer = result["answer"]
        assert RAW_LOG_SECRET not in result["raw_json"]
        assert RAW_LOG_SECRET not in answer
        assert "Local evidence mode" in answer
        assert "CI investigation could not be completed" in answer
        assert "No repository write was attempted" in answer
        assert "Proposed correction (not executed):" not in answer
        assert "Next action: review the decision-only plan in chat." not in answer

        # The workflow row is persisted as FAILED with no plan or execution.
        with env.app.state.database() as db:
            from foundation.store import EngineeringWorkflowRunRecord

            rows = list(db.query(EngineeringWorkflowRunRecord).all())
            assert len(rows) == 1
            row = rows[0]
            assert row.status == "FAILED"
            wf_id = row.id
            failure = json.loads(row.failure_json or "{}")
            assert failure.get("stage") == "model_diagnosis"
            assert "MODEL_DIAGNOSIS_FAILED" in str(failure.get("code") or failure.get("reason") or "")
        detail = client.get(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf_id}"
        )
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["status"] == "FAILED"
        assert body.get("execution_plan") is None
        assert body.get("latest_plan_revision", 0) == 0
        assert body["audit"]["chain_valid"] is True
        assert RAW_LOG_SECRET not in detail.text
        approve = client.post(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf_id}/approve",
            json={"reason": "should not be possible"},
        )
        assert approve.status_code == 409, approve.text
        assert approve.json().get("code") == "WORKFLOW_NOT_APPROVABLE"
        _assert_no_writes(env, proposer_calls=1)
        _assert_no_secret_in_db(env)
