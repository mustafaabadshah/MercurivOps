"""WP-1 / BLK-03 regression tests: legacy JSON agent routes stay inside canonical governance."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation import github, plans
from foundation.agent_runtime.tool_adapter import build_governed_tools
from foundation.store import (
    AgentRun,
    AuditEvent,
    Document,
    Member,
    OrganizationMember,
    Plan,
    Repository,
    User,
    Workspace,
    WorkspaceControl,
)
from foundation.v3.composio_adapter import build_stateful_composio_harness

API = "/api/v1"
ORIGIN = {"Origin": application.ORIGIN}
REPOS = [
    {"id": 12, "full_name": "team/example"},
    {"id": 22, "full_name": "team/other"},
]


def _github_login(client: TestClient, code: str) -> None:
    login = client.get("/auth/github")
    assert login.status_code in {302, 303, 307}, login.text
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    callback = client.get(f"/auth/github/callback?code={code}&state={state}")
    assert callback.status_code in {302, 303, 307}, callback.text


def _evidence_revision(app, repo_id: str) -> str | None:
    with app.state.database() as db:
        docs = list(db.scalars(select(Document).where(Document.repository_id == repo_id)))
    return application._documents_evidence_revision(docs)


def _create_plan(
    app,
    *,
    plan_id: str,
    workspace_id: str,
    user_id: str,
    repo_id: str,
    objective: str = "Review CI",
    project_id: str | None = None,
    evidence_revision: str | None = None,
    approved_by: str | None = None,
    approved_at: int | None = None,
    status: str = "approved",
) -> tuple[str, str]:
    with app.state.database() as db:
        repo = db.get(Repository, repo_id)
        assert repo is not None
        payload = plans.draft(
            plan_id,
            workspace_id,
            repo,
            objective,
            plan_type="ci_review",
            project_id=project_id,
            evidence_revision=evidence_revision,
            repository_github_id=repo.github_id,
        )
        digest = plans.fingerprint(payload)
    with app.state.database.begin() as db:
        db.add(
            Plan(
                id=plan_id,
                workspace_id=workspace_id,
                author_id=approved_by or user_id,
                repository_id=repo_id,
                revision=1,
                digest=digest,
                payload=payload,
                created_at=int(time.time()),
                status=status,
                approved_by=approved_by or user_id,
                approved_at=int(time.time()) if approved_at is None else approved_at,
                next_step=0,
            )
        )
    return digest, payload


def _install_fake_runtime(monkeypatch):
    calls: dict[str, dict] = {}

    def fake_run_turn(self, *, question, thread_id, ctx, provider, model, api_key=None, **kwargs):
        calls["run"] = {
            "question": question,
            "thread_id": thread_id,
            "ctx": ctx,
            "provider": provider,
            "model": model,
            "kwargs": kwargs,
        }
        return SimpleNamespace(
            thread_id=thread_id,
            runtime_engine="deepagents",
            run_id="run-wp1",
            cancelled=False,
            answer="ok",
            interrupted=False,
            interrupt_payload=None,
            tool_calls=[],
            delegations=[],
            drafted_plans=[],
            status_events=[],
        )

    def fake_resume_turn(self, *, thread_id, ctx, decision=None, provider=None, model=None,
                         api_key=None, **kwargs):
        calls["resume"] = {
            "thread_id": thread_id,
            "ctx": ctx,
            "decision": decision,
            "provider": provider,
            "model": model,
            "kwargs": kwargs,
        }
        return SimpleNamespace(
            thread_id=thread_id,
            runtime_engine="deepagents",
            run_id="run-wp1",
            cancelled=False,
            answer="ok",
            interrupted=False,
            tool_calls=[],
            status_events=[],
        )

    monkeypatch.setattr(application, "DEEPAGENTS_AVAILABLE", True)
    monkeypatch.setattr(application.MercurivOpsAgentRuntime, "run_turn", fake_run_turn)
    monkeypatch.setattr(application.MercurivOpsAgentRuntime, "resume_turn", fake_resume_turn)
    return calls


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "fixture-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "fixture-client-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "fixture-webhook-secret")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)

    tokens = {"alice-code": "fixture-token-alice", "bob-code": "fixture-token-bob"}
    users = {
        "fixture-token-alice": {"id": 1001, "login": "alice"},
        "fixture-token-bob": {"id": 2002, "login": "bob"},
    }
    monkeypatch.setattr(github, "oauth_exchange", lambda code: tokens[code])
    monkeypatch.setattr(github, "api", lambda path, token, payload=None: users[token])
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([]))
    monkeypatch.setattr(
        github,
        "paged",
        lambda path, token, key: iter(REPOS if key == "repositories" else []),
    )

    app = application.create_app(f"sqlite:///{(tmp_path / 'wp1.sqlite3').as_posix()}")
    alice = TestClient(app, headers=ORIGIN, follow_redirects=False)
    bob = TestClient(app, headers=ORIGIN, follow_redirects=False)
    alice.__enter__()
    bob.__enter__()
    try:
        _github_login(alice, "alice-code")
        wid = alice.post(API + "/workspaces", json={"name": "WP-1 Legacy Guardrail"}).json()["id"]
        assert alice.put(f"{API}/workspaces/{wid}/model", json={"provider": "local"}).status_code == 200
        _github_login(bob, "bob-code")
        with app.state.database() as db:
            alice_id = db.scalar(select(User.id).where(User.identity == "github:1001"))
            bob_id = db.scalar(select(User.id).where(User.identity == "github:2002"))
            ws = db.get(Workspace, wid)
            assert alice_id and bob_id and ws
        with app.state.database.begin() as db:
            db.add(Member(workspace_id=wid, user_id=bob_id, role="owner", status="ACTIVE"))
            db.add(OrganizationMember(organization_id=ws.organization_id, user_id=bob_id,
                                      role="owner", status="ACTIVE"))
            db.add(Repository(
                id="repo-a", workspace_id=wid, connected_by=alice_id, github_id=12,
                installation_id=3, name="team/example", revoked=False, commit="a" * 40,
                head_epoch=1, needs_index=False, partial_index=False,
            ))
            db.add(Repository(
                id="repo-b", workspace_id=wid, connected_by=alice_id, github_id=22,
                installation_id=3, name="team/other", revoked=False, commit="a" * 40,
                head_epoch=1, needs_index=False, partial_index=False,
            ))
            db.flush()
            db.add(Document(repository_id="repo-a", path="pyproject.toml", blob_sha="blob-a",
                            text="[project]\nname = 'example'\n"))
            db.add(Document(repository_id="repo-b", path="README.md", blob_sha="blob-b",
                            text="other repository\n"))
        rev_a = _evidence_revision(app, "repo-a")
        yield SimpleNamespace(
            app=app, alice=alice, bob=bob, wid=wid, alice_id=alice_id, bob_id=bob_id,
            base=f"{API}/workspaces/{wid}", rev_a=rev_a,
        )
    finally:
        bob.__exit__(None, None, None)
        alice.__exit__(None, None, None)


def _valid_plan(env, *, plan_id="plan-valid", repo_id="repo-a", **overrides):
    evidence = overrides.pop("evidence_revision", env.rev_a)
    return _create_plan(
        env.app,
        plan_id=plan_id,
        workspace_id=env.wid,
        user_id=env.alice_id,
        repo_id=repo_id,
        evidence_revision=evidence,
        **overrides,
    )


def test_legacy_run_and_resume_use_structured_governed_context(env, monkeypatch):
    calls = _install_fake_runtime(monkeypatch)
    digest, _ = _valid_plan(env)

    run = env.alice.post(
        env.base + "/agent/run",
        json={"question": "Inspect the repository", "repository_id": "repo-a", "mode": "execute"},
    )
    assert run.status_code == 200, run.text
    run_ctx = calls["run"]["ctx"]
    assert calls["run"]["kwargs"]["harness_profile"] == "STRUCTURED"
    assert run_ctx.harness_profile == "STRUCTURED"
    assert run_ctx.workspace_id == env.wid
    assert run_ctx.actor_id == env.alice_id
    assert run_ctx.repository_record_id == "repo-a"
    assert run_ctx.repository_id == "repo-a"
    assert run_ctx.commit_sha == "a" * 40
    assert run_ctx.kill_switch_fn() == "normal"
    assert callable(run_ctx.audit_fn)
    assert callable(run_ctx.consume_plan_fn)
    assert run_ctx.working_memory is not None
    assert run_ctx.managed_execute_fn is None
    assert run_ctx.ci_investigation_fn is None
    assert "invoke_managed_tool" not in build_governed_tools(run_ctx)

    resume = env.alice.post(
        env.base + "/agent/resume",
        json={
            "thread_id": "thread-structured",
            "decision": "approve",
            "plan_digest": digest,
            "repository_id": "repo-a",
        },
    )
    assert resume.status_code == 200, resume.text
    resume_ctx = calls["resume"]["ctx"]
    assert calls["resume"]["kwargs"]["harness_profile"] == "STRUCTURED"
    assert resume_ctx.harness_profile == "STRUCTURED"
    assert resume_ctx.workspace_id == env.wid
    assert resume_ctx.actor_id == env.alice_id
    assert resume_ctx.repository_record_id == "repo-a"
    assert resume_ctx.approved_plan_digests == {digest}
    assert resume_ctx.allow_mutation is True
    assert callable(resume_ctx.kill_switch_fn)
    assert callable(resume_ctx.audit_fn)
    assert callable(resume_ctx.consume_plan_fn)
    assert resume_ctx.working_memory is not None
    assert resume_ctx.managed_execute_fn is None
    assert resume_ctx.ci_investigation_fn is None
    assert "invoke_managed_tool" not in build_governed_tools(resume_ctx)

    with env.app.state.database() as db:
        actions = {
            row.action
            for row in db.scalars(select(AuditEvent).where(AuditEvent.workspace_id == env.wid))
        }
    assert "agent.run" in actions and "agent.resume" in actions

    resume_ctx.audit_fn("fixture.tool", {"allowed": True, "reason": "checked"})
    with env.app.state.database() as db:
        tool_audit = db.scalar(
            select(AuditEvent).where(
                AuditEvent.workspace_id == env.wid,
                AuditEvent.action == "orchestrator.tool",
            )
        )
    assert tool_audit is not None and tool_audit.target == "fixture.tool"


def _assert_resume_rejected(env, monkeypatch, *, body, status_code, prepare=None):
    calls = _install_fake_runtime(monkeypatch)
    if prepare is not None:
        prepare()
    response = env.alice.post(env.base + "/agent/resume", json=body)
    assert response.status_code == status_code, response.text
    assert "resume" not in calls
    return response


def test_legacy_resume_rejects_cross_repository_plan(env, monkeypatch):
    digest, _ = _valid_plan(env)
    _assert_resume_rejected(
        env,
        monkeypatch,
        body={"thread_id": "cross-repo", "plan_digest": digest, "repository_id": "repo-b"},
        status_code=409,
    )


def test_legacy_resume_rejects_cross_project_plan(env, monkeypatch):
    digest, _ = _valid_plan(env, plan_id="plan-proj", project_id="proj-a")
    response = _assert_resume_rejected(
        env,
        monkeypatch,
        body={"thread_id": "cross-proj", "plan_digest": digest, "repository_id": "repo-a"},
        status_code=403,
    )
    assert "project" in response.text.lower()


def test_legacy_resume_rejects_other_actor_plan(env, monkeypatch):
    digest, _ = _valid_plan(env)
    calls = _install_fake_runtime(monkeypatch)

    def reassign_owner():
        with env.app.state.database.begin() as db:
            row = db.get(Repository, "repo-a")
            row.connected_by = env.bob_id

    reassign_owner()
    response = env.bob.post(
        env.base + "/agent/resume",
        json={"thread_id": "other-actor", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert response.status_code == 403, response.text
    assert "actor" in response.text.lower()
    assert "resume" not in calls


def test_legacy_resume_rejects_expired_and_stale_plans(env, monkeypatch):
    expired_digest, _ = _valid_plan(
        env,
        plan_id="plan-expired",
        approved_at=int(time.time()) - plans.APPROVAL_TTL - 30,
    )
    _assert_resume_rejected(
        env,
        monkeypatch,
        body={"thread_id": "expired", "plan_digest": expired_digest, "repository_id": "repo-a"},
        status_code=409,
    )

    stale_digest, _ = _valid_plan(env, plan_id="plan-stale")
    calls = _install_fake_runtime(monkeypatch)

    def advance_commit():
        with env.app.state.database.begin() as db:
            row = db.get(Repository, "repo-a")
            row.commit = "b" * 40

    advance_commit()
    stale = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "stale", "plan_digest": stale_digest, "repository_id": "repo-a"},
    )
    assert stale.status_code == 409, stale.text
    assert "resume" not in calls


def test_legacy_resume_rejects_altered_evidence(env, monkeypatch):
    digest, _ = _valid_plan(env, plan_id="plan-evidence")
    calls = _install_fake_runtime(monkeypatch)
    with env.app.state.database.begin() as db:
        doc = db.get(Document, ("repo-a", "pyproject.toml"))
        doc.blob_sha = "blob-altered"
    response = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "evidence", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert response.status_code == 409, response.text
    assert "resume" not in calls


def test_legacy_resume_consumes_plan_atomically_and_blocks_replay(env, monkeypatch):
    calls = _install_fake_runtime(monkeypatch)
    digest, _ = _valid_plan(env, plan_id="plan-replay")
    first = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "replay-1", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert first.status_code == 200, first.text
    first_ctx = calls["resume"]["ctx"]
    assert first_ctx.consume_plan_fn(digest) is True
    assert first_ctx.consume_plan_fn(digest) is False

    second = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "replay-2", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert second.status_code == 200, second.text
    second_ctx = calls["resume"]["ctx"]
    assert second_ctx.consume_plan_fn(digest) is False
    tools = build_governed_tools(second_ctx)
    outcome = json.loads(tools["execute_governed_plan_step"].invoke({
        "plan_digest": digest,
        "step_summary": "Apply approved change",
        "dry_run": False,
    }))
    assert outcome["status"] == "blocked"
    assert outcome["replay"] is True
    assert outcome["approval_consumed"] is False
    assert outcome["execution_performed"] is False
    assert outcome["write_execution_enabled"] is False


def test_legacy_routes_still_enforce_kill_switch_and_cancelled_runs(env, monkeypatch):
    calls = _install_fake_runtime(monkeypatch)
    digest, _ = _valid_plan(env, plan_id="plan-kill")
    with env.app.state.database.begin() as db:
        db.add(WorkspaceControl(
            workspace_id=env.wid, kill_switch_state="emergency_halt",
            max_autonomy="L2", updated_by=env.alice_id, updated_at=int(time.time()),
        ))
    halted_run = env.alice.post(
        env.base + "/agent/run",
        json={"question": "Inspect", "repository_id": "repo-a"},
    )
    assert halted_run.status_code == 423, halted_run.text
    halted_resume = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "halted", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert halted_resume.status_code == 423, halted_resume.text
    assert not calls

    with env.app.state.database.begin() as db:
        ctrl = db.get(WorkspaceControl, env.wid)
        ctrl.kill_switch_state = "safe_mode"
    safe_resume = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "safe", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert safe_resume.status_code == 409, safe_resume.text
    assert not calls

    with env.app.state.database.begin() as db:
        ctrl = db.get(WorkspaceControl, env.wid)
        ctrl.kill_switch_state = "normal"
        db.add(AgentRun(
            id="cancelled-run", workspace_id=env.wid, user_id=env.alice_id,
            thread_id="cancelled-thread", use_case_id="DX-01", agent_role="engineer",
            autonomy_level="L2", status="CANCELLED", summary="cancelled", created_at=int(time.time()),
        ))
    cancelled = env.alice.post(
        env.base + "/agent/resume",
        json={"thread_id": "cancelled-thread", "plan_digest": digest, "repository_id": "repo-a"},
    )
    assert cancelled.status_code == 409, cancelled.text
    assert not calls


def test_legacy_routes_fail_closed_without_managed_or_workflow_callbacks(tmp_path, monkeypatch):
    for key in ["GITHUB_APP", "GITLAB_OAUTH"]:
        monkeypatch.setenv(f"{key}_CLIENT_ID", "fixture-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "fixture-client-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("COMPOSIO_EXECUTION_MODE", "session")
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)

    app = application.create_app(f"sqlite:///{(tmp_path / 'wp1-managed.sqlite3').as_posix()}")
    transport, state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    calls = _install_fake_runtime(monkeypatch)
    with TestClient(app, headers=ORIGIN, follow_redirects=False) as owner:
        assert owner.post(
            API + "/auth/register",
            json={"email": "wp1-managed@example.test", "password": "fixture-local-password"},
        ).status_code == 201
        wid = owner.post(API + "/workspaces", json={"name": "WP-1 Managed"}).json()["id"]
        assert owner.put(f"{API}/workspaces/{wid}/model", json={"provider": "local"}).status_code == 200
        link = owner.post(
            f"{API}/workspaces/{wid}/managed-integrations/github/connect-link",
            json={"callback_url": "http://127.0.0.1:8100/api/v1/managed-integrations/callback"},
        )
        assert link.status_code == 201, link.text
        comp = owner.post(
            f"{API}/workspaces/{wid}/managed-integrations/attempts/{link.json()['attempt_id']}/complete"
        )
        assert comp.status_code == 200, comp.text
        with app.state.database.begin() as db:
            db.add(application.Project(
                id="managed-project", workspace_id=wid, name="Managed Project",
                active_source_id=None, created_at=int(time.time()), updated_at=int(time.time()),
            ))
        run = owner.post(
            f"{API}/workspaces/{wid}/agent/run",
            json={"question": "Inspect managed project", "project_id": "managed-project"},
        )
        assert run.status_code == 200, run.text
        ctx = calls["run"]["ctx"]
        assert ctx.managed_read_only is True
        assert ctx.execution_profile == "managed_read_only"
        assert ctx.managed_execute_fn is None
        assert ctx.managed_discovery_fn is None
        assert ctx.managed_auth_fn is None
        assert ctx.ci_investigation_fn is None
        tools = build_governed_tools(ctx)
        assert "invoke_managed_tool" not in tools
        assert "run_ci_investigation_workflow" not in tools
        assert state["tool_calls"] == []
