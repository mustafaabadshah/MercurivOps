"""M41 UCH managed-authorization tests (offline fixture only).

Verifies the UCH-3 boundary end to end: in-chat GitHub authorization interrupt,
attempt completion, explicit repository grant, strict resume validation,
tenant isolation, cancellation, revocation, stranded RESUMING reconciliation,
phase events, durable persistence, audit evidence and restart reconstruction.
No live provider or external write is contacted.
"""

from __future__ import annotations

import json
import time

from m41_uch_fixture import (
    CI_QUESTION,
    MANAGED_GITHUB_READ_SLUGS,
    RAW_LOG_SECRET,
    WRITE_OPS,
    checks_by_name,
    create_project,
    deterministic_thread_id,
    find_runtime_event,
    get_run_events,
    interrupt_payload,
    login_and_workspace,
    make_m41_env,
    managed_connection_id,
    new_client,
    register,
    restart_app,
    run_chat,
    runtime_types,
    seed_managed_project,
)

CONTRACT_VERSION = "m41.chat.v1"
FAILED_RUN_ID = 9_007_199_254_741_001
JOB_ID = 9_007_199_254_742_001
REQUIRED_CHECKS = (
    "repository_identity",
    "commit_sha",
    "workflow_run_id",
    "job_id",
    "failing_step",
    "log_evidence",
    "diagnosis_validated",
    "correction_validation",
    "no_external_write",
)


def _start_pending(env, client, *, email: str, workspace_name: str = "UCH3 Managed"):
    owner = register(client, email=email, workspace_name=workspace_name)
    wid, uid = owner["workspace_id"], owner["user_id"]
    pid = create_project(client, wid, "UCH3 Project")
    seed = seed_managed_project(
        env.app,
        workspace_id=wid,
        project_id=pid,
        user_id=uid,
        env=env,
        connected=False,
        granted=False,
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


def _assert_no_writes(env, *, proposer_calls: int = 0):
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


def _assert_no_secret_in_db(env):
    from foundation.store import (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowAuditEventRecord,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
        ProjectSourceRecord,
        Repository,
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
    )

    models = (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowAuditEventRecord,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
        ProjectSourceRecord,
        Repository,
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
    )
    with env.app.state.database() as db:
        for model in models:
            for row in db.query(model).all():
                blob = json.dumps(
                    {col.name: getattr(row, col.name) for col in model.__table__.columns},
                    default=str,
                )
                assert RAW_LOG_SECRET not in blob, f"secret leaked into {model.__tablename__}"


def _event_index(events: list[dict], kind: str, *, start: int = 0) -> int:
    for idx in range(start, len(events)):
        if events[idx].get("type") == kind:
            return idx
    raise AssertionError(f"missing event type {kind}: {[e.get('type') for e in events]}")


def test_uch3_managed_auth_grant_resume_end_to_end(tmp_path, monkeypatch):
    from foundation.store import (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
    )

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        owner, wid, uid, pid, seed, result = _start_pending(
            env, client, email="uch3-full@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["errors"] == []
        meta = result["meta"]
        assert meta["contract_version"] == CONTRACT_VERSION
        assert meta["status"] == "INTERRUPTED"
        assert meta["runtime_engine"] == "deepagents"
        assert meta["model_mode"] == "local_evidence"
        assert meta["verification_status"] == "PARTIAL_COMPLETION"
        assert meta["delegations"] == ["cicd_engineer"]
        assert meta["delegation_records"], "expected persisted delegation trace"
        assert meta["workflow_results"] == []
        assert meta["drafted_plans"] == []
        assert meta["re_grounding_applied"] is False
        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]
        thread_id = meta["thread_id"]
        assert thread_id == deterministic_thread_id(wid, uid, conv_id)
        assert result["done"]["status"] == "INTERRUPTED"
        assert RAW_LOG_SECRET not in result["raw_json"]
        assert RAW_LOG_SECRET not in result["answer"]

        # Structured AUTH_REQUIRED interrupt payload.
        payload = interrupt_payload(result)
        assert payload["requirement"] == "AUTH_REQUIRED"
        assert payload["purpose"] == "in_chat_auth"
        assert payload["toolkit"] == "github"
        assert payload["provider_id"] == "github"
        assert payload["workspace_id"] == wid
        assert payload["project_id"] == pid
        assert payload["conversation_id"] == conv_id
        assert payload["thread_id"] == thread_id
        assert payload["run_id"] == run_id
        assert payload["resource_id"] == seed["resource_id"]
        assert payload["repository_id"] == str(env.harness.repository_id)
        assert payload["repository_name"] == env.harness.full_name
        attempt_id = payload["attempt_id"]
        assert attempt_id.startswith("mauth_")
        assert isinstance(payload["expires_at"], int)
        assert payload["authorize_url"].startswith("https://backend.composio.dev/connect/")
        assert attempt_id in payload["authorize_url"]
        assert "Connect your GitHub account" in payload["message"]
        assert "Connect your GitHub account" in result["answer"]

        # Runtime phase ordering and event contract for the initial interrupt.
        types = runtime_types(result)
        for required in (
            "run_started",
            "delegation_started",
            "auth_required",
            "auth_pending",
            "interrupt",
        ):
            assert required in types, f"missing runtime event {required}: {types}"
        assert types[0] == "run_started"
        i_req = types.index("auth_required")
        i_pend = types.index("auth_pending")
        i_int = types.index("interrupt")
        assert i_req < i_pend < i_int
        sequences = []
        for item in result["runtime_events"]:
            assert item["contract_version"] == CONTRACT_VERSION
            assert item["run_id"] == run_id
            assert isinstance(item["sequence"], int)
            sequences.append(item["sequence"])
        # SSE delivery order is not guaranteed; the contract sequences are unique and contiguous.
        assert sorted(sequences) == list(range(1, len(sequences) + 1))
        req_evt = find_runtime_event(result, "auth_required")
        assert req_evt["payload"]["requirement"] == "AUTH_REQUIRED"
        assert req_evt["payload"]["resource_id"] == seed["resource_id"]
        assert req_evt["payload"]["repository_name"] == env.harness.full_name
        pend_evt = find_runtime_event(result, "auth_pending")
        assert pend_evt["payload"]["requirement"] == "AUTH_REQUIRED"
        int_evt = find_runtime_event(result, "interrupt")
        assert int_evt["payload"]["auth_requirement"]["attempt_id"] == attempt_id
        assert int_evt["payload"]["requirement"] == "AUTH_REQUIRED"

        # Connect-link creation is local fixture only; no write or proposer activity.
        assert len(env.state["link_calls"]) == 1
        assert attempt_id in env.state["link_calls"][0]["callback_url"]
        _assert_no_writes(env, proposer_calls=0)

        # Durable initial run/event persistence.
        with env.app.state.database() as db:
            run_row = db.get(AgentRun, run_id)
            assert run_row is not None
            assert run_row.status == "INTERRUPTED"
            assert run_row.thread_id == thread_id
            stored = json.loads(run_row.result_json)
            assert stored["status"] == "INTERRUPTED"
            assert stored["interrupted"] is True
            assert stored["interrupt_payload"]["attempt_id"] == attempt_id
            assert stored["workflow_results"] == []
            graph_events = list(
                db.query(GraphRunEvent)
                .filter(GraphRunEvent.run_id == run_id)
                .order_by(GraphRunEvent.sequence)
            )
            kinds = [e.kind for e in graph_events]
            assert kinds[0] == "run_started"
            for required in ("auth_required", "auth_pending", "interrupt"):
                assert required in kinds, kinds
            assert [e.sequence for e in graph_events] == list(range(1, len(graph_events) + 1))
            assert kinds.index("auth_required") < kinds.index("auth_pending") < kinds.index("interrupt")
            assert kinds.index("interrupt") < kinds.index("verification_started") < kinds.index("approval_required")
            assert RAW_LOG_SECRET not in "".join(e.payload_json or "" for e in graph_events)
            assert list(db.query(EngineeringWorkflowRunRecord).all()) == []

        # Manual provider completion is not trusted until the fixture callback completes.
        status_url = f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/status"
        st1 = client.get(status_url)
        assert st1.status_code == 200, st1.text
        assert st1.json() == {
            "attempt_id": attempt_id,
            "provider_id": "github",
            "status": "pending",
            "connection_id": None,
            "grant_ready": False,
            "can_auto_resume": False,
        }

        complete = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/complete",
            json={},
        )
        assert complete.status_code == 200, complete.text
        comp = complete.json()
        conn_id = managed_connection_id(wid, uid)
        assert comp["status"] == "connected"
        assert comp["connection_id"] == conn_id
        assert comp["connected_account_id"].startswith("ca_m41_")
        assert comp["external_account_id"] == "gh_acct_p73"
        assert comp["display_name"] == "m41-fixture-account"
        assert comp["thread_id"] == thread_id
        assert comp["run_id"] == run_id
        assert RAW_LOG_SECRET not in complete.text
        repeat_complete = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/complete",
            json={},
        )
        assert repeat_complete.status_code == 409, repeat_complete.text
        st2 = client.get(status_url)
        assert st2.status_code == 200
        assert st2.json() == {
            "attempt_id": attempt_id,
            "provider_id": "github",
            "status": "connected",
            "connection_id": conn_id,
            "grant_ready": False,
            "can_auto_resume": False,
        }
        with env.app.state.database() as db:
            conn_row = db.get(SelfServiceConnectionRecord, conn_id)
            assert conn_row is not None
            assert conn_row.workspace_id == wid
            assert conn_row.owner_id == uid
            assert conn_row.status == "CONNECTED"
            assert conn_row.provider_id == "github"

        # Wrong repository is denied by the provider-observed identity; valid grant is explicit.
        wrong_grant = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "wrong/wrong"},
        )
        assert wrong_grant.status_code == 403, wrong_grant.text
        grant = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": env.harness.full_name},
        )
        assert grant.status_code == 201, grant.text
        grant_body = grant.json()
        assert grant_body["grant_id"].startswith("rg_cmp_")
        assert grant_body["resource_id"] == seed["resource_id"]
        assert grant_body["repository_full_name"] == env.harness.full_name
        assert grant_body["status"] == "ACTIVE"
        st3 = client.get(status_url)
        assert st3.status_code == 200
        assert st3.json()["status"] == "connected"
        assert st3.json()["grant_ready"] is True
        assert st3.json()["can_auto_resume"] is True
        with env.app.state.database() as db:
            remaining_grants = list(db.query(ResourceGrantRecord).all())
            assert len(remaining_grants) == 1
            assert remaining_grants[0].resource_id == seed["resource_id"]
            assert remaining_grants[0].status == "ACTIVE"

        # Strict body schema and thread binding reject malformed/unknown resume attempts.
        resume_url = f"/api/v1/workspaces/{wid}/conversations/{conv_id}/resume-managed"
        bad_extra = client.post(
            resume_url,
            json={
                "thread_id": thread_id,
                "connection_id": conn_id,
                "resource_id": seed["resource_id"],
                "cancel": False,
                "extra_field": "nope",
            },
        )
        assert bad_extra.status_code == 422, bad_extra.text
        bad_thread = client.post(
            resume_url,
            json={
                "thread_id": "wrong-thread",
                "connection_id": conn_id,
                "resource_id": seed["resource_id"],
                "cancel": False,
            },
        )
        assert bad_thread.status_code == 409, bad_thread.text
        assert "No interrupted run" in bad_thread.json()["detail"]
        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "INTERRUPTED"

        # Authorized resume executes the managed read-only investigation through the shared context.
        resume = client.post(
            resume_url,
            json={
                "thread_id": thread_id,
                "connection_id": conn_id,
                "resource_id": seed["resource_id"],
                "cancel": False,
            },
        )
        assert resume.status_code == 200, resume.text
        rb = resume.json()
        assert rb["status"] == "COMPLETED"
        assert rb["interrupted"] is False
        assert rb["thread_id"] == thread_id
        assert rb["run_id"] == run_id
        assert rb["resume_run_id"] and rb["resume_run_id"] != run_id
        assert rb["runtime_engine"] == "deepagents"
        assert rb["model_mode"] == "local_evidence"
        assert rb["verification_status"] == "VERIFIED_SUCCESS", rb.get("verification_reasons")
        assert rb["unverified_claims"] == []
        assert rb["delegations"] == ["cicd_engineer"]
        assert rb["delegation_records"]
        assert rb["re_grounding_applied"] is False
        assert "task_contract" in rb
        assert rb["model_resolution"]["state"] == "LOCAL_EVIDENCE"
        assert rb["provenance"]["commit_sha"] == env.head
        assert rb["provenance"]["grounded"] is True
        checks = checks_by_name(rb["verification_checks"])
        for required in REQUIRED_CHECKS:
            assert required in checks, sorted(checks)
            assert checks[required]["status"] == "pass", checks[required]
        assert "fail" not in {c["status"] for c in rb["verification_checks"]}

        assert len(rb["workflow_results"]) == 1
        wf = rb["workflow_results"][0]
        assert str(wf["workflow_id"]).startswith("wfp_")
        assert wf["status"] == "AWAITING_APPROVAL"
        assert wf["decision_only"] is True
        assert wf["execution_permitted"] is False
        assert wf["write_execution_enabled"] is False
        assert wf["repository"]["full_name"] == env.harness.full_name
        assert wf["repository"]["base_commit"] == env.head
        assert wf["evidence"]["source"] == "composio_managed_github_read_only"
        assert wf["evidence"]["log_retrieval_source"] == "m50_github_engine"
        assert wf["evidence"]["log_available"] is True
        assert "[REDACTED]" in wf["evidence"]["log_excerpt"]
        assert wf["validation"]["diagnosis"]["validated"] is True
        assert wf["validation"]["patch"]["status"] == "validated"
        assert len(rb["drafted_plans"]) == 1
        draft = rb["drafted_plans"][0]
        assert draft["plan_id"] == wf["plan_id"]
        assert draft["revision"] == wf["plan_revision"]
        assert draft["digest"] == wf["plan_digest"]
        assert draft["workflow_id"] == wf["workflow_id"]
        assert draft["decision_only"] is True
        assert draft["execution_permitted"] is False
        assert draft["write_execution_enabled"] is False
        answer = rb["answer"]
        assert "Local evidence mode (deterministic; no external LLM key configured)." in answer
        assert env.harness.full_name in answer
        assert env.head[:12] in answer
        assert str(FAILED_RUN_ID) in answer
        assert str(JOB_ID) in answer
        assert "Run pytest" in answer
        assert "Diagnosis (evidence-grounded):" in answer
        assert "Proposed correction (not executed):" in answer
        assert "Isolated validation: validated (write_execution_enabled=false)." in answer
        assert "decision-only review; execution_permitted=false." in answer
        assert "No branch, pull request, or repository write was attempted" in answer
        assert RAW_LOG_SECRET not in answer
        assert RAW_LOG_SECRET not in json.dumps(rb, default=str)

        # Phase trace: connected -> grant_required -> granted -> resumed -> completed.
        ev = get_run_events(client, wid, conv_id, run_id, after=0)
        assert ev.status_code == 200, ev.text
        evp = ev.json()
        assert evp["contract_version"] == CONTRACT_VERSION
        assert evp["run_id"] == run_id
        assert evp["status"] == "COMPLETED"
        assert evp["verification_status"] == "VERIFIED_SUCCESS"
        assert evp["interrupted"] is False
        assert evp["answer"] == answer
        assert len(evp["workflow_results"]) == 1
        assert evp["workflow_results"][0]["workflow_id"] == wf["workflow_id"]
        assert len(evp["drafted_plans"]) == 1
        events = evp["events"]
        assert events
        assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
        assert all(e["contract_version"] == CONTRACT_VERSION for e in events)
        assert all(e["run_id"] == run_id for e in events)
        assert RAW_LOG_SECRET not in ev.text
        assert evp["next_sequence"] == events[-1]["sequence"]

        event_types = [e["type"] for e in events]
        chain = [
            "auth_required",
            "auth_pending",
            "interrupt",
            "run_resumed",
            "connected",
            "grant_required",
            "granted",
            "resumed",
            "workflow_started",
            "workflow_investigation_result",
            "plan_created",
            "plan_approval_required",
            "completed",
        ]
        positions = [_event_index(events, kind) for kind in chain]
        assert positions == sorted(positions), (chain, event_types)
        assert "workflow_failed" not in event_types
        assert "failed" not in event_types
        by_type = {}
        for e in events:
            by_type.setdefault(e["type"], []).append(e)
        assert by_type["connected"][0]["payload"]["connection_id"] == conn_id
        assert by_type["grant_required"][0]["payload"]["requirement"] == "RESOURCE_GRANT_REQUIRED"
        assert by_type["grant_required"][0]["payload"]["resource_id"] == seed["resource_id"]
        assert by_type["granted"][0]["payload"]["resource_id"] == seed["resource_id"]
        assert by_type["resumed"][0]["payload"]["requirement"] == "AUTH_REQUIRED"
        assert by_type["workflow_started"][0]["payload"]["workflow_id"] == wf["workflow_id"]
        assert by_type["workflow_started"][0]["payload"]["idempotency_key"].startswith("chat-")
        assert by_type["completed"][0]["payload"]["decision_only"] is True
        assert by_type["completed"][0]["payload"]["write_execution_enabled"] is False
        last = events[-1]
        assert last["type"] == "managed_phase"
        assert last["payload"]["phase"] == "completed"
        assert last["payload"]["resume_run_id"] == rb["resume_run_id"]
        run_completed = _event_index(events, "run_completed")
        assert run_completed < len(events) - 1

        # Persisted run state, child resume run, messages and audit chain.
        with env.app.state.database() as db:
            parent = db.get(AgentRun, run_id)
            assert parent is not None
            assert parent.status == "COMPLETED"
            stored = json.loads(parent.result_json)
            assert stored["status"] == "COMPLETED"
            assert stored["phase"] == "COMPLETED"
            assert stored["resumed"] is True
            assert stored["interrupted"] is False
            assert stored["connection_id"] == conn_id
            assert stored["resource_id"] == seed["resource_id"]
            assert stored["provenance"]["commit_sha"] == env.head
            assert stored["verification_status"] == "VERIFIED_SUCCESS"
            assert len(stored["workflow_results"]) == 1
            assert stored["workflow_results"][0]["workflow_id"] == wf["workflow_id"]
            assert len(stored["drafted_plans"]) == 1
            child = db.get(AgentRun, rb["resume_run_id"])
            assert child is not None
            assert child.status == "COMPLETED"
            assert child.summary == "deepagents completed"
            messages = list(
                db.query(ChatMessage)
                .filter(ChatMessage.conversation_id == conv_id)
                .order_by(ChatMessage.id)
            )
            assert [m.role for m in messages] == ["user", "assistant", "assistant"]
            assert messages[1].run_id == run_id
            assert "Connect your GitHub account" in messages[1].text
            assert messages[2].run_id == rb["resume_run_id"]
            assert messages[2].text == answer
            assert messages[2].commit_sha == env.head
            assert json.loads(messages[2].provenance_json)["commit_sha"] == env.head
            workflow_rows = list(db.query(EngineeringWorkflowRunRecord).all())
            assert len(workflow_rows) == 1
            assert workflow_rows[0].id == wf["workflow_id"]
            assert workflow_rows[0].status == "AWAITING_APPROVAL"
            assert workflow_rows[0].idempotency_key.startswith("chat-")
            actions = [(a.action, a.decision) for a in db.query(AuditEvent).all()]
            assert ("managed.auth.completed", "allowed") in actions
            assert ("managed.repository.granted", "allowed") in actions
            assert ("managed.run.resumed", "allowed") in actions
            resumed_audit = (
                db.query(AuditEvent)
                .filter(AuditEvent.action == "managed.run.resumed")
                .one()
            )
            assert resumed_audit.target == run_id
            assert resumed_audit.detail == seed["resource_id"]

        _assert_no_writes(env, proposer_calls=1)

        # Audit verification and workflow detail remain valid.
        verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert verify.status_code == 200, verify.text
        assert verify.json()["valid"] is True
        detail = client.get(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf['workflow_id']}"
        )
        assert detail.status_code == 200, detail.text
        detail_body = detail.json()
        assert detail_body["status"] == "AWAITING_APPROVAL"
        assert detail_body["write_execution_enabled"] is False
        assert detail_body["audit"]["chain_valid"] is True
        assert detail_body["audit"]["workspace_chain_valid"] is True
        assert RAW_LOG_SECRET not in detail.text

        # Authoritative evidence stays read-only: only the six-tool allowlist + M50 read_logs.
        slugs = {call["slug"] for call in env.state["session_calls"]}
        assert slugs
        assert slugs <= MANAGED_GITHUB_READ_SLUGS, slugs
        assert "read_logs" in [entry.get("op") for entry in env.harness.requests]

    # Restart / reload reconstructs the same completed trace and workflow evidence.
    restart_app(env)
    with new_client(env) as reloaded:
        login_and_workspace(
            reloaded,
            email=owner["email"],
            password=owner["password"],
            workspace_id=wid,
        )
        ev2 = get_run_events(reloaded, wid, conv_id, run_id, after=0)
        assert ev2.status_code == 200, ev2.text
        evp2 = ev2.json()
        assert evp2["status"] == "COMPLETED"
        assert evp2["verification_status"] == "VERIFIED_SUCCESS"
        assert evp2["answer"] == answer
        assert len(evp2["workflow_results"]) == 1
        assert evp2["workflow_results"][0]["workflow_id"] == wf["workflow_id"]
        assert len(evp2["drafted_plans"]) == 1
        types2 = [e["type"] for e in evp2["events"]]
        for kind in (
            "auth_required",
            "auth_pending",
            "interrupt",
            "connected",
            "grant_required",
            "granted",
            "resumed",
            "workflow_started",
            "plan_approval_required",
            "completed",
            "managed_phase",
        ):
            assert kind in types2, (kind, types2)
        assert all(e["contract_version"] == CONTRACT_VERSION for e in evp2["events"])
        assert RAW_LOG_SECRET not in ev2.text
        detail2 = reloaded.get(
            f"/api/v1/workspaces/{wid}/projects/{pid}/workflows/{wf['workflow_id']}"
        )
        assert detail2.status_code == 200
        assert detail2.json()["audit"]["chain_valid"] is True
    _assert_no_secret_in_db(env)


def test_uch3_cancel_resume_and_tenant_isolation(tmp_path, monkeypatch):
    from foundation.store import AgentRun, AuditEvent, ChatMessage, Member, OrganizationMember, Workspace

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        _owner, wid, _uid, _pid, _seed, result = _start_pending(
            env, client, email="uch3-cancel@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        meta = result["meta"]
        assert meta["status"] == "INTERRUPTED"
        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]
        thread_id = meta["thread_id"]
        attempt_id = interrupt_payload(result)["attempt_id"]
        resume_url = f"/api/v1/workspaces/{wid}/conversations/{conv_id}/resume-managed"

        # Another tenant cannot read the attempt or resume the conversation.
        with new_client(env) as other:
            other_owner = register(
                other, email="uch3-other@example.test", workspace_name="Other Tenant"
            )
            other_wid, other_uid = other_owner["workspace_id"], other_owner["user_id"]
            cross_attempt = other.get(
                f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/status"
            )
            assert cross_attempt.status_code in (403, 404), cross_attempt.text
            cross_complete = other.post(
                f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/complete",
                json={},
            )
            assert cross_complete.status_code in (403, 404), cross_complete.text
            cross_resume = other.post(
                resume_url, json={"thread_id": thread_id, "cancel": True}
            )
            assert cross_resume.status_code in (403, 404), cross_resume.text
            assert answer_not_leaked(cross_resume.text)

            # Cross-workspace mismatch with the owner's own conversation id also fails.
            wrong_ws = client.post(
                f"/api/v1/workspaces/{other_wid}/conversations/{conv_id}/resume-managed",
                json={"thread_id": thread_id, "cancel": True},
            )
            assert wrong_ws.status_code in (403, 404), wrong_ws.text

            # Even an added workspace member cannot resume another user's conversation.
            with env.app.state.database.begin() as db:
                ws = db.get(Workspace, wid)
                assert ws is not None
                db.add(Member(workspace_id=wid, user_id=other_uid, role="member", status="ACTIVE"))
                db.add(OrganizationMember(organization_id=ws.organization_id, user_id=other_uid, role="member"))
            member_resume = other.post(
                resume_url, json={"thread_id": thread_id, "cancel": True}
            )
            assert member_resume.status_code == 404, member_resume.text
            assert "Conversation not found" in member_resume.json().get("detail", "")
            member_status = other.get(
                f"/api/v1/workspaces/{wid}/managed-integrations/attempts/{attempt_id}/status"
            )
            assert member_status.status_code == 404, member_status.text

        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "INTERRUPTED"

        # Explicit cancellation resumes the checkpoint as cancelled, with no workflow or write.
        cancel = client.post(resume_url, json={"thread_id": thread_id, "cancel": True})
        assert cancel.status_code == 200, cancel.text
        cb = cancel.json()
        assert cb["status"] == "CANCELLED"
        assert cb["interrupted"] is False
        assert cb["workflow_results"] == []
        assert cb["drafted_plans"] == []
        assert cb["delegations"] == ["cicd_engineer"]
        assert cb["verification_status"] != "VERIFIED_SUCCESS"
        assert cb["verification_status"] in {
            "VERIFIED_FAILURE",
            "PARTIAL_COMPLETION",
            "INSUFFICIENT_EVIDENCE",
            "REJECTED_INVALID",
            "NOT_APPLICABLE",
        }
        cancel_answer = cb["answer"]
        assert "Local evidence mode" in cancel_answer
        assert "CI investigation cancelled" in cancel_answer
        assert "No repository write was attempted" in cancel_answer
        assert "Proposed correction (not executed):" not in cancel_answer
        assert "Next action: review the decision-only plan in chat." not in cancel_answer
        assert RAW_LOG_SECRET not in cancel_answer
        assert RAW_LOG_SECRET not in json.dumps(cb, default=str)

        ev = get_run_events(client, wid, conv_id, run_id, after=0)
        assert ev.status_code == 200, ev.text
        evp = ev.json()
        assert evp["status"] == "CANCELLED"
        event_types = [e["type"] for e in evp["events"]]
        assert "run_resumed" in event_types
        assert "cancelled" in event_types, event_types
        assert "workflow_started" not in event_types
        assert "plan_created" not in event_types
        last = evp["events"][-1]
        assert last["type"] == "managed_phase"
        assert last["payload"]["phase"] == "cancelled"
        assert last["payload"]["resume_run_id"] == cb["resume_run_id"]
        assert evp["workflow_results"] == []
        assert evp["drafted_plans"] == []
        assert all(e["contract_version"] == CONTRACT_VERSION for e in evp["events"])
        assert RAW_LOG_SECRET not in ev.text

        with env.app.state.database() as db:
            run_row = db.get(AgentRun, run_id)
            assert run_row.status == "CANCELLED"
            stored = json.loads(run_row.result_json)
            assert stored["status"] == "CANCELLED"
            assert stored["resumed"] is True
            assert stored["cancelled"] is True
            assert stored["workflow_results"] == []
            assert list(db.query(ChatMessage).filter(ChatMessage.conversation_id == conv_id)) and [
                m.role for m in db.query(ChatMessage)
                .filter(ChatMessage.conversation_id == conv_id)
                .order_by(ChatMessage.id)
            ] == ["user", "assistant", "assistant"]
            audits = list(db.query(AuditEvent).filter(AuditEvent.action == "managed.run.cancelled"))
            assert len(audits) == 1
            assert audits[0].decision == "allowed"
            assert audits[0].target == run_id
            assert audits[0].detail == "cancelled"
            assert list(
                db.query(AuditEvent).filter(AuditEvent.action == "managed.run.resumed")
            ) == []

        # A second resume of the cancelled thread is rejected without side effects.
        again = client.post(resume_url, json={"thread_id": thread_id, "cancel": True})
        assert again.status_code == 409, again.text
        assert "No interrupted run" in again.json()["detail"]
        verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert verify.status_code == 200 and verify.json()["valid"] is True
        _assert_no_writes(env, proposer_calls=0)
        _assert_no_secret_in_db(env)


def answer_not_leaked(text: str) -> bool:
    return RAW_LOG_SECRET not in text and "Local evidence mode" not in text


def test_uch3_revocation_grant_requirements_and_account_selection(tmp_path, monkeypatch):
    from foundation.store import AgentRun, EngineeringWorkflowRunRecord, SelfServiceConnectionRecord

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        _owner, wid, uid, _pid, seed, result = _start_pending(
            env, client, email="uch3-revoke@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        meta = result["meta"]
        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]
        thread_id = meta["thread_id"]
        resume_url = f"/api/v1/workspaces/{wid}/conversations/{conv_id}/resume-managed"
        status_url = (
            f"/api/v1/workspaces/{wid}/managed-integrations/attempts/"
            f"{interrupt_payload(result)['attempt_id']}/status"
        )

        # Resume before connecting fails closed and leaves the run interrupted.
        before_auth = client.post(resume_url, json={"thread_id": thread_id, "cancel": False})
        assert before_auth.status_code == 409, before_auth.text
        assert before_auth.json()["detail"].startswith("AUTH_REQUIRED")

        complete = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/attempts/"
            f"{interrupt_payload(result)['attempt_id']}/complete",
            json={},
        )
        assert complete.status_code == 200, complete.text
        conn_id = complete.json()["connection_id"]
        assert conn_id == managed_connection_id(wid, uid)

        # Connected but no repository grant: fail closed both with and without explicit resource.
        no_grant = client.post(
            resume_url,
            json={"thread_id": thread_id, "connection_id": conn_id, "cancel": False},
        )
        assert no_grant.status_code == 409, no_grant.text
        assert no_grant.json()["detail"].startswith("RESOURCE_GRANT_REQUIRED")
        explicit_grant_missing = client.post(
            resume_url,
            json={
                "thread_id": thread_id,
                "connection_id": conn_id,
                "resource_id": seed["resource_id"],
                "cancel": False,
            },
        )
        assert explicit_grant_missing.status_code == 403, explicit_grant_missing.text
        assert "grant is missing, unverified, or revoked" in explicit_grant_missing.json()["detail"]
        assert client.get(status_url).json()["grant_ready"] is False

        # Wrong repo grant is denied; valid grant succeeds and is idempotent.
        wrong = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "other/repo"},
        )
        assert wrong.status_code == 403, wrong.text
        grant = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": env.harness.full_name},
        )
        assert grant.status_code == 201, grant.text
        grant_body = grant.json()
        again_grant = client.post(
            f"/api/v1/workspaces/{wid}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": env.harness.full_name},
        )
        assert again_grant.status_code == 201, again_grant.text
        assert again_grant.json()["grant_id"] == grant_body["grant_id"]
        assert again_grant.json()["resource_id"] == seed["resource_id"]

        # A second connected GitHub account makes ambiguous resume fail closed.
        from foundation.v3.connection_broker import SelfServiceConnectionView

        now_ts = int(time.time())
        second_view = SelfServiceConnectionView(
            connection_id="conn_cmp_second",
            workspace_id=wid,
            owner_id=uid,
            provider_id="github",
            ownership_scope="PERSONAL",
            auth_strategy="composio_managed",
            display_name="GitHub second (m41 fixture)",
            external_account_id="gh_acct_second",
            credential_ref="ca_second",
            status="CONNECTED",
            health_status="healthy",
            verified_at=str(now_ts),
            revision=1,
        )
        with env.app.state.database.begin() as db:
            db.add(SelfServiceConnectionRecord(
                id="conn_cmp_second",
                workspace_id=wid,
                owner_id=uid,
                provider_id="github",
                ownership_scope="PERSONAL",
                credential_ref="ca_second",
                status="CONNECTED",
                revision=1,
                connection_json=second_view.model_dump_json(),
                updated_at=now_ts,
            ))
        ambiguous = client.post(resume_url, json={"thread_id": thread_id, "cancel": False})
        assert ambiguous.status_code == 409, ambiguous.text
        assert ambiguous.json()["detail"].startswith("ACCOUNT_SELECTION_REQUIRED")
        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "INTERRUPTED"

        # Revoking the connection revokes grants and blocks resume immediately.
        # The duplicate fixture connection is marked revoked directly so the
        # single-connection revocation state is unambiguous for the status route.
        with env.app.state.database.begin() as db:
            second = db.get(SelfServiceConnectionRecord, "conn_cmp_second")
            assert second is not None
            second.status = "REVOKED"
        revoke = client.post(
            f"/api/v1/workspaces/{wid}/connections/v31/{conn_id}/revoke", json={}
        )
        assert revoke.status_code == 200, revoke.text
        assert revoke.json()["status"] == "REVOKED"
        revoked_resume = client.post(
            resume_url,
            json={
                "thread_id": thread_id,
                "connection_id": conn_id,
                "resource_id": seed["resource_id"],
                "cancel": False,
            },
        )
        assert revoked_resume.status_code == 403, revoked_resume.text
        assert "unavailable or revoked" in revoked_resume.json()["detail"]
        after_revoke_status = client.get(status_url)
        assert after_revoke_status.status_code == 200
        assert after_revoke_status.json()["status"] == "revoked"
        assert after_revoke_status.json()["connection_id"] is None
        assert after_revoke_status.json()["grant_ready"] is False
        assert after_revoke_status.json()["can_auto_resume"] is False

        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "INTERRUPTED"
            assert list(db.query(EngineeringWorkflowRunRecord).all()) == []
        verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert verify.status_code == 200 and verify.json()["valid"] is True
        _assert_no_writes(env, proposer_calls=0)
        _assert_no_secret_in_db(env)


def test_uch3_stranded_resuming_reconciliation_and_strict_validation(tmp_path, monkeypatch):
    from foundation.store import AgentRun, AuditEvent, GraphRunEvent

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        _owner, wid, uid, _pid, _seed, result = _start_pending(
            env, client, email="uch3-reconcile@example.test"
        )
        assert result["status_code"] == 200, result["error_text"]
        meta = result["meta"]
        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]
        thread_id = meta["thread_id"]
        resume_url = f"/api/v1/workspaces/{wid}/conversations/{conv_id}/resume-managed"
        reconcile_url = f"/api/v1/workspaces/{wid}/runs/{run_id}/reconcile"

        now_ts = int(time.time())
        with env.app.state.database.begin() as db:
            row = db.get(AgentRun, run_id)
            assert row is not None
            original = json.loads(row.result_json)
            row.status = "RESUMING"
            row.result_json = json.dumps(
                {
                    **original,
                    "phase": "RESUMING",
                    "resume_token": "tok_active",
                    "started_at": now_ts,
                    "lease_expires_at": now_ts + 60,
                    "external_action_attempted": False,
                },
                sort_keys=True,
            )

        # Active lease cannot be stolen by a second resume call.
        active = client.post(resume_url, json={"thread_id": thread_id, "cancel": True})
        assert active.status_code == 409, active.text
        assert "already being resumed" in active.json()["detail"]
        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "RESUMING"

        # Expired lease is converted to RECONCILIATION_REQUIRED with audit + event evidence.
        with env.app.state.database.begin() as db:
            row = db.get(AgentRun, run_id)
            current = json.loads(row.result_json)
            current["resume_token"] = "tok_expired"
            current["lease_expires_at"] = now_ts - 10
            row.result_json = json.dumps(current, sort_keys=True)

        stranded = client.post(resume_url, json={"thread_id": thread_id, "cancel": True})
        assert stranded.status_code == 409, stranded.text
        assert stranded.json()["detail"].startswith("RECONCILIATION_REQUIRED")
        with env.app.state.database() as db:
            row = db.get(AgentRun, run_id)
            assert row.status == "RECONCILIATION_REQUIRED"
            stored = json.loads(row.result_json)
            assert stored["phase"] == "RECONCILIATION_REQUIRED"
            assert stored["reconciled"] is False
            assert stored["prior_resume_token"] == "tok_expired"
            assert stored["external_action_attempted"] is False
            failed_events = [
                e for e in db.query(GraphRunEvent)
                .filter(GraphRunEvent.run_id == run_id)
                .order_by(GraphRunEvent.sequence)
                if e.kind == "failed"
            ]
            assert failed_events, "expected stranded resume failure event"
            failure_payload = json.loads(failed_events[-1].payload_json)
            assert failure_payload["phase"] == "failed"
            assert failure_payload["reason"] == "resuming_lease_expired"
            assert failure_payload["reconciliation_required"] is True
            audits = [
                a for a in db.query(AuditEvent).all()
                if a.action == "managed.run.stranded_reconciliation_required"
            ]
            assert len(audits) == 1
            assert audits[0].decision == "denied"
            assert audits[0].detail == "resuming_lease_expired"
            assert audits[0].target == run_id

        # Reconciliation request schema is strict: unknown fields, bad action, short reason.
        for payload in (
            {"action": "reopen_interrupt", "reason": "ok reason", "extra": True},
            {"action": "destroy", "reason": "ok reason"},
            {"action": "mark_failed", "reason": "no"},
            {},
        ):
            bad = client.post(reconcile_url, json=payload)
            assert bad.status_code == 422, (payload, bad.text)
        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "RECONCILIATION_REQUIRED"

        # If an external action may have occurred, reopening the interrupt is refused.
        with env.app.state.database.begin() as db:
            row = db.get(AgentRun, run_id)
            stored = json.loads(row.result_json)
            stored["external_action_attempted"] = True
            row.result_json = json.dumps(stored, sort_keys=True)
        refused = client.post(
            reconcile_url,
            json={"action": "reopen_interrupt", "reason": "attempt reopen after external action"},
        )
        assert refused.status_code == 409, refused.text
        assert "Cannot reopen a run" in refused.json()["detail"]
        with env.app.state.database() as db:
            assert db.get(AgentRun, run_id).status == "RECONCILIATION_REQUIRED"

        # Resolve as failed; the run leaves RESUMING/RECONCILIATION_REQUIRED durably.
        resolved = client.post(
            reconcile_url,
            json={"action": "mark_failed", "reason": "resume worker crashed during authorization"},
        )
        assert resolved.status_code == 200, resolved.text
        body = resolved.json()
        assert body["run_id"] == run_id
        assert body["status"] == "FAILED"
        assert body["action"] == "mark_failed"
        assert body["reason"] == "resume worker crashed during authorization"

        with env.app.state.database() as db:
            row = db.get(AgentRun, run_id)
            assert row.status == "FAILED"
            stored = json.loads(row.result_json)
            assert stored["phase"] == "FAILED"
            assert stored["reconciled"] is True
            assert stored["reconciled_by"] == uid
            assert stored["action"] == "mark_failed"
            assert stored["prior_resume_token"] == "tok_expired"
            assert stored["external_action_attempted"] is True
            reconc_audits = [
                a for a in db.query(AuditEvent).all()
                if a.action == "managed.run.reconciled"
            ]
            assert len(reconc_audits) == 1
            assert reconc_audits[0].decision == "allowed"
            assert reconc_audits[0].detail.startswith("mark_failed:")

        ev = get_run_events(client, wid, conv_id, run_id, after=0)
        assert ev.status_code == 200, ev.text
        evp = ev.json()
        assert evp["status"] == "FAILED"
        last = evp["events"][-1]
        assert last["type"] == "managed_phase"
        assert last["payload"]["phase"] == "failed"
        assert last["payload"]["action"] == "mark_failed"
        assert last["payload"]["reconciled"] is True
        assert RAW_LOG_SECRET not in ev.text

        # Reconciled failed run is no longer resumable and no workflow/writes occurred.
        retry = client.post(resume_url, json={"thread_id": thread_id, "cancel": True})
        assert retry.status_code == 409, retry.text
        assert "No interrupted run" in retry.json()["detail"]
        not_reconcilable = client.post(
            reconcile_url, json={"action": "mark_failed", "reason": "duplicate reconcile"}
        )
        assert not_reconcilable.status_code == 409, not_reconcilable.text
        assert "not awaiting reconciliation" in not_reconcilable.json()["detail"]

        verify = client.get(f"/api/v1/workspaces/{wid}/audit/verify")
        assert verify.status_code == 200 and verify.json()["valid"] is True
        _assert_no_writes(env, proposer_calls=0)
        _assert_no_secret_in_db(env)
