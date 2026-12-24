"""M40-A end-to-end offline workflow composition, plan, validation, and product-journey tests.

These tests exercise normal application startup composition from validated environment
configuration with local persistence and explicitly labelled offline adapters. No live
provider, Composio, or GitHub calls are made. Production validation remains fail-closed;
tests that exercise validated-patch mechanics attach the explicitly test-only simulated
isolation backend from ``tests/support_m40a_validation.py`` and never claim OS-enforced
isolation.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_p7_3_ci_investigation import (
    ACCOUNT_ID,
    EXPECTED_EXCLUDED_META,
    EXPECTED_TOOLS,
    FAILED_RUN_ID,
    RAW_LOG_SECRET,
    _add_member,
    _bootstrap,
    _login_headers,
    _make_git_repo,
    _make_harness,
    _seed_managed_binding,
    _wf_url,
    build_p73_transport,
)

import foundation.app as app_module
from foundation.store import (
    AuditEvent,
    ChatMessage,
    Conversation,
    Document,
    EngineeringExecutionPlanRecord,
    EngineeringWorkflowRunRecord,
    Project,
    WorkingMemoryRecord,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    inspect_composio_tool_policy,
)
from foundation.v3.workflow_integration import WRITE_EXECUTION_DISABLED


@pytest.fixture(autouse=True)
def _venv_scripts_on_path(monkeypatch):
    scripts = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", scripts + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)


def _make_e2e_app(
    tmp_path: Path,
    monkeypatch,
    *,
    proposer_mode: str,
    db_name: str,
    repo: Path,
    harness,
    transport,
    extra_env: dict[str, str | None] | None = None,
):
    for key in (
        "COMPOSIO_API_KEY",
        "MERCURIVOPS_WORKFLOW_LIVE_PROVIDER",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL",
        "MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD",
        "MERCURIVOPS_WORKFLOW_LIVE_VERIFIED_ZERO_COST",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED",
        "MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION",
        "MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON",
    ):
        monkeypatch.delenv(key, raising=False)
    env = {
        "MERCURIVOPS_LOCAL_VAULT_DIR": str(tmp_path / "vault"),
        "GITHUB_WEBHOOK_SECRET": "m40a-webhook-secret",
        "MERCURIVOPS_WORKFLOW_EVIDENCE_MODE": "managed_investigation",
        "MERCURIVOPS_WORKFLOW_LEASE_SECONDS": "180",
        "MERCURIVOPS_WORKFLOW_PROPOSER_MODE": proposer_mode,
        "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
        "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps(
            {f"github_repository_id:{harness.repository_id}": str(repo)}
        ),
        "MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR": str(tmp_path / "wf_base"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for key, value in (extra_env or {}).items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / db_name}")
    # Offline connector adapters only; workflow proposer, source resolver, validation
    # contract and fail-closed isolation backend all come from normal startup composition.
    app.state.github_harness = harness
    app.state.composio_transport = transport
    return app


def _dispose_app(app) -> None:
    bind = getattr(app.state.database, "kw", {}).get("bind")
    if bind is not None:
        bind.dispose()


def _audit_events(app, workspace_id: str) -> list[AuditEvent]:
    with app.state.database() as db:
        return list(
            db.scalars(
                select(AuditEvent).where(AuditEvent.workspace_id == workspace_id).order_by(AuditEvent.id.asc())
            ).all()
        )


def test_normal_startup_offline_fail_closed_plan_approval_restart_and_security(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    app = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_scripted_fixture",
        db_name="m40a-e2e.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        # AC-01: normal startup composed workflow dependencies; production isolation stays fail-closed.
        assert app.state.workflow_composition["contract_version"] == "m40a.composition.v1"
        assert app.state.workflow_composition["evidence_mode"] == "managed_investigation"
        assert app.state.workflow_composition["proposer_mode"] == "offline_scripted_fixture"
        assert app.state.workflow_composition["offline_proposer"] is True
        assert app.state.workflow_composition["live_model_enabled"] is False
        assert app.state.workflow_composition["source_resolver_mode"] == "configured_roots"
        assert app.state.workflow_composition["write_execution_enabled"] is False
        assert app.state.workflow_composition["github_writes_disabled"] is True
        assert app.state.workflow_composition["validation_isolation"]["available"] is False
        assert app.state.workflow_composition["validation_isolation"]["mode"] == "fail_closed"
        assert app.state.workflow_validation_isolation_backend.probe()["available"] is False
        contract_revision = app.state.workflow_validation_contract.contract_revision

        with TestClient(app) as client:
            ctx = _bootstrap(client)
            _seed_managed_binding(app, state, ctx=ctx, harness=harness, head=head)
            base = _wf_url(ctx)
            request_body = {
                "objective": "Scenario C: investigate the failing CI test and propose a minimal correction",
                "run_id": str(FAILED_RUN_ID),
                "evidence_paths": ["calculator.py", "test_calculator.py"],
            }
            started = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-e2e-main"},
                json=request_body,
            )
            assert started.status_code == 201, started.text
            body = started.json()
            wf_id = body["workflow_id"]
            assert isinstance(wf_id, str)
            assert body["status"] == "AWAITING_APPROVAL"
            assert body["contract_version"] == "p7.3"
            assert body["write_execution_enabled"] is False
            assert body["write_execution"]["enabled"] is False
            assert body["write_execution"]["reason"] == "P7_1_WRITE_EXECUTION_DISABLED"
            assert body["failure"] is None

            # Exact 64-bit run IDs remain decimal strings through persistence and origin.
            assert body["result"]["failing_run_id"] == str(FAILED_RUN_ID)
            assert body["evidence"]["failing_run"]["id"] == str(FAILED_RUN_ID)
            assert body["investigation"]["failing_run_id"] == str(FAILED_RUN_ID)

            # Offline model labelling and separate authorization decisions.
            model_auth = body["model_authorization"]
            assert model_auth["offline"] is True
            assert model_auth["offline_quality_label"] == "OFFLINE_SCRIPTED_FIXTURE_NOT_LIVE_MODEL_QUALITY"
            assert model_auth["live_calls"] is False
            assert model_auth["authorization_mode"] == "offline_proposal_permission_only"
            assert model_auth["proposal_permission"]["allowed"] is True
            assert model_auth["proposal_permission"]["reason"] == "PROPOSAL_PERMISSION_GRANTED_OFFLINE"
            assert model_auth["live_provider_authorization"]["allowed"] is False
            assert model_auth["live_provider_authorization"]["requested"] is False
            assert model_auth["live_provider_authorization"]["live_calls"] is False

            # Grounded diagnosis, capability gap, and no fabricated patch output when validation is blocked.
            evidence = body["evidence"]
            assert evidence["source"] == "composio_managed_github_read_only"
            assert evidence["provenance"]["managed_execution_used"] is True
            assert evidence["provenance"]["composio_managed"]["allowlist_unchanged"] is True
            assert evidence["provenance"]["capability_gap_codes"] == ["CAPABILITY_GAP_CI_JOB_LOGS"]
            assert body["capability_report"]["capability_gaps"][0]["code"] == "CAPABILITY_GAP_CI_JOB_LOGS"
            proposed = body["proposed_changes"]
            assert proposed["unexecuted"] is True
            assert proposed["write_execution_enabled"] is False
            assert proposed["diagnosis"]["validation"]["validated"] is True
            assert proposed["diagnosis"]["supporting_evidence_ids"]
            calc = next(i for i in evidence["items"] if i.get("path") == "calculator.py")
            assert calc["commit_sha"] == head
            assert calc["evidence_id"] in proposed["diagnosis"]["supporting_evidence_ids"]
            patch_validation = proposed["patch_validation"]
            assert patch_validation["status"] == "not_validated"
            assert patch_validation["reason"] == "VALIDATION_ISOLATION_UNAVAILABLE"
            assert patch_validation["validation_contract"]["contract_revision"] == contract_revision
            assert patch_validation["baseline_validation_result"]["status"] == "blocked"
            assert patch_validation["baseline_validation_result"]["executed"] is False
            assert patch_validation["baseline_validation_result"]["code"] == "VALIDATION_ISOLATION_UNAVAILABLE"
            isolation = patch_validation["baseline_validation_result"]["isolation"]
            assert isolation["available"] is False
            assert isolation["backend_id"] == "fail_closed_unconfigured"
            assert isolation["enforced_controls"] == []
            assert not proposed.get("unified_diff")
            assert proposed["proposed_edits"] == []
            assert body["proposal_id"] is None
            assert body["proposal_digest"] is None

            # AC-03: immutable persisted plan revision bound to evidence/diagnosis/validation contract.
            plan = body["execution_plan"]
            assert plan is not None
            assert plan["revision"] == 1
            assert plan["status"] == "CURRENT"
            assert plan["superseded"] is False
            assert plan["parent_revision_id"] is None
            assert body["latest_plan_revision"] == 1
            assert body["latest_plan_digest"] == plan["content_digest"]
            assert plan["content_digest"].startswith("epl_")
            assert plan["workflow_id"] == wf_id
            assert plan["workspace_id"] == ctx.ws_id
            assert plan["project_id"] == ctx.project_id
            assert plan["base_commit"] == head
            assert plan["validation_contract_revision"] == contract_revision
            assert plan["evidence_digest"] and plan["diagnosis_digest"]
            assert plan["proposed_change_scope"]["unexecuted"] is True
            assert plan["proposed_change_scope"]["files"] == []
            assert plan["validation"]["network_access"] == "denied"
            assert plan["validation"]["shell_allowed"] is False
            assert plan["validation"]["contract_revision"] == contract_revision
            assert plan["validation"]["required"] is True
            assert plan["validation"]["result"] is None
            assert (
                plan["validation"]["patch_validation"]["reason"]
                == "VALIDATION_ISOLATION_UNAVAILABLE"
            )
            assert body["plan_revisions"] == [plan]
            assert plan["diagnosis"]["root_cause"]
            assert plan["capability_gaps"] and plan["capability_gaps"][0]["code"] == "CAPABILITY_GAP_CI_JOB_LOGS"

            # AC-10: no secrets, credentials, or connected account ids in plan/view/audit payloads.
            serialized = json.dumps(
                {"body": body, "plan": plan, "revisions": body["plan_revisions"]}, ensure_ascii=False
            )
            assert RAW_LOG_SECRET not in serialized
            assert "connected_account_id" not in json.dumps(plan, ensure_ascii=False)
            assert ACCOUNT_ID not in json.dumps(plan, ensure_ascii=False)
            assert "ca_" not in json.dumps(plan, ensure_ascii=False)

            # Audit chain, plan event, and separate model-authorization receipt.
            assert body["audit"]["chain_valid"] is True
            assert body["audit"]["workspace_chain_valid"] is True
            stages = [event["stage"] for event in body["audit_history"]]
            assert "plan_revision_created" in stages
            assert stages[-1] == "workflow_persisted"
            plan_event = next(e for e in body["audit_history"] if e["stage"] == "plan_revision_created")
            assert plan_event["detail"]["immutable"] is True
            assert plan_event["detail"]["plan_id"] == plan["plan_id"]
            assert plan_event["detail"]["plan_digest"] == plan["content_digest"]
            workspace_events = _audit_events(app, ctx.ws_id)
            model_events = [e for e in workspace_events if e.action == "workflow.model_authorization"]
            assert model_events
            receipt = json.loads(model_events[-1].receipt_json)
            assert receipt["proposal_permission"]["allowed"] is True
            assert receipt["live_provider_authorization"]["allowed"] is False
            assert receipt["live_calls"] is False
            plan_audit = [e for e in workspace_events if e.action == "workflow.plan_revision"]
            assert plan_audit and plan["content_digest"][:16] in plan_audit[-1].detail

            # Zero writes anywhere: harness read_logs only, no branches/commits/pulls, clean repo,
            # allowlisted read-only tools only, no direct tool execution endpoint.
            assert [r["op"] for r in harness.requests] == ["read_logs"]
            assert len(harness.branches) == 1
            assert harness.pulls == {}
            assert len(harness.commits) == 1
            assert state["tool_calls"] == []
            assert state["session_calls"]
            assert {c["slug"] for c in state["session_calls"]} <= set(EXPECTED_TOOLS)
            assert (repo / "calculator.py").read_text(encoding="utf-8") == (
                "def multiply(a, b):\n    return a + b\n"
            )
            assert client.post(f"{base}/{wf_id}/execute", headers=ctx.headers, json={}).status_code in (404, 405)

            # Negative security: unauthenticated and member read-only.
            anon = TestClient(app)
            assert anon.get(f"{base}/{wf_id}").status_code == 401
            assert anon.post(
                f"{base}/{wf_id}/approve", headers={"Origin": app_module.ORIGIN}, json={}
            ).status_code == 401
            _add_member(app, ctx=ctx, email="member-m40a@example.com", role="member")
            with TestClient(app) as member_client:
                member_headers = _login_headers(member_client, "member-m40a@example.com")
                assert member_client.get(f"{base}/{wf_id}", headers=member_headers).status_code == 200
                assert member_client.get(f"{base}/runs", headers=member_headers).status_code in (403, 409)
                assert member_client.post(
                    f"{base}/{wf_id}/approve", headers=member_headers, json={}
                ).status_code in (403, 404)
                assert member_client.post(
                    f"{base}/{wf_id}/reject", headers=member_headers, json={}
                ).status_code in (403, 404)
                assert member_client.post(
                    f"{base}/{wf_id}/resume", headers=member_headers
                ).status_code in (403, 404)
            assert client.get(f"{base}/{wf_id}", headers=ctx.headers).json()["status"] == "AWAITING_APPROVAL"

            # Stale/mismatched plan binding fails closed and does not change state.
            wrong_digest = client.post(
                f"{base}/{wf_id}/approve",
                headers=ctx.headers,
                json={"plan_id": plan["plan_id"], "plan_revision": 1, "plan_digest": "epl_wrong"},
            )
            assert wrong_digest.status_code == 409, wrong_digest.text
            assert wrong_digest.json()["code"] == "PLAN_DIGEST_MISMATCH"
            stale = client.post(
                f"{base}/{wf_id}/approve",
                headers=ctx.headers,
                json={"plan_id": plan["plan_id"], "plan_revision": 2, "plan_digest": plan["content_digest"]},
            )
            assert stale.status_code == 409, stale.text
            assert stale.json()["code"] == "PLAN_STALE"
            assert client.get(f"{base}/{wf_id}", headers=ctx.headers).json()["status"] == "AWAITING_APPROVAL"
            duplicate_request = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-e2e-main"},
                json=request_body,
            )
            assert duplicate_request.status_code == 200
            assert duplicate_request.json()["workflow_id"] == wf_id
            conflicted = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-e2e-main"},
                json={**request_body, "objective": "different objective"},
            )
            assert conflicted.status_code == 409
            assert conflicted.json()["code"] == "IDEMPOTENCY_CONFLICT"

            # Tampered plan payload fails closed on read and approval.
            with app.state.database() as db:
                record = db.get(EngineeringExecutionPlanRecord, plan["plan_id"])
                original_payload = record.payload_json
                record.payload_json = original_payload.replace("plan", "tampered", 1)
                db.commit()
            tampered_read = client.get(f"{base}/{wf_id}", headers=ctx.headers)
            assert tampered_read.status_code == 409, tampered_read.text
            assert tampered_read.json()["code"] in {"PLAN_TAMPERED", "PLAN_DIGEST_MISMATCH"}
            tampered_approve = client.post(
                f"{base}/{wf_id}/approve",
                headers=ctx.headers,
                json={"plan_id": plan["plan_id"], "plan_revision": 1, "plan_digest": plan["content_digest"]},
            )
            assert tampered_approve.status_code == 409, tampered_approve.text
            assert tampered_approve.json()["code"] in {"PLAN_TAMPERED", "PLAN_DIGEST_MISMATCH"}
            with app.state.database() as db:
                record = db.get(EngineeringExecutionPlanRecord, plan["plan_id"])
                record.payload_json = original_payload
                db.commit()
            assert client.get(f"{base}/{wf_id}", headers=ctx.headers).status_code == 200

            # Persist a conversation/document/working-memory context before restart.
            conv_id = "a" * 32
            now = int(time.time())
            with app.state.database() as db:
                db.add(
                    Conversation(
                        id=conv_id,
                        workspace_id=ctx.ws_id,
                        user_id=ctx.user_id,
                        repository_id=None,
                        project_id=ctx.project_id,
                        title="M40-A persistent conversation",
                        updated_at=now,
                    )
                )
                db.add(
                    ChatMessage(
                        workspace_id=ctx.ws_id,
                        user_id=ctx.user_id,
                        repository_id=None,
                        project_id=ctx.project_id,
                        conversation_id=conv_id,
                        role="user",
                        text="Persisted question about the CI failure",
                    )
                )
                db.add(
                    Document(
                        repository_id="repo_p73",
                        path="docs/architecture.md",
                        blob_sha="b" * 40,
                        text="Architecture document retained separately from plans.",
                    )
                )
                db.commit()

        # Restart: new app over same DB and normal env startup retains plan/state/context.
        app2 = _make_e2e_app(
            tmp_path,
            monkeypatch,
            proposer_mode="offline_scripted_fixture",
            db_name="m40a-e2e.db",
            repo=repo,
            harness=harness,
            transport=transport,
        )
        try:
            with TestClient(app2) as client2:
                headers2 = _login_headers(client2, ctx.email)
                detail = client2.get(f"{base}/{wf_id}", headers=headers2)
                assert detail.status_code == 200, detail.text
                detail_body = detail.json()
                assert detail_body["status"] == "AWAITING_APPROVAL"
                assert detail_body["execution_plan"]["plan_id"] == plan["plan_id"]
                assert detail_body["execution_plan"]["content_digest"] == plan["content_digest"]
                assert detail_body["latest_plan_revision"] == 1
                assert len(detail_body["plan_revisions"]) == 1
                assert detail_body["model_authorization"]["offline"] is True
                assert detail_body["model_authorization"]["live_calls"] is False
                assert detail_body["audit"]["chain_valid"] is True
                assert detail_body["audit"]["workspace_chain_valid"] is True
                assert detail_body["evidence"]["failing_run"]["id_text"] == str(FAILED_RUN_ID)

                # Context stores survive reload without being overwritten by workflow activity.
                conv = client2.get(f"/workspaces/{ctx.ws_id}/conversations/{conv_id}", headers=headers2)
                assert conv.status_code == 200, conv.text
                assert conv.json()["title"] == "M40-A persistent conversation"
                assert conv.json()["project_id"] == ctx.project_id
                messages = client2.get(f"/workspaces/{ctx.ws_id}/conversations/{conv_id}/messages", headers=headers2)
                assert messages.status_code == 200, messages.text
                assert any("Persisted question" in item["content"] for item in messages.json()["items"])
                with app2.state.database() as db:
                    doc = db.get(Document, ("repo_p73", "docs/architecture.md"))
                    assert doc is not None and "Architecture document retained separately" in doc.text
                    mem_rows = db.scalars(select(WorkingMemoryRecord)).all()
                    assert mem_rows == []

                # Cross-tenant/cross-workspace conversation access is denied.
                other_ws = client2.post(
                    "/workspaces", headers=headers2, json={"name": "M40-A Other Workspace"}
                )
                assert other_ws.status_code == 201, other_ws.text
                other_ws_id = other_ws.json()["id"]
                assert client2.get(
                    f"/workspaces/{other_ws_id}/conversations/{conv_id}", headers=headers2
                ).status_code == 404
                assert client2.get(
                    f"/workspaces/{other_ws_id}/conversations/{conv_id}/messages", headers=headers2
                ).status_code == 404

                # Approval binds the exact plan and remains decision-only; second decision fails.
                approved = client2.post(
                    f"{base}/{wf_id}/approve",
                    headers=headers2,
                    json={
                        "reason": "Reviewed diagnosis and immutable plan; decision only",
                        "plan_id": plan["plan_id"],
                        "plan_revision": 1,
                        "plan_digest": plan["content_digest"],
                    },
                )
                assert approved.status_code == 200, approved.text
                approved_body = approved.json()
                assert approved_body["status"] == "APPROVED"
                assert approved_body["write_execution_enabled"] is False
                approval = approved_body["approval"]
                assert approval["decision"] == "APPROVED"
                assert approval["decision_scope"] == "diagnosis_decision_only"
                assert approval["execution_permitted"] is False
                assert approval["write_execution_enabled"] is False
                assert approval["approved_operations"] == []
                assert approval["plan_id"] == plan["plan_id"]
                assert approval["plan_revision"] == 1
                assert approval["plan_digest"] == plan["content_digest"]
                assert approval["approval_binds_plan"] is True
                assert approved_body["audit"]["chain_valid"] is True
                assert [r["op"] for r in harness.requests] == ["read_logs"]
                assert len(harness.branches) == 1 and harness.pulls == {} and len(harness.commits) == 1
                assert state["tool_calls"] == []
                assert client2.post(f"{base}/{wf_id}/approve", headers=headers2, json={}).status_code == 409
                assert client2.post(f"{base}/{wf_id}/reject", headers=headers2, json={}).status_code == 409
                assert client2.post(f"{base}/{wf_id}/execute", headers=headers2, json={}).status_code in (404, 405)
        finally:
            _dispose_app(app2)
    finally:
        _dispose_app(app)


def test_test_only_simulated_validation_backend_mechanics_on_normal_startup(tmp_path, monkeypatch):
    """Validated-patch mechanics under the explicitly TEST-ONLY simulated backend.

    The production composition still fails closed (see previous test); this test labels
    its simulated isolation probe as os_enforced=False / test_only=True.
    """
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    app = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_scripted_fixture",
        db_name="m40a-e2e-sim.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        from support_m40a_validation import attach_test_only_validation_backend

        attach_test_only_validation_backend(app)
        probe = app.state.workflow_validation_isolation_backend.probe()
        assert probe["test_only"] is True
        assert probe["os_enforced"] is False
        assert probe["available"] is True

        with TestClient(app) as client:
            ctx = _bootstrap(client)
            _seed_managed_binding(app, state, ctx=ctx, harness=harness, head=head)
            base = _wf_url(ctx)
            started = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-e2e-sim"},
                json={
                    "objective": "Scenario C: failing CI test with offline scripted fixture fix",
                    "run_id": str(FAILED_RUN_ID),
                    "evidence_paths": ["calculator.py", "test_calculator.py"],
                },
            )
            assert started.status_code == 201, started.text
            body = started.json()
            assert body["status"] == "AWAITING_APPROVAL"
            assert body["investigation"]["approval_scope"] == "proposal_review_only"
            assert body["proposal_id"] and body["proposal_digest"]
            assert body["proposed_changes"]["unexecuted"] is True
            assert body["proposed_changes"]["patch_status"] == "validated"
            assert body["proposed_changes"]["patch_validation"]["status"] == "validated"
            verification = body["test_verification"]
            assert verification["verification"]["verified"] is True
            assert verification["verification"]["original_preserved"] is True
            # Fixture baseline fails on the buggy calculator and passes after the proposed patch.
            assert verification["baseline_command"]["status"] == "failed"
            assert verification["validation_command"]["status"] == "passed"
            assert verification["baseline_command"]["contract_revision"] == (
                app.state.workflow_validation_contract.contract_revision
            )
            assert verification["baseline_command"]["result_digest"].startswith("vres_")
            assert verification["validation_command"]["result_digest"].startswith("vres_")

            plan = body["execution_plan"]
            assert plan["revision"] == 1
            assert plan["proposed_change_scope"]["unexecuted"] is True
            assert plan["proposed_change_scope"]["proposal_id"] == body["proposal_id"]
            assert plan["validation"]["network_access"] == "denied"
            assert plan["validation"]["shell_allowed"] is False
            assert plan["validation"]["result"]["status"] in {"passed", "failed"}
            assert plan["validation"]["independent_verification"]["verified"] is True
            assert plan["patch_digest"]

            approved = client.post(
                f"{base}/{body['workflow_id']}/approve",
                headers=ctx.headers,
                json={
                    "reason": "Decision only under test-only simulated validation backend",
                    "plan_id": plan["plan_id"],
                    "plan_revision": 1,
                    "plan_digest": plan["content_digest"],
                },
            )
            assert approved.status_code == 200, approved.text
            approved_body = approved.json()
            approval = approved_body["approval"]
            assert approval["decision_scope"] == "proposal_review_only"
            assert approval["execution_permitted"] is False
            assert approval["write_execution_enabled"] is False
            assert approval["approval_binds_plan"] is True
            assert approval["plan_binding_digest"]
            assert approved_body["execution_plan"]["plan_id"] == plan["plan_id"]
            assert [r["op"] for r in harness.requests] == ["read_logs"]
            assert len(harness.branches) == 1 and harness.pulls == {} and len(harness.commits) == 1
            assert state["tool_calls"] == []
            assert (repo / "calculator.py").read_text(encoding="utf-8").startswith("def multiply(a, b):\n    return a + b")
            status = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            assert status == ""
    finally:
        _dispose_app(app)


def test_live_model_start_denied_by_default_no_provider_call_and_separate_audit(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    import foundation.v3.engineering_workflow as ew

    def _forbidden(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("live provider must not be constructed or called")

    monkeypatch.setattr(ew.GatewayEngineeringModel, "__init__", _forbidden)
    app = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="live",
        db_name="m40a-e2e-live.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        assert app.state.workflow_composition["proposer_mode"] == "live"
        assert app.state.workflow_composition["live_model_enabled"] is False
        with TestClient(app) as client:
            ctx = _bootstrap(client)
            _seed_managed_binding(app, state, ctx=ctx, harness=harness, head=head)
            base = _wf_url(ctx)
            denied = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-live-denied"},
                json={"objective": "Live model denied by default", "run_id": str(FAILED_RUN_ID)},
            )
            assert denied.status_code == 403, denied.text
            denied_body = denied.json()
            assert denied_body["code"] == "LIVE_MODEL_NOT_ENABLED"
            assert "ca_" not in denied.text
            with app.state.database() as db:
                rows = db.scalars(
                    select(EngineeringWorkflowRunRecord).where(
                        EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
                    )
                ).all()
                assert rows == []
            events = _audit_events(app, ctx.ws_id)
            actions = [(e.action, e.decision) for e in events]
            assert ("workflow.model_authorization", "blocked") in actions
            assert ("workflow.start", "denied") in actions
            model_event = next(e for e in events if e.action == "workflow.model_authorization")
            receipt = json.loads(model_event.receipt_json)
            assert receipt["proposal_permission"]["allowed"] is True
            assert receipt["live_provider_authorization"]["allowed"] is False
            assert receipt["live_provider_authorization"]["reason"] == "LIVE_MODEL_NOT_ENABLED"
            assert receipt["live_provider_authorization"]["requested"] is True
            assert receipt["live_provider_authorization"]["live_calls"] is False
            assert receipt["live_provider_authorization"]["operator_live_enabled"] is False
            assert "API_KEY" not in model_event.receipt_json
            assert state["tool_calls"] == [] and state["session_calls"] == []
            assert [r["op"] for r in harness.requests] == []
    finally:
        _dispose_app(app)


def test_plan_revision_supersession_resume_recovery_and_stale_approval(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    app1 = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_scripted_fixture",
        db_name="m40a-e2e-rev.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        with TestClient(app1) as client:
            ctx = _bootstrap(client)
            _seed_managed_binding(app1, state, ctx=ctx, harness=harness, head=head)
            base = _wf_url(ctx)
            started = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-rev"},
                json={
                    "objective": "Revision chain recovery objective",
                    "run_id": str(FAILED_RUN_ID),
                    "evidence_paths": ["calculator.py", "test_calculator.py"],
                },
            )
            assert started.status_code == 201, started.text
            body = started.json()
            wf_id = body["workflow_id"]
            rev1 = body["execution_plan"]
            assert rev1["revision"] == 1
            assert body["status"] == "AWAITING_APPROVAL"

        # Simulate a stale RUNNING lease from a crash after rev 1 was persisted; restart with a
        # different configured offline proposer mode so the resumed diagnosis changes and must
        # create a new immutable revision instead of mutating rev 1.
        with app1.state.database() as db:
            row = db.get(EngineeringWorkflowRunRecord, wf_id)
            row.status = "RUNNING"
            row.lease_expires_at = int(time.time()) - 5
            db.commit()
        _dispose_app(app1)

        app2 = _make_e2e_app(
            tmp_path,
            monkeypatch,
            proposer_mode="offline_deterministic",
            db_name="m40a-e2e-rev.db",
            repo=repo,
            harness=harness,
            transport=transport,
        )
        try:
            with TestClient(app2) as client2:
                headers2 = _login_headers(client2, ctx.email)
                # Explicit stale binding is rejected before resume changes anything.
                stale_before = client2.post(
                    f"{base}/{wf_id}/approve",
                    headers=headers2,
                    json={"plan_id": rev1["plan_id"], "plan_revision": 1, "plan_digest": rev1["content_digest"]},
                )
                assert stale_before.status_code == 409
                assert stale_before.json()["code"] == "WORKFLOW_NOT_APPROVABLE"

                resumed = client2.post(f"{base}/{wf_id}/resume", headers=headers2)
                assert resumed.status_code == 200, resumed.text
                resumed_body = resumed.json()
                assert resumed_body["status"] == "AWAITING_APPROVAL"
                assert resumed_body["attempt"] == 2
                assert resumed_body["model_authorization"]["offline"] is True
                assert resumed_body["model_authorization"]["offline_quality_label"] == (
                    "OFFLINE_DETERMINISTIC_NOT_LIVE_MODEL_QUALITY"
                )
                rev2 = resumed_body["execution_plan"]
                assert rev2["revision"] == 2
                assert rev2["plan_id"] != rev1["plan_id"]
                assert rev2["parent_revision_id"] == rev1["plan_id"]
                assert rev2["content_digest"] != rev1["content_digest"]
                assert resumed_body["latest_plan_revision"] == 2
                assert resumed_body["latest_plan_digest"] == rev2["content_digest"]
                assert len(resumed_body["plan_revisions"]) == 2
                assert resumed_body["plan_revisions"][0]["plan_id"] == rev1["plan_id"]
                assert resumed_body["plan_revisions"][0]["status"] == "SUPERSEDED"
                assert resumed_body["plan_revisions"][0]["superseded"] is True
                assert resumed_body["plan_revisions"][0]["content_digest"] == rev1["content_digest"]
                assert resumed_body["plan_revisions"][1]["status"] == "CURRENT"
                assert resumed_body["audit"]["chain_valid"] is True
                assert any(
                    event["stage"] == "plan_revision_created" and event["detail"]["plan_revision"] == 2
                    for event in resumed_body["audit_history"]
                )
                # The old rev1 diagnosis (scripted actionable) differs from deterministic diagnosis.
                assert rev1["diagnosis"]["actionable"] is True
                assert rev2["diagnosis"]["actionable"] is False
                assert rev2["proposed_change_scope"]["unexecuted"] is True

                # Superseded revision binding fails closed; current revision approval succeeds.
                stale = client2.post(
                    f"{base}/{wf_id}/approve",
                    headers=headers2,
                    json={"plan_id": rev1["plan_id"], "plan_revision": 1, "plan_digest": rev1["content_digest"]},
                )
                assert stale.status_code == 409, stale.text
                assert stale.json()["code"] == "PLAN_STALE"
                assert client2.get(f"{base}/{wf_id}", headers=headers2).json()["status"] == "AWAITING_APPROVAL"
                approved = client2.post(
                    f"{base}/{wf_id}/approve",
                    headers=headers2,
                    json={
                        "reason": "Approved current immutable plan revision",
                        "plan_id": rev2["plan_id"],
                        "plan_revision": 2,
                        "plan_digest": rev2["content_digest"],
                    },
                )
                assert approved.status_code == 200, approved.text
                approved_body = approved.json()
                assert approved_body["status"] == "APPROVED"
                assert approved_body["approval"]["plan_revision"] == 2
                assert approved_body["approval"]["plan_id"] == rev2["plan_id"]
                assert approved_body["approval"]["execution_permitted"] is False
                assert approved_body["write_execution_enabled"] is False
                assert [r["op"] for r in harness.requests] == ["read_logs", "read_logs"]
                assert len(harness.branches) == 1 and harness.pulls == {} and len(harness.commits) == 1
                assert state["tool_calls"] == []
        finally:
            _dispose_app(app2)
    finally:
        _dispose_app(app1)


def test_offline_deterministic_product_journey_context_layers_and_tenant_isolation(tmp_path, monkeypatch):
    """Offline deterministic (non-scripted) journey with separate context stores and isolation."""
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    app = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_deterministic",
        db_name="m40a-e2e-deterministic.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        with TestClient(app) as client:
            ctx = _bootstrap(client, workspace_name="M40-A Primary", project_name="M40-A Project")
            _seed_managed_binding(app, state, ctx=ctx, harness=harness, head=head)
            base = _wf_url(ctx)

            # Separate context layers: conversation history, repository documents, and working memory.
            conv_id = "c" * 32
            with app.state.database() as db:
                db.add(
                    Conversation(
                        id=conv_id,
                        workspace_id=ctx.ws_id,
                        user_id=ctx.user_id,
                        repository_id="repo_p73",
                        project_id=ctx.project_id,
                        title="Scenario D conversation",
                        updated_at=int(time.time()),
                    )
                )
                message = ChatMessage(
                    workspace_id=ctx.ws_id,
                    user_id=ctx.user_id,
                    repository_id="repo_p73",
                    project_id=ctx.project_id,
                    conversation_id=conv_id,
                    role="user",
                    text="Conversation context must remain separate from workflow plans",
                )
                db.add(message)
                db.add(
                    Document(
                        repository_id="repo_p73",
                        path="docs/design.md",
                        blob_sha="d" * 40,
                        text="Uploaded architecture design document text.",
                    )
                )
                project = db.get(Project, ctx.project_id)
                project.constraints_json = json.dumps({"context_layer": "project_constraints"})
                db.commit()
                message_id = message.id
            memory_write = client.post(
                f"/workspaces/{ctx.ws_id}/projects/{ctx.project_id}/working-memory",
                headers=ctx.headers,
                json={
                    "thread_id": "default",
                    "kind": "finding",
                    "content": "Working memory entry distinct from conversation and documents",
                },
            )
            assert memory_write.status_code in (200, 201), memory_write.text
            mem_before = memory_write.json()
            with app.state.database() as db:
                conv_before = db.get(Conversation, conv_id)
                doc_before = db.get(Document, ("repo_p73", "docs/design.md"))
                mem_row_before = db.scalar(select(WorkingMemoryRecord))
                snapshots_before = {
                    "conv_title": conv_before.title,
                    "conv_updated_at": conv_before.updated_at,
                    "msg_text": db.get(ChatMessage, message_id).text,
                    "doc_text": doc_before.text,
                    "doc_sha": doc_before.blob_sha,
                    "mem_json": mem_row_before.memory_json,
                    "mem_revision": mem_row_before.revision,
                    "project_constraints": db.get(Project, ctx.project_id).constraints_json,
                }

            started = client.post(
                base,
                headers={**ctx.headers, "Idempotency-Key": "m40a-deterministic"},
                json={
                    "objective": "Scenario A/B/C: grounded investigation with offline deterministic proposer",
                    "run_id": str(FAILED_RUN_ID),
                    "evidence_paths": ["calculator.py", "test_calculator.py"],
                },
            )
            assert started.status_code == 201, started.text
            body = started.json()
            assert body["status"] == "AWAITING_APPROVAL"
            assert body["model_authorization"]["offline"] is True
            assert body["model_authorization"]["offline_quality_label"] == "OFFLINE_DETERMINISTIC_NOT_LIVE_MODEL_QUALITY"
            assert body["model_authorization"]["live_calls"] is False
            assert body["execution_plan"]["proposed_change_scope"]["unexecuted"] is True
            assert body["execution_plan"]["proposed_change_scope"]["files"] == []
            assert body["proposed_changes"]["patch_validation"]["status"] == "not_proposed"
            assert body["proposed_changes"]["patch_validation"]["reason"] == "NO_PATCH_PROPOSED"
            # Offline deterministic diagnosis is grounded in evidence and explicitly non-actionable.
            diagnosis = body["proposed_changes"]["diagnosis"]
            assert diagnosis["validation"]["validated"] is True
            assert diagnosis["supporting_evidence_ids"]
            assert diagnosis["limitations"]
            assert any("Offline deterministic" in item for item in diagnosis["limitations"])
            assert not body["proposed_changes"]["unified_diff"]
            assert body["execution_plan"]["diagnosis"]["actionable"] is False
            assert body["execution_plan"]["proposed_change_scope"]["unexecuted"] is True
            assert body["write_execution_enabled"] is False
            assert body["audit"]["chain_valid"] is True

            # Workflow activity did not modify conversation, documents, memory, or project context.
            with app.state.database() as db:
                conv_after = db.get(Conversation, conv_id)
                doc_after = db.get(Document, ("repo_p73", "docs/design.md"))
                mem_row_after = db.scalar(select(WorkingMemoryRecord))
                snapshots_after = {
                    "conv_title": conv_after.title,
                    "conv_updated_at": conv_after.updated_at,
                    "msg_text": db.get(ChatMessage, message_id).text,
                    "doc_text": doc_after.text,
                    "doc_sha": doc_after.blob_sha,
                    "mem_json": mem_row_after.memory_json,
                    "mem_revision": mem_row_after.revision,
                    "project_constraints": db.get(Project, ctx.project_id).constraints_json,
                }
            assert snapshots_after == snapshots_before
            assert body["execution_plan"]["workspace_id"] == ctx.ws_id
            assert "Conversation context must remain separate" not in json.dumps(body)
            assert "Uploaded architecture design document" not in json.dumps(body)
            assert "Working memory entry" not in json.dumps(body)
            assert "Working memory entry" not in json.dumps(body["execution_plan"])

            # Working memory read-back through the API returns the separate store.
            mem_read = client.get(
                f"/workspaces/{ctx.ws_id}/projects/{ctx.project_id}/working-memory?thread_id=default",
                headers=ctx.headers,
            )
            assert mem_read.status_code == 200, mem_read.text
            assert mem_read.json()["memory_id"] == mem_before["memory_id"]

            # Cross-tenant/cross-workspace access is denied server-side.
            other_ws = client.post("/workspaces", headers=ctx.headers, json={"name": "M40-A Tenant B"})
            assert other_ws.status_code == 201, other_ws.text
            other_ws_id = other_ws.json()["id"]
            assert client.get(
                f"/workspaces/{other_ws_id}/projects/{ctx.project_id}/working-memory", headers=ctx.headers
            ).status_code in (403, 404)
            assert client.get(
                f"/workspaces/{other_ws_id}/projects/{ctx.project_id}/working-memory", headers=ctx.headers
            ).json().get("detail") != "Working memory entry"

            # Reject path is decision-only and preserves plan binding on the rejection record.
            rejected = client.post(
                f"{base}/{body['workflow_id']}/reject",
                headers=ctx.headers,
                json={"reason": "Offline deterministic diagnosis reviewed and rejected"},
            )
            assert rejected.status_code == 200, rejected.text
            rejected_body = rejected.json()
            assert rejected_body["status"] == "REJECTED"
            assert rejected_body["approval"]["decision"] == "REJECTED"
            assert rejected_body["approval"]["execution_permitted"] is False
            assert rejected_body["approval"]["write_execution_enabled"] is False
            assert rejected_body["approval"]["plan_binding"]["plan_id"] == body["execution_plan"]["plan_id"]
            assert rejected_body["approval"]["plan_binding"]["plan_revision"] == 1
            assert rejected_body["approval"]["plan_binding"]["plan_digest"] == (
                body["execution_plan"]["content_digest"]
            )
            assert rejected_body["audit"]["chain_valid"] is True
            assert [r["op"] for r in harness.requests] == ["read_logs"]
            assert len(harness.branches) == 1 and harness.pulls == {} and len(harness.commits) == 1
            assert state["tool_calls"] == []
    finally:
        _dispose_app(app)


def test_static_no_write_allowlist_and_production_isolation_boundary():
    # Frozen read-only allowlist and excluded meta-tools remain unchanged.
    assert set(ALLOWED_GITHUB_READ_TOOLS) == set(EXPECTED_TOOLS)
    assert set(EXCLUDED_META_TOOLS) == set(EXPECTED_EXCLUDED_META)
    policy = inspect_composio_tool_policy()
    assert policy["server_policy_aligned"] is True
    assert set(policy["server_allowlist"]) == set(EXPECTED_TOOLS)
    assert policy["meta_overlap"] == []
    assert WRITE_EXECUTION_DISABLED["enabled"] is False
    assert WRITE_EXECUTION_DISABLED["reason"] == "P7_1_WRITE_EXECUTION_DISABLED"

    root = Path(__file__).resolve().parent.parent
    workflow_routes = (root / "foundation/v3/workflow_routes.py").read_text(encoding="utf-8")
    integration = (root / "foundation/v3/workflow_integration.py").read_text(encoding="utf-8")
    composition = (root / "foundation/v3/workflow_composition.py").read_text(encoding="utf-8")
    executable_routes = [
        line.strip()
        for line in workflow_routes.splitlines()
        if re.search(r"@(router|app)\.(get|post|put|patch|delete)\(", line)
    ]
    assert executable_routes
    assert not any("/execute" in line for line in executable_routes)
    assert "execute_approved_github_change" not in integration
    assert "execute_approved_github_change" not in workflow_routes
    assert "FailClosedIsolationBackend" in composition
    assert "support_m40a_validation" not in composition
    # Test-only simulated backend is never imported by production modules.
    production_sources = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in (root / "foundation").rglob("*.py")
    )
    assert "support_m40a_validation" not in production_sources
    assert "TestOnlySimulatedIsolationBackend" not in production_sources
