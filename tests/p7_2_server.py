"""P7.2 offline worker server used for application-level PostgreSQL validation.

This is a test-only loopback FastAPI process. It runs the real application
(`foundation.app.create_app`) against an explicit isolated PostgreSQL database,
with offline GitHub and model-proposal providers injected into `app.state`.
It never contacts live GitHub, Composio, or model providers and never invokes
GitHub write-execution helpers.

Fixture routes under `/__p7_2_fixture/*` are enabled only when
`P72_ENABLE_FIXTURES=1`; they seed repository bindings and workspace
membership through the same persistence models used by the application tests.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Annotated, Any

# Module level: postponed annotations on the fixture routes must resolve ``Body``.
from fastapi import Body, HTTPException

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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
WRITE_OPS = {
    "create_branch",
    "create_commit",
    "create_pull",
    "control_workflow",
    "create_workflow",
}


def _clean_provider_environment() -> None:
    """Remove any operator provider credentials before importing the app."""
    try:
        from foundation import models
    except Exception:  # pragma: no cover - defensive: app import will surface errors
        models = None
    if models is not None:
        try:
            for provider in models.available_providers().values():
                os.environ.pop(provider.key_env, None)
                os.environ.pop(provider.model_env, None)
        except Exception:
            pass
    os.environ.pop("MERCURIVOPS_CUSTOM_CHAT_ENDPOINT", None)
    for key in list(os.environ):
        upper = key.upper()
        if upper.startswith("COMPOSIO_") or upper in {
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GITHUB_TOKEN",
            "GH_TOKEN",
            "OMNIROUTE_API_KEY",
        }:
            os.environ.pop(key, None)


def make_harness(head: str):
    from foundation.v3.github_engineering import StatefulGitHubHarness

    harness = StatefulGitHubHarness(
        base_commit=head,
        initial_files={
            "calculator.py": BUGGY_CALCULATOR,
            "test_calculator.py": TEST_CALCULATOR,
        },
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


class P72ScriptedProposer:
    """Offline deterministic proposer with controllable failure and delay."""

    def __init__(self, control: dict[str, Any]) -> None:
        self.control = control
        self.calls: list[dict[str, Any]] = []

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "scripted-p72-test",
            "model": "p72-offline-engineering-proposer",
            "live_calls": False,
        }

    def propose(self, **kwargs: Any):
        from foundation.v3.engineering_workflow import (
            ModelInvestigationProposal,
            ProposedEdit,
        )

        self.calls.append(
            {
                "objective": kwargs.get("objective"),
                "workspace_id": kwargs.get("workspace_id"),
                "project_id": kwargs.get("project_id"),
                "run_id": kwargs.get("run_id"),
            }
        )
        delay = max(0.0, float(self.control.get("proposer_delay_seconds", 0.0)))
        if delay:
            time.sleep(delay)
        if self.control.get("fail_next"):
            self.control["fail_next"] = False
            raise RuntimeError("Controlled P7.2 offline proposer failure")
        return ModelInvestigationProposal(
            root_cause="multiply() adds operands instead of multiplying them",
            explanation=(
                "The failing assertion expects 12 for 3*4 but the implementation "
                "returns 3+4=7."
            ),
            edits=[
                ProposedEdit(
                    path="calculator.py", action="modify", content=FIXED_CALCULATOR
                )
            ],
            confidence=0.99,
        )


def _install_fixture_routes(
    app,
    *,
    harness,
    proposer: P72ScriptedProposer,
    control: dict[str, Any],
    worker_name: str,
    port: int,
    head: str,
) -> None:
    from sqlalchemy import select, text

    from foundation.store import (
        Member,
        OrganizationMember,
        Project,
        ProjectSourceRecord,
        Repository,
        User,
        Workspace,
    )

    def _safe_state() -> dict[str, Any]:
        with app.state.database() as db:
            try:
                pg_version = db.execute(text("SELECT version()")).scalar_one()
            except Exception:
                pg_version = None
            try:
                revisions = list(
                    db.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
                )
            except Exception:
                revisions = None
        ops = [entry.get("op") for entry in harness.requests]
        return {
            "worker_name": worker_name,
            "pid": os.getpid(),
            "port": port,
            "harness": {
                "repository_id": harness.repository_id,
                "installation_id": harness.installation_id,
                "full_name": harness.full_name,
                "default_branch": harness.default_branch,
                "base_commit": head,
                "request_count": len(harness.requests),
                "op_counts": dict(Counter(str(op) for op in ops)),
                "read_ops": sorted(
                    {
                        str(op)
                        for op in ops
                        if op not in WRITE_OPS
                    }
                ),
                "write_ops": sorted({str(op) for op in ops if op in WRITE_OPS}),
                "write_request_count": sum(1 for op in ops if op in WRITE_OPS),
                "branches": sorted(harness.branches),
                "branch_count": len(harness.branches),
                "commit_count": len(harness.commits),
                "commits": sorted(harness.commits),
                "pull_count": len(harness.pulls),
                "revoked": harness.revoked,
            },
            "proposer": {
                "describe": proposer.describe(),
                "call_count": len(proposer.calls),
                "calls": list(proposer.calls),
            },
            "control": dict(control),
            "lease_seconds": getattr(app.state, "workflow_lease_seconds", None),
            "pg_version": pg_version,
            "schema_revisions": revisions,
        }

    @app.get("/__p7_2_fixture/state")
    def fixture_state():
        return _safe_state()

    @app.post("/__p7_2_fixture/config")
    def fixture_config(body: Annotated[dict[str, Any], Body(default_factory=dict)]):
        if "fail_next" in body:
            control["fail_next"] = bool(body["fail_next"])
        if "proposer_delay_seconds" in body:
            control["proposer_delay_seconds"] = max(
                0.0, float(body["proposer_delay_seconds"])
            )
        if "lease_seconds" in body:
            app.state.workflow_lease_seconds = max(1, int(body["lease_seconds"]))
        return {
            "control": dict(control),
            "lease_seconds": getattr(app.state, "workflow_lease_seconds", None),
        }

    @app.post("/__p7_2_fixture/bind-repo")
    def fixture_bind_repo(body: Annotated[dict[str, Any], Body(default_factory=dict)]):
        workspace_id = str(body.get("workspace_id") or "").strip()
        project_id = str(body.get("project_id") or "").strip()
        if not workspace_id or not project_id:
            raise HTTPException(422, "workspace_id and project_id are required.")
        repo_id = str(body.get("repository_record_id") or "repo_p72")
        source_id = str(body.get("source_id") or "src_p72")
        requested_owner = body.get("user_id")
        now_ts = int(time.time())
        with app.state.database() as db:
            workspace = db.get(Workspace, workspace_id)
            project = db.get(Project, project_id)
            if workspace is None or project is None or project.workspace_id != workspace_id:
                raise HTTPException(404, "Workspace or project not found.")
            owner_id = requested_owner or db.scalar(
                select(Member.user_id).where(
                    Member.workspace_id == workspace_id,
                    Member.role == "owner",
                    Member.status == "ACTIVE",
                )
            )
            if not owner_id:
                raise HTTPException(409, "Workspace owner membership is required.")
            repo = db.get(Repository, repo_id)
            if repo is None:
                repo = Repository(
                    id=repo_id,
                    workspace_id=workspace_id,
                    connected_by=owner_id,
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
            elif repo.workspace_id != workspace_id:
                raise HTTPException(409, "Repository record belongs to another workspace.")
            source = db.get(ProjectSourceRecord, source_id)
            if source is None:
                source = ProjectSourceRecord(
                    id=source_id,
                    project_id=project_id,
                    workspace_id=workspace_id,
                    source_type="git_repository",
                    label=harness.full_name,
                    provider="github",
                    commit_sha=head,
                    connection_id=None,
                    resource_id=None,
                    local_grant_id=None,
                    snapshot_json="[]",
                    maturity="T3",
                    stale=False,
                    created_at=now_ts,
                    updated_at=now_ts,
                )
                db.add(source)
                db.flush()
            elif source.workspace_id != workspace_id or source.project_id != project_id:
                raise HTTPException(409, "Project source record scope mismatch.")
            project = db.get(Project, project_id)
            project.active_source_id = source.id
            project.updated_at = now_ts
            db.commit()
            return {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "repository_record_id": repo.id,
                "source_id": source.id,
                "github_repository_id": harness.repository_id,
                "installation_id": harness.installation_id,
                "full_name": harness.full_name,
                "head_commit": head,
            }

    @app.post("/__p7_2_fixture/add-member")
    def fixture_add_member(body: Annotated[dict[str, Any], Body(default_factory=dict)]):
        workspace_id = str(body.get("workspace_id") or "").strip()
        user_id = str(body.get("user_id") or "").strip()
        role = str(body.get("role") or "member").strip()
        if not workspace_id or not user_id:
            raise HTTPException(422, "workspace_id and user_id are required.")
        if role not in {"member", "admin", "owner"}:
            raise HTTPException(422, "Unsupported workspace role.")
        with app.state.database() as db:
            workspace = db.get(Workspace, workspace_id)
            user = db.get(User, user_id)
            if workspace is None or user is None:
                raise HTTPException(404, "Workspace or user not found.")
            if workspace.organization_id:
                org_member = db.scalar(
                    select(OrganizationMember).where(
                        OrganizationMember.organization_id == workspace.organization_id,
                        OrganizationMember.user_id == user_id,
                    )
                )
                if org_member is None:
                    db.add(
                        OrganizationMember(
                            organization_id=workspace.organization_id,
                            user_id=user_id,
                            role=role,
                        )
                    )
                    db.flush()
            member = db.scalar(
                select(Member).where(
                    Member.workspace_id == workspace_id, Member.user_id == user_id
                )
            )
            if member is None:
                member = Member(workspace_id=workspace_id, user_id=user_id, role=role)
                db.add(member)
            db.commit()
            return {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "role": member.role,
            }


def main() -> None:
    database_url = os.environ.get("P72_DATABASE_URL") or os.environ.get(
        "MERCURIVOPS_DATABASE", ""
    )
    source_root = os.environ.get("P72_SOURCE_ROOT", "")
    harness_head = os.environ.get("P72_HARNESS_HEAD", "")
    workspace_base = os.environ.get("P72_WORKSPACE_BASE", "")
    if not database_url or not source_root or not harness_head or not workspace_base:
        raise RuntimeError(
            "P72_DATABASE_URL, P72_SOURCE_ROOT, P72_HARNESS_HEAD, and "
            "P72_WORKSPACE_BASE are required."
        )
    if not database_url.startswith("postgresql"):
        raise RuntimeError("P7.2 validation server requires isolated PostgreSQL.")
    port = int(os.environ.get("P72_PORT", "8100"))
    worker_name = os.environ.get("P72_WORKER_NAME", "worker")
    lease_seconds = max(1, int(os.environ.get("P72_LEASE_SECONDS", "300")))
    proposer_delay = max(
        0.0, float(os.environ.get("P72_PROPOSER_DELAY_SECONDS", "0"))
    )
    fixtures_enabled = os.environ.get("P72_ENABLE_FIXTURES") == "1"

    _clean_provider_environment()
    os.environ["MERCURIVOPS_PERSISTENCE_MODE"] = "test"
    os.environ["MERCURIVOPS_AUTH_METHODS"] = "local"
    os.environ["MERCURIVOPS_WEB_ORIGIN"] = "http://127.0.0.1:3100"
    os.environ["MERCURIVOPS_DATABASE"] = database_url
    os.environ["MERCURIVOPS_PUBLIC_API"] = f"http://127.0.0.1:{port}"
    os.environ.setdefault("GITHUB_WEBHOOK_SECRET", "p72-local-webhook-secret")
    os.environ.setdefault("MERCURIVOPS_LOCAL_VAULT_DIR", str(Path(workspace_base) / "vault"))
    if not os.environ.get("MERCURIVOPS_ENCRYPTION_KEY"):
        from cryptography.fernet import Fernet

        os.environ["MERCURIVOPS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    scripts_dir = str(Path(sys.executable).parent)
    os.environ["PATH"] = scripts_dir + os.pathsep + os.environ.get("PATH", "")

    Path(workspace_base).mkdir(parents=True, exist_ok=True)
    Path(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"]).mkdir(
        parents=True, exist_ok=True
    )

    import uvicorn

    from foundation import app as application

    harness = make_harness(harness_head)
    control: dict[str, Any] = {
        "fail_next": False,
        "proposer_delay_seconds": proposer_delay,
    }
    proposer = P72ScriptedProposer(control)

    app = application.create_app(database_url=database_url)
    from support_m40a_validation import attach_test_only_validation_backend

    attach_test_only_validation_backend(app)
    app.state.github_harness = harness
    app.state.workflow_proposer_factory = lambda **kwargs: proposer
    app.state.workflow_source_resolver = lambda **kwargs: Path(source_root)
    app.state.workflow_workspace_base_dir = Path(workspace_base)
    app.state.workflow_lease_seconds = lease_seconds

    if fixtures_enabled:
        _install_fixture_routes(
            app,
            harness=harness,
            proposer=proposer,
            control=control,
            worker_name=worker_name,
            port=port,
            head=harness_head,
        )

    from sqlalchemy.engine import make_url

    database_name = make_url(database_url).database
    print(
        json.dumps(
            {
                "event": "p72_worker_started",
                "worker": worker_name,
                "pid": os.getpid(),
                "port": port,
                "database": database_name,
                "fixtures_enabled": fixtures_enabled,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    main()
