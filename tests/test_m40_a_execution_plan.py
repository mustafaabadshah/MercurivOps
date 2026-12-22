"""M40-A immutable ExecutionPlan revisioning, integrity, and approval binding tests."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from foundation.approval_binding import ApprovalBindingError
from foundation.store import Base, EngineeringExecutionPlanRecord
from foundation.v3.execution_plan import (
    ALLOWED_TRANSITIONS,
    PLAN_CONTRACT_VERSION,
    PlanIntegrityError,
    assert_transition,
    compute_plan_content_digest,
    load_plan_chain,
    persist_plan_revision,
    plan_view,
    plans_for_workflow_view,
    verify_approval_plan_binding,
    verify_plan_record,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _row(*, workspace_id="ws_1", workflow_id="wfp_abc123", project_id="proj_1"):
    return SimpleNamespace(
        id=workflow_id,
        workspace_id=workspace_id,
        project_id=project_id,
        repository_record_id="repo_1",
        github_repository_id=123456,
        installation_id=98765,
        repository_full_name="acme/calculator",
        created_by="user_1",
        created_by_role="owner",
        status="AWAITING_APPROVAL",
        objective="Investigate failing CI and prepare minimal fix",
    )


def _result(*, diagnosis_text="Offline diagnosis v1", patch=True, contract_rev="vc_1", evidence="ev_1", commit="a" * 40):
    diagnosis = {
        "failure_summary": f"Summary {diagnosis_text}",
        "likely_root_cause": diagnosis_text,
        "supporting_evidence_ids": [evidence],
        "reasoning": f"Reasoning for {diagnosis_text}",
        "confidence": 0.5,
        "uncertainty": "Offline uncertainty",
        "missing_evidence": ["No live model"],
        "limitations": ["Offline deterministic"],
        "remediation": ["Fix calculator.py"],
        "affected_locations": [{"path": "calculator.py", "evidence_id": evidence}],
        "actionable": bool(patch),
        "edits": (
            [{"path": "calculator.py", "action": "modify", "content": "def multiply(a, b):\n    return a * b\n"}]
            if patch
            else []
        ),
    }
    result = {
        "contract_version": "p7.3",
        "workflow_id": "wfp_abc123",
        "commit_sha": commit,
        "base_branch": "main",
        "evidence_items": [
            {
                "evidence_id": evidence,
                "evidence_type": "repository_file",
                "path": "calculator.py",
                "commit_sha": commit,
                "content_digest": "cd_" + evidence,
                "retrieval_source": "m50_github_engine",
                "availability": "available",
            }
        ],
        "diagnosis": diagnosis,
        "diagnosis_digest": "diag_" + diagnosis_text.replace(" ", "_"),
        "validation_contract": {"contract_revision": contract_rev},
        "patch_validation": {"status": "validated" if patch else "not_proposed"},
        "evidence_gaps": [
            {
                "code": "CAPABILITY_GAP_CI_JOB_LOGS",
                "need": "ci_job_logs",
                "message": "Managed log capability unavailable",
                "fallback_allowed": False,
                "bypass_allowed": False,
            }
        ],
        "write_execution_enabled": False,
    }
    if patch:
        result["proposed_edits"] = diagnosis["edits"]
        result["patch"] = {"unified_diff": "--- a/calculator.py\n+++ b/calculator.py\n"}
        result["github_proposal"] = {
            "proposal_id": "prop_1",
            "proposal_digest": "pd_1",
            "files": [{"path": "calculator.py", "action": "modify"}],
        }
    return result


def test_plan_revision_creation_immutability_and_reuse(db):
    row = _row()
    result = _result()
    rec1, created1, doc1 = persist_plan_revision(db, row, result, created_at=1000)
    assert created1 is True
    assert rec1.revision == 1
    assert rec1.parent_revision_id is None
    assert doc1["contract_version"] == PLAN_CONTRACT_VERSION
    assert doc1["status"] == "FINALIZED"
    assert doc1["proposed_change_scope"]["unexecuted"] is True
    assert doc1["diagnosis"]["root_cause"] == "Offline diagnosis v1"
    assert doc1["capability_gaps"][0]["code"] == "CAPABILITY_GAP_CI_JOB_LOGS"
    assert doc1["validation"]["network_access"] == "denied"
    assert doc1["validation"]["shell_allowed"] is False
    assert doc1["content_digest"] == compute_plan_content_digest(doc1)
    verify_plan_record(rec1)
    db.commit()

    unchanged, created_again, doc_same = persist_plan_revision(db, row, copy.deepcopy(result), created_at=2000)
    assert created_again is False
    assert unchanged.id == rec1.id
    assert unchanged.revision == 1
    assert unchanged.payload_json == rec1.payload_json
    chain = load_plan_chain(db, workspace_id="ws_1", workflow_id=row.id)
    assert len(chain) == 1


def test_changed_inputs_create_new_immutable_revision_with_parent(db):
    row = _row()
    base_result = _result()
    rec1, _, _ = persist_plan_revision(db, row, base_result, created_at=1000)
    db.commit()

    variants = [
        ("diagnosis", {**_result(diagnosis_text="Offline diagnosis v2"), }, "diagnosis_digest"),
        ("evidence", {**_result(evidence="ev_2")}, "evidence_digest"),
        ("patch", {**_result(patch=False)}, "patch_digest"),
        ("base_commit", {**_result(commit="b" * 40)}, "base_commit"),
        ("validation_contract", {**_result(contract_rev="vc_2")}, "validation_contract_revision"),
    ]
    previous = rec1
    revision = 1
    for name, variant, changed_field in variants:
        revision += 1
        rec, created, doc = persist_plan_revision(db, row, variant, created_at=1000 + revision)
        assert created is True, name
        assert rec.revision == revision, name
        assert rec.parent_revision_id == previous.id, name
        assert rec.content_digest != previous.content_digest, name
        assert rec.content_digest == compute_plan_content_digest(doc), name
        if changed_field == "diagnosis_digest":
            assert rec.diagnosis_digest != previous.diagnosis_digest, name
        elif changed_field == "evidence_digest":
            assert rec.evidence_digest != previous.evidence_digest, name
        elif changed_field == "patch_digest":
            assert rec.patch_digest != previous.patch_digest, name
        elif changed_field == "base_commit":
            assert rec.base_commit != previous.base_commit, name
        elif changed_field == "validation_contract_revision":
            assert rec.validation_contract_revision != previous.validation_contract_revision, name
        db.commit()
        previous = rec

    chain = load_plan_chain(db, workspace_id="ws_1", workflow_id=row.id)
    assert [r.revision for r in chain] == list(range(1, revision + 1))
    # Prior revisions remain untouched.
    assert chain[0].content_digest == rec1.content_digest
    assert json.loads(chain[0].payload_json)["diagnosis"]["root_cause"] == "Offline diagnosis v1"


def test_plan_tamper_detection_codes(db):
    row = _row()
    rec, _, _ = persist_plan_revision(db, row, _result(), created_at=1000)
    db.commit()

    original_payload = rec.payload_json
    doc = json.loads(original_payload)
    doc["diagnosis"]["root_cause"] = "tampered"
    rec.payload_json = json.dumps(doc)
    with pytest.raises(PlanIntegrityError) as exc:
        verify_plan_record(rec)
    assert exc.value.code == "PLAN_TAMPERED"
    rec.payload_json = original_payload

    rec.content_digest = "epl_" + "0" * 64
    with pytest.raises(PlanIntegrityError) as exc2:
        verify_plan_record(rec)
    assert exc2.value.code == "PLAN_DIGEST_MISMATCH"
    rec.content_digest = doc["content_digest"]
    verify_plan_record(rec)

    rec.workspace_id = "ws_other"
    with pytest.raises(PlanIntegrityError) as exc3:
        verify_plan_record(rec)
    assert exc3.value.code == "PLAN_TAMPERED"


def test_plan_view_chain_marks_superseded_and_isolates_tenants(db):
    row = _row()
    persist_plan_revision(db, row, _result(diagnosis_text="v1"), created_at=1000)
    db.commit()
    persist_plan_revision(db, row, _result(diagnosis_text="v2"), created_at=2000)
    db.commit()
    view = plans_for_workflow_view(db, row)
    assert view["latest_plan_revision"] == 2
    assert len(view["plan_revisions"]) == 2
    assert view["execution_plan"]["revision"] == 2
    assert view["execution_plan"]["status"] == "CURRENT"
    assert view["execution_plan"]["superseded"] is False
    assert view["plan_revisions"][0]["status"] == "SUPERSEDED"
    assert view["plan_revisions"][0]["superseded"] is True
    assert view["latest_plan_digest"] == view["execution_plan"]["content_digest"]
    # No tenant/cross-workspace leakage through scoped chain lookup.
    assert load_plan_chain(db, workspace_id="ws_other", workflow_id=row.id) == []
    other_row = _row(workspace_id="ws_other", workflow_id=row.id)
    other_view = plans_for_workflow_view(db, other_row)
    assert other_view["execution_plan"] is None
    assert other_view["plan_revisions"] == []
    assert view["execution_plan"]["workspace_id"] == "ws_1"


def test_approval_plan_binding_rejects_stale_superseded_tampered_and_mismatched(db):
    row = _row()
    result = _result(diagnosis_text="v1")
    rec1, _, _ = persist_plan_revision(db, row, result, created_at=1000)
    db.commit()
    binding = verify_approval_plan_binding(
        db, row, result, actor_id="user_1", actor_role="owner"
    )
    assert binding["plan_id"] == rec1.id
    assert binding["plan_revision"] == 1
    assert binding["plan_digest"] == rec1.content_digest
    assert binding["evidence_digest"] == rec1.evidence_digest
    assert binding["diagnosis_digest"] == rec1.diagnosis_digest

    # Explicit requested binding must match latest.
    assert verify_approval_plan_binding(
        db, row, result, requested_plan_id=rec1.id, requested_revision=1, requested_digest=rec1.content_digest,
        actor_id="user_1", actor_role="owner",
    )["plan_id"] == rec1.id
    with pytest.raises(PlanIntegrityError) as exc:
        verify_approval_plan_binding(
            db, row, result, requested_plan_id="eplan_other", actor_id="user_1", actor_role="owner"
        )
    assert exc.value.code == "PLAN_STALE"
    with pytest.raises(PlanIntegrityError) as exc_rev:
        verify_approval_plan_binding(
            db, row, result, requested_revision=2, actor_id="user_1", actor_role="owner"
        )
    assert exc_rev.value.code == "PLAN_STALE"
    with pytest.raises(PlanIntegrityError) as exc_digest:
        verify_approval_plan_binding(
            db, row, result, requested_digest="epl_wrong", actor_id="user_1", actor_role="owner"
        )
    assert exc_digest.value.code == "PLAN_DIGEST_MISMATCH"

    # Missing actor context fails closed.
    with pytest.raises(ApprovalBindingError) as exc_actor:
        verify_approval_plan_binding(db, row, result)
    assert exc_actor.value.code == "APPROVAL_ACTOR_FORBIDDEN"
    assert exc_actor.value.status_code == 403

    # Changing the persisted result after plan creation invalidates approval.
    with pytest.raises(PlanIntegrityError) as exc_stale:
        verify_approval_plan_binding(
            db, row, _result(diagnosis_text="changed"), actor_id="user_1", actor_role="owner"
        )
    assert exc_stale.value.code == "PLAN_STALE"

    # A new revision supersedes revision 1; stale explicit approval fails.
    rec2, created, _ = persist_plan_revision(db, row, _result(diagnosis_text="v2"), created_at=2000)
    db.commit()
    assert created is True and rec2.revision == 2
    with pytest.raises(PlanIntegrityError) as exc_sup:
        verify_approval_plan_binding(
            db, row, result, requested_plan_id=rec1.id, requested_revision=1, requested_digest=rec1.content_digest,
            actor_id="user_1", actor_role="owner",
        )
    assert exc_sup.value.code == "PLAN_STALE"
    latest = verify_approval_plan_binding(
        db, row, _result(diagnosis_text="v2"), actor_id="user_1", actor_role="owner"
    )
    assert latest["plan_revision"] == 2 and latest["plan_digest"] == rec2.content_digest

    # Tampered latest plan fails closed.
    rec2.payload_json = rec2.payload_json.replace("v2", "tampered")
    db.commit()
    with pytest.raises(PlanIntegrityError) as exc_tamper:
        verify_approval_plan_binding(
            db, row, _result(diagnosis_text="v2"), actor_id="user_1", actor_role="owner"
        )
    assert exc_tamper.value.code in {"PLAN_TAMPERED", "PLAN_DIGEST_MISMATCH"}


def test_plan_redacts_secrets_and_never_leaks_connected_account_id(db):
    row = _row()
    result = _result(diagnosis_text="API_KEY=supersecret123 leaked ca_abcd1234")
    result["evidence_items"][0]["retrieval_source"] = "composio_managed_github_read_only"
    result["connected_account_id"] = "ca_should_not_appear"
    rec, _, doc = persist_plan_revision(db, row, result, created_at=1000)
    db.commit()
    dumped = rec.payload_json + json.dumps(plan_view(rec, latest_id=rec.id))
    assert "supersecret123" not in dumped
    assert "ca_abcd1234" not in dumped
    assert "connected_account_id" not in dumped
    assert "ca_should_not_appear" not in dumped
    assert doc["proposed_change_scope"]["unexecuted"] is True


def test_state_machine_transitions_are_explicit():
    assert "AWAITING_APPROVAL" in ALLOWED_TRANSITIONS["RUNNING"]
    assert "FAILED" in ALLOWED_TRANSITIONS["RUNNING"]
    assert "APPROVED" in ALLOWED_TRANSITIONS["AWAITING_APPROVAL"]
    assert "REJECTED" in ALLOWED_TRANSITIONS["AWAITING_APPROVAL"]
    assert ALLOWED_TRANSITIONS["APPROVED"] == ()
    assert ALLOWED_TRANSITIONS["REJECTED"] == ()
    assert ALLOWED_TRANSITIONS["FAILED"] == ("RUNNING",)
    assert_transition("RUNNING", "AWAITING_APPROVAL")
    assert_transition("AWAITING_APPROVAL", "APPROVED")
    assert_transition("FAILED", "RUNNING")
    for current, target in [
        ("AWAITING_APPROVAL", "RUNNING"),
        ("APPROVED", "RUNNING"),
        ("REJECTED", "APPROVED"),
        ("APPROVED", "APPROVED"),
        ("UNKNOWN", "RUNNING"),
    ]:
        with pytest.raises(PlanIntegrityError) as exc:
            assert_transition(current, target)
        assert exc.value.code == "WORKFLOW_TRANSITION_INVALID"
