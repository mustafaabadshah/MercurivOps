"""P7.1 Workflow Integration Foundation tests (offline, zero live calls)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text, update

import foundation.app as app_module
from foundation.persistence import (
    SCHEMA_REVISION,
    PersistenceUnavailable,
    require_revision,
    validate_schema,
)
from foundation.store import (
    AuditEvent,
    Base,
    EngineeringWorkflowAuditEventRecord,
    EngineeringWorkflowRunRecord,
    Member,
    OrganizationMember,
    Project,
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
    Workspace,
    WorkspaceControl,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    MANAGED_GITHUB_TOOL_SCHEMAS,
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
)
from foundation.v3.engineering_workflow import (
    DEFAULT_APPROVAL_OPERATIONS,
    READ_ONLY_PROVIDER_OPERATIONS,
    ModelInvestigationProposal,
    ProposedEdit,
    issue_workflow_approval,
)
from foundation.v3.github_engineering import (
    GitHubExecutionEngine,
    StatefulGitHubHarness,
)
from foundation.v3.workflow_integration import (
    CAPABILITY_GAP_CI_JOB_LOGS,
    WorkflowDependencies,
    WorkflowIntegrationError,
    WorkflowManagedEvidenceBridge,
    approve_workflow,
    resume_workflow,
)
from services.migrate_database import upgrade

BUGGY_CALCULATOR = "def multiply(a, b):\n    return a + b\n"
FIXED_CALCULATOR = "def multiply(a, b):\n    return a * b\n"
TEST_CALCULATOR = (
    "from calculator import multiply\n"
    "\n"
    "\n"
    "def test_multiply():\n"
    "    assert multiply(3, 4) == 12\n"
)
RAW_LOG_SECRET = "ghp_supersecrettest1234567890"
EXPECTED_TOOLS = frozenset(
    {
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
        "GITHUB_GET_A_COMMIT",
        "GITHUB_GET_REPOSITORY_CONTENT",
        "GITHUB_LIST_PULL_REQUESTS",
    }
)
EXPECTED_EXCLUDED_META = frozenset(
    {
        "COMPOSIO_MANAGE_CONNECTIONS",
        "COMPOSIO_SEARCH_TOOLS",
        "COMPOSIO_MULTI_EXECUTE_TOOL",
        "COMPOSIO_REMOTE_WORKBENCH",
        "COMPOSIO_RAW_HTTP",
    }
)
WRITE_OPS = {"create_branch", "create_commit", "create_pull", "control_workflow", "create_workflow"}


@pytest.fixture(autouse=True)
def _venv_scripts_on_path(monkeypatch):
    scripts = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", scripts + os.pathsep + os.environ.get("PATH", ""))


def _write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def _make_git_repo(tmp_path: Path, name: str = "repo") -> tuple[Path, str]:
    repo = tmp_path / name
    repo.mkdir(parents=True)
    _write_lf(repo / "calculator.py", BUGGY_CALCULATOR)
    _write_lf(repo / "test_calculator.py", TEST_CALCULATOR)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "ci@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "CI"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial fixture"], check=True, capture_output=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    return repo, head


def _make_harness(head: str) -> StatefulGitHubHarness:
    harness = StatefulGitHubHarness(
        base_commit=head,
        initial_files={"calculator.py": BUGGY_CALCULATOR, "test_calculator.py": TEST_CALCULATOR},
    )
    harness.runs[7001] = {
        "id": 7001,
        "workflow_id": "101",
        "name": "CI",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": head,
        "event": "push",
        "attempt": 1,
        "html_url": f"https://github.com/{harness.full_name}/actions/runs/7001",
    }
    harness.jobs[7001] = [
        {
            "id": 70011,
            "name": "test",
            "status": "completed",
            "conclusion": "failure",
            "failed_step": "Run pytest",
        }
    ]
    harness.logs[7001] = (
        "Run pytest -q\n"
        "FAILED test_calculator.py::test_multiply - AssertionError: assert 7 == 12\n"
        "1 failed in 0.12s\n"
        f"debug token={RAW_LOG_SECRET}\n"
    )
    return harness


def _proposal() -> ModelInvestigationProposal:
    return ModelInvestigationProposal(
        root_cause="multiply() adds operands instead of multiplying them",
        explanation="The failing assertion expects 12 for 3*4 but the implementation returns 3+4=7.",
        edits=[ProposedEdit(path="calculator.py", action="modify", content=FIXED_CALCULATOR)],
        confidence=0.99,
    )


class FakeEngineeringProposer:
    def __init__(self, proposal=None, *, error: Exception | None = None) -> None:
        self.proposal = proposal if proposal is not None else _proposal()
        self.error = error
        self.calls: list[dict] = []

    def describe(self) -> dict:
        return {"provider": "scripted-test", "model": "fake-engineering-proposer", "live_calls": False}

    def propose(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.proposal


def _make_app(
    tmp_path: Path,
    monkeypatch,
    *,
    harness: StatefulGitHubHarness | None = None,
    proposer: FakeEngineeringProposer | None = None,
    source_root: Path | None = None,
    db_name: str = "p71.db",
):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "p71-webhook-secret")
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / db_name}")
    from support_m40a_validation import attach_test_only_validation_backend

    attach_test_only_validation_backend(app)
    if harness is not None:
        app.state.github_harness = harness
    if proposer is not None:
        app.state.workflow_proposer_factory = lambda **kwargs: proposer
    if source_root is not None:
        app.state.workflow_source_resolver = lambda **kwargs: source_root
    app.state.workflow_workspace_base_dir = tmp_path / "exec_ws"
    return app


def _bootstrap(
    client: TestClient,
    *,
    email: str = "owner71@example.com",
    workspace_name: str = "P7.1 Workspace",
    project_name: str = "Fixture Project",
):
    reg = client.post(
        "/auth/register",
        headers={"Origin": app_module.ORIGIN},
        json={"email": email, "password": "Password123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    me = client.get("/me")
    assert me.status_code == 200, me.text
    user_id = me.json()["id"]
    ws_resp = client.post("/workspaces", headers=headers, json={"name": workspace_name})
    assert ws_resp.status_code == 201, ws_resp.text
    ws = ws_resp.json()
    ws_id = ws["id"]
    org_id = ws.get("organization_id")
    proj_resp = client.post(
        f"/workspaces/{ws_id}/projects", headers=headers, json={"name": project_name}
    )
    assert proj_resp.status_code == 201, proj_resp.text
    project_id = proj_resp.json()["id"]
    return SimpleNamespace(
        user_id=user_id,
        headers=headers,
        ws_id=ws_id,
        org_id=org_id,
        project_id=project_id,
        project_name=project_name,
        email=email,
    )


def _bind_repo(
    app,
    *,
    ctx,
    harness: StatefulGitHubHarness,
    head: str,
    repo_id: str = "repo_p71",
    source_id: str = "src_p71",
    source_type: str = "git_repository",
    connection_id: str | None = None,
    resource_id: str | None = None,
) -> None:
    now = int(time.time())
    with app.state.database() as db:
        repo = Repository(
            id=repo_id,
            workspace_id=ctx.ws_id,
            connected_by=ctx.user_id,
            github_id=harness.repository_id,
            installation_id=harness.installation_id,
            name=harness.full_name,
            revoked=False,
            commit=head,
            head_epoch=0,
            needs_index=False,
            partial_index=False,
        )
        db.add(repo)
        db.flush()
        source = ProjectSourceRecord(
            id=source_id,
            project_id=ctx.project_id,
            workspace_id=ctx.ws_id,
            source_type=source_type,
            label=harness.full_name,
            provider="github",
            commit_sha=head,
            connection_id=connection_id,
            resource_id=resource_id,
            local_grant_id=None,
            snapshot_json="[]",
            maturity="T3",
            stale=False,
            created_at=now,
            updated_at=now,
        )
        db.add(source)
        db.flush()
        project = db.get(Project, ctx.project_id)
        project.active_source_id = source.id
        project.updated_at = now
        db.commit()


def _add_member(app, *, ctx, email: str = "member71@example.com", role: str = "member"):
    with TestClient(app) as member_client:
        reg = member_client.post(
            "/auth/register",
            headers={"Origin": app_module.ORIGIN},
            json={"email": email, "password": "Password123!"},
        )
        assert reg.status_code == 201, reg.text
        member_id = member_client.get("/me").json()["id"]
    with app.state.database() as db:
        if ctx.org_id:
            db.add(OrganizationMember(organization_id=ctx.org_id, user_id=member_id, role=role))
        db.add(Member(workspace_id=ctx.ws_id, user_id=member_id, role=role))
        db.commit()
    return member_id


def _wf_url(ctx, suffix: str = "") -> str:
    return f"/workspaces/{ctx.ws_id}/projects/{ctx.project_id}/workflows{suffix}"


def _repo_path(ctx, workflow_id: str) -> str:
    return f"/workspaces/{ctx.ws_id}/projects/{ctx.project_id}/repositories/{workflow_id}"


def test_p7_1_migration_schema_and_validation(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig71.db'}")
    try:
        upgrade(engine)
        with engine.connect() as connection:
            require_revision(connection)
            validate_schema(connection, Base.metadata)
            revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            assert revisions == [SCHEMA_REVISION] == ["wp10_001"]
        snapshot = inspect(engine)
        tables = set(snapshot.get_table_names())
        assert {"engineering_workflow_runs", "engineering_workflow_audit_events", "engineering_execution_plans"} <= tables
        run_cols = {c["name"]: c for c in snapshot.get_columns("engineering_workflow_runs")}
        assert run_cols["github_repository_id"]["nullable"] is False
        assert run_cols["installation_id"]["nullable"] is False
        assert run_cols["proposal_digest"]["nullable"] is True
        assert run_cols["lease_expires_at"]["nullable"] is True
        event_cols = {c["name"]: c for c in snapshot.get_columns("engineering_workflow_audit_events")}
        assert {"id", "workspace_id", "workflow_id", "sequence", "stage", "status", "recorded_at", "detail_json", "prev_digest", "event_digest"} <= set(event_cols)
        assert snapshot.get_pk_constraint("engineering_workflow_runs")["constrained_columns"] == ["id"]
        assert snapshot.get_pk_constraint("engineering_workflow_audit_events")["constrained_columns"] == ["id"]
        run_uniques = {tuple(u["column_names"]) for u in snapshot.get_unique_constraints("engineering_workflow_runs")}
        assert ("workspace_id", "created_by", "idempotency_key") in run_uniques
        event_uniques = {tuple(u["column_names"]) for u in snapshot.get_unique_constraints("engineering_workflow_audit_events")}
        assert ("workflow_id", "sequence") in event_uniques
        run_fks = {tuple(fk["constrained_columns"]) for fk in snapshot.get_foreign_keys("engineering_workflow_runs")}
        assert ("workspace_id",) in run_fks and ("created_by",) in run_fks
        event_fks = {tuple(fk["constrained_columns"]) for fk in snapshot.get_foreign_keys("engineering_workflow_audit_events")}
        assert ("workspace_id",) in event_fks and ("workflow_id",) in event_fks
        plan_cols = {c["name"] for c in snapshot.get_columns("engineering_execution_plans")}
        assert {
            "id",
            "workspace_id",
            "project_id",
            "workflow_id",
            "repository_record_id",
            "github_repository_id",
            "revision",
            "parent_revision_id",
            "status",
            "base_commit",
            "evidence_digest",
            "diagnosis_digest",
            "patch_digest",
            "validation_contract_revision",
            "content_digest",
            "payload_json",
            "created_by",
            "created_by_role",
            "created_at",
        } <= plan_cols
        assert snapshot.get_pk_constraint("engineering_execution_plans")["constrained_columns"] == ["id"]
        plan_uniques = {tuple(u["column_names"]) for u in snapshot.get_unique_constraints("engineering_execution_plans")}
        assert ("workspace_id", "workflow_id", "revision") in plan_uniques
        assert ("workflow_id", "content_digest") in plan_uniques
        plan_fks = {tuple(fk["constrained_columns"]) for fk in snapshot.get_foreign_keys("engineering_execution_plans")}
        assert ("workspace_id",) in plan_fks and ("workflow_id",) in plan_fks and ("created_by",) in plan_fks
    finally:
        engine.dispose()


def test_p7_1_full_authenticated_journey_restart_approval_no_writes(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    app = _make_app(
        tmp_path, monkeypatch, harness=harness, proposer=proposer, source_root=repo
    )
    request_body = {
        "objective": "Investigate the failing CI test and prepare a minimal fix",
        "run_id": 7001,
        "evidence_paths": ["calculator.py", "test_calculator.py"],
    }
    with TestClient(app) as client:
        ctx = _bootstrap(client)
        _bind_repo(app, ctx=ctx, harness=harness, head=head)
        base = _wf_url(ctx)

        # List endpoints are reachable both prefixed and unprefixed.
        for list_url in (base, f"/api/v1{base}"):
            listed = client.get(list_url)
            assert listed.status_code == 200, listed.text
            payload = listed.json()
            assert payload["workflows"] == []
            assert payload["write_execution"] == {
                "enabled": False,
                "reason": "P7_1_WRITE_EXECUTION_DISABLED",
            }
            assert payload["capability_report"]["policy_aligned"] is True

        # No execute route exists.
        openapi_paths = app.openapi()["paths"]
        assert not any("workflows" in path and path.endswith("/execute") for path in openapi_paths)
        no_execute = client.post(f"{base}/wfp_any/execute", headers=ctx.headers, json={})
        assert no_execute.status_code in (404, 405)

        started = client.post(
            base,
            headers={**ctx.headers, "Idempotency-Key": "wf-key-1"},
            json=request_body,
        )
        assert started.status_code == 201, started.text
        assert RAW_LOG_SECRET not in started.text
        wf = started.json()
        workflow_id = wf["workflow_id"]
        assert wf["status"] == "AWAITING_APPROVAL"
        assert wf["workspace_id"] == ctx.ws_id
        assert wf["project_id"] == ctx.project_id
        assert wf["created_by"] == ctx.user_id
        assert wf["created_by_role"] == "owner"
        assert wf["write_execution"] == {
            "enabled": False,
            "reason": "P7_1_WRITE_EXECUTION_DISABLED",
        }
        assert wf["write_execution_enabled"] is False
        assert wf["attempt"] == 1
        assert wf["repository"] == {
            "repository_record_id": "repo_p71",
            "github_repository_id": harness.repository_id,
            "installation_id": harness.installation_id,
            "full_name": harness.full_name,
        }

        # Evidence is explicitly labelled m50_github_engine, redacted, and the gap is explicit.
        evidence = wf["evidence"]
        assert evidence["source"] == "m50_github_engine"
        assert evidence["retrieval_source"] == "m50_github_engine"
        assert evidence["provenance"]["evidence_retrieved_via"] == "m50_github_engine"
        assert evidence["provenance"]["managed_capability_used"] is False
        assert evidence["provenance"]["managed_execute_called"] is False
        assert evidence["failing_run"]["id"] == 7001
        assert all(job["retrieved_via"] == "m50_github_engine" for job in evidence["jobs"])
        assert RAW_LOG_SECRET not in evidence["log_excerpt"]
        assert "[REDACTED]" in evidence["log_excerpt"]
        assert evidence["log_redacted_count"] >= 1
        assert {item["path"] for item in evidence["files"]} == {"calculator.py", "test_calculator.py"}
        assert all(
            item["retrieved_via"] == "m50_github_engine"
            and item["managed_capability_available"] is False
            for item in evidence["files"]
        )
        gap = evidence["capability_gaps"][0]
        assert gap["code"] == CAPABILITY_GAP_CI_JOB_LOGS
        assert gap["available"] is False
        assert gap["managed_capability_available"] is False
        assert gap["fallback_allowed"] is False
        assert gap["bypass_allowed"] is False
        assert wf["capability_gaps"] == [gap]

        # Capability report exactly reflects the unchanged allowlists.
        cap = wf["capability_report"]
        assert set(cap["allowlist"]) == set(EXPECTED_TOOLS) == set(ALLOWED_GITHUB_READ_TOOLS)
        assert set(cap["schema_tools"]) == set(EXPECTED_TOOLS) == set(MANAGED_GITHUB_TOOL_SCHEMAS)
        assert set(cap["excluded_meta_tools"]) == set(EXPECTED_EXCLUDED_META) == set(EXCLUDED_META_TOOLS)
        assert cap["policy_aligned"] is True
        assert cap["managed_execution_used"] is False
        assert len(cap["capabilities"]) == 6
        assert all(item["available"] and item["managed_capability_available"] for item in cap["capabilities"])
        assert all(item["fallback_allowed"] is False and item["bypass_allowed"] is False for item in cap["capabilities"])

        # Proposed changes and verification.
        proposed = wf["proposed_changes"]
        assert proposed["root_cause"].startswith("multiply() adds operands")
        assert proposed["confidence"] == pytest.approx(0.99)
        assert "-    return a + b" in proposed["unified_diff"]
        assert "+    return a * b" in proposed["unified_diff"]
        assert proposed["proposal_id"]
        assert proposed["proposal_digest"] == wf["proposal_digest"]
        assert proposed["base_branch"] == "main"
        assert proposed["base_commit"] == head
        assert proposed["approval_operations"] == list(DEFAULT_APPROVAL_OPERATIONS)
        verification = wf["test_verification"]
        assert int(verification["baseline_command"]["exit_code"]) != 0
        assert int(verification["validation_command"]["exit_code"]) == 0
        assert verification["verification"]["verified"] is True
        assert verification["verification"]["verdict"] == "PASS"
        assert verification["verification"]["original_preserved"] is True
        assert verification["workspace_mode"] == "git_worktree"

        # Audit chains.
        assert wf["audit"]["chain_valid"] is True
        assert wf["audit"]["workspace_chain_valid"] is True
        assert wf["audit_history"] == wf["audit"]["events"]
        sequences = [event["sequence"] for event in wf["audit_history"]]
        assert sequences == list(range(1, len(sequences) + 1))
        stages = [event["stage"] for event in wf["audit_history"]]
        assert "awaiting_human_approval" in stages
        assert stages[-1] == "workflow_persisted"
        assert RAW_LOG_SECRET not in json.dumps(wf["audit_history"])

        # Zero GitHub writes; only governed read operations.
        ops = {entry["op"] for entry in harness.requests}
        assert ops <= READ_ONLY_PROVIDER_OPERATIONS
        assert not (ops & WRITE_OPS)
        assert set(harness.branches) == {"main"}
        assert set(harness.commits) == {head}
        assert harness.pulls == {}

        # Response contract keys used by the frontend are present.
        for key in (
            "workflow_id",
            "status",
            "objective",
            "repository",
            "created_by",
            "created_by_role",
            "write_execution",
            "write_execution_enabled",
            "evidence",
            "proposed_changes",
            "test_verification",
            "approval",
            "approval_digest",
            "failure",
            "audit_history",
            "audit",
            "capability_gaps",
            "capability_report",
            "result",
        ):
            assert key in wf

        # Prefixed route also serves detail.
        prefixed = client.get(f"/api/v1{base}/{workflow_id}")
        assert prefixed.status_code == 200, prefixed.text
        assert prefixed.json()["workflow_id"] == workflow_id

        # Approval records decision only, no execution.
        approved = client.post(
            f"{base}/{workflow_id}/approve",
            headers=ctx.headers,
            json={"reason": "Looks good, record approval only", "approved_operations": list(DEFAULT_APPROVAL_OPERATIONS)},
        )
        assert approved.status_code == 200, approved.text
        approved_body = approved.json()
        assert approved_body["status"] == "APPROVED"
        assert approved_body["approval_digest"]
        assert approved_body["approval"]["decision"] == "APPROVED"
        assert approved_body["approval"]["actor_id"] == ctx.user_id
        assert approved_body["approval"]["actor_role"] == "owner"
        assert approved_body["approval"]["approval_digest"] == approved_body["approval_digest"]
        assert approved_body["approval"]["proposal_digest"] == approved_body["proposal_digest"]
        assert approved_body["approval"]["write_execution_enabled"] is False
        assert approved_body["approval"]["approved_operations"] == list(DEFAULT_APPROVAL_OPERATIONS)
        assert approved_body["audit"]["chain_valid"] is True
        assert approved_body["audit"]["workspace_chain_valid"] is True
        assert approved_body["audit_history"][-1]["stage"] == "human_approval_recorded"
        assert set(harness.branches) == {"main"}
        assert set(harness.commits) == {head}
        assert harness.pulls == {}
        assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS

        # Terminal state rejections.
        again = client.post(f"{base}/{workflow_id}/approve", headers=ctx.headers, json={})
        assert again.status_code == 409
        assert again.json()["code"] == "WORKFLOW_NOT_APPROVABLE"
        resumed_approved = client.post(f"{base}/{workflow_id}/resume", headers=ctx.headers)
        assert resumed_approved.status_code == 409
        assert resumed_approved.json()["code"] == "WORKFLOW_NOT_RESUMABLE"

        # Rejection path on a second workflow.
        second = client.post(
            base,
            headers={**ctx.headers, "Idempotency-Key": "wf-key-2"},
            json={**request_body, "objective": "Second run for rejection path"},
        )
        assert second.status_code == 201, second.text
        second_id = second.json()["workflow_id"]
        rejected = client.post(
            f"{base}/{second_id}/reject",
            headers=ctx.headers,
            json={"reason": "Not needed"},
        )
        assert rejected.status_code == 200, rejected.text
        rejected_body = rejected.json()
        assert rejected_body["status"] == "REJECTED"
        assert rejected_body["approval"]["decision"] == "REJECTED"
        assert rejected_body["approval"]["reason"] == "Not needed"
        assert rejected_body["approval_digest"] is None
        assert rejected_body["audit"]["chain_valid"] is True
        assert rejected_body["audit"]["workspace_chain_valid"] is True
        assert rejected_body["audit_history"][-1]["stage"] == "human_rejection_recorded"
        assert set(harness.branches) == {"main"}
        assert harness.pulls == {}
        assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS

        calls_before_restart = len(proposer.calls)
        ops_before_restart = list(harness.requests)

    # Simulated process restart: fresh app + TestClient against the same SQLite database.
    restarted_proposer = FakeEngineeringProposer()
    app2 = _make_app(
        tmp_path,
        monkeypatch,
        harness=harness,
        proposer=restarted_proposer,
        source_root=repo,
    )
    with TestClient(app2) as client2:
        login = client2.post(
            "/auth/login",
            headers={"Origin": app_module.ORIGIN},
            json={"email": ctx.email, "password": "Password123!"},
        )
        assert login.status_code == 200, login.text
        csrf = login.cookies.get("mercurivops_csrf", "")
        headers2 = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
        detail = client2.get(f"{base}/{workflow_id}")
        assert detail.status_code == 200, detail.text
        persisted = detail.json()
        assert persisted["status"] == "APPROVED"
        assert persisted["proposal_digest"] == approved_body["proposal_digest"]
        assert persisted["approval_digest"] == approved_body["approval_digest"]
        assert persisted["approval"]["decision"] == "APPROVED"
        assert persisted["write_execution"]["enabled"] is False
        assert persisted["audit"]["chain_valid"] is True
        assert persisted["audit"]["workspace_chain_valid"] is True
        assert len(persisted["audit_history"]) == len(approved_body["audit_history"])
        assert persisted["proposed_changes"]["unified_diff"] == approved_body["proposed_changes"]["unified_diff"]
        assert persisted["evidence"]["log_excerpt"] == approved_body["evidence"]["log_excerpt"]

        listed = client2.get(base)
        assert listed.status_code == 200
        assert {item["workflow_id"] for item in listed.json()["workflows"]} == {workflow_id, second_id}

        # Idempotency replay after restart: same key + same request returns same workflow, no new row/run.
        replay = client2.post(
            base,
            headers={**headers2, "Idempotency-Key": "wf-key-1"},
            json=request_body,
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["workflow_id"] == workflow_id
        assert len(restarted_proposer.calls) == 0
        conflict = client2.post(
            base,
            headers={**headers2, "Idempotency-Key": "wf-key-1"},
            json={**request_body, "objective": "Different objective"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        assert len(restarted_proposer.calls) == 0
        listed_after = client2.get(base)
        assert len(listed_after.json()["workflows"]) == 2

    assert len(proposer.calls) == calls_before_restart
    assert harness.requests == ops_before_restart
    assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS
    assert set(harness.branches) == {"main"}
    assert set(harness.commits) == {head}
    assert harness.pulls == {}


def _start_payload(**overrides) -> dict:
    body = {
        "objective": "Investigate the failing CI test and prepare a minimal fix",
        "run_id": 7001,
        "evidence_paths": ["calculator.py"],
    }
    body.update(overrides)
    return body


def test_p7_1_failure_persistence_resume_lease_and_single_transition(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer(error=RuntimeError("offline model unavailable"))
    app = _make_app(tmp_path, monkeypatch, harness=harness, proposer=proposer, source_root=repo)
    with TestClient(app) as client:
        ctx = _bootstrap(client)
        _bind_repo(app, ctx=ctx, harness=harness, head=head)
        base = _wf_url(ctx)

        # Orchestration failure from the P7.0 model proposal stage persists FAILED + partial chain.
        failed = client.post(
            base,
            headers={**ctx.headers, "Idempotency-Key": "failure-key-1"},
            json=_start_payload(),
        )
        assert failed.status_code == 409, failed.text
        failure_body = failed.json()
        assert failure_body["code"] == "WORKFLOW_MODEL_PROPOSAL_FAILED"
        assert failure_body["failure_stage"] == "model_proposal"
        workflow_id = failure_body["workflow_id"]
        assert workflow_id.startswith("wfp_")
        assert RAW_LOG_SECRET not in failed.text
        assert failure_body["failure"]["stage"] == "model_proposal"

        detail = client.get(f"{base}/{workflow_id}")
        assert detail.status_code == 200, detail.text
        failed_view = detail.json()
        assert failed_view["status"] == "FAILED"
        assert failed_view["failure"]["code"] == "WORKFLOW_MODEL_PROPOSAL_FAILED"
        assert failed_view["failure"]["stage"] == "model_proposal"
        assert failed_view["result"] is None
        assert failed_view["proposed_changes"] is None
        assert failed_view["proposal_digest"] is None
        assert failed_view["approval"] is None
        assert failed_view["write_execution"]["enabled"] is False
        assert failed_view["audit"]["chain_valid"] is True
        assert failed_view["audit"]["workspace_chain_valid"] is True
        failure_stages = [e["stage"] for e in failed_view["audit_history"]]
        assert "workflow_started" in failure_stages
        assert "workflow_failed" in failure_stages
        assert failure_stages[-1] == "workflow_state_persisted"
        assert [e["sequence"] for e in failed_view["audit_history"]] == list(
            range(1, len(failed_view["audit_history"]) + 1)
        )
        assert len(proposer.calls) == 1

        # A failed workflow cannot be approved or rejected.
        for action in ("approve", "reject"):
            blocked = client.post(f"{base}/{workflow_id}/{action}", headers=ctx.headers, json={})
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["code"] == "WORKFLOW_NOT_APPROVABLE"

        # Owner resume re-runs read-only orchestration and preserves one continuous chain.
        proposer.error = None
        resumed = client.post(f"{base}/{workflow_id}/resume", headers=ctx.headers)
        assert resumed.status_code == 200, resumed.text
        resumed_view = resumed.json()
        assert resumed_view["workflow_id"] == workflow_id
        assert resumed_view["status"] == "AWAITING_APPROVAL"
        assert resumed_view["attempt"] == 2
        assert resumed_view["resumed_at"] is not None
        assert resumed_view["resumed_at"] >= resumed_view["created_at"]
        assert resumed_view["failure"] is None
        assert resumed_view["result"] is not None
        assert resumed_view["proposed_changes"]["proposal_digest"] == resumed_view["proposal_digest"]
        assert resumed_view["write_execution"]["enabled"] is False
        assert resumed_view["audit"]["chain_valid"] is True
        assert resumed_view["audit"]["workspace_chain_valid"] is True
        resume_stages = [e["stage"] for e in resumed_view["audit_history"]]
        assert "workflow_resume_claimed" in resume_stages
        assert resume_stages[-1] == "workflow_persisted"
        assert [e["sequence"] for e in resumed_view["audit_history"]] == list(
            range(1, len(resumed_view["audit_history"]) + 1)
        )
        assert len(proposer.calls) == 2
        assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS
        assert set(harness.branches) == {"main"}
        assert harness.pulls == {}

        # Resume is a single-winner transition: AWAITING_APPROVAL cannot be resumed again.
        not_resumable = client.post(f"{base}/{workflow_id}/resume", headers=ctx.headers)
        assert not_resumable.status_code == 409
        assert not_resumable.json()["code"] == "WORKFLOW_NOT_RESUMABLE"

        # Stale RUNNING row uses a database-backed lease with atomic conditional claim.
        stale_id = "wfp_stale_lease"
        now = int(time.time())
        safe_request = {
            "objective": "Recover interrupted workflow",
            "run_id": 7001,
            "base_branch": None,
            "evidence_paths": ["calculator.py"],
        }
        with app.state.database() as db:
            db.add(
                EngineeringWorkflowRunRecord(
                    id=stale_id,
                    workspace_id=ctx.ws_id,
                    project_id=ctx.project_id,
                    repository_record_id="repo_p71",
                    github_repository_id=harness.repository_id,
                    installation_id=harness.installation_id,
                    repository_full_name=harness.full_name,
                    created_by=ctx.user_id,
                    created_by_role="owner",
                    status="RUNNING",
                    objective="Recover interrupted workflow",
                    request_json=json.dumps(safe_request),
                    result_json=None,
                    failure_json=None,
                    proposal_id=None,
                    proposal_digest=None,
                    approval_digest=None,
                    approval_json=None,
                    idempotency_key=None,
                    request_hash="stale-hash",
                    attempt=1,
                    lease_token="lease-active-other-worker",
                    lease_owner="worker:other",
                    lease_expires_at=now + 300,
                    created_at=now,
                    updated_at=now,
                    resumed_at=None,
                )
            )
            db.commit()

        running = client.get(f"{base}/{stale_id}")
        assert running.status_code == 200
        assert running.json()["status"] == "RUNNING"
        assert running.json()["audit"]["chain_valid"] is True
        conflict = client.post(f"{base}/{stale_id}/resume", headers=ctx.headers)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["code"] == "WORKFLOW_RESUME_CONFLICT"
        still_running = client.get(f"{base}/{stale_id}").json()
        assert still_running["status"] == "RUNNING"
        assert still_running["attempt"] == 1

        with app.state.database() as db:
            db.execute(
                update(EngineeringWorkflowRunRecord)
                .where(EngineeringWorkflowRunRecord.id == stale_id)
                .values(lease_expires_at=int(time.time()) - 10)
            )
            db.commit()

        reclaimed = client.post(f"{base}/{stale_id}/resume", headers=ctx.headers)
        assert reclaimed.status_code == 200, reclaimed.text
        reclaimed_view = reclaimed.json()
        assert reclaimed_view["status"] == "AWAITING_APPROVAL"
        assert reclaimed_view["attempt"] == 2
        assert reclaimed_view["audit"]["chain_valid"] is True
        assert reclaimed_view["audit"]["workspace_chain_valid"] is True
        assert reclaimed_view["audit_history"][0]["stage"] == "workflow_resume_claimed"
        assert reclaimed_view["audit_history"][-1]["stage"] == "workflow_persisted"
        assert [e["sequence"] for e in reclaimed_view["audit_history"]] == list(
            range(1, len(reclaimed_view["audit_history"]) + 1)
        )
        loser = client.post(f"{base}/{stale_id}/resume", headers=ctx.headers)
        assert loser.status_code == 409
        assert loser.json()["code"] == "WORKFLOW_NOT_RESUMABLE"

        # Concurrent/second approval attempts result in exactly one transition and one audit event.
        first_approve = client.post(f"{base}/{stale_id}/approve", headers=ctx.headers, json={})
        assert first_approve.status_code == 200, first_approve.text
        first_body = first_approve.json()
        assert first_body["status"] == "APPROVED"
        assert first_body["audit"]["chain_valid"] is True
        assert sum(1 for e in first_body["audit_history"] if e["stage"] == "human_approval_recorded") == 1
        second_approve = client.post(f"{base}/{stale_id}/approve", headers=ctx.headers, json={})
        assert second_approve.status_code == 409
        assert second_approve.json()["code"] == "WORKFLOW_NOT_APPROVABLE"
        final_detail = client.get(f"{base}/{stale_id}").json()
        assert final_detail["status"] == "APPROVED"
        assert sum(1 for e in final_detail["audit_history"] if e["stage"] == "human_approval_recorded") == 1
        assert len(final_detail["audit_history"]) == len(first_body["audit_history"])
        with app.state.database() as db:
            assert len(
                db.scalars(
                    select(EngineeringWorkflowAuditEventRecord).where(
                        EngineeringWorkflowAuditEventRecord.workflow_id == stale_id,
                        EngineeringWorkflowAuditEventRecord.stage == "human_approval_recorded",
                    )
                ).all()
            ) == 1
            assert len(
                db.scalars(
                    select(AuditEvent).where(
                        AuditEvent.workspace_id == ctx.ws_id,
                        AuditEvent.action == "workflow.approve",
                        AuditEvent.target == stale_id,
                        AuditEvent.decision == "allowed",
                    )
                ).all()
            ) == 1

        # Injecting a generic orchestrator failure still persists FAILED with a safe structured error.
        def _boom(**_kwargs):
            raise RuntimeError("injected orchestrator failure")

        app.state.workflow_orchestrator = _boom
        injected = client.post(
            base,
            headers={**ctx.headers, "Idempotency-Key": "injected-orch-failure"},
            json=_start_payload(objective="Injected orchestrator error"),
        )
        assert injected.status_code == 409, injected.text
        injected_body = injected.json()
        assert injected_body["code"] == "WORKFLOW_ORCHESTRATION_FAILED"
        assert injected_body["failure_stage"] == "orchestration"
        injected_view = client.get(f"{base}/{injected_body['workflow_id']}").json()
        assert injected_view["status"] == "FAILED"
        assert injected_view["failure"]["code"] == "WORKFLOW_ORCHESTRATION_FAILED"
        assert injected_view["audit"]["chain_valid"] is True
        assert injected_view["audit_history"][-1]["stage"] == "workflow_state_persisted"
        app.state.workflow_orchestrator = None
        assert set(harness.branches) == {"main"}
        assert harness.pulls == {}


def test_p7_1_source_model_identity_and_evidence_mode_fail_closed(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    other_repo, other_head = _make_git_repo(tmp_path, name="repo_other")
    (other_repo / "extra.txt").write_text("different commit\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(other_repo), "add", "extra.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(other_repo), "commit", "-m", "extra"], check=True, capture_output=True)
    other_head = subprocess.run(
        ["git", "-C", str(other_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    assert other_head != head
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    app = _make_app(tmp_path, monkeypatch, harness=harness, proposer=None, source_root=None)
    with TestClient(app) as client:
        ctx = _bootstrap(client)
        _bind_repo(app, ctx=ctx, harness=harness, head=head)
        base = _wf_url(ctx)

        def _assert_fails(code: str, status: int = 409):
            resp = client.post(base, headers=ctx.headers, json=_start_payload())
            assert resp.status_code == status, resp.text
            body = resp.json()
            assert body["code"] == code, body
            assert "workflow_id" not in body or code in {CAPABILITY_GAP_CI_JOB_LOGS, "WORKFLOW_ORCHESTRATION_FAILED"}
            listed = client.get(base)
            assert listed.status_code == 200
            assert listed.json()["workflows"] == []
            assert proposer.calls == []
            assert harness.requests == []
            return body

        # Source unavailable: no resolver configured / nonexistent directory / None.
        _assert_fails("SOURCE_UNAVAILABLE")
        app.state.workflow_source_resolver = lambda **kwargs: tmp_path / "does-not-exist"
        _assert_fails("SOURCE_UNAVAILABLE")
        app.state.workflow_source_resolver = lambda **kwargs: None
        _assert_fails("SOURCE_UNAVAILABLE")

        # Source available but model provider/configuration missing, unauthorized, or None.
        app.state.workflow_source_resolver = lambda **kwargs: repo
        _assert_fails("MODEL_PROVIDER_NOT_CONFIGURED")

        def _deny(**_kwargs):
            raise PermissionError("model provider denied")

        app.state.workflow_proposer_factory = _deny
        _assert_fails("MODEL_NOT_AUTHORIZED", status=403)
        app.state.workflow_proposer_factory = lambda **kwargs: None
        _assert_fails("MODEL_NOT_AUTHORIZED")
        app.state.workflow_proposer_factory = lambda **kwargs: proposer

        # Repository identity cross-checks fail closed before orchestration.
        def _mismatch(mutate):
            with app.state.database() as db:
                repo_row = db.get(Repository, "repo_p71")
                source_row = db.get(ProjectSourceRecord, "src_p71")
                original = {
                    "github_id": repo_row.github_id,
                    "installation_id": repo_row.installation_id,
                    "name": repo_row.name,
                    "commit": repo_row.commit,
                    "label": source_row.label,
                }
                mutate(repo_row)
                source_row.label = repo_row.name
                db.commit()
            try:
                _assert_fails("REPOSITORY_IDENTITY_MISMATCH")
            finally:
                with app.state.database() as db:
                    repo_row = db.get(Repository, "repo_p71")
                    source_row = db.get(ProjectSourceRecord, "src_p71")
                    for key, value in original.items():
                        if key == "label":
                            source_row.label = value
                        else:
                            setattr(repo_row, key, value)
                    db.commit()

        _mismatch(lambda row: setattr(row, "github_id", 9999))
        _mismatch(lambda row: setattr(row, "installation_id", 7777))
        _mismatch(lambda row: setattr(row, "name", "other/repo"))
        _mismatch(lambda row: setattr(row, "commit", "0" * 40))

        # Git checkout HEAD mismatch and remote mismatch fail closed.
        app.state.workflow_source_resolver = lambda **kwargs: other_repo
        _assert_fails("REPOSITORY_IDENTITY_MISMATCH")
        app.state.workflow_source_resolver = lambda **kwargs: repo
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/attacker/other.git"],
            check=True,
            capture_output=True,
        )
        try:
            _assert_fails("REPOSITORY_IDENTITY_MISMATCH")
        finally:
            subprocess.run(
                ["git", "-C", str(repo), "remote", "remove", "origin"],
                check=True,
                capture_output=True,
            )

        # Managed-only evidence mode fails closed with an explicit capability gap and no fallback.
        app.state.workflow_evidence_mode = "managed_only"
        gap_body = client.post(base, headers=ctx.headers, json=_start_payload())
        assert gap_body.status_code == 409, gap_body.text
        gap = gap_body.json()
        assert gap["code"] == CAPABILITY_GAP_CI_JOB_LOGS
        assert gap["fallback_allowed"] is False
        assert gap["bypass_allowed"] is False
        assert gap["capability_gap"]["code"] == CAPABILITY_GAP_CI_JOB_LOGS
        assert gap["capability_gap"]["fallback_allowed"] is False
        assert gap["capability_gap"]["bypass_allowed"] is False
        assert client.get(base).json()["workflows"] == []
        assert proposer.calls == []
        assert harness.requests == []
        app.state.workflow_evidence_mode = "bogus"
        invalid_mode = client.post(base, headers=ctx.headers, json=_start_payload())
        assert invalid_mode.status_code == 409
        assert invalid_mode.json()["code"] == "EVIDENCE_MODE_INVALID"
        app.state.workflow_evidence_mode = "m50"

        # Denial audits were recorded for resolvable workspace failures and chain remains valid.
        with app.state.database() as db:
            denied = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.workspace_id == ctx.ws_id,
                    AuditEvent.action == "workflow.start",
                    AuditEvent.decision == "denied",
                )
            ).all()
            assert len(denied) >= 5
        assert set(harness.branches) == {"main"}
        assert harness.pulls == {}


def test_p7_1_composio_bridge_capability_gap_and_fail_closed():
    # Existing allowlists and meta-tool exclusions are unchanged.
    assert set(ALLOWED_GITHUB_READ_TOOLS) == set(EXPECTED_TOOLS) == set(MANAGED_GITHUB_TOOL_SCHEMAS)
    assert set(EXCLUDED_META_TOOLS) == set(EXPECTED_EXCLUDED_META)
    assert len(ALLOWED_GITHUB_READ_TOOLS) == 6
    bridge = WorkflowManagedEvidenceBridge()
    report = bridge.capability_report()
    assert report["source"] == "composio_managed_github_read_only"
    assert report["evidence_retrieval_source"] == "m50_github_engine"
    assert report["managed_execution_used"] is False
    assert set(report["allowlist"]) == set(EXPECTED_TOOLS)
    assert set(report["schema_tools"]) == set(EXPECTED_TOOLS)
    assert set(report["excluded_meta_tools"]) == set(EXPECTED_EXCLUDED_META)
    assert report["policy_aligned"] is True
    assert {item["tool_slug"] for item in report["capabilities"]} == set(EXPECTED_TOOLS)
    assert all(item["available"] and item["managed_capability_available"] for item in report["capabilities"])
    assert all(
        item["fallback_allowed"] is False and item["bypass_allowed"] is False
        for item in report["capabilities"]
    )
    assert len(report["capability_gaps"]) == 1
    gap = report["capability_gaps"][0]
    assert gap["need"] == "ci_job_logs"
    assert gap["code"] == CAPABILITY_GAP_CI_JOB_LOGS
    assert gap["available"] is False
    assert gap["managed_capability_available"] is False
    assert gap["tool_slug"] is None
    assert gap["fallback_allowed"] is False
    assert gap["bypass_allowed"] is False
    assert "forbidden" in gap["message"].lower()

    # Only allowlisted tools pass; job-log tools, meta-tools, and unknown tools are denied.
    for slug in sorted(EXPECTED_TOOLS):
        assert bridge.authorize_tool(slug) == slug
    denied_slugs = [
        "GITHUB_LIST_WORKFLOW_RUN_LOGS",
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN_LOGS",
        "COMPOSIO_RAW_HTTP",
        "COMPOSIO_MULTI_EXECUTE_TOOL",
        "COMPOSIO_REMOTE_WORKBENCH",
        "GITHUB_CREATE_A_PULL_REQUEST",
        "UNKNOWN_TOOL",
        None,
    ]
    for slug in denied_slugs:
        with pytest.raises(WorkflowIntegrationError) as excinfo:
            bridge.authorize_tool(slug)
        assert excinfo.value.status_code == 403
        assert excinfo.value.code == "COMPOSIO_TOOL_DENIED"
        assert excinfo.value.details == {"fallback_allowed": False, "bypass_allowed": False}

    class RecordingAdapter:
        def __init__(self, error: Exception | None = None) -> None:
            self.calls: list[dict] = []
            self.error = error

        def execute_governed_tool(self, **kwargs):
            self.calls.append(kwargs)
            if self.error is not None:
                raise self.error
            return {"ok": True, "tool": kwargs["tool_slug"]}

    adapter = RecordingAdapter()
    result = bridge.execute_managed_read(
        adapter,
        workspace_id="ws1",
        user_id="u1",
        connected_account_id="acc1",
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "fixture", "repo": "repository"},
        authorized_repository_full_name="fixture/repository",
        expected_repository_id=31,
    )
    assert result["ok"] is True and result["tool"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    assert len(adapter.calls) == 1
    assert adapter.calls[0]["workspace_id"] == "ws1" and adapter.calls[0]["user_id"] == "u1"

    # Denied tool never reaches the adapter (no fallback/direct call).
    adapter.calls.clear()
    for slug in ("GITHUB_LIST_WORKFLOW_RUN_LOGS", "COMPOSIO_RAW_HTTP", *sorted(EXPECTED_EXCLUDED_META)):
        with pytest.raises(WorkflowIntegrationError) as excinfo:
            bridge.execute_managed_read(
                adapter,
                workspace_id="ws1",
                user_id="u1",
                connected_account_id="acc1",
                tool_slug=slug,
                arguments={},
                authorized_repository_full_name="fixture/repository",
                expected_repository_id=31,
            )
        assert excinfo.value.code == "COMPOSIO_TOOL_DENIED"
    assert adapter.calls == []

    # Grant revocation, emergency halt, and P6.7 epoch failure fail closed before adapter use.
    fail_closed_cases = [
        ({"repo_revoked": True}, 403, "REPOSITORY_REVOKED"),
        ({"kill_switch_state": "emergency_halt"}, 403, "WORKSPACE_EMERGENCY_HALT"),
        ({"authorization_epoch_valid": False}, 409, "AUTHORIZATION_STATE_EPOCH_MISMATCH"),
    ]
    for overrides, status, code in fail_closed_cases:
        with pytest.raises(WorkflowIntegrationError) as excinfo:
            bridge.execute_managed_read(
                adapter,
                workspace_id="ws1",
                user_id="u1",
                connected_account_id="acc1",
                tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
                arguments={"owner": "fixture", "repo": "repository"},
                authorized_repository_full_name="fixture/repository",
                expected_repository_id=31,
                **overrides,
            )
        assert excinfo.value.status_code == status
        assert excinfo.value.code == code
    assert adapter.calls == []

    denying_adapter = RecordingAdapter(error=ComposioDenied("managed vendor denied"))
    with pytest.raises(WorkflowIntegrationError) as excinfo:
        bridge.execute_managed_read(
            denying_adapter,
            workspace_id="ws1",
            user_id="u1",
            connected_account_id="acc1",
            tool_slug="GITHUB_GET_A_REPOSITORY",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert excinfo.value.status_code == 403
    assert excinfo.value.code == "COMPOSIO_TOOL_DENIED"
    assert len(denying_adapter.calls) == 1

    # Offline stateful Composio mock transport proves actual adapter execution and denial.
    transport, state = build_stateful_composio_harness()
    composio_adapter = ComposioSessionAdapter(transport=transport)
    session = composio_adapter.create_session(workspace_id="ws1", user_id="u1")
    assert session["composio_user_id"]
    link = composio_adapter.create_connect_link(
        workspace_id="ws1",
        user_id="u1",
        toolkit="github",
        callback_url="http://127.0.0.1:8100/cb",
    )
    acc_id = link["pending_account_id"]
    managed_result = bridge.execute_managed_read(
        composio_adapter,
        workspace_id="ws1",
        user_id="u1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "fixture", "repo": "repository"},
        authorized_repository_full_name="fixture/repository",
        expected_repository_id=31,
    )
    assert managed_result is not None
    # The governed adapter performs a metadata check (GITHUB_GET_A_REPOSITORY) before the requested read.
    assert [call["slug"] for call in state["tool_calls"]] == [
        "GITHUB_GET_A_REPOSITORY",
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]
    assert state["tool_calls"][-1] == {
        "slug": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        "arguments": {"owner": "fixture", "repo": "repository"},
    }
    before_calls = len(state["tool_calls"])
    with pytest.raises(WorkflowIntegrationError) as excinfo:
        bridge.execute_managed_read(
            composio_adapter,
            workspace_id="ws1",
            user_id="u1",
            connected_account_id=acc_id,
            tool_slug="GITHUB_LIST_WORKFLOW_RUN_LOGS",
            arguments={"owner": "fixture", "repo": "repository"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert excinfo.value.code == "COMPOSIO_TOOL_DENIED"
    with pytest.raises(WorkflowIntegrationError) as excinfo:
        bridge.execute_managed_read(
            composio_adapter,
            workspace_id="ws1",
            user_id="u1",
            connected_account_id=acc_id,
            tool_slug="COMPOSIO_RAW_HTTP",
            arguments={"url": "https://api.github.com"},
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
    assert excinfo.value.code == "COMPOSIO_TOOL_DENIED"
    assert len(state["tool_calls"]) == before_calls


def _login_headers(client: TestClient, email: str) -> dict[str, str]:
    login = client.post(
        "/auth/login",
        headers={"Origin": app_module.ORIGIN},
        json={"email": email, "password": "Password123!"},
    )
    assert login.status_code == 200, login.text
    csrf = login.cookies.get("mercurivops_csrf", "")
    return {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}


def test_p7_1_negative_authorization_and_tenant_isolation(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    app = _make_app(tmp_path, monkeypatch, harness=harness, proposer=proposer, source_root=repo)
    with TestClient(app) as owner_client:
        ctx = _bootstrap(owner_client)
        _bind_repo(app, ctx=ctx, harness=harness, head=head)
        base = _wf_url(ctx)
        started = owner_client.post(base, headers=ctx.headers, json=_start_payload())
        assert started.status_code == 201, started.text
        original = started.json()
        wf_id = original["workflow_id"]
        baseline_event_count = len(original["audit_history"])

        # Unauthenticated requests to every endpoint (unprefixed and /api/v1) are 401.
        with TestClient(app) as anon:
            origin_only = {"Origin": app_module.ORIGIN}
            assert anon.get(base).status_code == 401
            assert anon.get(f"/api/v1{base}").status_code == 401
            assert anon.post(base, headers=origin_only, json=_start_payload()).status_code == 401
            assert anon.get(f"{base}/{wf_id}").status_code == 401
            assert anon.post(f"{base}/{wf_id}/resume", headers=origin_only).status_code == 401
            assert anon.post(f"{base}/{wf_id}/approve", headers=origin_only, json={}).status_code == 401
            assert anon.post(f"{base}/{wf_id}/reject", headers=origin_only, json={}).status_code == 401

        # Cross-tenant user (owner of another workspace) is denied on every endpoint with no leak.
        with TestClient(app) as other_client:
            other = _bootstrap(
                other_client,
                email="other71@example.com",
                workspace_name="Other Workspace",
                project_name="Other Project",
            )
            other_base = _wf_url(other)
            assert other_client.get(other_base).status_code == 200
            assert other_client.get(base).status_code == 404
            assert other_client.post(base, headers=other.headers, json=_start_payload()).status_code == 404
            assert other_client.get(f"{base}/{wf_id}").status_code == 404
            assert other_client.post(f"{base}/{wf_id}/resume", headers=other.headers).status_code == 404
            assert other_client.post(f"{base}/{wf_id}/approve", headers=other.headers, json={}).status_code == 404
            assert other_client.post(f"{base}/{wf_id}/reject", headers=other.headers, json={}).status_code == 404
            # Cross-workspace project_id injection is also denied.
            assert other_client.get(f"/workspaces/{other.ws_id}/projects/{ctx.project_id}/workflows").status_code == 404
            assert other_client.get(f"/workspaces/{ctx.ws_id}/projects/{other.project_id}/workflows").status_code == 404
            # Owner of workspace A cannot read workspace B.
            assert owner_client.get(other_base).status_code == 404
            with app.state.database() as db:
                db.add(
                    Repository(
                        id="repo_other_ws",
                        workspace_id=other.ws_id,
                        connected_by=other.user_id,
                        github_id=8888,
                        installation_id=8888,
                        name="other/repo",
                        revoked=False,
                        commit=head,
                        head_epoch=0,
                        needs_index=False,
                        partial_index=False,
                    )
                )
                db.commit()

        # Member (non-owner) can list/get/start but cannot resume/approve/reject.
        _add_member(app, ctx=ctx, email="member71@example.com", role="member")
        with TestClient(app) as member_client:
            member_headers = _login_headers(member_client, "member71@example.com")
            assert member_client.get(base).status_code == 200
            member_detail = member_client.get(f"{base}/{wf_id}")
            assert member_detail.status_code == 200
            for action in ("resume", "approve", "reject"):
                kwargs = {} if action == "resume" else {"json": {}}
                denied = member_client.post(f"{base}/{wf_id}/{action}", headers=member_headers, **kwargs)
                assert denied.status_code == 404, (action, denied.text)
            # Member cannot spoof actor/role fields either.
            spoof_member = member_client.post(
                f"{base}/{wf_id}/approve",
                headers=member_headers,
                json={"actor_id": "owner", "actor_role": "owner"},
            )
            assert spoof_member.status_code == 422
            # Member start passes authz and fails closed only at the explicit capability gap.
            app.state.workflow_evidence_mode = "managed_only"
            try:
                member_start = member_client.post(base, headers=member_headers, json=_start_payload())
                assert member_start.status_code == 409, member_start.text
                assert member_start.json()["code"] == CAPABILITY_GAP_CI_JOB_LOGS
            finally:
                app.state.workflow_evidence_mode = "m50"
        unchanged = owner_client.get(f"{base}/{wf_id}").json()
        assert unchanged["status"] == "AWAITING_APPROVAL"
        assert unchanged["proposal_digest"] == original["proposal_digest"]
        assert unchanged["approval"] is None
        assert unchanged["audit_history"] == original["audit_history"]
        assert len(unchanged["audit_history"]) == baseline_event_count
        assert unchanged["audit"]["chain_valid"] is True
        assert unchanged["audit"]["workspace_chain_valid"] is True
        assert len(owner_client.get(base).json()["workflows"]) == 1

        # Client cannot spoof source_root/workspace/actor/role/executable fields.
        spoof = owner_client.post(
            base,
            headers=ctx.headers,
            json={
                **_start_payload(),
                "source_root": "C:\\tmp",
                "workspace_id": "other",
                "actor_id": "agent:planner",
                "actor_role": "owner",
                "validation_executable": "cmd",
            },
        )
        assert spoof.status_code == 422, spoof.text
        assert len(owner_client.get(base).json()["workflows"]) == 1
        assert len(proposer.calls) == 1

        # Cross-workspace repository_id -> 404; unbound workspace repository -> 409; no row.
        cross_repo = owner_client.post(
            base,
            headers=ctx.headers,
            json=_start_payload(repository_id="repo_other_ws"),
        )
        assert cross_repo.status_code == 404, cross_repo.text
        assert cross_repo.json()["code"] == "REPOSITORY_NOT_FOUND"
        with app.state.database() as db:
            db.add(
                Repository(
                    id="repo_unbound",
                    workspace_id=ctx.ws_id,
                    connected_by=ctx.user_id,
                    github_id=9002,
                    installation_id=9002,
                    name="sandbox/unbound",
                    revoked=False,
                    commit=head,
                    head_epoch=0,
                    needs_index=False,
                    partial_index=False,
                )
            )
            db.commit()
        unbound = owner_client.post(
            base,
            headers=ctx.headers,
            json=_start_payload(repository_id="repo_unbound"),
        )
        assert unbound.status_code == 409, unbound.text
        assert unbound.json()["code"] == "REPOSITORY_NOT_BOUND_TO_PROJECT"
        assert len(owner_client.get(base).json()["workflows"]) == 1
        assert len(proposer.calls) == 1

        # Ambiguous source binding fails closed; explicit validated repository selection resolves it.
        now = int(time.time())
        with app.state.database() as db:
            db.add(
                Repository(
                    id="repo_two",
                    workspace_id=ctx.ws_id,
                    connected_by=ctx.user_id,
                    github_id=9003,
                    installation_id=harness.installation_id,
                    name="sandbox/second",
                    revoked=False,
                    commit=head,
                    head_epoch=0,
                    needs_index=False,
                    partial_index=False,
                )
            )
            db.flush()
            db.add(
                ProjectSourceRecord(
                    id="src_two",
                    project_id=ctx.project_id,
                    workspace_id=ctx.ws_id,
                    source_type="git_repository",
                    label="sandbox/second",
                    provider="github",
                    commit_sha=head,
                    snapshot_json="[]",
                    maturity="T3",
                    stale=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.flush()
            project = db.get(Project, ctx.project_id)
            project.active_source_id = None
            project.updated_at = now
            db.commit()
        ambiguous = owner_client.post(base, headers=ctx.headers, json=_start_payload())
        assert ambiguous.status_code == 409, ambiguous.text
        assert ambiguous.json()["code"] == "REPOSITORY_AMBIGUOUS"
        assert len(proposer.calls) == 1
        assert len(owner_client.get(base).json()["workflows"]) == 1
        # With explicit repository_id=repo_p71 ambiguity is resolved, reaching source resolution.
        app.state.workflow_source_resolver = None
        try:
            explicit = owner_client.post(
                base,
                headers=ctx.headers,
                json=_start_payload(repository_id="repo_p71"),
            )
            assert explicit.status_code == 409, explicit.text
            assert explicit.json()["code"] == "SOURCE_UNAVAILABLE"
        finally:
            app.state.workflow_source_resolver = lambda **kwargs: repo
        with app.state.database() as db:
            db.delete(db.get(ProjectSourceRecord, "src_two"))
            db.delete(db.get(Repository, "repo_two"))
            db.delete(db.get(Repository, "repo_unbound"))
            project = db.get(Project, ctx.project_id)
            project.active_source_id = "src_p71"
            project.updated_at = int(time.time())
            db.commit()

        # Revoked repository fails closed before orchestration/approval with denial audit.
        with app.state.database() as db:
            db.get(Repository, "repo_p71").revoked = True
            db.commit()
        try:
            for url, kwargs in (
                (base, {"json": _start_payload()}),
                (f"{base}/{wf_id}/approve", {"json": {}}),
            ):
                denied = owner_client.post(url, headers=ctx.headers, **kwargs)
                assert denied.status_code == 403, denied.text
                assert denied.json()["code"] == "REPOSITORY_REVOKED"
        finally:
            with app.state.database() as db:
                db.get(Repository, "repo_p71").revoked = False
                db.commit()

        # Revoked harness grant fails closed.
        harness.revoked = True
        try:
            denied = owner_client.post(base, headers=ctx.headers, json=_start_payload())
            assert denied.status_code == 403
            assert denied.json()["code"] == "REPOSITORY_REVOKED"
            denied_approve = owner_client.post(f"{base}/{wf_id}/approve", headers=ctx.headers, json={})
            assert denied_approve.status_code == 403
            assert denied_approve.json()["code"] == "REPOSITORY_REVOKED"
        finally:
            harness.revoked = False

        # Workspace emergency halt blocks start, approval, and resume (with a resumable FAILED row).
        failed_id = "wfp_failed_halt"
        with app.state.database() as db:
            db.add(
                EngineeringWorkflowRunRecord(
                    id=failed_id,
                    workspace_id=ctx.ws_id,
                    project_id=ctx.project_id,
                    repository_record_id="repo_p71",
                    github_repository_id=harness.repository_id,
                    installation_id=harness.installation_id,
                    repository_full_name=harness.full_name,
                    created_by=ctx.user_id,
                    created_by_role="owner",
                    status="FAILED",
                    objective="Halted workflow",
                    request_json=json.dumps(
                        {
                            "objective": "Halted workflow",
                            "run_id": 7001,
                            "base_branch": None,
                            "evidence_paths": ["calculator.py"],
                        }
                    ),
                    result_json=None,
                    failure_json=json.dumps({"stage": "prior", "code": "PRIOR", "reason": "prior"}),
                    proposal_id=None,
                    proposal_digest=None,
                    approval_digest=None,
                    approval_json=None,
                    idempotency_key=None,
                    request_hash="halt-hash",
                    attempt=1,
                    lease_token=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    created_at=now,
                    updated_at=now,
                    resumed_at=None,
                )
            )
            db.add(
                WorkspaceControl(
                    workspace_id=ctx.ws_id,
                    kill_switch_state="emergency_halt",
                    max_autonomy="L2",
                    updated_by=ctx.user_id,
                    updated_at=now,
                )
            )
            db.commit()
        try:
            for url, kwargs in (
                (base, {"json": _start_payload()}),
                (f"{base}/{wf_id}/approve", {"json": {}}),
                (f"{base}/{failed_id}/resume", {}),
            ):
                halted = owner_client.post(url, headers=ctx.headers, **kwargs)
                assert halted.status_code == 403, halted.text
                assert halted.json()["code"] == "WORKSPACE_EMERGENCY_HALT"
        finally:
            with app.state.database() as db:
                db.get(WorkspaceControl, ctx.ws_id).kill_switch_state = "normal"
                db.commit()
        assert owner_client.get(f"{base}/{wf_id}").json()["status"] == "AWAITING_APPROVAL"
        assert owner_client.get(f"{base}/{failed_id}").json()["status"] == "FAILED"

        # Revoked managed connection / grant fail closed (no provider call).
        resource_id = f"github-repository:managed:{harness.repository_id}"
        with app.state.database() as db:
            source = db.get(ProjectSourceRecord, "src_p71")
            source.source_type = "github_account_repository"
            source.connection_id = "conn_revoked"
            source.resource_id = resource_id
            db.add(
                SelfServiceConnectionRecord(
                    id="conn_revoked",
                    workspace_id=ctx.ws_id,
                    project_id=None,
                    owner_id=ctx.user_id,
                    provider_id="github",
                    ownership_scope="PERSONAL",
                    route="DIRECT_PROVIDER",
                    credential_ref=None,
                    status="REVOKED",
                    revision=1,
                    connection_json="{}",
                    updated_at=now,
                )
            )
            db.flush()
            db.add(
                ResourceGrantRecord(
                    id="grant_revoked",
                    connection_id="conn_revoked",
                    workspace_id=ctx.ws_id,
                    project_id=None,
                    actor_id=ctx.user_id,
                    resource_id=resource_id,
                    status="ACTIVE",
                    grant_json="{}",
                    updated_at=now,
                )
            )
            db.commit()
        try:
            revoked_conn = owner_client.post(base, headers=ctx.headers, json=_start_payload())
            assert revoked_conn.status_code == 403, revoked_conn.text
            assert revoked_conn.json()["code"] == "MANAGED_CONNECTION_REVOKED"
            with app.state.database() as db:
                db.get(SelfServiceConnectionRecord, "conn_revoked").status = "CONNECTED"
                db.get(ResourceGrantRecord, "grant_revoked").status = "REVOKED"
                db.commit()
            revoked_grant = owner_client.post(base, headers=ctx.headers, json=_start_payload())
            assert revoked_grant.status_code == 403, revoked_grant.text
            assert revoked_grant.json()["code"] == "MANAGED_GRANT_REVOKED"
        finally:
            with app.state.database() as db:
                grant = db.get(ResourceGrantRecord, "grant_revoked")
                connection = db.get(SelfServiceConnectionRecord, "conn_revoked")
                if grant is not None:
                    db.delete(grant)
                if connection is not None:
                    db.delete(connection)
                source = db.get(ProjectSourceRecord, "src_p71")
                source.source_type = "git_repository"
                source.connection_id = None
                source.resource_id = None
                db.commit()

        # Model/agent cannot approve: route spoof rejected and service maps PermissionError to 403.
        import foundation.v3.workflow_integration as workflow_integration

        direct_deps = WorkflowDependencies(github_engine_for=lambda *args, **kwargs: None)
        with app.state.database() as db:
            for actor_id, actor_role in (("agent:planner", "owner"), ("model", "owner"), ("human_member", "member")):
                with pytest.raises(WorkflowIntegrationError) as excinfo:
                    approve_workflow(
                        db,
                        app.state,
                        direct_deps,
                        workspace_id=ctx.ws_id,
                        project_id=ctx.project_id,
                        workflow_id=wf_id,
                        actor_id=actor_id,
                        actor_role=actor_role,
                    )
                assert excinfo.value.status_code == 403
                assert excinfo.value.code == "APPROVAL_DENIED"
        still_pending = owner_client.get(f"{base}/{wf_id}").json()
        assert still_pending["status"] == "AWAITING_APPROVAL"
        assert still_pending["approval"] is None
        assert still_pending["audit"]["chain_valid"] is True
        assert still_pending["audit"]["workspace_chain_valid"] is True
        assert len(still_pending["audit_history"]) == baseline_event_count

        with app.state.database() as db:
            denied_actions = [
                (row.action, row.decision)
                for row in db.scalars(
                    select(AuditEvent).where(AuditEvent.workspace_id == ctx.ws_id)
                ).all()
            ]
            assert ("workflow.start", "denied") in denied_actions
            assert ("workflow.approve", "denied") in denied_actions

        # Owner approval still succeeds after all denied attempts; no writes.
        approved = owner_client.post(f"{base}/{wf_id}/approve", headers=ctx.headers, json={})
        assert approved.status_code == 200, approved.text
        approved_view = approved.json()
        assert approved_view["status"] == "APPROVED"
        assert approved_view["audit"]["chain_valid"] is True
        assert approved_view["audit"]["workspace_chain_valid"] is True
        assert approved_view["write_execution"]["enabled"] is False
        assert set(harness.branches) == {"main"}
        assert harness.pulls == {}
        assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS


def test_p7_1_atomic_rollback_tamper_and_persistence_failures(tmp_path, monkeypatch):
    import foundation.v3.workflow_integration as workflow_integration

    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    app = _make_app(tmp_path, monkeypatch, harness=harness, proposer=proposer, source_root=repo)

    def _recorder_raising_on(target_action: str):
        def recorder(db, workspace_id, actor_id, action, target, decision, detail, **kwargs):
            if action == target_action:
                raise RuntimeError(f"injected audit failure for {target_action}")
            return workflow_integration._fallback_audit(
                db, workspace_id, actor_id, action, target, decision, detail, **kwargs
            )

        return recorder

    with TestClient(app) as client:
        ctx = _bootstrap(client)
        _bind_repo(app, ctx=ctx, harness=harness, head=head)
        base = _wf_url(ctx)
        started = client.post(base, headers=ctx.headers, json=_start_payload())
        assert started.status_code == 201, started.text
        first = started.json()
        wf_id = first["workflow_id"]

        # Audit persistence failure during approval rolls back state + workflow event atomically.
        app.state.workflow_audit_recorder = _recorder_raising_on("workflow.approve")
        failed_approve = client.post(
            f"{base}/{wf_id}/approve", headers=ctx.headers, json={"reason": "attempt"}
        )
        assert failed_approve.status_code == 503, failed_approve.text
        assert failed_approve.json()["code"] == "APPROVAL_PERSISTENCE_FAILED"
        assert failed_approve.json()["workflow_id"] == wf_id
        app.state.workflow_audit_recorder = None
        rolled_back = client.get(f"{base}/{wf_id}").json()
        assert rolled_back["status"] == "AWAITING_APPROVAL"
        assert rolled_back["approval"] is None
        assert rolled_back["approval_digest"] is None
        assert rolled_back["audit_history"] == first["audit_history"]
        assert all(e["stage"] != "human_approval_recorded" for e in rolled_back["audit_history"])
        assert rolled_back["audit"]["chain_valid"] is True
        assert rolled_back["audit"]["workspace_chain_valid"] is True

        # Approval scope mismatch is rejected without state change.
        wrong_scope = client.post(
            f"{base}/{wf_id}/approve",
            headers=ctx.headers,
            json={"approved_operations": [DEFAULT_APPROVAL_OPERATIONS[0]]},
        )
        assert wrong_scope.status_code == 409, wrong_scope.text
        assert wrong_scope.json()["code"] == "APPROVAL_SCOPE_MISMATCH"
        assert client.get(f"{base}/{wf_id}").json()["status"] == "AWAITING_APPROVAL"

        # Audit/DB failure at start (before row commit) returns 503 with no row/orchestration.
        calls_before = len(proposer.calls)
        ops_before = list(harness.requests)
        app.state.workflow_audit_recorder = _recorder_raising_on("workflow.start")
        failed_start = client.post(
            base, headers={**ctx.headers, "Idempotency-Key": "start-audit-fail"}, json=_start_payload()
        )
        assert failed_start.status_code == 503, failed_start.text
        assert failed_start.json()["code"] == "WORKFLOW_PERSISTENCE_UNAVAILABLE"
        app.state.workflow_audit_recorder = None
        assert len(proposer.calls) == calls_before
        assert harness.requests == ops_before
        assert len(client.get(base).json()["workflows"]) == 1

        # Result/audit persistence failure after orchestration rolls back and leaves RUNNING resumable.
        app.state.workflow_audit_recorder = _recorder_raising_on("workflow.awaiting_approval")
        failed_result = client.post(
            base, headers={**ctx.headers, "Idempotency-Key": "result-audit-fail"}, json=_start_payload()
        )
        assert failed_result.status_code == 503, failed_result.text
        failed_result_body = failed_result.json()
        assert failed_result_body["code"] == "WORKFLOW_PERSISTENCE_FAILED"
        rolled_wf_id = failed_result_body["workflow_id"]
        assert rolled_wf_id.startswith("wfp_")
        app.state.workflow_audit_recorder = None
        rolled_running = client.get(f"{base}/{rolled_wf_id}").json()
        assert rolled_running["status"] == "RUNNING"
        assert rolled_running["result"] is None
        assert rolled_running["proposed_changes"] is None
        assert rolled_running["proposal_digest"] is None
        assert rolled_running["approval"] is None
        assert rolled_running["audit"]["chain_valid"] is True
        assert rolled_running["audit"]["workspace_chain_valid"] is True
        assert client.post(f"{base}/{rolled_wf_id}/approve", headers=ctx.headers, json={}).status_code == 409

        # Expire the lease and resume the safely inspectable RUNNING row.
        with app.state.database() as db:
            db.execute(
                update(EngineeringWorkflowRunRecord)
                .where(EngineeringWorkflowRunRecord.id == rolled_wf_id)
                .values(lease_expires_at=int(time.time()) - 10)
            )
            db.commit()
        resumed = client.post(f"{base}/{rolled_wf_id}/resume", headers=ctx.headers)
        assert resumed.status_code == 200, resumed.text
        resumed_view = resumed.json()
        assert resumed_view["status"] == "AWAITING_APPROVAL"
        assert resumed_view["attempt"] == 2
        assert resumed_view["audit"]["chain_valid"] is True
        assert resumed_view["audit"]["workspace_chain_valid"] is True
        assert resumed_view["write_execution"]["enabled"] is False

        # Tampered persisted proposal fails closed and cannot be approved.
        with app.state.database() as db:
            row = db.get(EngineeringWorkflowRunRecord, rolled_wf_id)
            original_result_json = row.result_json
            tampered_result = json.loads(row.result_json)
            tampered_result["github_proposal"]["files"][0]["content"] += "\n# tampered\n"
            row.result_json = json.dumps(tampered_result)
            db.commit()
        try:
            tampered_file = client.post(f"{base}/{rolled_wf_id}/approve", headers=ctx.headers, json={})
            assert tampered_file.status_code == 409, tampered_file.text
            assert tampered_file.json()["code"] == "PROPOSAL_INTEGRITY_FAILED"
            assert client.get(f"{base}/{rolled_wf_id}").json()["status"] == "AWAITING_APPROVAL"
        finally:
            with app.state.database() as db:
                row = db.get(EngineeringWorkflowRunRecord, rolled_wf_id)
                row.result_json = original_result_json
                db.commit()

        with app.state.database() as db:
            row = db.get(EngineeringWorkflowRunRecord, rolled_wf_id)
            original_proposal_digest = row.proposal_digest
            row.proposal_digest = "0" * 64
            db.commit()
        try:
            tampered_digest = client.post(f"{base}/{rolled_wf_id}/approve", headers=ctx.headers, json={})
            assert tampered_digest.status_code == 409, tampered_digest.text
            assert tampered_digest.json()["code"] == "PROPOSAL_DIGEST_MISMATCH"
            assert client.get(f"{base}/{rolled_wf_id}").json()["status"] == "AWAITING_APPROVAL"
        finally:
            with app.state.database() as db:
                row = db.get(EngineeringWorkflowRunRecord, rolled_wf_id)
                row.proposal_digest = original_proposal_digest
                db.commit()

        # Tampered workflow audit chain is exposed and blocks approval/resume; never auto-repaired.
        with app.state.database() as db:
            events = list(
                db.scalars(
                    select(EngineeringWorkflowAuditEventRecord)
                    .where(EngineeringWorkflowAuditEventRecord.workflow_id == rolled_wf_id)
                    .order_by(EngineeringWorkflowAuditEventRecord.sequence.asc())
                ).all()
            )
            last_event = events[-1]
            original_digest = last_event.event_digest
            last_event_id = last_event.id
            last_event.event_digest = "f" * 64
            db.commit()
            event_count = len(events)
        try:
            chain_view = client.get(f"{base}/{rolled_wf_id}").json()
            assert chain_view["audit"]["chain_valid"] is False
            assert chain_view["status"] == "AWAITING_APPROVAL"
            blocked_chain = client.post(f"{base}/{rolled_wf_id}/approve", headers=ctx.headers, json={})
            assert blocked_chain.status_code == 409, blocked_chain.text
            assert blocked_chain.json()["code"] == "AUDIT_CHAIN_INVALID"
            after_denial = client.get(f"{base}/{rolled_wf_id}").json()
            assert after_denial["audit"]["chain_valid"] is False
            assert after_denial["status"] == "AWAITING_APPROVAL"
            assert len(after_denial["audit_history"]) == event_count
            assert after_denial["audit"]["workspace_chain_valid"] is True
            # Resume also fails closed on a tampered chain when the state is otherwise resumable.
            with app.state.database() as db:
                db.get(EngineeringWorkflowRunRecord, rolled_wf_id).status = "FAILED"
                db.commit()
            blocked_resume = client.post(f"{base}/{rolled_wf_id}/resume", headers=ctx.headers)
            assert blocked_resume.status_code == 409, blocked_resume.text
            assert blocked_resume.json()["code"] == "AUDIT_CHAIN_INVALID"
            assert client.get(f"{base}/{rolled_wf_id}").json()["status"] == "FAILED"
            assert len(client.get(f"{base}/{rolled_wf_id}").json()["audit_history"]) == event_count
            with app.state.database() as db:
                db.get(EngineeringWorkflowRunRecord, rolled_wf_id).status = "AWAITING_APPROVAL"
                db.commit()
        finally:
            with app.state.database() as db:
                last_event = db.get(EngineeringWorkflowAuditEventRecord, last_event_id)
                last_event.event_digest = original_digest
                db.commit()

        # Once restored, owner approval still succeeds (no execution).
        final_approve = client.post(f"{base}/{rolled_wf_id}/approve", headers=ctx.headers, json={})
        assert final_approve.status_code == 200, final_approve.text
        final_view = final_approve.json()
        assert final_view["status"] == "APPROVED"
        assert final_view["audit"]["chain_valid"] is True
        assert final_view["audit"]["workspace_chain_valid"] is True
        assert set(harness.branches) == {"main"}
        assert set(harness.commits) == {head}
        assert harness.pulls == {}
        assert {entry["op"] for entry in harness.requests} <= READ_ONLY_PROVIDER_OPERATIONS
