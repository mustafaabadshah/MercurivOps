"""WP-9 P0/P1 regression tests: canonical GitHub mutation gateway, trusted principal, and approval ordering."""
from __future__ import annotations

import concurrent.futures
import json
import time
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation import app as application
from foundation import github as legacy_github
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.authorization import Principal
from foundation.store import (
    Member,
    Organization,
    OrganizationMember,
    Repository,
    Session,
    User,
    Workspace,
)
from foundation.trusted_principal import (
    NON_HUMAN_PRINCIPAL_KINDS,
    PrincipalTrustError,
    VerifiedHumanPrincipal,
    classify_principal_kind,
    controlled_verified_human_principal,
    verify_human_principal,
)
from foundation.v3.engineering_workflow import (
    execute_approved_github_change,
)
from foundation.v3.github_engineering import (
    GitHubChangeProposal,
    GitHubExecutionEngine,
    StatefulGitHubHarness,
    issue_github_approval,
    prepare_github_change_proposal,
)
from foundation.v3.github_mutation_gateway import (
    issue_github_mutation_authorization,
    reset_github_mutation_gateway_state_for_tests,
    revoke_github_approval,
)
from foundation.v3.workflow_integration import (
    WorkflowDependencies,
    WorkflowIntegrationError,
    approve_workflow,
    reject_workflow,
)

OP_CREATE_BRANCH = "github.branch.create"
OP_CREATE_COMMIT = "github.commit.create"
OP_CREATE_PULL = "github.pull.create"
OP_WORKFLOW_DISPATCH = "github.actions.workflow.dispatch"


@pytest.fixture(autouse=True)
def _reset_gateway_state():
    reset_github_mutation_gateway_state_for_tests()
    yield
    reset_github_mutation_gateway_state_for_tests()


def _make_proposal(harness: StatefulGitHubHarness, *, workspace_id: str = "ws-wp9", project_id: str = "proj-wp9") -> GitHubChangeProposal:
    return prepare_github_change_proposal(
        workspace_id=workspace_id,
        project_id=project_id,
        repository_id=harness.repository_id,
        repository_name=harness.full_name,
        installation_id=harness.installation_id,
        base_branch="main",
        base_commit=harness.branches["main"],
        target_branch="fix/wp9-gateway",
        proposed_files={"README.md": "updated\n"},
        provider=harness,
    )


def _setup_app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    app = application.create_app(f"sqlite:///{(tmp_path / 'wp9_gateway.sqlite3').as_posix()}")
    return app


# ---------------------------------------------------------------------------
# 1. Trusted principal model & classification
# ---------------------------------------------------------------------------


def test_verified_human_principal_cannot_be_constructed_directly():
    with pytest.raises(PrincipalTrustError, match="server verification is required"):
        VerifiedHumanPrincipal()


def test_classify_principal_kind_distinguishes_all_categories():
    for kind in ("human", "service", "agent", "model", "tool", "worker", "scheduled_job", "device"):
        p = Principal(
            user_id="u-1" if kind == "human" else "",
            principal_id=f"{kind}-1",
            kind=kind,
            authentication_method="local" if kind == "human" else "api_token",
        )
        assert classify_principal_kind(p) == kind

    # Raw strings / dicts / duck-typed objects claiming human are untrusted.
    assert classify_principal_kind("human") == "untrusted"
    assert classify_principal_kind("user-1") == "unknown"
    assert classify_principal_kind({"kind": "human"}) == "untrusted"
    assert classify_principal_kind(SimpleNamespace(kind="human")) == "untrusted"
    assert classify_principal_kind(Principal(user_id="", principal_id="x", kind="unknown")) == "unknown"
    assert classify_principal_kind(None) == "untrusted"


def test_verify_human_principal_rejects_non_human_suspended_and_read_actions(tmp_path, monkeypatch):
    app = _setup_app(tmp_path, monkeypatch)
    with app.state.database.begin() as db:
        db.add(User(id="u-owner", identity="email:owner@wp9.test", label="Owner", password="x", status="ACTIVE"))
        db.add(Organization(id="org-wp9", name="WP9 Org"))
        db.flush()
        db.add(Workspace(id="ws-wp9", organization_id="org-wp9", name="WP9 WS"))
        db.flush()
        db.add(Member(workspace_id="ws-wp9", user_id="u-owner", role="owner"))
        db.add(OrganizationMember(organization_id="org-wp9", user_id="u-owner", role="owner"))
        db.add(Session(id="cred-1", user_id="u-owner", expires=int(time.time()) + 3600))

    with app.state.database() as db:
        for non_human_kind in sorted(NON_HUMAN_PRINCIPAL_KINDS):
            p = Principal(
                user_id="u-owner",
                principal_id=f"{non_human_kind}:1",
                kind=non_human_kind,
                authentication_method="local",
                credential_id="cred-1",
                scoped_workspace_id="ws-wp9",
            )
            with pytest.raises(PrincipalTrustError):
                verify_human_principal(db, p, workspace_id="ws-wp9", action="approval.approve")

        human = Principal(
            user_id="u-owner",
            principal_id="u-owner",
            kind="human",
            authentication_method="local",
            credential_id="cred-1",
            scoped_workspace_id="ws-wp9",
        )
        with pytest.raises(PrincipalTrustError):
            verify_human_principal(db, human, workspace_id="ws-wp9", action="approval.read")

        verified = verify_human_principal(db, human, workspace_id="ws-wp9", action="approval.approve")
        assert verified.kind == "human"
        assert verified.user_id == "u-owner"
        assert verified.role == "owner"


# ---------------------------------------------------------------------------
# 2. Canonical GitHub mutation gateway & engine enforcement
# ---------------------------------------------------------------------------


def test_engine_mutations_require_single_use_gateway_lease_and_block_denials():
    harness = StatefulGitHubHarness()
    engine = GitHubExecutionEngine(harness)
    proposal = _make_proposal(harness)
    owner = controlled_verified_human_principal(
        user_id="owner-1", workspace_id="ws-wp9", project_id="proj-wp9", role="owner"
    )
    envelope = issue_github_approval(
        proposal,
        approved_operations=[OP_CREATE_BRANCH, OP_CREATE_COMMIT, OP_CREATE_PULL],
        verified_principal=owner,
    )

    # Direct engine mutation without gateway lease fails closed with zero provider calls.
    calls_before = len(harness.requests)
    with pytest.raises(PermissionError, match="Canonical GitHub mutation gateway"):
        engine.create_branch(proposal=proposal, approval=envelope, operation_id="op-no-lease")
    with pytest.raises(PermissionError, match="Canonical GitHub mutation gateway"):
        engine.create_commit(proposal=proposal, approval=envelope, commit_message="WP-9 fix", operation_id="op-no-lease-2")
    with pytest.raises(PermissionError, match="Canonical GitHub mutation gateway"):
        engine.create_pull(proposal=proposal, approval=envelope, title="WP-9 PR", body="WP-9 body", operation_id="op-no-lease-3")
    wf_envelope = issue_github_approval(
        proposal,
        approved_operations=[OP_WORKFLOW_DISPATCH],
        verified_principal=owner,
    )
    with pytest.raises(PermissionError, match="Canonical GitHub mutation gateway"):
        engine.control_workflow(action="dispatch", proposal=proposal, approval=wf_envelope, workflow_id="ci.yml", ref="main", operation_id="op-no-lease-4")
    assert len(harness.requests) == calls_before
    assert harness.branches == {"main": harness.base_commit if hasattr(harness, "base_commit") else harness.branches["main"]}
    assert harness.pulls == {}

    # Single-use lease works once, then cannot be replayed.
    lease = issue_github_mutation_authorization(
        engine,
        principal=owner,
        proposal=proposal,
        approval=envelope,
        operation_type=OP_CREATE_BRANCH,
    )
    receipt = engine.create_branch(
        proposal=proposal, approval=envelope, operation_id="op-branch-1", mutation_authorization=lease
    )
    assert receipt.state == "SUCCEEDED"
    assert receipt.verified is True
    assert "fix/wp9-gateway" in harness.branches

    calls_after_branch = len(harness.requests)
    with pytest.raises(PermissionError, match="already consumed"):
        engine.create_branch(
            proposal=proposal, approval=envelope, operation_id="op-branch-replay", mutation_authorization=lease
        )
    assert len(harness.requests) == calls_after_branch


def test_gateway_denies_forged_mismatched_expired_revoked_cross_scope_and_kill_switch():
    harness = StatefulGitHubHarness()
    engine = GitHubExecutionEngine(harness)
    proposal = _make_proposal(harness)
    requests_after_prep = len(harness.requests)
    owner = controlled_verified_human_principal(
        user_id="owner-1", workspace_id="ws-wp9", project_id="proj-wp9", role="owner"
    )
    envelope = issue_github_approval(
        proposal,
        approved_operations=[OP_CREATE_BRANCH, OP_CREATE_COMMIT, OP_CREATE_PULL],
        verified_principal=owner,
    )

    # Forged actor_role="owner" without VerifiedHumanPrincipal
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine,
            principal=SimpleNamespace(kind="human", user_id="owner-1", role="owner", workspace_id="ws-wp9"),  # type: ignore[arg-type]
            proposal=proposal,
            approval=envelope,
            operation_type=OP_CREATE_BRANCH,
        )

    # Non-human Principal
    non_human = Principal(user_id="owner-1", principal_id="agent-1", kind="agent")
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=non_human, proposal=proposal, approval=envelope, operation_type=OP_CREATE_BRANCH  # type: ignore[arg-type]
        )

    # Actor mismatch
    other_owner = controlled_verified_human_principal(
        user_id="owner-2", workspace_id="ws-wp9", project_id="proj-wp9", role="owner"
    )
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=other_owner, proposal=proposal, approval=envelope, operation_type=OP_CREATE_BRANCH
        )

    # Cross-workspace principal
    other_ws_owner = controlled_verified_human_principal(
        user_id="owner-1", workspace_id="ws-other", project_id="proj-wp9", role="owner"
    )
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=other_ws_owner, proposal=proposal, approval=envelope, operation_type=OP_CREATE_BRANCH
        )

    # Wrong operation not in approved_operations
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=owner, proposal=proposal, approval=envelope, operation_type=OP_WORKFLOW_DISPATCH
        )

    # Kill-switch denial
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine,
            principal=owner,
            proposal=proposal,
            approval=envelope,
            operation_type=OP_CREATE_BRANCH,
            kill_switch_state="emergency_halt",
        )

    # Expired approval
    expired_env = envelope.model_copy(update={"expires_at": int(time.time()) - 10})
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=owner, proposal=proposal, approval=expired_env, operation_type=OP_CREATE_BRANCH
        )

    # Revoked approval
    revoke_github_approval(envelope.approval_id)
    with pytest.raises(PermissionError):
        issue_github_mutation_authorization(
            engine, principal=owner, proposal=proposal, approval=envelope, operation_type=OP_CREATE_BRANCH
        )
    assert len(harness.requests) == requests_after_prep


def test_concurrent_execution_same_approval_allows_at_most_one_execution():
    harness = StatefulGitHubHarness()
    engine = GitHubExecutionEngine(harness)
    proposal = _make_proposal(harness)
    owner = controlled_verified_human_principal(
        user_id="owner-1", workspace_id="ws-wp9", project_id="proj-wp9", role="owner"
    )
    envelope = issue_github_approval(
        proposal,
        approved_operations=[OP_CREATE_BRANCH, OP_CREATE_COMMIT, OP_CREATE_PULL],
        verified_principal=owner,
    )

    def _run(_idx: int):
        try:
            return execute_approved_github_change(
                engine=engine,
                proposal=proposal,
                approval=envelope,
                verified_principal=owner,
            )
        except Exception as exc:
            return exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_run, range(6)))

    successes = [o for o in outcomes if not isinstance(o, Exception)]
    assert len(successes) >= 1, outcomes
    assert len(harness.pulls) == 1
    assert len(harness.commits) == 2


# ---------------------------------------------------------------------------
# 3. Legacy GitHub route, agent runtime tool, and HTTP routes
# ---------------------------------------------------------------------------


def test_legacy_create_branch_and_pr_fails_closed_without_gateway_grant():
    with pytest.raises(PermissionError, match="Canonical GitHub mutation gateway authorization"):
        legacy_github.create_branch_and_pr(
            "ghp_fake",
            "acme/repo",
            "main",
            "fix/bypass",
            [{"path": "a.py", "content": "x"}],
            "title",
            "body",
        )


def test_agent_runtime_github_write_tool_disabled_with_zero_engine_calls():
    called = []
    fake_engine = SimpleNamespace(
        create_branch=lambda *a, **kw: called.append(("branch", a, kw)),
        create_commit=lambda *a, **kw: called.append(("commit", a, kw)),
        create_pull=lambda *a, **kw: called.append(("pull", a, kw)),
    )
    ctx = ToolRuntimeContext(
        workspace_id="ws-wp9",
        actor_id="owner-1",
        actor_role="owner",
        github_engine=fake_engine,
    )
    tools = build_governed_tools(ctx)
    out = json.loads(
        tools["execute_approved_github_pr"].invoke(
            {
                "branch": "fix/bypass",
                "title": "Bypass",
                "body": "Body",
                "file_path": "a.py",
                "content": "x",
                "approval_digest": "d" * 64,
                "operation_id": "op-bypass-1",
            }
        )
    )
    assert out["status"] == "unavailable"
    assert out["code"] == "CANONICAL_GITHUB_GATEWAY_REQUIRED"
    assert out["mutation_performed"] is False
    assert called == []


def test_http_github_routes_reject_member_and_forged_principal_with_zero_engine_calls(tmp_path, monkeypatch):
    app = _setup_app(tmp_path, monkeypatch)
    harness = StatefulGitHubHarness()
    app.state.github_harness = harness
    origin_headers = {"Origin": application.ORIGIN}
    with (
        TestClient(app, headers=origin_headers) as owner_c,
        TestClient(app, headers=origin_headers) as member_c,
    ):
        assert owner_c.post("/api/v1/auth/register", json={"email": "o@wp9.test", "password": "Password123!"}).status_code == 201
        assert member_c.post("/api/v1/auth/register", json={"email": "m@wp9.test", "password": "Password123!"}).status_code == 201
        wid = owner_c.post("/api/v1/workspaces", json={"name": "WP9 HTTP"}).json()["id"]
        proj_id = owner_c.post(f"/api/v1/workspaces/{wid}/projects", json={"name": "Proj"}).json()["id"]
        with app.state.database.begin() as db:
            o_id = db.query(User).filter(User.identity == "email:o@wp9.test").one().id
            m_id = db.query(User).filter(User.identity == "email:m@wp9.test").one().id
            org_id = db.query(Workspace).filter(Workspace.id == wid).one().organization_id
            db.add(Member(workspace_id=wid, user_id=m_id, role="member"))
            db.add(OrganizationMember(organization_id=org_id, user_id=m_id, role="member"))
            db.add(
                Repository(
                    id="repo-http",
                    workspace_id=wid,
                    connected_by=o_id,
                    github_id=harness.repository_id,
                    installation_id=harness.installation_id,
                    name=harness.full_name,
                )
            )

        prep = owner_c.post(
            f"/api/v1/workspaces/{wid}/projects/{proj_id}/github/proposals",
            json={
                "repository_id": "repo-http",
                "target_branch": "fix/http-wp9",
                "proposed_files": {"README.md": "new\n"},
            },
        )
        assert prep.status_code == 200, prep.text
        prop_id = prep.json()["proposal_id"]
        requests_after_prep = len(harness.requests)

        # Member cannot approve or execute proposal or legacy publish-pr or workflow-action.
        assert member_c.post(
            f"/api/v1/workspaces/{wid}/projects/{proj_id}/github/proposals/{prop_id}/approve",
            json={"approved_operations": ["github.branch.create"]},
        ).status_code == 403
        assert member_c.post(
            f"/api/v1/workspaces/{wid}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            json={"approval_id": "fake"},
        ).status_code == 403
        assert member_c.post(
            f"/api/v1/workspaces/{wid}/projects/{proj_id}/github/runs/1/dispatch",
            json={"proposal_id": prop_id, "approval_id": "fake", "workflow_id": "ci.yml", "ref": "main"},
        ).status_code == 403
        assert member_c.post(
            f"/api/v1/workspaces/{wid}/plans/plan-missing/publish-pr",
            json={"digest": "d" * 64, "branch_name": "b", "title": "t"},
        ).status_code in (403, 404)

        # Legacy publish-pr rejects unapproved digest even for owner, with zero provider calls.
        legacy_denied = owner_c.post(
            f"/api/v1/workspaces/{wid}/plans/plan-missing/publish-pr",
            json={"digest": "d" * 64, "branch_name": "b", "title": "t"},
        )
        assert legacy_denied.status_code in (403, 404, 409)
        assert len(harness.requests) == requests_after_prep
        assert harness.pulls == {}


# ---------------------------------------------------------------------------
# 4. Approval authorization ordering (Section 5 P1)
# ---------------------------------------------------------------------------


def test_workflow_approve_and_reject_validate_principal_before_state_inspection(tmp_path, monkeypatch):
    app = _setup_app(tmp_path, monkeypatch)
    with app.state.database.begin() as db:
        db.add(User(id="u-owner", identity="email:owner@ord.test", label="Owner", password="x", status="ACTIVE"))
        db.add(User(id="u-member", identity="email:member@ord.test", label="Member", password="x", status="ACTIVE"))
        db.add(Organization(id="org-ord", name="Order Org"))
        db.flush()
        db.add(Workspace(id="ws-ord", organization_id="org-ord", name="Order WS"))
        db.flush()
        db.add(Member(workspace_id="ws-ord", user_id="u-owner", role="owner"))
        db.add(Member(workspace_id="ws-ord", user_id="u-member", role="member"))

    deps = WorkflowDependencies(github_engine_for=lambda *a, **kw: None)
    non_human = Principal(user_id="u-owner", principal_id="agent-1", kind="agent", authentication_method="local")
    member_p = Principal(
        user_id="u-member",
        principal_id="u-member",
        kind="human",
        authentication_method="local",
        credential_id="cred-m",
        scoped_workspace_id="ws-ord",
    )

    with app.state.database() as db:
        # Missing workflow ID would normally raise 404 WORKFLOW_NOT_FOUND if state were inspected first.
        # Unauthorized callers must receive 403 APPROVAL_DENIED without learning workflow existence/status.
        for fn in (approve_workflow, reject_workflow):
            with pytest.raises(WorkflowIntegrationError) as exc_agent:
                fn(
                    db,
                    app.state,
                    deps,
                    workspace_id="ws-ord",
                    project_id="proj-missing",
                    workflow_id="wf-nonexistent",
                    actor_id="agent:planner",
                    actor_role="owner",
                )
            assert exc_agent.value.status_code == 403
            assert exc_agent.value.code == "APPROVAL_DENIED"

            with pytest.raises(WorkflowIntegrationError) as exc_principal:
                fn(
                    db,
                    app.state,
                    deps,
                    workspace_id="ws-ord",
                    project_id="proj-missing",
                    workflow_id="wf-nonexistent",
                    actor_id="u-owner",
                    actor_role="owner",
                    principal=non_human,
                )
            assert exc_principal.value.status_code == 403
            assert exc_principal.value.code == "APPROVAL_DENIED"

            with pytest.raises(WorkflowIntegrationError) as exc_member:
                fn(
                    db,
                    app.state,
                    deps,
                    workspace_id="ws-ord",
                    project_id="proj-missing",
                    workflow_id="wf-nonexistent",
                    actor_id="u-member",
                    actor_role="member",
                    principal=member_p,
                )
            assert exc_member.value.status_code == 403
            assert exc_member.value.code == "APPROVAL_DENIED"
