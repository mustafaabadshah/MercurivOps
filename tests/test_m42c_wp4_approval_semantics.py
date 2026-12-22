"""M42-C WP-4 approval binding and truthful plan-step semantics regression tests."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from foundation import plans
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.approval_binding import (
    ApprovalBindingError,
    validate_approval_actor,
    validate_plan_approval_binding,
    validate_workflow_plan_approval,
)
from foundation.store import Base
from foundation.v3.execution_plan import persist_plan_revision, verify_approval_plan_binding

EXPECTED_DECISION_FLAGS = {
    "decision_only": True,
    "execution_permitted": False,
    "write_execution_enabled": False,
    "execution_performed": False,
    "provider_execution_completed": False,
    "provider_execution_independently_verified": False,
    "execution_not_performed": True,
}


def _repo(**overrides):
    values = {
        "id": "repo_1",
        "workspace_id": "ws_1",
        "name": "acme/calculator",
        "commit": "a" * 40,
        "head_epoch": 7,
        "revoked": False,
        "needs_index": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _approved_plan(*, repo=None, **overrides):
    repo = repo or _repo()
    payload = plans.draft(
        "plan_1",
        "ws_1",
        repo,
        "Apply validated CI fix",
        project_id="proj_1",
        evidence_revision="ev_1",
        repository_github_id=123456,
    )
    values = {
        "id": "plan_1",
        "workspace_id": "ws_1",
        "author_id": "user_1",
        "repository_id": "repo_1",
        "revision": 1,
        "digest": plans.fingerprint(payload),
        "payload": payload,
        "status": "approved",
        "approved_by": "user_1",
        "approved_at": 1000,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _binding_kwargs(plan, repo, **overrides):
    kwargs = {
        "workspace_id": "ws_1",
        "repository_record_id": "repo_1",
        "repository_name": "acme/calculator",
        "project_id": "proj_1",
        "actor_id": "user_1",
        "actor_role": "owner",
        "commit_sha": repo.commit,
        "evidence_revision": "ev_1",
        "repo": repo,
        "now_ts": 1100,
    }
    kwargs.update(overrides)
    return kwargs


def _assert_binding_error(plan, repo, expected_code, **overrides):
    with pytest.raises(ApprovalBindingError) as exc:
        validate_plan_approval_binding(plan, **_binding_kwargs(plan, repo, **overrides))
    assert exc.value.code == expected_code
    return exc.value


def test_plan_approval_binding_rejects_expired_foreign_stale_and_altered_context():
    repo = _repo()
    plan = _approved_plan(repo=repo)
    bound = validate_plan_approval_binding(plan, **_binding_kwargs(plan, repo))
    assert bound["plan_id"] == "plan_1"
    assert bound["plan_digest"] == plan.digest
    assert bound["workspace_id"] == "ws_1"
    assert bound["repository_id"] == "repo_1"
    assert bound["project_id"] == "proj_1"
    assert bound["actor_id"] == "user_1"
    assert bound["commit_sha"] == repo.commit
    assert bound["evidence_revision"] == "ev_1"

    assert _assert_binding_error(plan, repo, "APPROVAL_EXPIRED", now_ts=1900).status_code == 409
    assert _assert_binding_error(plan, repo, "APPROVAL_ACTOR_FORBIDDEN", actor_id="user_2").status_code == 403
    assert _assert_binding_error(plan, repo, "APPROVAL_ACTOR_FORBIDDEN", actor_role="member").status_code == 403
    assert _assert_binding_error(plan, repo, "APPROVAL_ACTOR_FORBIDDEN", actor_id="agent:planner").status_code == 403
    assert _assert_binding_error(plan, repo, "APPROVAL_ACTOR_FORBIDDEN", actor_id="assistant:helper").status_code == 403
    assert _assert_binding_error(plan, repo, "APPROVAL_WORKSPACE_MISMATCH", workspace_id="ws_other").status_code == 403
    _assert_binding_error(plan, repo, "APPROVAL_REPOSITORY_MISMATCH", repository_record_id="repo_other")
    _assert_binding_error(plan, repo, "APPROVAL_REPOSITORY_MISMATCH", repository_name="acme/other")
    _assert_binding_error(plan, repo, "APPROVAL_PROJECT_MISMATCH", project_id="proj_other")
    _assert_binding_error(plan, repo, "APPROVAL_STALE_COMMIT", commit_sha="b" * 40)
    _assert_binding_error(plan, repo, "APPROVAL_STALE_EVIDENCE", evidence_revision="ev_2")
    _assert_binding_error(plan, repo, "APPROVAL_REPOSITORY_MISMATCH", repository_record_id=None)

    other_repo = _repo(commit="b" * 40)
    _assert_binding_error(plan, other_repo, "APPROVAL_STALE_COMMIT")
    revoked_repo = _repo(revoked=True)
    assert _assert_binding_error(plan, revoked_repo, "APPROVAL_REPOSITORY_REVOKED").status_code == 403
    stale_repo = _repo(needs_index=True)
    _assert_binding_error(plan, stale_repo, "APPROVAL_REPOSITORY_STALE")

    pending_plan = _approved_plan(repo=repo, status="pending")
    _assert_binding_error(pending_plan, repo, "APPROVAL_STATUS_INVALID")
    agent_approved = _approved_plan(repo=repo, approved_by="agent:planner")
    _assert_binding_error(agent_approved, repo, "APPROVAL_MISSING_APPROVAL")
    unapproved_timestamp = _approved_plan(repo=repo, approved_at=None)
    _assert_binding_error(unapproved_timestamp, repo, "APPROVAL_MISSING_APPROVAL")
    author_mismatch = _approved_plan(repo=repo, author_id="user_2")
    assert _assert_binding_error(author_mismatch, repo, "APPROVAL_ACTOR_FORBIDDEN").status_code == 403
    tampered_plan = _approved_plan(repo=repo, payload=plan.payload.replace("Apply validated CI fix", "Tampered"))
    _assert_binding_error(tampered_plan, repo, "APPROVAL_INTEGRITY")


def test_plan_approval_binding_rejects_workspace_and_project_payload_drift():
    repo = _repo()
    payload = plans.draft(
        "plan_1",
        "ws_other",
        repo,
        "Apply validated CI fix",
        project_id="proj_1",
        evidence_revision="ev_1",
    )
    drifted_meta = _approved_plan(
        repo=repo,
        payload=payload,
        digest=plans.fingerprint(payload),
    )
    # Re-signed payload carrying a foreign workspace still fails binding validation.
    with pytest.raises(ApprovalBindingError) as exc:
        validate_plan_approval_binding(drifted_meta, **_binding_kwargs(drifted_meta, repo))
    assert exc.value.code == "APPROVAL_WORKSPACE_MISMATCH"


def test_shared_approval_actor_validation_requires_humans_and_authorized_roles():
    validate_approval_actor("user_1", "owner")
    validate_approval_actor("user_2", "admin", expected_actor_id="user_2")
    for actor_id, actor_role in (
        ("agent:planner", "owner"),
        ("model", "owner"),
        ("assistant:helper", "admin"),
        ("bot:ci", "owner"),
        ("system", "owner"),
        ("user_1", "member"),
        ("user_1", "viewer"),
        ("user_1", ""),
    ):
        with pytest.raises(ApprovalBindingError) as exc:
            validate_approval_actor(actor_id, actor_role)
        assert exc.value.code == "APPROVAL_ACTOR_FORBIDDEN"
        assert exc.value.status_code == 403
    with pytest.raises(ApprovalBindingError) as exc:
        validate_approval_actor("user_2", "owner", expected_actor_id="user_1")
    assert exc.value.code == "APPROVAL_ACTOR_FORBIDDEN"


def _workflow_fixtures(**overrides):
    repo = _repo()
    row_values = {
        "id": "wf_1",
        "workspace_id": "ws_1",
        "project_id": "proj_1",
        "repository_record_id": "repo_1",
        "github_repository_id": 123456,
        "installation_id": 98765,
        "repository_full_name": "acme/calculator",
        "created_by": "user_1",
        "created_by_role": "owner",
        "status": "AWAITING_APPROVAL",
    }
    row_values.update(overrides.pop("row", {}))
    row = SimpleNamespace(**row_values)
    doc = {
        "plan_id": "eplan_1",
        "workspace_id": "ws_1",
        "project_id": "proj_1",
        "workflow_id": "wf_1",
        "status": "FINALIZED",
        "base_commit": repo.commit,
        "created_by": "user_1",
        "created_by_role": "owner",
        "repository": {
            "repository_record_id": "repo_1",
            "github_repository_id": 123456,
            "installation_id": 98765,
            "full_name": "acme/calculator",
        },
    }
    doc.update(overrides.pop("doc", {}))
    record_values = {
        "id": "eplan_1",
        "workspace_id": "ws_1",
        "project_id": "proj_1",
        "workflow_id": "wf_1",
        "repository_record_id": "repo_1",
        "github_repository_id": 123456,
        "revision": 1,
        "status": "FINALIZED",
        "base_commit": repo.commit,
        "content_digest": "epl_digest",
        "created_by": "user_1",
        "created_by_role": "owner",
    }
    record_values.update(overrides.pop("record", {}))
    record = SimpleNamespace(**record_values)
    return record, doc, row


def test_workflow_plan_approval_binding_is_context_and_actor_bound():
    record, doc, row = _workflow_fixtures()
    bound = validate_workflow_plan_approval(
        record,
        doc,
        row,
        actor_id="user_1",
        actor_role="owner",
        workspace_id="ws_1",
        project_id="proj_1",
    )
    assert bound["workflow_id"] == "wf_1"
    assert bound["workspace_id"] == "ws_1"
    assert bound["project_id"] == "proj_1"
    assert bound["repository_record_id"] == "repo_1"
    assert bound["github_repository_id"] == 123456
    assert bound["actor_id"] == "user_1"
    assert bound["base_commit"] == "a" * 40

    def denied(expected_code, **kwargs):
        actor_id = kwargs.pop("actor_id", "user_1")
        actor_role = kwargs.pop("actor_role", "owner")
        record_i, doc_i, row_i = _workflow_fixtures(**kwargs)
        with pytest.raises(ApprovalBindingError) as exc:
            validate_workflow_plan_approval(
                record_i,
                doc_i,
                row_i,
                actor_id=actor_id,
                actor_role=actor_role,
            )
        assert exc.value.code == expected_code

    denied("APPROVAL_ACTOR_FORBIDDEN", actor_id="agent:planner")
    denied("APPROVAL_ACTOR_FORBIDDEN", actor_id="assistant:helper")
    denied("APPROVAL_ACTOR_FORBIDDEN", actor_role="member")
    denied("APPROVAL_ACTOR_FORBIDDEN", actor_role="viewer")
    denied("APPROVAL_STATUS_INVALID", row={"status": "APPROVED"})
    denied("APPROVAL_STATUS_INVALID", row={"status": "RUNNING"})
    denied("APPROVAL_STATUS_INVALID", record={"status": "DRAFT"})
    denied("APPROVAL_STATUS_INVALID", doc={"status": "SUPERSEDED"})
    denied("APPROVAL_WORKSPACE_MISMATCH", row={"workspace_id": "ws_other"})
    denied("APPROVAL_WORKSPACE_MISMATCH", record={"workspace_id": "ws_other"})
    denied("APPROVAL_WORKSPACE_MISMATCH", doc={"workspace_id": "ws_other"})
    denied("APPROVAL_PROJECT_MISMATCH", row={"project_id": "proj_other"})
    denied("APPROVAL_PROJECT_MISMATCH", record={"project_id": "proj_other"})
    denied("APPROVAL_PROJECT_MISMATCH", doc={"project_id": "proj_other"})
    denied("APPROVAL_INTEGRITY", record={"workflow_id": "wf_other"})
    denied("APPROVAL_INTEGRITY", doc={"workflow_id": "wf_other"})
    denied("APPROVAL_REPOSITORY_MISMATCH", record={"repository_record_id": "repo_other"})
    denied("APPROVAL_REPOSITORY_MISMATCH", record={"github_repository_id": 999})
    denied("APPROVAL_REPOSITORY_MISMATCH", row={"github_repository_id": 999})
    denied("APPROVAL_REPOSITORY_MISMATCH", row={"repository_record_id": None})
    denied("APPROVAL_REPOSITORY_MISMATCH", doc={"repository": {**doc["repository"], "full_name": "acme/other"}})
    denied("APPROVAL_REPOSITORY_MISMATCH", doc={"repository": {**doc["repository"], "installation_id": 1}})
    denied("APPROVAL_REPOSITORY_MISMATCH", doc={"repository": None})
    denied("APPROVAL_ACTOR_FORBIDDEN", record={"created_by": "user_2"})
    denied("APPROVAL_ACTOR_FORBIDDEN", doc={"created_by_role": "member"})
    denied("APPROVAL_STALE_COMMIT", record={"base_commit": ""})
    denied("APPROVAL_STALE_COMMIT", doc={"base_commit": None})

    # Explicit workspace/project expectations must match the resolved workflow row.
    with pytest.raises(ApprovalBindingError) as exc:
        validate_workflow_plan_approval(
            record, doc, row, actor_id="user_1", actor_role="owner", workspace_id="ws_other"
        )
    assert exc.value.code == "APPROVAL_WORKSPACE_MISMATCH"
    with pytest.raises(ApprovalBindingError) as exc:
        validate_workflow_plan_approval(
            record, doc, row, actor_id="user_1", actor_role="owner", project_id="proj_other"
        )
    assert exc.value.code == "APPROVAL_PROJECT_MISMATCH"


def test_verify_approval_plan_binding_shares_workflow_security_requirements():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    result = {
        "contract_version": "p7.3",
        "workflow_id": "wf_1",
        "commit_sha": "a" * 40,
        "base_branch": "main",
        "evidence_items": [],
        "diagnosis": {
            "failure_summary": "CI failed",
            "likely_root_cause": "Offline fixture",
            "supporting_evidence_ids": [],
            "confidence": 0.5,
            "actionable": False,
        },
        "diagnosis_digest": "diag_fixture",
        "validation_contract": {"contract_revision": "vc_1"},
        "write_execution_enabled": False,
    }
    try:
        with Session(engine) as db:
            row = SimpleNamespace(
                id="wf_1",
                workspace_id="ws_1",
                project_id="proj_1",
                repository_record_id="repo_1",
                github_repository_id=123456,
                installation_id=98765,
                repository_full_name="acme/calculator",
                created_by="user_1",
                created_by_role="owner",
                status="AWAITING_APPROVAL",
            )
            record, created, _doc = persist_plan_revision(db, row, result, created_at=1000)
            db.commit()
            assert created is True

            bound = verify_approval_plan_binding(
                db,
                row,
                result,
                actor_id="user_1",
                actor_role="owner",
                expected_workspace_id="ws_1",
                expected_project_id="proj_1",
            )
            assert bound["plan_id"] == record.id
            assert bound["plan_digest"] == record.content_digest

            for actor_id, actor_role in (("agent:planner", "owner"), ("model", "owner"), ("user_1", "member")):
                with pytest.raises(ApprovalBindingError) as exc:
                    verify_approval_plan_binding(
                        db, row, result, actor_id=actor_id, actor_role=actor_role
                    )
                assert exc.value.code == "APPROVAL_ACTOR_FORBIDDEN"
                assert exc.value.status_code == 403

            with pytest.raises(ApprovalBindingError) as exc:
                verify_approval_plan_binding(db, row, result, actor_id="user_1", actor_role="owner", expected_project_id="proj_other")
            assert exc.value.code == "APPROVAL_PROJECT_MISMATCH"

            # Missing actor context must fail closed rather than skipping binding checks.
            for missing_actor_kwargs in ({}, {"actor_id": "user_1"}, {"actor_role": "owner"}):
                with pytest.raises(ApprovalBindingError) as exc:
                    verify_approval_plan_binding(db, row, result, **missing_actor_kwargs)
                assert exc.value.code == "APPROVAL_ACTOR_FORBIDDEN"
                assert exc.value.status_code == 403

            approved_row = SimpleNamespace(**{**vars(row), "status": "APPROVED"})
            with pytest.raises(ApprovalBindingError) as exc:
                verify_approval_plan_binding(
                    db, approved_row, result, actor_id="user_1", actor_role="owner"
                )
            assert exc.value.code == "APPROVAL_STATUS_INVALID"

            drifted_row = SimpleNamespace(**{**vars(row), "github_repository_id": 999999})
            with pytest.raises(ApprovalBindingError) as exc:
                verify_approval_plan_binding(
                    db, drifted_row, result, actor_id="user_1", actor_role="owner"
                )
            assert exc.value.code == "APPROVAL_REPOSITORY_MISMATCH"
    finally:
        engine.dispose()


def _invoke_plan_step(ctx, digest="digest-1", step_summary="Apply approved patch", dry_run=False):
    tools_map = build_governed_tools(ctx)
    raw = tools_map["execute_governed_plan_step"].invoke(
        {"plan_digest": digest, "step_summary": step_summary, "dry_run": dry_run}
    )
    return json.loads(raw)


def test_execute_governed_plan_step_requires_atomic_consumption_callback():
    ctx = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        allow_mutation=True,
        approved_plan_digests={"digest-1"},
    )
    response = _invoke_plan_step(ctx)
    assert response["status"] == "blocked"
    assert "consumption callback is unavailable" in response["reason"].lower()
    assert response["approval_validated"] is True
    assert response["approval_consumed"] is False
    assert response["policy_authorized"] is False
    for key, expected in EXPECTED_DECISION_FLAGS.items():
        assert response[key] is expected
    assert ctx.tool_log[-1]["detail"]["missing_consume_callback"] is True
    assert ctx.tool_log[-1]["allowed"] is False


def test_execute_governed_plan_step_consumption_is_not_stale_provider_execution():
    calls: list[str] = []

    def consume_once(digest: str) -> bool:
        calls.append(digest)
        return len(calls) == 1

    ctx = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        allow_mutation=True,
        approved_plan_digests={"digest-1"},
        consume_plan_fn=consume_once,
    )
    first = _invoke_plan_step(ctx, step_summary="Apply approved patch")
    assert first["status"] == "approval_consumed_execution_not_performed"
    assert first["status"] != "executed"
    assert first["approval_validated"] is True
    assert first["approval_consumed"] is True
    assert first["policy_authorized"] is True
    for key, expected in EXPECTED_DECISION_FLAGS.items():
        assert first[key] is expected
    assert calls == ["digest-1"]
    assert ctx.consumed_plan_digests == {"digest-1"}
    audit_detail = ctx.tool_log[-1]["detail"]
    assert audit_detail["approval_consumed"] is True
    assert audit_detail["provider_execution_completed"] is False
    assert audit_detail["provider_execution_independently_verified"] is False
    assert audit_detail["write_execution_enabled"] is False

    # Replay in the same context is rejected before the callback or policy runs.
    replay = _invoke_plan_step(ctx, step_summary="Replay approved patch")
    assert replay["status"] == "blocked"
    assert "replay blocked" in replay["reason"].lower()
    assert replay["approval_consumed"] is False
    assert replay["policy_authorized"] is False
    for key, expected in EXPECTED_DECISION_FLAGS.items():
        assert replay[key] is expected
    assert calls == ["digest-1"]
    assert ctx.tool_log[-1]["detail"]["replay"] is True


def test_execute_governed_plan_step_atomic_callback_rejection_and_kill_switch():
    calls: list[str] = []

    def reject_consume(digest: str) -> bool:
        calls.append(digest)
        return False

    ctx = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        allow_mutation=True,
        approved_plan_digests={"digest-1"},
        consume_plan_fn=reject_consume,
    )
    replay = _invoke_plan_step(ctx, step_summary="Second process replay")
    assert replay["status"] == "blocked"
    assert "already atomically consumed" in replay["reason"].lower()
    assert replay["approval_validated"] is True
    assert replay["approval_consumed"] is False
    assert replay["policy_authorized"] is False
    for key, expected in EXPECTED_DECISION_FLAGS.items():
        assert replay[key] is expected
    assert calls == ["digest-1"]
    assert ctx.tool_log[-1]["detail"]["replay"] is True

    halt_calls: list[str] = []

    def halt_consume(digest: str) -> bool:
        halt_calls.append(digest)
        return True

    halt_ctx = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        allow_mutation=True,
        kill_switch_state="emergency_halt",
        approved_plan_digests={"digest-1"},
        consume_plan_fn=halt_consume,
    )
    halted = _invoke_plan_step(halt_ctx, step_summary="Halted plan")
    assert halted["status"] == "blocked"
    assert halted["approval_consumed"] is False
    for key, expected in EXPECTED_DECISION_FLAGS.items():
        assert halted[key] is expected
    assert halt_calls == []


def test_shared_human_approver_contract_covers_workflow_and_github_approval_paths():
    from foundation.v3.engineering_workflow import execute_approved_github_change, issue_workflow_approval
    from foundation.v3.github_engineering import issue_github_approval

    proposal = SimpleNamespace(
        workspace_id="ws_1",
        project_id="proj_1",
        repository_id=12345,
        installation_id=98765,
        grant_revision=1,
        base_commit="a" * 40,
        target_branch="mercurivops/fix",
        proposal_id="ghp_1",
        proposal_digest="digest_1",
        expires_at=int(time.time()) + 900,
    )
    invalid_actors = (
        ("agent:planner", "owner"),
        ("model", "owner"),
        ("assistant:helper", "admin"),
        ("bot:ci", "owner"),
        ("system", "owner"),
        ("user_1", "member"),
        ("", "owner"),
        (None, "owner"),
    )
    for actor_id, actor_role in invalid_actors:
        with pytest.raises(PermissionError):
            issue_github_approval(
                proposal,
                actor_id=actor_id,
                actor_role=actor_role,
                approved_operations=["github.branch.create"],
            )
        with pytest.raises(PermissionError):
            issue_workflow_approval(proposal, actor_id=actor_id, actor_role=actor_role)

    envelope = issue_github_approval(
        proposal,
        actor_id="user_1",
        actor_role="admin",
        approved_operations=["github.branch.create"],
    )
    assert envelope.actor_id == "user_1"
    assert envelope.actor_role == "admin"

    for actor_id, actor_role in invalid_actors:
        forged = envelope.model_copy(update={"actor_id": actor_id, "actor_role": actor_role})
        with pytest.raises(PermissionError):
            execute_approved_github_change(engine=None, proposal=proposal, approval=forged)


def test_plan_digest_consumption_is_atomic_under_genuine_concurrency(tmp_path):
    db_file = tmp_path / "checkpoints-concurrent.sqlite3"
    worker_count = 8
    savers = [SqliteCheckpointSaver(db_file) for _ in range(worker_count)]
    barrier = threading.Barrier(worker_count, timeout=10)
    results: list[bool] = []
    errors: list[BaseException] = []
    results_lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            barrier.wait()
            won = savers[index].try_consume_plan_digest(
                "ws_1", "race-digest", f"thread-{index}"
            )
            with results_lock:
                results.append(won)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            with results_lock:
                errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(index,), name=f"digest-worker-{index}")
        for index in range(worker_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    assert results.count(True) == 1
    assert results.count(False) == worker_count - 1

    restarted = SqliteCheckpointSaver(db_file)
    assert restarted.try_consume_plan_digest("ws_1", "race-digest", "thread-restart") is False
    assert restarted.try_consume_plan_digest("ws_1", "race-digest-other", "thread-restart") is True


def test_plan_digest_consumption_is_atomic_across_threads_and_restart(tmp_path):
    db_file = tmp_path / "checkpoints.sqlite3"
    saver = SqliteCheckpointSaver(db_file)
    assert saver.try_consume_plan_digest("ws_1", "digest-1", "thread-a") is True
    assert saver.try_consume_plan_digest("ws_1", "digest-1", "thread-b") is False
    assert saver.try_consume_plan_digest("ws_1", "", "thread-b") is False

    restarted = SqliteCheckpointSaver(db_file)
    assert restarted.try_consume_plan_digest("ws_1", "digest-1", "thread-c") is False

    # A plan digest approved for ws_1 cannot be rebound to another workspace.
    repo = _repo()
    plan = _approved_plan(repo=repo)
    with pytest.raises(ApprovalBindingError) as exc:
        validate_plan_approval_binding(plan, **_binding_kwargs(plan, repo, workspace_id="ws_other"))
    assert exc.value.code == "APPROVAL_WORKSPACE_MISMATCH"

    # A fresh digest remains consumable exactly once under its own workspace scope.
    assert saver.try_consume_plan_digest("ws_1", "digest-2", "thread-a") is True
    assert restarted.try_consume_plan_digest("ws_1", "digest-2", "thread-d") is False
