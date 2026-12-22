"""Offline fixtures and helpers for M41 Unified Chat Execution Harness tests.

Everything here is local, deterministic and fixture-only. No live model,
Composio, GitHub or other provider is contacted.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

RAW_LOG_SECRET = "ghp_supersecrettest1234567890"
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

MANAGED_GITHUB_READ_SLUGS = {
    "GITHUB_GET_A_REPOSITORY",
    "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    "GITHUB_GET_A_COMMIT",
    "GITHUB_GET_REPOSITORY_CONTENT",
    "GITHUB_LIST_PULL_REQUESTS",
}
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

CI_QUESTION = (
    "Investigate the failing GitHub Actions CI workflow run and diagnose why the "
    "tests are failing. Prepare a minimal verified fix."
)


def write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def make_git_repo(root: Path, *, email: str = "m41@example.test") -> tuple[Path, str]:
    from p7_3_closure_server import BUGGY_CALCULATOR, TEST_CALCULATOR

    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    write_lf(repo / "calculator.py", BUGGY_CALCULATOR)
    write_lf(repo / "test_calculator.py", TEST_CALCULATOR)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", email], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "M41 Fixture"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    return repo, head


def wrap_transport(transport, state: dict[str, Any], *, repo_full_name: str, repository_id: int):
    """Wrap the P7.3 fixture transport with managed link/revoke endpoints."""
    import httpx

    base_handler = transport.handler
    state.setdefault("revoked_accounts", set())
    state.setdefault("link_calls", [])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "POST" and path.endswith("/connected_accounts/link"):
            body = json.loads(request.read().decode("utf-8") or "{}")
            acc_id = f"ca_m41_{len(state['accounts']) + 1}"
            state["accounts"][acc_id] = {
                "connected_account_id": acc_id,
                "user_id": body.get("user_id"),
                "toolkit": {"slug": body.get("toolkit") or "github"},
                "status": "ACTIVE",
                "external_account_id": "gh_acct_p73",
                "display_name": "m41-fixture-account",
                "repositories": [{"repository_id": repository_id, "full_name": repo_full_name}],
            }
            state["link_calls"].append({"account_id": acc_id, "callback_url": body.get("callback_url")})
            return httpx.Response(200, json={
                "connected_account_id": acc_id,
                "redirect_url": f"https://backend.composio.dev/connect/{acc_id}?callback={body.get('callback_url')}",
            })
        if method == "POST" and "/connected_accounts/" in path and path.endswith("/revoke"):
            acc_id = path.rsplit("/", 2)[-2]
            state["revoked_accounts"].add(acc_id)
            if acc_id in state["accounts"]:
                state["accounts"][acc_id]["status"] = "REVOKED"
            return httpx.Response(200, json={"status": "REVOKED", "connected_account_id": acc_id})
        if method == "DELETE" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            state["revoked_accounts"].add(acc_id)
            if acc_id in state["accounts"]:
                state["accounts"][acc_id]["status"] = "REVOKED"
            return httpx.Response(204)
        if method == "GET" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            acc = state["accounts"].get(acc_id)
            if acc is not None and acc_id in state["revoked_accounts"]:
                return httpx.Response(200, json={**acc, "status": "REVOKED"})
        return base_handler(request)

    from foundation.v3.composio_adapter import register_approved_fixture_transport

    return register_approved_fixture_transport(httpx.MockTransport(handler))


def clean_env(monkeypatch, tmp_path: Path) -> None:
    from cryptography.fernet import Fernet

    for key in PROVIDER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "development")
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "m41-fixture-webhook-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    scripts = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", scripts + os.pathsep + os.environ.get("PATH", ""))


def _apply_state(env: Any, app: Any) -> None:
    app.state.workflow_evidence_mode = "managed_investigation"
    app.state.github_harness = env.harness
    app.state.workflow_proposer_factory = lambda **kwargs: env.proposer
    app.state.workflow_source_resolver = lambda **kwargs: env.repo
    app.state.workflow_workspace_base_dir = env.tmp_path / "ws"
    app.state.workflow_lease_seconds = 300
    app.state.composio_transport = env.transport


def make_m41_env(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    """Create a complete offline app + fixture repository + transport."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if str(REPO_ROOT / "tests") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "tests"))
    clean_env(monkeypatch, tmp_path)
    from p7_3_closure_server import P73ScriptedProposer, build_p73_transport, make_harness
    from support_m40a_validation import attach_test_only_validation_backend

    from foundation import app as application

    repo, head = make_git_repo(tmp_path)
    harness = make_harness(head)
    raw_transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    transport = wrap_transport(
        raw_transport, state, repo_full_name=harness.full_name, repository_id=harness.repository_id
    )
    control = {"fail_next": False, "proposer_delay_seconds": 0.0, "include_edits": True}
    proposer = P73ScriptedProposer(control)
    db_path = tmp_path / "m41.sqlite3"
    app = application.create_app(database_url=f"sqlite:///{db_path.as_posix()}")
    attach_test_only_validation_backend(app)
    env = SimpleNamespace(
        app=app,
        application=application,
        tmp_path=tmp_path,
        db_path=db_path,
        repo=repo,
        head=head,
        harness=harness,
        transport=transport,
        state=state,
        control=control,
        proposer=proposer,
    )
    _apply_state(env, app)
    return env


def restart_app(env: SimpleNamespace) -> Any:
    """Simulate a backend process restart on the same SQLite database."""
    from support_m40a_validation import attach_test_only_validation_backend

    from foundation import app as application

    app = application.create_app(database_url=f"sqlite:///{env.db_path.as_posix()}")
    attach_test_only_validation_backend(app)
    _apply_state(env, app)
    env.app = app
    return app


def new_client(env_or_app: Any, *, headers: dict[str, str] | None = None):
    from fastapi.testclient import TestClient

    from foundation import app as application

    app = getattr(env_or_app, "app", env_or_app)
    merged = {"Origin": application.ORIGIN}
    if headers:
        merged.update(headers)
    return TestClient(app, headers=merged, raise_server_exceptions=False)


def attach_csrf(client) -> None:
    csrf = client.cookies.get("mercurivops_csrf", "")
    if csrf:
        client.headers["x-csrf-token"] = csrf


def register(client, *, email: str, workspace_name: str, configure_local: bool = True) -> dict[str, Any]:
    password = "Password123!aA"
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201, reg.text
    attach_csrf(client)
    me = client.get("/me")
    assert me.status_code == 200, me.text
    user_id = me.json()["id"]
    ws = client.post("/workspaces", json={"name": workspace_name})
    assert ws.status_code == 201, ws.text
    wid = ws.json()["id"]
    if configure_local:
        model = client.put(f"/api/v1/workspaces/{wid}/model", json={"provider": "local"})
        assert model.status_code == 200, model.text
    return {
        "user_id": user_id,
        "workspace_id": wid,
        "email": email,
        "password": password,
        "csrf": client.headers.get("x-csrf-token", ""),
    }


def login_and_workspace(client, *, email: str, password: str, workspace_id: str) -> dict[str, Any]:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    attach_csrf(client)
    me = client.get("/me")
    assert me.status_code == 200, me.text
    return {"user_id": me.json()["id"], "workspace_id": workspace_id}


def create_project(client, workspace_id: str, name: str = "M41 Project") -> str:
    res = client.post(f"/api/v1/workspaces/{workspace_id}/projects", json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def deterministic_thread_id(workspace_id: str, user_id: str, conversation_id: str) -> str:
    return hashlib.sha256(f"{workspace_id}:{user_id}:{conversation_id}".encode()).hexdigest()


def managed_connection_id(workspace_id: str, user_id: str, external_account_id: str = "gh_acct_p73",
                          toolkit: str = "github") -> str:
    return "conn_cmp_" + hashlib.sha256(
        f"{workspace_id}:{user_id}:{toolkit}:{external_account_id}".encode()
    ).hexdigest()[:20]


def seed_managed_project(
    app: Any,
    *,
    workspace_id: str,
    project_id: str,
    user_id: str,
    env: SimpleNamespace,
    connected: bool = True,
    granted: bool = True,
    commit_sha: str | None = None,
    external_account_id: str = "gh_acct_p73",
    transport_account: str = "ca_seeded_account",
    connection_id: str | None = None,
    grant_id: str | None = None,
    source_id: str = "src_uch",
    repo_record_id: str = "repo_uch",
    label: str | None = None,
) -> dict[str, Any]:
    """Seed a managed GitHub project source (optionally pending/connected/granted)."""
    from foundation.store import (
        Project,
        ProjectSourceRecord,
        Repository,
        ResourceGrantRecord,
        SelfServiceConnectionRecord,
    )
    from foundation.v3.composio_adapter import composio_user_id
    from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView

    harness = env.harness
    head = commit_sha or env.head
    full_name = label or harness.full_name
    res_id = f"github-repository:managed:{harness.repository_id}"
    conn_id = connection_id or managed_connection_id(
        workspace_id, user_id, external_account_id=external_account_id
    )
    grant_id = grant_id or f"rg_uch_{harness.repository_id}"
    now_ts = int(time.time())
    with app.state.database.begin() as db:
        if connected:
            view = SelfServiceConnectionView(
                connection_id=conn_id, workspace_id=workspace_id, owner_id=user_id,
                provider_id="github", ownership_scope="PERSONAL",
                auth_strategy="composio_managed", display_name="GitHub (m41 fixture)",
                external_account_id=external_account_id, credential_ref=transport_account,
                status="CONNECTED", health_status="healthy", verified_at=str(now_ts), revision=1,
            )
            db.add(SelfServiceConnectionRecord(
                id=conn_id, workspace_id=workspace_id, owner_id=user_id, provider_id="github",
                ownership_scope="PERSONAL", credential_ref=transport_account, status="CONNECTED",
                revision=1, connection_json=view.model_dump_json(), updated_at=now_ts,
            ))
            db.flush()
        if connected and granted:
            gview = ResourceGrantView(
                grant_id=grant_id, connection_id=conn_id, workspace_id=workspace_id,
                actor_id=user_id, provider_id="github", resource_id=res_id,
                resource_label=full_name, permitted_operations=["github.account.repository.read"],
                status="ACTIVE", subject_scope="USER", granted_by=user_id,
            )
            db.add(ResourceGrantRecord(
                id=gview.grant_id, connection_id=conn_id, workspace_id=workspace_id,
                actor_id=user_id, resource_id=res_id, status="ACTIVE",
                grant_json=gview.model_dump_json(), updated_at=now_ts,
            ))
            db.flush()
        db.add(Repository(
            id=repo_record_id, workspace_id=workspace_id, connected_by=user_id,
            github_id=harness.repository_id, installation_id=harness.installation_id,
            name=full_name, revoked=False, commit=head, head_epoch=0,
            needs_index=False, partial_index=False,
        ))
        db.flush()
        db.add(ProjectSourceRecord(
            id=source_id, project_id=project_id, workspace_id=workspace_id,
            source_type="github_account_repository", label=full_name, provider="github",
            commit_sha=head, connection_id=conn_id, resource_id=res_id,
            snapshot_json="[]", maturity="T3", stale=False, created_at=now_ts, updated_at=now_ts,
        ))
        db.flush()
        project = db.get(Project, project_id)
        project.active_source_id = source_id
        project.updated_at = now_ts
    if connected:
        env.state["accounts"][transport_account] = {
            "connected_account_id": transport_account,
            "user_id": composio_user_id(workspace_id, user_id),
            "toolkit": {"slug": "github"},
            "status": "ACTIVE",
            "external_account_id": external_account_id,
            "display_name": "m41-seeded-account",
            "repositories": [{"repository_id": harness.repository_id, "full_name": full_name}],
        }
    return {
        "connection_id": conn_id,
        "resource_id": res_id,
        "grant_id": grant_id if (connected and granted) else None,
        "source_id": source_id,
        "repo_record_id": repo_record_id,
        "full_name": full_name,
        "head": head,
        "external_account_id": external_account_id,
        "transport_account": transport_account,
    }


def seed_local_project(
    app: Any,
    *,
    workspace_id: str,
    project_id: str,
    commit_sha: str,
    snapshot_docs: list[dict[str, str]],
    label: str = "sandbox/local-repo",
    source_id: str = "src_local_uch",
) -> str:
    from foundation.store import Project, ProjectSourceRecord

    now_ts = int(time.time())
    with app.state.database.begin() as db:
        source = ProjectSourceRecord(
            id=source_id, project_id=project_id, workspace_id=workspace_id,
            source_type="git_repository", label=label, provider="github",
            commit_sha=commit_sha, connection_id=None, resource_id=None,
            snapshot_json=json.dumps(snapshot_docs), maturity="T3", stale=False,
            created_at=now_ts, updated_at=now_ts,
        )
        db.add(source)
        db.flush()
        project = db.get(Project, project_id)
        project.active_source_id = source_id
        project.updated_at = now_ts
    return source_id


def update_local_project_source(
    app: Any,
    *,
    source_id: str,
    commit_sha: str,
    snapshot_docs: list[dict[str, str]],
) -> None:
    from foundation.store import ProjectSourceRecord

    with app.state.database.begin() as db:
        source = db.get(ProjectSourceRecord, source_id)
        assert source is not None
        source.commit_sha = commit_sha
        source.snapshot_json = json.dumps(snapshot_docs)
        source.updated_at = int(time.time())


def collect_sse(client, method: str, path: str, **kwargs) -> tuple[int, str, list[tuple[str, Any]]]:
    events: list[tuple[str, Any]] = []
    with client.stream(method, path, **kwargs) as resp:
        if resp.status_code != 200:
            return resp.status_code, resp.read().decode("utf-8", "replace"), events
        label = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                label = line[7:].strip()
            elif line.startswith("data: "):
                raw = line[6:]
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = raw
                events.append((label or "message", parsed))
    return 200, "", events


def run_chat(client, workspace_id: str, payload: dict[str, Any], *, headers: dict[str, str] | None = None) -> dict[str, Any]:
    status_code, error_text, events = collect_sse(
        client, "POST", f"/api/v1/workspaces/{workspace_id}/chat", json=payload, headers=headers
    )
    metas = [data for label, data in events if label == "meta" and isinstance(data, dict)]
    meta = metas[-1] if metas else {}
    answer = "".join(str(data) for label, data in events if label == "delta")
    runtime_events = [data for label, data in events if label == "runtime" and isinstance(data, dict)]
    workflow_results = [data for label, data in events if label == "workflow" and isinstance(data, dict)]
    plans = [data for label, data in events if label == "plan" and isinstance(data, dict)]
    verification = next((data for label, data in events if label == "verification" and isinstance(data, dict)), None)
    interrupt = next((data for label, data in events if label == "interrupt" and isinstance(data, dict)), None)
    done = next((data for label, data in reversed(events) if label == "done" and isinstance(data, dict)), None)
    errors = [data for label, data in events if label == "error"]
    return {
        "status_code": status_code,
        "error_text": error_text,
        "events": events,
        "meta": meta,
        "answer": answer,
        "runtime_events": runtime_events,
        "workflow_results": workflow_results,
        "plans": plans,
        "verification": verification,
        "interrupt": interrupt,
        "done": done,
        "errors": errors,
        "raw_json": json.dumps(events, default=str),
    }


def runtime_types(result: dict[str, Any]) -> list[str]:
    return [str(item.get("type")) for item in result.get("runtime_events") or [] if isinstance(item, dict)]


def find_runtime_event(result: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for item in result.get("runtime_events") or []:
        if isinstance(item, dict) and item.get("type") == kind:
            return item
    return None


def interrupt_payload(result: dict[str, Any]) -> dict[str, Any]:
    data = result.get("interrupt") or {}
    payload = data.get("payload") if isinstance(data, dict) else None
    return payload if isinstance(payload, dict) else {}


def get_run_events(client, workspace_id: str, conversation_id: str, run_id: str, *, after: int = 0):
    return client.get(
        f"/api/v1/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/events",
        params={"after": after},
    )


def check(name: str) -> dict[str, Any]:
    return {"name": name}


def checks_by_name(checks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(item.get("name")): item for item in checks or [] if isinstance(item, dict)}
