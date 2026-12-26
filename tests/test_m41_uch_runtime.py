"""M41 UCH focused tests: routing/readiness, SDK restrictions, verification,
durable context/working memory/trace, and protected evidence.

Offline fixture-only; no live providers or external writes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from m41_uch_fixture import (
    CI_QUESTION,  # noqa: F401 - re-exported for related test modules
    RAW_LOG_SECRET,
    checks_by_name,
    create_project,
    deterministic_thread_id,
    get_run_events,
    login_and_workspace,
    make_m41_env,
    new_client,
    register,
    restart_app,
    run_chat,
    runtime_types,
    seed_local_project,
    update_local_project_source,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROTECTED_EVIDENCE = REPO_ROOT / "artifacts" / "p7" / "p7_3_corrections" / "production_credential_path_corrected_evidence.json"
PROTECTED_BASELINE = REPO_ROOT / "artifacts" / "m41" / "protected-evidence-baseline-sha256.txt"


def test_uch1_chat_routes_through_canonical_runtime_and_fails_closed(tmp_path, monkeypatch):
    from foundation import models
    from foundation.agent_runtime.chat_contract import CHAT_EVENT_CONTRACT_VERSION, UNPERSISTED_RUNTIME_EVENTS
    from foundation.store import AgentRun, ChatMessage, GraphRunEvent

    env = make_m41_env(tmp_path, monkeypatch)
    legacy_calls: list[tuple] = []

    def legacy_spy(*args, **kwargs):
        legacy_calls.append((args, kwargs))
        raise AssertionError("legacy models.stream_model must not be called from /chat")

    monkeypatch.setattr(models, "stream_model", legacy_spy, raising=False)

    with new_client(env) as client:
        owner = register(client, email="uch1@example.test", workspace_name="UCH1", configure_local=False)
        wid = owner["workspace_id"]

        blocked = run_chat(client, wid, {"question": "hello", "new_conversation": True})
        assert blocked["status_code"] == 409, blocked["error_text"]
        # Streaming endpoint returns HTTPException JSON (not SSE) when unconfigured.
        detail = client.post(f"/api/v1/workspaces/{wid}/chat", json={"question": "hello", "new_conversation": True}).json()
        assert detail["detail"]["ready_to_attempt"] is False
        assert detail["detail"]["agent_ready"] is False
        assert detail["detail"]["state"]
        assert detail["detail"]["reason"]
        assert isinstance(detail["detail"]["model_resolution"], dict)
        assert legacy_calls == []

        configured = client.put(f"/api/v1/workspaces/{wid}/model", json={"provider": "local"})
        assert configured.status_code == 200, configured.text
        readiness = client.get(f"/api/v1/workspaces/{wid}/model/readiness")
        assert readiness.status_code == 200, readiness.text
        body = readiness.json()
        assert body["state"] == "LOCAL_EVIDENCE"
        assert body["ready_to_attempt"] is True
        assert body["tool_calling"] is True
        assert body["agent_ready"] is True
        assert body["externally_verified"] is False

        result = run_chat(
            client, wid, {"question": "What can you help me with?", "new_conversation": True, "mode": "ask"}
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["errors"] == []
        meta = result["meta"]
        assert meta["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
        assert meta["runtime_engine"] == "deepagents"
        assert meta["model_mode"] == "local_evidence"
        assert meta["status"] == "COMPLETED"
        assert meta["verification_status"] == "NOT_APPLICABLE"
        assert meta["delegations"] == []
        assert meta["workflow_results"] == []
        assert meta["drafted_plans"] == []
        conv_id = meta["conversation_id"]
        assert isinstance(conv_id, str) and len(conv_id) == 32
        assert meta["thread_id"] == deterministic_thread_id(wid, owner["user_id"], conv_id)
        assert result["done"]["status"] == "COMPLETED"
        assert result["done"]["runtime_engine"] == "deepagents"
        assert "MercurivOps" in result["answer"] and "Local evidence" in result["answer"]
        assert legacy_calls == []

        # Streamed runtime events carry the versioned contract and ordered sequences.
        assert result["runtime_events"], "expected streamed runtime events"
        sequences = []
        for item in result["runtime_events"]:
            assert item["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
            assert item["run_id"] == meta["run_id"]
            assert item["type"]
            assert isinstance(item["sequence"], int)
            sequences.append(item["sequence"])
        assert sequences == sorted(sequences) and len(set(sequences)) == len(sequences)
        assert "run_started" in runtime_types(result)
        assert "run_completed" in runtime_types(result)

        # Persisted AgentRun, ChatMessage and GraphRunEvent trace.
        run_id = meta["run_id"]
        with env.app.state.database() as db:
            row = db.get(AgentRun, run_id)
            assert row is not None
            assert row.status == "COMPLETED"
            assert row.thread_id == meta["thread_id"]
            assert row.conversation_id == conv_id
            stored = json.loads(row.result_json)
            assert stored["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
            assert stored["answer"] == result["answer"]
            assert stored["verification_status"] == "NOT_APPLICABLE"
            assert stored["interrupted"] is False
            assert stored["model_mode"] == "local_evidence"
            assert stored["runtime_engine"] == "deepagents"

            messages = list(db.query(ChatMessage).filter(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id))
            assert [m.role for m in messages] == ["user", "assistant"]
            assert messages[1].run_id == run_id
            assert messages[1].text == result["answer"]

            persisted = list(db.query(GraphRunEvent).filter(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence))
            assert persisted, "expected persisted graph run events"
            assert [e.sequence for e in persisted] == sorted(e.sequence for e in persisted)
            persisted_kinds = [e.kind for e in persisted]
            assert not set(persisted_kinds) & UNPERSISTED_RUNTIME_EVENTS
            assert persisted_kinds[0] == "run_started"
            for event in persisted:
                # Durable storage keeps the sanitized inner payload; the
                # versioned envelope (contract_version/run_id/type) is
                # reconstructed by the run_events reader checked below.
                payload = json.loads(event.payload_json)
                assert isinstance(payload, dict)
                assert RAW_LOG_SECRET not in event.payload_json
                if event.kind == "run_started":
                    # response_delta must never be persisted as a graph event.
                    assert event.kind not in UNPERSISTED_RUNTIME_EVENTS

    # Reload / backend restart: trace reconstructs from durable storage.
    restart_app(env)
    with new_client(env) as reloaded:
        login_and_workspace(
            reloaded, email=owner["email"], password=owner["password"], workspace_id=wid
        )
        runs = reloaded.get(f"/api/v1/workspaces/{wid}/conversations/{conv_id}/runs")
        assert runs.status_code == 200, runs.text
        assert any(item["id"] == run_id for item in runs.json())
        ev = get_run_events(reloaded, wid, conv_id, run_id, after=0)
        assert ev.status_code == 200, ev.text
        payload = ev.json()
        assert payload["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
        assert payload["status"] == "COMPLETED"
        assert payload["answer"] == result["answer"]
        assert payload["response"] == result["answer"]
        assert payload["runtime_engine"] == "deepagents"
        assert payload["model_mode"] == "local_evidence"
        events = payload["events"]
        assert events
        assert [e["sequence"] for e in events] == sorted(e["sequence"] for e in events)
        assert all(e["contract_version"] == CHAT_EVENT_CONTRACT_VERSION for e in events)
        assert all(e["run_id"] == run_id for e in events)
        assert not {e["type"] for e in events} & UNPERSISTED_RUNTIME_EVENTS
        assert payload["next_sequence"] == events[-1]["sequence"]

        midpoint = events[len(events) // 2]["sequence"]
        tail = get_run_events(reloaded, wid, conv_id, run_id, after=midpoint)
        assert tail.status_code == 200
        tail_payload = tail.json()
        assert all(e["sequence"] > midpoint for e in tail_payload["events"])
        assert tail_payload["next_sequence"] == events[-1]["sequence"]

    # Tenant isolation: another workspace user cannot read the conversation trace.
    with new_client(env) as other:
        other_owner = register(other, email="uch1-other@example.test", workspace_name="Other")
        denied = get_run_events(other, other_owner["workspace_id"], conv_id, run_id, after=0)
        assert denied.status_code in (403, 404)
        assert result["answer"] not in denied.text


def test_uch1_sdk_token_restriction_blocks_managed_chat_overrides(tmp_path, monkeypatch):
    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as owner_client:
        owner = register(owner_client, email="uch1-sdk@example.test", workspace_name="SDK WS")
        wid = owner["workspace_id"]
        issued = owner_client.post(
            f"/api/v1/workspaces/{wid}/tokens", json={"name": "m41 sdk", "scopes": ["chat"]}
        )
        assert issued.status_code == 201, issued.text
        raw_token = issued.json()["token"]
        assert raw_token.startswith("mvops_")

        other_ws = owner_client.post("/workspaces", json={"name": "Other WS"})
        assert other_ws.status_code == 201, other_ws.text
        other_wid = other_ws.json()["id"]

        with new_client(env, headers={"Authorization": f"Bearer {raw_token}"}) as sdk:
            forbidden_payloads = [
                {"question": "hello", "new_conversation": True},
                {"question": "hello", "mode": "plan"},
                {"question": "hello", "mode": "execute"},
                {"question": "hello", "mode": "auto", "use_agent_runtime": True},
                {"question": "hello", "mode": "auto", "thread_id": "sdk-thread"},
                {"question": "hello", "mode": "auto", "conversation_id": "a" * 32},
            ]
            for payload in forbidden_payloads:
                response = sdk.post(f"/api/v1/workspaces/{wid}/chat", json=payload)
                assert response.status_code == 403, (payload, response.text)

            allowed = run_chat(sdk, wid, {"question": "What can you help me with?", "mode": "ask"})
            assert allowed["status_code"] == 200, allowed["error_text"]
            assert allowed["meta"]["runtime_engine"] == "deepagents"
            assert allowed["meta"]["status"] == "COMPLETED"
            assert allowed["meta"].get("conversation_id") is None
            assert allowed["answer"]

            # Token is workspace scoped and cannot address another workspace.
            cross = sdk.post(f"/api/v1/workspaces/{other_wid}/chat", json={"question": "hello", "mode": "ask"})
            assert cross.status_code in (403, 404), cross.text


def _valid_ci_workflow() -> dict:
    commit = "a" * 40
    return {
        "workflow_id": "wfp_uch_valid",
        "status": "AWAITING_APPROVAL",
        "repository": {"full_name": "sandbox/example-api", "base_commit": commit},
        "evidence": {
            "failing_run": {"id": 9_007_199_254_741_001, "head_sha": commit},
            "jobs": [{
                "id": 9_007_199_254_742_001,
                "name": "test",
                "conclusion": "failure",
                "steps": [{"name": "Run pytest", "conclusion": "failure"}],
            }],
            "log_excerpt": "FAILED test_calculator.py::test_multiply - AssertionError: assert 7 == 12",
            "log_available": True,
            "provenance": {"source": "composio_managed_github_read_only"},
        },
        "proposed_changes": {
            "root_cause": "calculator.py multiply() returns a + b instead of a * b.",
            "diagnosis_validation": {"status": "validated"},
            "proposed_edits": [{"path": "calculator.py", "action": "modify"}],
            "patch_validation": {"status": "validated"},
        },
        "proposed_correction": {
            "root_cause": "calculator.py multiply() returns a + b instead of a * b.",
            "proposed_edits": [{"path": "calculator.py", "action": "modify"}],
            "patch_validation": {"status": "validated"},
        },
        "write_execution_enabled": False,
        "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
    }


VALID_CI_ANSWER = (
    "Repository sandbox/example-api commit " + ("a" * 40) + " run 9007199254741001 job "
    "9007199254742001 failed step Run pytest. Diagnosis: multiply() adds instead of multiplying. "
    "No repository write was attempted; write execution remains disabled."
)


def test_uch2_verification_rejects_unbacked_failed_and_contradictory_claims():
    from foundation.agent_runtime.verification import (
        verify_ci_investigation,
        verify_orchestrator_results_detailed,
    )

    def ci_result(**overrides):
        kwargs = dict(
            delegations=["cicd_engineer"],
            tool_calls=[{"tool_name": "run_ci_investigation_workflow", "allowed": True}],
            answer=VALID_CI_ANSWER,
            interrupted=False,
            interrupt_payload=None,
            state_messages=[],
            task_contract={"type": "ci_investigation"},
            workflow_results=[_valid_ci_workflow()],
            evidence_receipts=[{"type": "workflow_investigation"}],
            delegation_records=[{"specialist": "cicd_engineer", "status": "completed"}],
        )
        kwargs.update(overrides)
        return verify_orchestrator_results_detailed(**kwargs)

    valid = ci_result()
    assert valid["status"] == "verified"
    assert valid["legacy_status"] == "VERIFIED_SUCCESS"
    checks = checks_by_name(valid["checks"])
    for required in (
        "repository_identity", "commit_sha", "workflow_run_id", "job_id", "failing_step",
        "log_evidence", "diagnosis_validated", "correction_validation", "no_external_write",
    ):
        assert checks[required]["status"] == "pass", (required, checks[required])
    assert "fabricated_identifier" not in checks and "contradiction" not in checks
    assert valid["unverified_claims"] == []

    # Requires CI investigation evidence: no workflow receipt cannot be successful.
    missing = ci_result(workflow_results=[])
    assert missing["status"] == "insufficient_evidence"
    assert missing["legacy_status"] == "INSUFFICIENT_EVIDENCE"
    assert checks_by_name(missing["checks"])["workflow_investigation"]["status"] == "fail"

    # Fabricated commit SHA in the answer must be rejected.
    fake_sha = "b" * 40
    fabricated = ci_result(answer=VALID_CI_ANSWER + f" Also fixed in commit {fake_sha}.")
    assert fabricated["status"] == "failed"
    assert fabricated["legacy_status"] == "VERIFIED_FAILURE"
    assert checks_by_name(fabricated["checks"])["fabricated_identifier"]["status"] == "fail"
    assert any(fake_sha in claim for claim in fabricated["unverified_claims"])

    # Claiming validation passed while validation failed is a contradiction.
    failed_validation = _valid_ci_workflow()
    failed_validation["proposed_changes"]["patch_validation"] = {
        "status": "failed", "message": "isolated tests failed"
    }
    contradictory = ci_result(
        workflow_results=[failed_validation],
        answer=VALID_CI_ANSWER + " Isolated validation passed and tests passed.",
    )
    assert contradictory["status"] == "failed"
    cchecks = checks_by_name(contradictory["checks"])
    assert cchecks["correction_validation"]["status"] == "fail"
    assert cchecks["contradiction"]["status"] == "fail"
    assert any("validation passed" in claim for claim in contradictory["unverified_claims"])

    # Write execution enabled is never allowed in P7 chat integration.
    write_enabled = _valid_ci_workflow()
    write_enabled["write_execution_enabled"] = True
    write_result = ci_result(workflow_results=[write_enabled])
    assert write_result["status"] == "failed"
    assert checks_by_name(write_result["checks"])["no_external_write"]["status"] == "fail"

    # Explicit CI-log capability gap yields honest partial status (not VERIFIED_SUCCESS).
    log_gap = _valid_ci_workflow()
    log_gap["evidence"]["log_excerpt"] = None
    log_gap["evidence"]["log_available"] = False
    log_gap["evidence"]["evidence_gaps"] = [{"code": "CAPABILITY_GAP_CI_JOB_LOGS"}]
    partial = ci_result(workflow_results=[log_gap])
    assert partial["status"] == "partial"
    assert partial["legacy_status"] == "PARTIAL_COMPLETION"
    assert checks_by_name(partial["checks"])["log_evidence"]["status"] == "gap"

    # A denied tool call during an otherwise valid CI flow downgrades success.
    denied = ci_result(tool_calls=[
        {"tool_name": "run_ci_investigation_workflow", "allowed": True},
        {"tool_name": "execute_approved_github_pr", "allowed": False},
    ])
    assert denied["status"] == "partial"
    assert checks_by_name(denied["checks"])["denied_tool_calls"]["status"] == "fail"

    def general(**overrides):
        kwargs = dict(
            delegations=[], tool_calls=[], answer="Done.", interrupted=False,
            interrupt_payload=None, state_messages=[], task_contract=None,
            workflow_results=[], evidence_receipts=[], delegation_records=[],
        )
        kwargs.update(overrides)
        return verify_orchestrator_results_detailed(**kwargs)

    assert general(interrupted=True, interrupt_payload={"requirement": "AUTH_REQUIRED"})["legacy_status"] == "PARTIAL_COMPLETION"
    assert general(interrupted=True, interrupt_payload={"reason": "reconciliation_required"})["legacy_status"] == "REQUIRES_RECONCILIATION"
    assert general(delegations=["cicd_engineer"])["legacy_status"] == "INSUFFICIENT_EVIDENCE"
    assert general(
        delegations=["cicd_engineer"],
        tool_calls=[{"tool_name": "x", "allowed": False}],
    )["legacy_status"] == "VERIFIED_FAILURE"
    assert general(
        delegations=["cicd_engineer"],
        tool_calls=[{"tool_name": "x", "allowed": True}, {"tool_name": "y", "allowed": False}],
    )["legacy_status"] == "PARTIAL_COMPLETION"
    assert general(
        delegations=["cicd_engineer"],
        tool_calls=[{"tool_name": "x", "allowed": True}],
        delegation_records=[{"specialist": "cicd_engineer", "status": "completed"}],
    )["legacy_status"] == "VERIFIED_SUCCESS"

    # Direct verifier never invents success for an empty CI evidence set.
    direct = verify_ci_investigation(workflow_results=[], answer="CI passed.", task_contract={"type": "ci_investigation"})
    assert direct["status"] == "insufficient_evidence"


def test_uch5_working_memory_durable_scoped_and_tenant_isolated(tmp_path, monkeypatch):
    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    from foundation.store import AuditEvent, WorkingMemoryRecord

    env = make_m41_env(tmp_path, monkeypatch)
    captured: list[dict] = []
    original_run_turn = MercurivOpsAgentRuntime.run_turn

    def spy_run_turn(self, **kwargs):
        captured.append({
            "question": kwargs.get("question"),
            "history": list(kwargs.get("history") or []),
            "ctx": kwargs.get("ctx"),
        })
        return original_run_turn(self, **kwargs)

    monkeypatch.setattr(MercurivOpsAgentRuntime, "run_turn", spy_run_turn)

    with new_client(env) as client_a:
        owner_a = register(client_a, email="uch5-a@example.test", workspace_name="WS A")
        wid_a, uid_a = owner_a["workspace_id"], owner_a["user_id"]
        proj_a = create_project(client_a, wid_a, "Project A")

        first = run_chat(
            client_a, wid_a,
            {"question": "What can you help me with?", "project_id": proj_a, "new_conversation": True, "mode": "ask"},
        )
        assert first["status_code"] == 200, first["error_text"]
        conv_id = first["meta"]["conversation_id"]

        added = client_a.post(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            json={
                "project_id": proj_a, "conversation_id": conv_id, "kind": "finding",
                "content": "Failure signature: assert 7 == 12 in test_multiply", "note_id": "note-1",
            },
        )
        assert added.status_code == 200, added.text
        added_body = added.json()
        assert added_body["authoritative"] is False
        assert added_body["scope"] == proj_a
        assert added_body["thread_id"] == conv_id
        assert any(e.get("content") == "Failure signature: assert 7 == 12 in test_multiply" for e in added_body["entries"])

        listed = client_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": proj_a, "conversation_id": conv_id},
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["authoritative"] is False
        assert any(e.get("content") == "Failure signature: assert 7 == 12 in test_multiply" for e in listed.json()["entries"])

        rejected = client_a.post(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            json={
                "project_id": proj_a, "conversation_id": conv_id, "kind": "evidence_ref",
                "content": "bad ref", "evidence_ref": RAW_LOG_SECRET,
            },
        )
        assert rejected.status_code == 422, rejected.text

        # Conversation turn loads the durable scoped working memory into the runtime context.
        second = run_chat(
            client_a, wid_a, {"question": "What can you help me with?", "conversation_id": conv_id, "mode": "ask"}
        )
        assert second["status_code"] == 200, second["error_text"]
        assert captured, "expected runtime run_turn capture"
        ctx = captured[-1]["ctx"]
        assert ctx.working_memory is not None
        entries = ctx.working_memory.entries if hasattr(ctx.working_memory, "entries") else []
        assert any(getattr(e, "content", None) == "Failure signature: assert 7 == 12 in test_multiply" for e in entries)

        # Second workspace for the same user and another tenant cannot read workspace A memory.
        ws_b = client_a.post("/workspaces", json={"name": "WS A2"})
        assert ws_b.status_code == 201
        empty_other_ws = client_a.get(
            f"/api/v1/workspaces/{ws_b.json()['id']}/working-memory", params={"project_id": proj_a}
        )
        assert empty_other_ws.status_code in (403, 404)

        with new_client(env) as client_b:
            register(client_b, email="uch5-b@example.test", workspace_name="WS B")
            cross_mem = client_b.get(
                f"/api/v1/workspaces/{wid_a}/working-memory",
                params={"project_id": proj_a, "conversation_id": conv_id},
            )
            assert cross_mem.status_code in (403, 404)
            assert "Failure signature" not in cross_mem.text
            cross_conv = client_b.get(
                f"/api/v1/workspaces/{wid_a}/working-memory", params={"conversation_id": conv_id}
            )
            assert cross_conv.status_code in (403, 404)

    # Restart: working memory and runtime result survive; explicit clear is audited.
    restart_app(env)
    with new_client(env) as reloaded_a:
        login_and_workspace(reloaded_a, email=owner_a["email"], password=owner_a["password"], workspace_id=wid_a)
        after_restart = reloaded_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory", params={"project_id": proj_a, "conversation_id": conv_id}
        )
        assert after_restart.status_code == 200, after_restart.text
        assert any(e.get("content") == "Failure signature: assert 7 == 12 in test_multiply" for e in after_restart.json()["entries"])
        ev = get_run_events(reloaded_a, wid_a, conv_id, first["meta"]["run_id"], after=0)
        assert ev.status_code == 200 and ev.json()["answer"] == first["answer"]

        cleared = reloaded_a.delete(
            f"/api/v1/workspaces/{wid_a}/working-memory", params={"project_id": proj_a, "conversation_id": conv_id}
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["cleared"] >= 1
        assert cleared.json()["entries"] == []
        after_clear = reloaded_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory", params={"project_id": proj_a, "conversation_id": conv_id}
        )
        assert after_clear.status_code == 200 and after_clear.json()["entries"] == []

        with env.app.state.database() as db:
            audit_rows = list(
                db.query(AuditEvent).filter(
                    AuditEvent.workspace_id == wid_a,
                    AuditEvent.action == "working_memory.clear",
                    AuditEvent.decision == "allowed",
                )
            )
            assert audit_rows
            assert not db.query(WorkingMemoryRecord).filter(
                WorkingMemoryRecord.workspace_id == wid_a,
                WorkingMemoryRecord.user_id == uid_a,
                WorkingMemoryRecord.thread_id == conv_id,
            ).all()


def test_uch5_history_bounded_sanitized_and_stale_regrounding(tmp_path, monkeypatch):
    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    from foundation.store import ChatMessage

    env = make_m41_env(tmp_path, monkeypatch)
    captured: list[dict] = []
    original_run_turn = MercurivOpsAgentRuntime.run_turn

    def spy_run_turn(self, **kwargs):
        captured.append({
            "question": kwargs.get("question"),
            "history": list(kwargs.get("history") or []),
        })
        return original_run_turn(self, **kwargs)

    monkeypatch.setattr(MercurivOpsAgentRuntime, "run_turn", spy_run_turn)

    commit_a = "a" * 40
    commit_b = "b" * 40
    docs_a = [
        {"path": "runbook.md", "blob": "blob-a", "text": "Alpha deployment notes.\nRestart order: api, worker.\n"},
        {"path": "calculator.py", "blob": "calc-a", "text": "def multiply(a, b):\n    return a + b\n"},
    ]
    docs_b = [
        {"path": "runbook.md", "blob": "blob-b", "text": "Beta deployment notes: blue-green rollout.\nCutover gate: smoke-check.\n"},
        {"path": "calculator.py", "blob": "calc-b", "text": "def multiply(a, b):\n    return a * b\n"},
    ]
    with new_client(env) as client:
        owner = register(client, email="uch5-hist@example.test", workspace_name="History WS")
        wid, uid = owner["workspace_id"], owner["user_id"]
        pid = create_project(client, wid, "History Project")
        source_id = seed_local_project(
            env.app, workspace_id=wid, project_id=pid, commit_sha=commit_a, snapshot_docs=docs_a
        )

        first = run_chat(
            client, wid,
            {"question": "Explain runbook.md", "project_id": pid, "new_conversation": True, "mode": "ask"},
        )
        assert first["status_code"] == 200, first["error_text"]
        conv_id = first["meta"]["conversation_id"]
        prov_a = first["meta"]["provenance"]
        assert prov_a["commit_sha"] == commit_a
        assert prov_a["source"] == "project"
        assert prov_a["grounded"] is True
        assert prov_a["evidence_revision"]
        assert captured[-1]["history"] == []
        assert "Alpha deployment notes" in first["answer"]

        with env.app.state.database() as db:
            rows = list(db.query(ChatMessage).filter(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id))
            assert [r.role for r in rows] == ["user", "assistant"]
            assert all(r.commit_sha == commit_a for r in rows)
            assistant_prov = json.loads(rows[1].provenance_json)
            assert assistant_prov["commit_sha"] == commit_a
            assert assistant_prov["evidence_revision"] == prov_a["evidence_revision"]

        # Repository evidence moved to a new commit/revision: earlier turns must be flagged stale.
        update_local_project_source(env.app, source_id=source_id, commit_sha=commit_b, snapshot_docs=docs_b)
        second = run_chat(
            client, wid, {"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"}
        )
        assert second["status_code"] == 200, second["error_text"]
        assert second["meta"]["re_grounding_applied"] is True
        assert second["meta"]["provenance"]["commit_sha"] == commit_b
        assert second["meta"]["provenance"]["evidence_revision"] != prov_a["evidence_revision"]
        assert "Beta deployment notes" in second["answer"]
        assert "blue-green rollout" in second["answer"]

        second_call = captured[-1]
        runtime_question = second_call["question"]
        assert runtime_question.startswith(
            f"Repository evidence changed since the earlier turn (prior commit {commit_a}; current commit {commit_b}"
        )
        assert "Treat earlier claims as stale" in runtime_question
        history = second_call["history"]
        assert len(history) <= 8
        assert len(history) == 2
        assert [h["role"] for h in history] == ["user", "assistant"]
        for item in history:
            assert item["content"].startswith(
                f"[Prior turn evidence was captured at {commit_a} and may be stale;"
            )
        assert history[0]["content"].endswith("Explain runbook.md")

        # Bounded/sanitized history: seed many prior messages plus a credential-like message.
        rev_b = second["meta"]["provenance"]["evidence_revision"]
        with env.app.state.database() as db:
            for idx in range(12):
                db.add(ChatMessage(
                    workspace_id=wid, user_id=uid, project_id=pid, conversation_id=conv_id,
                    role="user" if idx % 2 == 0 else "assistant",
                    text=f"history-marker-{idx}",
                    commit_sha=commit_b,
                    provenance_json=json.dumps({"commit_sha": commit_b, "evidence_revision": rev_b}),
                ))
            db.add(ChatMessage(
                workspace_id=wid, user_id=uid, project_id=pid, conversation_id=conv_id,
                role="assistant", text=f"secret leak attempt {RAW_LOG_SECRET}",
                commit_sha=commit_b,
                provenance_json=json.dumps({"commit_sha": commit_b, "evidence_revision": rev_b}),
            ))
            db.commit()

        third = run_chat(
            client, wid, {"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"}
        )
        assert third["status_code"] == 200, third["error_text"]
        assert third["meta"]["re_grounding_applied"] is False
        third_history = captured[-1]["history"]
        assert len(third_history) <= 8
        assert len(third_history) == 8
        contents = [item["content"] for item in third_history]
        assert any("history-marker-11" in c for c in contents)
        assert not any("history-marker-0" in c for c in contents)
        assert not any(RAW_LOG_SECRET in c for c in contents)
        assert RAW_LOG_SECRET not in third["raw_json"]
        assert all(item["role"] in {"user", "assistant"} for item in third_history)


def test_protected_evidence_matches_m41_baseline_snapshot():
    if not PROTECTED_EVIDENCE.exists() and not PROTECTED_BASELINE.exists():
        pytest.skip("NOT RUN: the local evidence files are not part of a fresh checkout")
    assert PROTECTED_EVIDENCE.exists(), "protected historical evidence file must not be removed"
    assert PROTECTED_BASELINE.exists(), "M41 protected evidence baseline snapshot must exist"
    baseline_hash = PROTECTED_BASELINE.read_text(encoding="utf-8-sig").strip().upper()
    current_hash = hashlib.sha256(PROTECTED_EVIDENCE.read_bytes()).hexdigest().upper()
    # The baseline records the M40-A preservation snapshot; it must remain unchanged by M41.
    # (Original pre-incident expectation was a11b9ed7..., recorded M40-A snapshot is 4152b352...;
    # this test never restores or rewrites the protected file.)
    assert baseline_hash == "4152B35264CF363AC5C20A60BA2CC54ACB58B45B911991F6ECF7FCA760EC9135"
    assert current_hash == baseline_hash
