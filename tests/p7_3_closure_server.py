"""P7.3 closure offline worker server (isolated PostgreSQL + offline providers).

This is a test-only loopback FastAPI process. It runs the real application
(`foundation.app.create_app`) against an explicit isolated PostgreSQL database,
with offline GitHub, Composio-session, and model-diagnosis providers injected
into `app.state`. It never contacts live GitHub, Composio, or model providers
and never invokes GitHub write-execution helpers.

Fixture routes under `/__p7_3_fixture/*` are enabled only when
`P73_ENABLE_FIXTURES=1`; they seed the managed repository binding and workspace
membership through the same persistence models used by application tests.
"""

from __future__ import annotations

import base64
import hashlib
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
FAILED_RUN_ID = 9_007_199_254_741_001  # > 2^53, exercises 64-bit preservation
JOB_ID = 9_007_199_254_742_001
SUCCESS_RUN_ID = 7002
CONN_ID = "conn_p73_closure"
ACCOUNT_ID = f"ca_{CONN_ID}"
SOURCE_ID = "src_p73_closure"
REPO_RECORD_ID = "repo_p73_closure"
GRANT_ID_PREFIX = "rg_p73_closure"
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
    harness.runs[FAILED_RUN_ID] = {
        "id": FAILED_RUN_ID,
        "workflow_id": "101",
        "name": "CI",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": head,
        "event": "push",
        "attempt": 1,
        "html_url": f"https://github.com/{harness.full_name}/actions/runs/{FAILED_RUN_ID}",
    }
    harness.jobs[FAILED_RUN_ID] = [
        {
            "id": JOB_ID,
            "name": "test",
            "status": "completed",
            "conclusion": "failure",
            "failed_step": "Run pytest",
        }
    ]
    harness.logs[FAILED_RUN_ID] = (
        "Run pytest -q\n"
        "FAILED test_calculator.py::test_multiply - AssertionError: assert 7 == 12\n"
        "1 failed in 0.12s\n"
        f"debug token={RAW_LOG_SECRET}\n"
    )
    return harness


def build_p73_transport(
    *,
    repo_full_name: str,
    repository_id: int,
    head: str,
) -> tuple[Any, dict[str, Any]]:
    """Controlled Composio session transport + stateful tool responses (offline)."""
    import httpx

    fixture_files = {
        "calculator.py": BUGGY_CALCULATOR,
        "test_calculator.py": TEST_CALCULATOR,
    }
    state: dict[str, Any] = {
        "accounts": {},
        "sessions": {},
        "session_calls": [],
        "tool_calls": [],
        "overrides": {},
        "requests": [],
    }
    binding = {"id": repository_id, "full_name": repo_full_name}

    def _file_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _run_entry(run_id: int, conclusion: str, name: str = "CI") -> dict[str, Any]:
        return {
            "id": run_id,
            "workflow_id": "101",
            "name": name,
            "status": "completed",
            "conclusion": conclusion,
            "head_branch": "main",
            "head_sha": head,
            "event": "push",
            "run_attempt": 1,
            "created_at": "2026-12-17T10:00:00Z",
            "updated_at": "2026-12-17T10:05:00Z",
            "html_url": f"https://github.com/{repo_full_name}/actions/runs/{run_id}",
            "repository": binding,
            "head_repository": binding,
        }

    def _tool_payload(slug: str, args: dict[str, Any], acc_id: str):
        if (
            acc_id not in state["accounts"]
            or state["accounts"][acc_id].get("status") != "ACTIVE"
        ):
            return httpx.Response(
                403, json={"detail": "connected account revoked or missing"}
            )
        target = f"{args.get('owner', '')}/{args.get('repo', '')}"
        if target.lower() != repo_full_name.lower():
            return httpx.Response(403, json={"detail": "repository not accessible"})
        override = state["overrides"].get(slug)
        if override is not None:
            result = override(args) if callable(override) else override
            if isinstance(result, httpx.Response):
                return result
            if (
                isinstance(result, tuple)
                and len(result) == 2
                and isinstance(result[0], int)
            ):
                return httpx.Response(result[0], json=result[1])
            return httpx.Response(200, json={"data": result})
        if slug == "GITHUB_GET_A_REPOSITORY":
            data = {
                "id": repository_id,
                "full_name": repo_full_name,
                "default_branch": "main",
                "private": True,
                "html_url": f"https://github.com/{repo_full_name}",
            }
        elif slug == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY":
            data = {
                "workflow_runs": [
                    _run_entry(FAILED_RUN_ID, "failure"),
                    _run_entry(SUCCESS_RUN_ID, "success", name="CI (passing)"),
                ]
            }
        elif slug == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN":
            data = {
                "jobs": [
                    {
                        "id": JOB_ID,
                        "run_id": FAILED_RUN_ID,
                        "name": "test",
                        "status": "completed",
                        "conclusion": "failure",
                        "failed_step": "Run pytest",
                        "steps": [
                            {
                                "number": 1,
                                "name": "Run pytest",
                                "status": "completed",
                                "conclusion": "failure",
                            }
                        ],
                        "started_at": "2026-12-17T10:01:00Z",
                        "completed_at": "2026-12-17T10:02:00Z",
                        "html_url": (
                            f"https://github.com/{repo_full_name}/actions/runs/"
                            f"{FAILED_RUN_ID}/job/{JOB_ID}"
                        ),
                        "repository": binding,
                        "head_repository": binding,
                    }
                ]
            }
        elif slug == "GITHUB_GET_A_COMMIT":
            data = {
                "sha": head,
                "repository": binding,
                "commit": {
                    "message": "break multiply",
                    "author": {"name": "CI", "date": "2026-12-17T10:00:00Z"},
                },
                "files": [
                    {
                        "filename": "calculator.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "changes": 2,
                    },
                    {
                        "filename": "test_calculator.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "changes": 2,
                    },
                ],
                "stats": {"additions": 2, "deletions": 2, "total": 4},
            }
        elif slug == "GITHUB_GET_REPOSITORY_CONTENT":
            path = args.get("path")
            if args.get("sha") != head:
                return httpx.Response(409, json={"detail": "commit sha mismatch"})
            if path not in fixture_files:
                return httpx.Response(404, json={"detail": "not found"})
            content = base64.b64encode(
                fixture_files[path].encode("utf-8")
            ).decode("ascii")
            data = {
                "type": "file",
                "path": path,
                "encoding": "base64",
                "content": content,
                "sha": _file_hash(fixture_files[path]),
                "size": len(fixture_files[path].encode("utf-8")),
            }
        elif slug == "GITHUB_LIST_PULL_REQUESTS":
            data = {"pull_requests": []}
        else:
            return httpx.Response(404, json={"detail": f"unhandled slug {slug}"})
        return httpx.Response(200, json={"data": data})

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        state["requests"].append({"method": method, "path": path})
        if method == "GET" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            acc = state["accounts"].get(acc_id)
            if not acc:
                return httpx.Response(404, json={"detail": "Not found"})
            return httpx.Response(200, json=acc)
        if method == "POST" and path.endswith("/tool_router/session"):
            body = json.loads(request.read().decode("utf-8") or "{}")
            n = len(state["sessions"]) + 1
            sess_id = f"csess_p73_closure_{n}"
            expires = time.time() + 3600
            state["sessions"][sess_id] = {
                "session_id": sess_id,
                "user_id": body.get("user_id"),
                "toolkits": body.get("toolkits", []),
                "tools": body.get("tools", {}),
                "connected_accounts": body.get("connected_accounts", {}),
                "auth_configs": body.get("auth_configs", {}),
                "manage_connections": body.get("manage_connections"),
                "expires_at": expires,
            }
            return httpx.Response(
                200, json={"session_id": sess_id, "expires_at": expires}
            )
        if (
            method == "POST"
            and "/tool_router/session/" in path
            and path.endswith("/execute")
        ):
            sess_id = path.rsplit("/", 2)[-2]
            sess = state["sessions"].get(sess_id)
            if not sess:
                return httpx.Response(404, json={"detail": "Session not found"})
            if float(sess.get("expires_at", 0.0)) <= time.time():
                return httpx.Response(403, json={"detail": "Session expired"})
            body = json.loads(request.read().decode("utf-8") or "{}")
            slug = str(body.get("tool_slug") or "")
            args = body.get("arguments", {}) or {}
            pinned = str((sess.get("connected_accounts") or {}).get("github") or "")
            acc_id = str(body.get("account") or pinned)
            if pinned and acc_id != pinned:
                return httpx.Response(
                    403,
                    json={"detail": "Connected account does not match session binding"},
                )
            gh_tools = ((sess.get("tools") or {}).get("github") or {}).get("enable") or []
            if slug not in gh_tools:
                return httpx.Response(
                    403, json={"detail": f"Tool '{slug}' is not enabled in session"}
                )
            state["session_calls"].append(
                {"session_id": sess_id, "slug": slug, "account": acc_id, "arguments": args}
            )
            return _tool_payload(slug, args, acc_id)
        if method == "POST" and "/tools/execute/" in path:
            slug = path.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode("utf-8") or "{}")
            args = body.get("arguments", {}) or {}
            state["tool_calls"].append({"slug": slug, "arguments": args})
            return _tool_payload(slug, args, str(body.get("connected_account_id") or ""))
        return httpx.Response(404, json={"detail": f"Unhandled path {path}"})

    from foundation.v3.composio_adapter import register_approved_fixture_transport

    return register_approved_fixture_transport(httpx.MockTransport(handler)), state


def _file_evidence_id(path: str) -> str:
    return f"ev_file_{hashlib.sha256(path.encode('utf-8')).hexdigest()[:12]}"


def _default_diagnosis(kwargs: dict[str, Any], *, include_edits: bool) -> dict[str, Any]:
    items = kwargs.get("evidence_items") or []
    calc_item = next(
        (
            item
            for item in kwargs.get("evidence_files") or []
            if item.get("path") == "calculator.py"
        ),
        None,
    )
    calc_id = (calc_item or {}).get("evidence_id") or _file_evidence_id("calculator.py")
    run_item = next(
        (i for i in items if i.get("evidence_type") == "workflow_run"), None
    )
    job_item = next(
        (i for i in items if i.get("evidence_type") == "workflow_job"), None
    )
    log_item = next((i for i in items if i.get("evidence_type") == "ci_log"), None)
    supporting = [calc_id]
    if run_item:
        supporting.append(str(run_item.get("evidence_id")))
    if job_item:
        supporting.append(str(job_item.get("evidence_id")))
    log_unavailable = bool(log_item and log_item.get("availability") != "available")
    if log_item and not log_unavailable:
        supporting.append(str(log_item.get("evidence_id")))
    diagnosis = {
        "failure_summary": "CI test test_multiply failed with AssertionError: assert 7 == 12.",
        "likely_root_cause": "calculator.py multiply() returns a + b instead of a * b.",
        "supporting_evidence_ids": supporting,
        "reasoning": (
            "The failing job step and pinned calculator.py implementation show "
            "addition instead of multiplication."
        ),
        "confidence": 0.99,
        "uncertainty": (
            "High confidence based on commit-pinned file evidence and failing test failure."
        ),
        "missing_evidence": (
            ["CI job logs were unavailable from the M50 GitHub evidence engine (CI_LOG_UNAVAILABLE)."]
            if log_unavailable
            else []
        ),
        "limitations": (
            ["CI job logs were unavailable; diagnosis relies on job metadata and pinned repository files."]
            if log_unavailable
            else ["CI job log excerpt is bounded and redacted."]
        ),
        "remediation": ["Change multiply() to return a * b."],
        "affected_locations": [
            {"path": "calculator.py", "line": 2, "evidence_id": calc_id},
        ],
        "actionable": True,
        "edits": (
            [{"path": "calculator.py", "action": "modify", "content": FIXED_CALCULATOR}]
            if include_edits
            else []
        ),
    }
    return diagnosis


class P73ScriptedProposer:
    """Offline deterministic diagnoser with controllable failure and delay."""

    def __init__(self, control: dict[str, Any]) -> None:
        self.control = control
        self.calls: list[dict[str, Any]] = []

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "scripted-p73-closure-test",
            "model": "p73-offline-closure-diagnoser",
            "live_calls": False,
        }

    def propose(self, **kwargs: Any):  # pragma: no cover - managed mode uses diagnose()
        raise AssertionError("P7.3 managed investigation must use diagnose(), not propose()")

    def diagnose(self, **kwargs: Any):
        self.calls.append(
            {
                "objective": kwargs.get("objective"),
                "workspace_id": kwargs.get("workspace_id"),
                "project_id": kwargs.get("project_id"),
                "run_id": kwargs.get("run_id"),
                "evidence_item_count": len(kwargs.get("evidence_items") or []),
                "evidence_file_count": len(kwargs.get("evidence_files") or []),
            }
        )
        delay = max(0.0, float(self.control.get("proposer_delay_seconds", 0.0)))
        if delay:
            time.sleep(delay)
        if self.control.get("fail_next"):
            self.control["fail_next"] = False
            raise RuntimeError("Controlled P7.3 offline diagnosis failure")
        include_edits = bool(self.control.get("include_edits", True))
        return _default_diagnosis(kwargs, include_edits=include_edits)


def _install_fixture_routes(
    app,
    *,
    harness,
    proposer: P73ScriptedProposer,
    transport_state: dict[str, Any],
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
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
        User,
        Workspace,
    )
    from foundation.v3.composio_adapter import composio_user_id
    from foundation.v3.connection_broker import (
        ResourceGrantView,
        SelfServiceConnectionView,
    )

    def _safe_state() -> dict[str, Any]:
        with app.state.database() as db:
            try:
                pg_version = db.execute(text("SELECT version()")).scalar_one()
            except Exception:
                pg_version = None
            try:
                revisions = list(
                    db.execute(
                        text("SELECT version_num FROM alembic_version")
                    ).scalars().all()
                )
            except Exception:
                revisions = None
        ops = [entry.get("op") for entry in harness.requests]
        session_calls = list(transport_state["session_calls"])
        return {
            "worker_name": worker_name,
            "pid": os.getpid(),
            "port": port,
            "evidence_mode": getattr(app.state, "workflow_evidence_mode", None),
            "write_execution_enabled": False,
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
                "commits": sorted(harness.commits),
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
                        "user_id": acct.get("user_id"),
                        "repositories": acct.get("repositories"),
                    }
                    for acct_id, acct in sorted(transport_state["accounts"].items())
                ],
                "session_count": len(transport_state["sessions"]),
                "session_ids": sorted(transport_state["sessions"]),
                "session_call_count": len(session_calls),
                "session_calls": session_calls,
                "tool_call_count": len(transport_state["tool_calls"]),
                "tool_calls": list(transport_state["tool_calls"]),
                "request_count": len(transport_state["requests"]),
            },
            "control": dict(control),
            "lease_seconds": getattr(app.state, "workflow_lease_seconds", None),
            "pg_version": pg_version,
            "schema_revisions": revisions,
            "live_provider_calls": False,
        }

    @app.get("/__p7_3_fixture/state")
    def fixture_state():
        return _safe_state()

    @app.post("/__p7_3_fixture/config")
    def fixture_config(body: Annotated[dict[str, Any], Body(default_factory=dict)]):
        if "fail_next" in body:
            control["fail_next"] = bool(body["fail_next"])
        if "proposer_delay_seconds" in body:
            control["proposer_delay_seconds"] = max(
                0.0, float(body["proposer_delay_seconds"])
            )
        if "lease_seconds" in body:
            app.state.workflow_lease_seconds = max(1, int(body["lease_seconds"]))
        if "include_edits" in body:
            control["include_edits"] = bool(body["include_edits"])
        return {
            "control": dict(control),
            "lease_seconds": getattr(app.state, "workflow_lease_seconds", None),
        }

    @app.post("/__p7_3_fixture/bind-managed")
    def fixture_bind_managed(body: Annotated[dict[str, Any], Body(default_factory=dict)]):
        workspace_id = str(body.get("workspace_id") or "").strip()
        project_id = str(body.get("project_id") or "").strip()
        if not workspace_id or not project_id:
            raise HTTPException(422, "workspace_id and project_id are required.")
        requested_owner = body.get("user_id")
        now = int(time.time())
        res_id = f"github-repository:managed:{harness.repository_id}"
        grant_id = f"{GRANT_ID_PREFIX}_{harness.repository_id}"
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

            conn = db.get(SelfServiceConnectionRecord, CONN_ID)
            if conn is not None:
                if conn.workspace_id != workspace_id:
                    raise HTTPException(409, "Connection belongs to another workspace.")
                account_id = str(conn.credential_ref or ACCOUNT_ID)
                owner_id = conn.owner_id
            else:
                account_id = ACCOUNT_ID
                view = SelfServiceConnectionView(
                    connection_id=CONN_ID,
                    workspace_id=workspace_id,
                    owner_id=owner_id,
                    provider_id="github",
                    ownership_scope="PERSONAL",
                    auth_strategy="composio_managed",
                    display_name=f"GitHub ({CONN_ID})",
                    external_account_id="gh_acct_p73",
                    credential_ref=account_id,
                    status="CONNECTED",
                    health_status="healthy",
                    verified_at=str(now),
                    revision=1,
                )
                db.add(
                    SelfServiceConnectionRecord(
                        id=CONN_ID,
                        workspace_id=workspace_id,
                        owner_id=owner_id,
                        provider_id="github",
                        ownership_scope="PERSONAL",
                        credential_ref=account_id,
                        status="CONNECTED",
                        revision=1,
                        connection_json=view.model_dump_json(),
                        updated_at=now,
                    )
                )
                db.flush()

            grant = db.get(ResourceGrantRecord, grant_id)
            if grant is None:
                gview = ResourceGrantView(
                    grant_id=grant_id,
                    connection_id=CONN_ID,
                    workspace_id=workspace_id,
                    actor_id=owner_id,
                    provider_id="github",
                    resource_id=res_id,
                    resource_label=harness.full_name,
                    permitted_operations=["github.account.repository.read"],
                    status="ACTIVE",
                    subject_scope="USER",
                    granted_by=owner_id,
                )
                db.add(
                    ResourceGrantRecord(
                        id=gview.grant_id,
                        connection_id=CONN_ID,
                        workspace_id=workspace_id,
                        actor_id=owner_id,
                        resource_id=res_id,
                        status="ACTIVE",
                        grant_json=gview.model_dump_json(),
                        updated_at=now,
                    )
                )
                db.flush()
            elif grant.workspace_id != workspace_id:
                raise HTTPException(409, "Grant belongs to another workspace.")

            repo = db.get(Repository, REPO_RECORD_ID)
            if repo is None:
                repo = Repository(
                    id=REPO_RECORD_ID,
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

            source = db.get(ProjectSourceRecord, SOURCE_ID)
            if source is None:
                source = ProjectSourceRecord(
                    id=SOURCE_ID,
                    project_id=project_id,
                    workspace_id=workspace_id,
                    source_type="github_account_repository",
                    label=harness.full_name,
                    provider="github",
                    commit_sha=head,
                    connection_id=CONN_ID,
                    resource_id=res_id,
                    local_grant_id=None,
                    snapshot_json="[]",
                    maturity="T3",
                    stale=False,
                    created_at=now,
                    updated_at=now,
                )
                db.add(source)
                db.flush()
            elif source.workspace_id != workspace_id or source.project_id != project_id:
                raise HTTPException(409, "Project source record scope mismatch.")
            project = db.get(Project, project_id)
            project.active_source_id = source.id
            project.updated_at = now
            db.commit()
            repo_record_id = repo.id
            source_record_id = source.id
            source_type = source.source_type

        transport_state["accounts"][account_id] = {
            "connected_account_id": account_id,
            "user_id": composio_user_id(workspace_id, owner_id),
            "toolkit": {"slug": "github"},
            "status": "ACTIVE",
            "external_account_id": "gh_acct_p73",
            "display_name": "p73-closure-account",
            "repositories": [
                {"repository_id": harness.repository_id, "full_name": harness.full_name}
            ],
        }
        return {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "repository_record_id": repo_record_id,
            "source_id": source_record_id,
            "connection_id": CONN_ID,
            "grant_id": grant_id,
            "github_repository_id": harness.repository_id,
            "installation_id": harness.installation_id,
            "full_name": harness.full_name,
            "head_commit": head,
            "source_type": source_type,
        }

    @app.post("/__p7_3_fixture/add-member")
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
    database_url = os.environ.get("P73_DATABASE_URL") or os.environ.get(
        "MERCURIVOPS_DATABASE", ""
    )
    source_root = os.environ.get("P73_SOURCE_ROOT", "")
    harness_head = os.environ.get("P73_HARNESS_HEAD", "")
    workspace_base = os.environ.get("P73_WORKSPACE_BASE", "")
    if not database_url or not source_root or not harness_head or not workspace_base:
        raise RuntimeError(
            "P73_DATABASE_URL, P73_SOURCE_ROOT, P73_HARNESS_HEAD, and "
            "P73_WORKSPACE_BASE are required."
        )
    if not database_url.startswith("postgresql"):
        raise RuntimeError("P7.3 closure server requires isolated PostgreSQL.")
    port = int(os.environ.get("P73_PORT", "8100"))
    worker_name = os.environ.get("P73_WORKER_NAME", "worker")
    lease_seconds = max(1, int(os.environ.get("P73_LEASE_SECONDS", "300")))
    proposer_delay = max(
        0.0, float(os.environ.get("P73_PROPOSER_DELAY_SECONDS", "0"))
    )
    fixtures_enabled = os.environ.get("P73_ENABLE_FIXTURES") == "1"

    _clean_provider_environment()
    os.environ["MERCURIVOPS_PERSISTENCE_MODE"] = "test"
    os.environ["MERCURIVOPS_AUTH_METHODS"] = "local"
    os.environ["MERCURIVOPS_WEB_ORIGIN"] = "http://127.0.0.1:3100"
    os.environ["MERCURIVOPS_DATABASE"] = database_url
    os.environ["MERCURIVOPS_PUBLIC_API"] = f"http://127.0.0.1:{port}"
    os.environ.setdefault("GITHUB_WEBHOOK_SECRET", "p73-local-webhook-secret")
    os.environ.setdefault(
        "MERCURIVOPS_LOCAL_VAULT_DIR", str(Path(workspace_base) / "vault")
    )
    if not os.environ.get("MERCURIVOPS_ENCRYPTION_KEY"):
        from cryptography.fernet import Fernet

        os.environ["MERCURIVOPS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    scripts_dir = str(Path(sys.executable).parent)
    os.environ["PATH"] = scripts_dir + os.pathsep + os.environ.get("PATH", "")

    Path(workspace_base).mkdir(parents=True, exist_ok=True)
    Path(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"]).mkdir(parents=True, exist_ok=True)

    import uvicorn

    from foundation import app as application

    harness = make_harness(harness_head)
    transport, transport_state = build_p73_transport(
        repo_full_name=harness.full_name,
        repository_id=harness.repository_id,
        head=harness_head,
    )
    control: dict[str, Any] = {
        "fail_next": False,
        "proposer_delay_seconds": proposer_delay,
        "include_edits": os.environ.get("P73_INCLUDE_EDITS", "1") == "1",
    }
    proposer = P73ScriptedProposer(control)

    app = application.create_app(database_url=database_url)
    from support_m40a_validation import attach_test_only_validation_backend

    attach_test_only_validation_backend(app)
    app.state.workflow_evidence_mode = "managed_investigation"
    app.state.github_harness = harness
    app.state.workflow_proposer_factory = lambda **kwargs: proposer
    app.state.workflow_source_resolver = lambda **kwargs: Path(source_root)
    app.state.workflow_workspace_base_dir = Path(workspace_base)
    app.state.workflow_lease_seconds = lease_seconds
    app.state.composio_transport = transport

    if fixtures_enabled:
        _install_fixture_routes(
            app,
            harness=harness,
            proposer=proposer,
            transport_state=transport_state,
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
                "event": "p73_closure_worker_started",
                "worker": worker_name,
                "pid": os.getpid(),
                "port": port,
                "database": database_name,
                "fixtures_enabled": fixtures_enabled,
                "evidence_mode": "managed_investigation",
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
