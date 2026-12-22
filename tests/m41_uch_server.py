"""Offline fixture backend for the M41 Unified Chat Execution Harness browser journey.

Runs the real FastAPI application on an isolated local SQLite database with a
deterministic fixture repository, managed GitHub read transport and scripted
diagnoser. No live model, Composio or GitHub provider is contacted and no
external write is enabled.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROVIDER_ENV_KEYS = (
    "COMPOSIO_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "OMNIROUTE_API_KEY",
    "TAVILY_API_KEY",
    "BRAVE_SEARCH_API_KEY",
    "MERCURIVOPS_CUSTOM_CHAT_ENDPOINT",
    "MERCURIVOPS_OIDC_ISSUER",
    "MERCURIVOPS_OIDC_CLIENT_ID",
    "MERCURIVOPS_OIDC_CLIENT_SECRET",
    "GITHUB_APP_CLIENT_ID",
    "GITHUB_APP_CLIENT_SECRET",
    "GITHUB_APP_PRIVATE_KEY_FILE",
    "GITHUB_APP_ID",
)
WRITE_OPS = {
    "create_branch",
    "create_commit",
    "create_pull",
    "dispatch_workflow",
    "rerun_workflow",
    "cancel_workflow",
    "control_workflow",
    "create_workflow",
}


def _clean_provider_environment() -> None:
    for key in PROVIDER_ENV_KEYS:
        os.environ.pop(key, None)


def _install_fixture_routes(
    app: Any,
    *,
    harness: Any,
    proposer: Any,
    transport_state: dict[str, Any],
    control: dict[str, Any],
    label: str,
    port: int,
    head: str,
    source_root: Path,
) -> None:
    from fastapi import Body, HTTPException
    from m41_uch_fixture import seed_managed_project
    from sqlalchemy import select, text

    from foundation.store import (
        AgentRun,
        AuditEvent,
        ChatMessage,
        EngineeringWorkflowRunRecord,
        GraphRunEvent,
        Member,
        Project,
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
        Workspace,
    )

    def _safe_state() -> dict[str, Any]:
        with app.state.database() as db:
            try:
                revisions = list(
                    db.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
                )
            except Exception:
                revisions = None
        ops = [entry.get("op") for entry in harness.requests]
        return {
            "fixture_mode": True,
            "live_provider_calls": False,
            "write_execution_enabled": False,
            "label": label,
            "pid": os.getpid(),
            "port": port,
            "evidence_mode": getattr(app.state, "workflow_evidence_mode", None),
            "source_root": str(source_root),
            "harness": {
                "repository_id": harness.repository_id,
                "installation_id": harness.installation_id,
                "full_name": harness.full_name,
                "default_branch": harness.default_branch,
                "base_commit": head,
                "request_count": len(harness.requests),
                "op_counts": dict(Counter(str(op) for op in ops)),
                "read_ops": sorted({str(op) for op in ops if op not in WRITE_OPS}),
                "write_ops": sorted({str(op) for op in ops if op in WRITE_OPS}),
                "write_request_count": sum(1 for op in ops if op in WRITE_OPS),
                "branches": sorted(harness.branches),
                "branch_count": len(harness.branches),
                "commit_count": len(harness.commits),
                "pull_count": len(harness.pulls),
                "revoked": harness.revoked,
            },
            "proposer": {
                "describe": proposer.describe(),
                "call_count": len(proposer.calls),
                "calls": list(proposer.calls),
            },
            "managed_transport": {
                "account_count": len(transport_state["accounts"]),
                "accounts": [
                    {
                        "connected_account_id": acct_id,
                        "status": acct.get("status"),
                        "toolkit": acct.get("toolkit"),
                        "external_account_id": acct.get("external_account_id"),
                    }
                    for acct_id, acct in sorted(transport_state["accounts"].items())
                ],
                "link_calls": list(transport_state.get("link_calls") or []),
                "revoked_accounts": sorted(transport_state.get("revoked_accounts") or []),
                "session_count": len(transport_state["sessions"]),
                "session_call_count": len(transport_state["session_calls"]),
                "session_calls": list(transport_state["session_calls"]),
                "tool_call_count": len(transport_state["tool_calls"]),
                "tool_calls": list(transport_state["tool_calls"]),
                "request_count": len(transport_state["requests"]),
            },
            "control": dict(control),
            "schema_revisions": revisions,
        }

    def _db_summary() -> dict[str, Any]:
        with app.state.database() as db:
            runs = list(db.query(AgentRun).order_by(AgentRun.created_at.asc()))
            workflows = list(db.query(EngineeringWorkflowRunRecord).all())
            messages = list(db.query(ChatMessage).order_by(ChatMessage.id.asc()))
            audit = list(db.query(AuditEvent).all())
            grants = list(db.query(ResourceGrantRecord).all())
            connections = list(db.query(SelfServiceConnectionRecord).all())
            events = list(db.query(GraphRunEvent).order_by(GraphRunEvent.sequence.asc()))
            event_counts = dict(Counter(str(e.run_id) for e in events))
            return {
                "agent_runs": [
                    {
                        "id": r.id,
                        "status": r.status,
                        "summary": r.summary,
                        "conversation_id": r.conversation_id,
                        "thread_id": r.thread_id,
                        "has_workflow_results": "workflow_results" in (r.result_json or ""),
                    }
                    for r in runs
                ],
                "workflows": [
                    {
                        "id": w.id,
                        "project_id": w.project_id,
                        "status": w.status,
                        "idempotency_key": w.idempotency_key,
                        "approval_digest": w.approval_digest,
                        "failure_json": w.failure_json,
                    }
                    for w in workflows
                ],
                "chat_messages": [
                    {
                        "role": m.role,
                        "conversation_id": m.conversation_id,
                        "run_id": m.run_id,
                        "commit_sha": m.commit_sha,
                        "text_prefix": (m.text or "")[:80],
                    }
                    for m in messages
                ],
                "graph_event_counts": event_counts,
                "audit_count": len(audit),
                "audit_chain_head": audit[-1].event_hash if audit else None,
                "audit_actions": [a.action for a in audit],
                "resource_grants": [
                    {"id": g.id, "resource_id": g.resource_id, "status": g.status}
                    for g in grants
                ],
                "connections": [
                    {
                        "id": c.id,
                        "provider_id": c.provider_id,
                        "status": c.status,
                        "owner_id": c.owner_id,
                    }
                    for c in connections
                ],
            }

    @app.get("/__m41_fixture/state")
    def fixture_state():
        return _safe_state()

    @app.get("/__m41_fixture/db-summary")
    def fixture_db_summary():
        return _db_summary()

    @app.post("/__m41_fixture/config")
    def fixture_config(body: dict[str, Any] = Body(default_factory=dict)):  # noqa: B008
        if "fail_next" in body:
            control["fail_next"] = bool(body["fail_next"])
        if "proposer_delay_seconds" in body:
            control["proposer_delay_seconds"] = max(0.0, float(body["proposer_delay_seconds"]))
        if "include_edits" in body:
            control["include_edits"] = bool(body["include_edits"])
        return {"control": dict(control)}

    @app.post("/__m41_fixture/seed-managed-project")
    def fixture_seed_managed_project(body: dict[str, Any] = Body(default_factory=dict)):  # noqa: B008
        workspace_id = str(body.get("workspace_id") or "").strip()
        project_id = str(body.get("project_id") or "").strip()
        if not workspace_id or not project_id:
            raise HTTPException(422, "workspace_id and project_id are required.")
        requested_owner = body.get("user_id")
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
            existing = db.scalar(
                select(SelfServiceConnectionRecord.id).where(
                    SelfServiceConnectionRecord.workspace_id == workspace_id,
                    SelfServiceConnectionRecord.provider_id == "github",
                )
            )
            if existing:
                raise HTTPException(409, "Fixture connection already seeded for workspace.")
            existing_source = db.scalar(
                select(Project.id).where(Project.id == project_id, Project.active_source_id.is_not(None))
            )
            if existing_source:
                raise HTTPException(409, "Fixture project source already seeded.")
        seed = seed_managed_project(
            app,
            workspace_id=workspace_id,
            project_id=project_id,
            user_id=str(owner_id),
            env=SimpleNamespace(harness=harness, state=transport_state, head=head),
            connected=False,
            granted=False,
        )
        return {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "owner_id": str(owner_id),
            "fixture_only": True,
            "connected": False,
            "granted": False,
            **seed,
        }

    @app.post("/__m41_fixture/add-member")
    def fixture_add_member(body: dict[str, Any] = Body(default_factory=dict)):  # noqa: B008
        workspace_id = str(body.get("workspace_id") or "").strip()
        user_id = str(body.get("user_id") or "").strip()
        role = str(body.get("role") or "member").strip()
        if not workspace_id or not user_id:
            raise HTTPException(422, "workspace_id and user_id are required.")
        if role not in {"member", "admin", "owner"}:
            raise HTTPException(422, "Unsupported workspace role.")
        with app.state.database() as db:
            workspace = db.get(Workspace, workspace_id)
            if workspace is None:
                raise HTTPException(404, "Workspace not found.")
            from foundation.store import OrganizationMember, User

            user = db.get(User, user_id)
            if user is None:
                raise HTTPException(404, "User not found.")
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
            member = db.scalar(
                select(Member).where(Member.workspace_id == workspace_id, Member.user_id == user_id)
            )
            if member is None:
                member = Member(workspace_id=workspace_id, user_id=user_id, role=role)
                db.add(member)
            db.commit()
            return {"workspace_id": workspace_id, "user_id": user_id, "role": member.role}


def main() -> None:
    repo_path = os.environ.get("M41_SOURCE_ROOT", "")
    head = os.environ.get("M41_HARNESS_HEAD", "")
    workspace_base = os.environ.get("M41_WORKSPACE_BASE", "")
    database_url = os.environ.get("M41_DATABASE_URL", "")
    if not repo_path or not head or not workspace_base or not database_url:
        raise RuntimeError(
            "M41_SOURCE_ROOT, M41_HARNESS_HEAD, M41_WORKSPACE_BASE and M41_DATABASE_URL are required."
        )
    port = int(os.environ.get("M41_PORT", "8100"))
    label = os.environ.get("M41_LABEL", "m41-fixture-worker")
    fixtures_enabled = os.environ.get("M41_ENABLE_FIXTURES") == "1"

    _clean_provider_environment()
    os.environ["MERCURIVOPS_PERSISTENCE_MODE"] = "development"
    os.environ["MERCURIVOPS_AUTH_METHODS"] = "local"
    os.environ["MERCURIVOPS_WEB_ORIGIN"] = "http://127.0.0.1:3100"
    os.environ["MERCURIVOPS_DATABASE"] = database_url
    os.environ["MERCURIVOPS_PUBLIC_API"] = f"http://127.0.0.1:{port}"
    os.environ.setdefault("GITHUB_WEBHOOK_SECRET", "m41-browser-webhook-secret")
    os.environ.setdefault("MERCURIVOPS_LOCAL_VAULT_DIR", str(Path(workspace_base) / "vault"))
    if not os.environ.get("MERCURIVOPS_ENCRYPTION_KEY"):
        from cryptography.fernet import Fernet

        os.environ["MERCURIVOPS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    scripts_dir = str(Path(sys.executable).parent)
    os.environ["PATH"] = scripts_dir + os.pathsep + os.environ.get("PATH", "")
    Path(workspace_base).mkdir(parents=True, exist_ok=True)
    Path(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"]).mkdir(parents=True, exist_ok=True)

    root_dir = str(Path(__file__).resolve().parents[1])
    tests_dir = str(Path(__file__).resolve().parent)
    if root_dir not in sys.path:
        sys.path.insert(0, root_dir)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)

    import uvicorn
    from m41_uch_fixture import wrap_transport
    from p7_3_closure_server import P73ScriptedProposer, build_p73_transport, make_harness
    from support_m40a_validation import attach_test_only_validation_backend

    from foundation import app as application

    harness = make_harness(head)
    raw_transport, transport_state = build_p73_transport(
        repo_full_name=harness.full_name,
        repository_id=harness.repository_id,
        head=head,
    )
    transport = wrap_transport(
        raw_transport,
        transport_state,
        repo_full_name=harness.full_name,
        repository_id=harness.repository_id,
    )
    control: dict[str, Any] = {
        "fail_next": False,
        "proposer_delay_seconds": 0.0,
        "include_edits": True,
    }
    proposer = P73ScriptedProposer(control)

    app = application.create_app(database_url=database_url)
    attach_test_only_validation_backend(app)
    app.state.workflow_evidence_mode = "managed_investigation"
    app.state.github_harness = harness
    app.state.workflow_proposer_factory = lambda **kwargs: proposer
    app.state.workflow_source_resolver = lambda **kwargs: Path(repo_path)
    app.state.workflow_workspace_base_dir = Path(workspace_base)
    app.state.workflow_lease_seconds = 300
    app.state.composio_transport = transport

    if fixtures_enabled:
        _install_fixture_routes(
            app,
            harness=harness,
            proposer=proposer,
            transport_state=transport_state,
            control=control,
            label=label,
            port=port,
            head=head,
            source_root=Path(repo_path),
        )

    print(
        json.dumps(
            {
                "event": "m41_uch_fixture_worker_started",
                "label": label,
                "pid": os.getpid(),
                "port": port,
                "database_backend": "sqlite",
                "fixtures_enabled": fixtures_enabled,
                "evidence_mode": "managed_investigation",
                "fixture_only": True,
                "live_provider_calls": False,
                "write_execution_enabled": False,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)


if __name__ == "__main__":
    main()
