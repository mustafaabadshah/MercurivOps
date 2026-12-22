"""Bounded P7.3 validation-closure tests (offline, local disposable PostgreSQL).

Covers the two Python-side closure items:
1. Isolated PostgreSQL persistence, restart recovery, idempotency, decision-only
   approval/rejection, audit-chain integrity, tenant isolation/authorization,
   and zero provider writes for the P7.3 read-only CI investigation path.
2. Focused offline verification of the corrected production managed-credential
   path without the test harness: read-only workflow context resolves the
   authorized Composio managed session path (never the vault broker) and keeps
   dispatch/write authority denied. Corrected evidence is written under
   artifacts/p7/p7_3_corrections/ so historical P7.3 closure evidence is preserved.

No live Composio, GitHub, or model provider calls are made. Reports/evidence
never include database connection strings or credentials.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor  # noqa: F401 - kept for parity
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql as psql_sql
from sqlalchemy import select, text

from foundation.store import (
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
    database,
)
from foundation.v3.ci_investigation import (
    CAPABILITY_GAP_CI_JOB_LOGS,
    COMPOSIO_SOURCE,
    MANAGED_EVIDENCE_MODE,
    M50_SOURCE,
)
from foundation.v3.composio_adapter import ALLOWED_GITHUB_READ_TOOLS, composio_user_id
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView
from foundation.v3.engineering_workflow import DEFAULT_APPROVAL_OPERATIONS
from foundation.v3.github_engineering import StatefulGitHubHarness
from foundation.persistence import SCHEMA_REVISION, require_revision, validate_schema
from services.migrate_database import upgrade

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = REPO_ROOT / "artifacts" / "p7" / "p7_3_closure"
ORIGIN_WEB = "http://127.0.0.1:3100"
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
FAILED_RUN_ID = 9_007_199_254_741_001
JOB_ID = 9_007_199_254_742_001
SUCCESS_RUN_ID = 7002
CONN_ID = "conn_p73_closure"
ACCOUNT_ID = f"ca_{CONN_ID}"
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


def _write_evidence(name: str, payload: dict) -> Path:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / name
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _dsn(engine) -> str:
    return engine.url.render_as_string(hide_password=False).replace(
        "postgresql+psycopg://", "postgresql://", 1
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_lf(path: Path, text_value: str) -> None:
    path.write_bytes(text_value.encode("utf-8"))


def _make_git_repo(base: Path, name: str = "repo") -> tuple[Path, str]:
    repo = base / name
    if repo.exists():
        import shutil

        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    _write_lf(repo / "calculator.py", BUGGY_CALCULATOR)
    _write_lf(repo / "test_calculator.py", TEST_CALCULATOR)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "p73-closure@example.test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "P7.3 Closure Fixture"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial fixture"],
        check=True,
        capture_output=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return repo, head


def _make_harness(head: str) -> StatefulGitHubHarness:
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


class WorkerHandle:
    def __init__(
        self,
        *,
        name: str,
        port: int,
        pg_url: str,
        source_root: Path,
        head: str,
        workspace_base: Path,
        encryption_key: str,
        log_path: Path,
        lease_seconds: int = 300,
        proposer_delay: float = 0.0,
    ) -> None:
        self.name = name
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self.log_path = log_path
        env = dict(os.environ)
        for key in (
            "MERCURIVOPS_TEST_POSTGRES",
            "MERCURIVOPS_DATABASE",
            "MERCURIVOPS_PERSISTENCE_MODE",
            "MERCURIVOPS_WEB_ORIGIN",
            "MERCURIVOPS_AUTH_METHODS",
            "MERCURIVOPS_ENCRYPTION_KEY",
            "COMPOSIO_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GITHUB_TOKEN",
            "GH_TOKEN",
        ):
            env.pop(key, None)
        env["PYTHONPATH"] = str(REPO_ROOT)
        env["P73_DATABASE_URL"] = pg_url
        env["P73_PORT"] = str(port)
        env["P73_WORKER_NAME"] = name
        env["P73_SOURCE_ROOT"] = str(source_root)
        env["P73_HARNESS_HEAD"] = head
        env["P73_WORKSPACE_BASE"] = str(workspace_base)
        env["P73_ENABLE_FIXTURES"] = "1"
        env["P73_LEASE_SECONDS"] = str(lease_seconds)
        env["P73_PROPOSER_DELAY_SECONDS"] = str(proposer_delay)
        env["P73_INCLUDE_EDITS"] = "1"
        env["MERCURIVOPS_ENCRYPTION_KEY"] = encryption_key
        env["MERCURIVOPS_LOCAL_VAULT_DIR"] = str(workspace_base / "vault")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_file = open(log_path, "w", encoding="utf-8")
        self.started_at = time.perf_counter()
        self.proc = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "tests" / "p7_3_closure_server.py")],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
        )
        self.pid = self.proc.pid
        self._exit_code: int | None = None
        self._stopped_at: float | None = None
        try:
            self._wait_ready()
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
            raise
        self.startup_seconds = round(time.perf_counter() - self.started_at, 3)
        server_pid = self.proc.pid
        try:
            state_response = httpx.get(
                self.base_url + "/__p7_3_fixture/state", timeout=10
            )
            if state_response.status_code == 200:
                reported = state_response.json().get("pid")
                if isinstance(reported, int):
                    server_pid = reported
        except Exception:
            pass
        self.pid = server_pid

    def _wait_ready(self, timeout: float = 120.0) -> None:
        deadline = time.monotonic() + timeout
        last_error = ""
        with httpx.Client(timeout=2.0, trust_env=False) as probe:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    self.log_file.flush()
                    tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                    raise RuntimeError(
                        f"Worker {self.name} exited early ({self.proc.returncode}): {tail}"
                    )
                try:
                    response = probe.get(self.base_url + "/health")
                    if response.status_code == 200:
                        return
                    last_error = f"HTTP {response.status_code}"
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(0.25)
        self.log_file.flush()
        tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(
            f"Worker {self.name} did not become ready at {self.base_url}: "
            f"{last_error}; log tail: {tail}"
        )

    def state(self) -> dict:
        response = httpx.get(self.base_url + "/__p7_3_fixture/state", timeout=10)
        assert response.status_code == 200, response.text
        return response.json()

    def stop(self, timeout: float = 20.0) -> dict:
        if self._exit_code is not None or self.proc.poll() is not None:
            if self._exit_code is None:
                self._exit_code = self.proc.wait(timeout=timeout)
            return {
                "worker": self.name,
                "pid": self.pid,
                "port": self.port,
                "exit_code": self._exit_code,
                "stop_seconds": self._stopped_at,
            }
        start = time.perf_counter()
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(self.pid), "/T", "/F"],
                capture_output=True,
                text=True,
            )
        try:
            self._exit_code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self._exit_code = self.proc.wait(timeout=timeout)
        self._stopped_at = round(time.perf_counter() - start, 3)
        self.log_file.flush()
        self.log_file.close()
        return {
            "worker": self.name,
            "pid": self.pid,
            "port": self.port,
            "exit_code": self._exit_code,
            "stop_seconds": self._stopped_at,
        }


def _client(base_url: str) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        headers={"Origin": ORIGIN_WEB},
        timeout=120.0,
    )


def _headers(client: httpx.Client) -> dict[str, str]:
    csrf = client.cookies.get("mercurivops_csrf", "")
    result = {"Origin": ORIGIN_WEB}
    if csrf:
        result["x-csrf-token"] = csrf
    return result


def _register_and_bootstrap(
    client: httpx.Client, *, email: str, password: str
) -> SimpleNamespace:
    register = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert register.status_code == 201, register.text
    me = client.get("/api/v1/me")
    assert me.status_code == 200, me.text
    user_id = me.json()["id"]
    ws = client.post(
        "/api/v1/workspaces",
        headers=_headers(client),
        json={"name": "P7.3 Closure PostgreSQL Workspace"},
    )
    assert ws.status_code == 201, ws.text
    ws_body = ws.json()
    ws_id = ws_body["id"]
    project = client.post(
        f"/api/v1/workspaces/{ws_id}/projects",
        headers=_headers(client),
        json={"name": "P7.3 Closure Calculator Project"},
    )
    assert project.status_code == 201, project.text
    return SimpleNamespace(
        user_id=user_id,
        ws_id=ws_id,
        org_id=ws_body.get("organization_id"),
        project_id=project.json()["id"],
        email=email,
        password=password,
    )


def _login(client: httpx.Client, email: str, password: str) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return _headers(client)


def _workflow_base(ctx: SimpleNamespace) -> str:
    return f"/api/v1/workspaces/{ctx.ws_id}/projects/{ctx.project_id}/workflows"


def _seed_managed_binding_sqlite(
    app,
    *,
    ctx: SimpleNamespace,
    harness: StatefulGitHubHarness,
    head: str,
) -> None:
    now = int(time.time())
    res_id = f"github-repository:managed:{harness.repository_id}"
    grant_id = f"rg_{CONN_ID}_{harness.repository_id}"
    with app.state.database() as db:
        view = SelfServiceConnectionView(
            connection_id=CONN_ID,
            workspace_id=ctx.ws_id,
            owner_id=ctx.user_id,
            provider_id="github",
            ownership_scope="PERSONAL",
            auth_strategy="composio_managed",
            display_name=f"GitHub ({CONN_ID})",
            external_account_id="gh_acct_p73",
            credential_ref=ACCOUNT_ID,
            status="CONNECTED",
            health_status="healthy",
            verified_at=str(now),
            revision=1,
        )
        db.add(
            SelfServiceConnectionRecord(
                id=CONN_ID,
                workspace_id=ctx.ws_id,
                owner_id=ctx.user_id,
                provider_id="github",
                ownership_scope="PERSONAL",
                credential_ref=ACCOUNT_ID,
                status="CONNECTED",
                revision=1,
                connection_json=view.model_dump_json(),
                updated_at=now,
            )
        )
        db.flush()
        gview = ResourceGrantView(
            grant_id=grant_id,
            connection_id=CONN_ID,
            workspace_id=ctx.ws_id,
            actor_id=ctx.user_id,
            provider_id="github",
            resource_id=res_id,
            resource_label=harness.full_name,
            permitted_operations=["github.account.repository.read"],
            status="ACTIVE",
            subject_scope="USER",
            granted_by=ctx.user_id,
        )
        db.add(
            ResourceGrantRecord(
                id=gview.grant_id,
                connection_id=CONN_ID,
                workspace_id=ctx.ws_id,
                actor_id=ctx.user_id,
                resource_id=res_id,
                status="ACTIVE",
                grant_json=gview.model_dump_json(),
                updated_at=now,
            )
        )
        repo = Repository(
            id="repo_p73_prod_path",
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
            id="src_p73_prod_path",
            project_id=ctx.project_id,
            workspace_id=ctx.ws_id,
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
        project = db.get(Project, ctx.project_id)
        project.active_source_id = source.id
        project.updated_at = now
        db.commit()


def test_p7_3_closure_postgres_persistence_restart_and_authorization(tmp_path):
    admin_url = os.getenv("MERCURIVOPS_TEST_POSTGRES")
    if not admin_url:
        pytest.skip("Requires authorized disposable PostgreSQL (MERCURIVOPS_TEST_POSTGRES).")

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    evidence: dict = {
        "gate": "P7.3 closure - PostgreSQL persistence, restart, authorization",
        "postgres": {
            "engine": "PostgreSQL (isolated disposable container)",
            "database_prefix": "mvo_p73_closure_",
            "distinct_from_original_p72_prefix": True,
        },
        "workers": [],
        "live_provider_calls": False,
        "zero_github_writes": False,
        "result": "FAIL_INCOMPLETE",
    }
    passed = False
    admin = None
    admin_dsn = ""
    db_name = None
    engine = None
    target_url = None
    worker1: WorkerHandle | None = None
    worker2: WorkerHandle | None = None
    clients: list[httpx.Client] = []
    cleanup: dict = {}

    try:
        admin, _admin_factory = database(admin_url)
        db_name = "mvo_p73_closure_" + uuid.uuid4().hex[:16]
        admin_dsn = (
            admin.url.render_as_string(hide_password=False)
            .replace("postgresql+psycopg://", "postgresql://", 1)
        )
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute(
                psql_sql.SQL("CREATE DATABASE {}").format(psql_sql.Identifier(db_name))
            )
        target_url = admin.url.set(database=db_name).render_as_string(
            hide_password=False
        )
        engine, _factory = database(target_url)

        upgrade(engine)
        dsn = _dsn(engine)
        with PostgresSaver.from_conn_string(dsn) as saver:
            saver.setup()
        with engine.connect() as connection:
            require_revision(connection)
            validate_schema(connection, Base.metadata)
            revisions = list(
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars().all()
            )
            pg_version = connection.execute(text("SELECT version()")).scalar_one()
            initial_runs = connection.execute(
                text("SELECT count(*) FROM engineering_workflow_runs")
            ).scalar_one()
            initial_events = connection.execute(
                text("SELECT count(*) FROM engineering_workflow_audit_events")
            ).scalar_one()
        assert revisions == [SCHEMA_REVISION] == ["m41_001"]
        assert initial_runs == 0
        assert initial_events == 0
        evidence["postgres"].update(
            {
                "pg_version": pg_version,
                "schema_revisions": revisions,
                "initial_row_counts": {"runs": initial_runs, "events": initial_events},
            }
        )

        repo, head = _make_git_repo(tmp_path)
        workspace_base = tmp_path / "exec_ws"
        encryption_key = Fernet.generate_key().decode()
        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)

        worker1 = WorkerHandle(
            name="closure-pg-worker-1",
            port=_free_port(),
            pg_url=target_url,
            source_root=repo,
            head=head,
            workspace_base=workspace_base,
            encryption_key=encryption_key,
            log_path=log_dir / "worker1.log",
        )
        evidence["workers"].append(
            {
                "worker": worker1.name,
                "role": "before_restart",
                "startup_seconds": worker1.startup_seconds,
                "pid": worker1.pid,
                "port": worker1.port,
            }
        )
        state1_start = worker1.state()
        assert state1_start["evidence_mode"] == MANAGED_EVIDENCE_MODE
        assert state1_start["live_provider_calls"] is False
        assert state1_start["write_execution_enabled"] is False
        assert state1_start["proposer"]["describe"]["live_calls"] is False

        client1 = _client(worker1.base_url)
        clients.append(client1)
        email = f"p73-closure-{uuid.uuid4().hex[:10]}@example.test"
        password = "P73-Closure-" + uuid.uuid4().hex + "!a1"
        ctx = _register_and_bootstrap(client1, email=email, password=password)
        owner_headers1 = _headers(client1)

        bind1 = client1.post(
            "/__p7_3_fixture/bind-managed",
            headers=owner_headers1,
            json={"workspace_id": ctx.ws_id, "project_id": ctx.project_id},
        )
        assert bind1.status_code == 200, bind1.text
        binding = bind1.json()
        assert binding["full_name"] == "sandbox/example-api"
        assert binding["head_commit"] == head
        assert binding["source_type"] == "github_account_repository"

        wf_base = _workflow_base(ctx)
        runs = client1.get(
            f"{wf_base}/runs",
            headers=owner_headers1,
        )
        assert runs.status_code == 200, runs.text
        runs_body = runs.json()
        assert runs_body["source"] == COMPOSIO_SOURCE
        assert runs_body["evidence_mode"] == MANAGED_EVIDENCE_MODE
        assert runs_body["write_execution_enabled"] is False
        assert runs_body["total_failed_runs"] == 1
        assert len(runs_body["runs"]) == 1
        listed = runs_body["runs"][0]
        assert listed["id"] == str(FAILED_RUN_ID)
        assert listed["id_text"] == str(FAILED_RUN_ID)
        assert listed["conclusion"] == "failure"
        assert runs_body["provenance"]["tools_used"] == [
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
        ]
        assert runs_body["provenance"]["execution_mode"] == "session"
        assert runs_body["provenance"]["fallback_allowed"] is False
        assert runs_body["provenance"]["bypass_allowed"] is False

        request_body = {
            "objective": "Investigate the failing CI test and prepare a minimal verified fix",
            "run_id": str(FAILED_RUN_ID),
            "evidence_paths": ["calculator.py", "test_calculator.py"],
        }
        start_headers = {**owner_headers1, "Idempotency-Key": "p73-closure-pg-1"}
        started = client1.post(wf_base, headers=start_headers, json=request_body)
        assert started.status_code == 201, started.text
        body = started.json()
        wf_id = body["workflow_id"]
        assert body["status"] == "AWAITING_APPROVAL"
        assert body["contract_version"] == "p7.3"
        assert body["write_execution_enabled"] is False
        assert body["write_execution"]["enabled"] is False

        evidence_body = body["evidence"]
        assert evidence_body["source"] == COMPOSIO_SOURCE
        assert evidence_body["retrieval_source"] == COMPOSIO_SOURCE
        provenance = evidence_body["provenance"]
        assert provenance["managed_capability_used"] is True
        assert provenance["managed_execute_called"] is True
        assert provenance["evidence_mode"] == MANAGED_EVIDENCE_MODE
        assert provenance["evidence_retrieved_via"] == COMPOSIO_SOURCE
        managed_prov = provenance["composio_managed"]
        assert managed_prov["used"] is True
        assert managed_prov["allowlist_unchanged"] is True
        assert managed_prov["fallback_allowed"] is False
        assert managed_prov["bypass_allowed"] is False
        assert managed_prov["execution_mode"] == "session"
        assert managed_prov["tool_call_count"] >= 6
        assert set(managed_prov["tools_used"]) <= EXPECTED_TOOLS
        for required_tool in (
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
            "GITHUB_GET_A_COMMIT",
            "GITHUB_GET_REPOSITORY_CONTENT",
        ):
            assert required_tool in managed_prov["tools_used"]
        assert managed_prov["session_ids"]
        assert all(
            sid.startswith("csess_p73_closure_") for sid in managed_prov["session_ids"]
        )

        m50_prov = provenance["m50_github_engine"]
        assert m50_prov["used"] is True
        assert m50_prov["source"] == M50_SOURCE
        assert m50_prov["operations_used"] == ["read_logs"]
        assert m50_prov["log_available"] is True
        assert m50_prov["fallback_allowed"] is False
        assert m50_prov["bypass_allowed"] is False
        assert m50_prov["capability_gap_code"] == CAPABILITY_GAP_CI_JOB_LOGS
        assert provenance["capability_gap_codes"] == [CAPABILITY_GAP_CI_JOB_LOGS]

        assert evidence_body["failing_run"]["id"] == str(FAILED_RUN_ID)
        assert evidence_body["failing_run"]["retrieved_via"] == COMPOSIO_SOURCE
        assert evidence_body["failing_run"]["head_sha"] == head
        assert evidence_body["jobs"][0]["job_id"] == str(JOB_ID)
        assert evidence_body["jobs"][0]["retrieved_via"] == COMPOSIO_SOURCE
        items_by_type: dict[str, list] = {}
        for item in evidence_body["items"]:
            items_by_type.setdefault(item["evidence_type"], []).append(item)
            if item["evidence_type"] == "ci_log":
                assert item["retrieved_via"] == M50_SOURCE
                assert item["retrieval_source"] == M50_SOURCE
                assert item["source_tool"] == "read_logs"
            else:
                assert item["retrieved_via"] == COMPOSIO_SOURCE
                assert item["retrieval_source"] == COMPOSIO_SOURCE
        assert len(items_by_type["repository_file"]) == 2
        assert len(items_by_type["workflow_job"]) == 1
        file_item = next(
            i for i in items_by_type["repository_file"] if i.get("path") == "calculator.py"
        )
        assert file_item["commit_sha"] == head
        assert file_item["content_digest"] == hashlib.sha256(
            BUGGY_CALCULATOR.encode("utf-8")
        ).hexdigest()
        assert file_item["availability"] == "available"
        assert evidence_body["log_retrieval_source"] == M50_SOURCE
        assert evidence_body["log_available"] is True
        assert evidence_body["log"]["retrieved_via"] == M50_SOURCE
        assert evidence_body["log"]["source_tool"] == "read_logs"
        assert evidence_body["log_excerpt"] and "[REDACTED]" in evidence_body["log_excerpt"]
        assert RAW_LOG_SECRET not in evidence_body["log_excerpt"]
        assert evidence_body["log_redacted_count"] >= 1
        assert RAW_LOG_SECRET not in json.dumps(body)

        proposed = body["proposed_changes"]
        assert proposed["root_cause"] == proposed["diagnosis"]["likely_root_cause"]
        assert proposed["diagnosis"]["diagnosis_digest"]
        assert proposed["diagnosis"]["validation"]["validated"] is True
        assert proposed["actionable"] is True
        assert proposed["unexecuted"] is True
        assert proposed["write_execution_enabled"] is False
        assert proposed["patch_status"] == "validated"
        assert proposed["patch_validation"]["status"] == "validated"
        assert "-    return a + b" in proposed["unified_diff"]
        assert "+    return a * b" in proposed["unified_diff"]
        assert proposed["proposal_id"] and proposed["proposal_digest"]
        assert proposed["proposal"]["base_commit"] == head
        assert proposed["approval_operations"] == list(DEFAULT_APPROVAL_OPERATIONS)
        assert proposed["proposed_edits"][0]["path"] == "calculator.py"

        verification = body["test_verification"]
        assert verification["patch_validation"]["status"] == "validated"
        assert verification["verification"]["verified"] is True
        assert verification["verification"]["verdict"] == "PASS"
        assert verification["verification"]["original_preserved"] is True
        assert int(verification["baseline_command"]["exit_code"]) != 0
        assert int(verification["validation_command"]["exit_code"]) == 0
        assert verification["workspace_base_revision"] == head
        assert body["investigation"]["contract_version"] == "p7.3"
        assert body["investigation"]["approval_scope"] == "proposal_review_only"
        assert (
            body["investigation"]["investigation_digest"]
            == body["result"]["investigation_digest"]
        )
        assert body["result"]["model_metadata"]["offline_deterministic"] is True
        assert body["result"]["model_metadata"]["live_model_call_made"] is False
        assert body["audit"]["chain_valid"] is True
        assert body["audit"]["workspace_chain_valid"] is True
        sequences = [event["sequence"] for event in body["audit_history"]]
        assert sequences == list(range(1, len(sequences) + 1))
        assert body["capability_gaps"][0]["code"] == CAPABILITY_GAP_CI_JOB_LOGS

        state1_after_start = worker1.state()
        session_calls1 = state1_after_start["managed_transport"]["session_calls"]
        assert session_calls1
        assert {call["slug"] for call in session_calls1} <= EXPECTED_TOOLS
        assert state1_after_start["managed_transport"]["tool_calls"] == []
        harness1 = state1_after_start["harness"]
        assert harness1["write_request_count"] == 0
        assert harness1["write_ops"] == []
        assert harness1["read_ops"] == ["read_logs"]
        assert harness1["branches"] == ["main"]
        assert harness1["commit_count"] == 1
        assert harness1["pull_count"] == 0
        assert state1_after_start["proposer"]["call_count"] == 1
        assert state1_after_start["proposer"]["describe"]["live_calls"] is False
        job_calls = [
            c
            for c in session_calls1
            if c["slug"] == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN"
        ]
        assert job_calls and all(
            c["arguments"]["run_id"] == FAILED_RUN_ID for c in job_calls
        )
        file_calls = [
            c for c in session_calls1 if c["slug"] == "GITHUB_GET_REPOSITORY_CONTENT"
        ]
        assert file_calls and all(c["arguments"]["sha"] == head for c in file_calls)
        assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR
        repo_status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert repo_status == ""
        if workspace_base.exists():
            # The test worker keeps its local credential-broker directory
            # (`MERCURIVOPS_LOCAL_VAULT_DIR`) under the workspace base. No
            # workflow execution workspace or verification checkout may remain.
            workspace_entries = sorted(p.name for p in workspace_base.iterdir())
            assert workspace_entries in ([], ["vault"]), workspace_entries
            if (workspace_base / "vault").exists():
                vault_entries = sorted(
                    p.name for p in (workspace_base / "vault").iterdir()
                )
                assert set(vault_entries) <= {"broker.key"}, vault_entries

        # Persisted database rows contain no raw synthetic log secret.
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT status, result_json, proposal_id, proposal_digest, "
                    "approval_json, idempotency_key FROM engineering_workflow_runs "
                    "WHERE id = :wf_id AND workspace_id = :ws_id"
                ),
                {"wf_id": wf_id, "ws_id": ctx.ws_id},
            ).mappings().one()
            assert row["status"] == "AWAITING_APPROVAL"
            assert row["proposal_id"] and row["proposal_digest"]
            assert RAW_LOG_SECRET not in (row["result_json"] or "")
            assert RAW_LOG_SECRET not in (row["approval_json"] or "")
            event_count = connection.execute(
                text(
                    "SELECT count(*) FROM engineering_workflow_audit_events "
                    "WHERE workflow_id = :wf_id AND workspace_id = :ws_id"
                ),
                {"wf_id": wf_id, "ws_id": ctx.ws_id},
            ).scalar_one()
            assert event_count == len(body["audit_history"])
            audit_details = connection.execute(
                text(
                    "SELECT detail_json FROM engineering_workflow_audit_events "
                    "WHERE workflow_id = :wf_id AND workspace_id = :ws_id"
                ),
                {"wf_id": wf_id, "ws_id": ctx.ws_id},
            ).scalars().all()
            assert RAW_LOG_SECRET not in json.dumps(audit_details)

        # Idempotency replay and conflict make zero provider/model calls.
        calls_before_replay = state1_after_start["managed_transport"]["session_call_count"]
        proposer_before_replay = state1_after_start["proposer"]["call_count"]
        harness_before_replay = harness1["request_count"]
        replay = client1.post(wf_base, headers=start_headers, json=request_body)
        assert replay.status_code == 200, replay.text
        assert replay.json()["workflow_id"] == wf_id
        conflict = client1.post(
            wf_base,
            headers=start_headers,
            json={**request_body, "objective": "Different objective for same key"},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        state1_after_replay = worker1.state()
        assert (
            state1_after_replay["managed_transport"]["session_call_count"]
            == calls_before_replay
        )
        assert state1_after_replay["proposer"]["call_count"] == proposer_before_replay
        assert state1_after_replay["harness"]["request_count"] == harness_before_replay

        # Keep an immutable snapshot of key persisted fields across the restart.
        before_restart = {
            "workflow_id": wf_id,
            "status": body["status"],
            "proposal_id": body["proposal_id"],
            "proposal_digest": body["proposal_digest"],
            "investigation_digest": body["investigation"]["investigation_digest"],
            "diagnosis_digest": body["investigation"]["diagnosis_digest"],
            "unified_diff": proposed["unified_diff"],
            "log_excerpt": evidence_body["log_excerpt"],
            "audit_history_count": len(body["audit_history"]),
        }
        state1_before_stop = worker1.state()
        stop1 = worker1.stop()
        evidence["workers"].append(
            {
                "worker": worker1.name,
                "role": "before_restart_stopped",
                "exit_code": stop1["exit_code"],
                "stop_seconds": stop1["stop_seconds"],
                "harness_write_ops": state1_before_stop["harness"]["write_ops"],
                "harness_read_ops": state1_before_stop["harness"]["read_ops"],
            }
        )
        worker1 = None
        client1.close()
        assert os.getenv("MERCURIVOPS_TEST_POSTGRES") is not None
        log1_text = (log_dir / "worker1.log").read_text(encoding="utf-8", errors="replace")
        assert RAW_LOG_SECRET not in log1_text
        assert "p73closure" not in log1_text

        # Restart: new worker process over the same PostgreSQL database.
        worker2 = WorkerHandle(
            name="closure-pg-worker-2",
            port=_free_port(),
            pg_url=target_url,
            source_root=repo,
            head=head,
            workspace_base=workspace_base,
            encryption_key=encryption_key,
            log_path=log_dir / "worker2.log",
        )
        evidence["workers"].append(
            {
                "worker": worker2.name,
                "role": "after_restart",
                "startup_seconds": worker2.startup_seconds,
                "pid": worker2.pid,
                "port": worker2.port,
                "different_pid_from_worker1": worker2.pid != stop1["pid"],
            }
        )
        client2 = _client(worker2.base_url)
        clients.append(client2)
        headers2 = _login(client2, email, password)
        rebind = client2.post(
            "/__p7_3_fixture/bind-managed",
            headers=headers2,
            json={"workspace_id": ctx.ws_id, "project_id": ctx.project_id},
        )
        assert rebind.status_code == 200, rebind.text
        assert rebind.json()["full_name"] == "sandbox/example-api"

        detail = client2.get(f"{wf_base}/{wf_id}", headers=headers2)
        assert detail.status_code == 200, detail.text
        detail_body = detail.json()
        assert detail_body["status"] == before_restart["status"] == "AWAITING_APPROVAL"
        assert detail_body["contract_version"] == "p7.3"
        assert detail_body["proposal_id"] == before_restart["proposal_id"]
        assert detail_body["proposal_digest"] == before_restart["proposal_digest"]
        assert (
            detail_body["investigation"]["investigation_digest"]
            == before_restart["investigation_digest"]
        )
        assert (
            detail_body["investigation"]["diagnosis_digest"]
            == before_restart["diagnosis_digest"]
        )
        assert detail_body["proposed_changes"]["unified_diff"] == before_restart["unified_diff"]
        assert detail_body["evidence"]["log_excerpt"] == before_restart["log_excerpt"]
        assert detail_body["evidence"]["log_retrieval_source"] == M50_SOURCE
        assert (
            len(detail_body["audit_history"])
            == before_restart["audit_history_count"]
        )
        assert detail_body["audit"]["chain_valid"] is True
        assert detail_body["audit"]["workspace_chain_valid"] is True
        assert detail_body["write_execution_enabled"] is False
        assert RAW_LOG_SECRET not in json.dumps(detail_body)

        state2_after_detail = worker2.state()
        assert state2_after_detail["harness"]["request_count"] == 0
        assert state2_after_detail["proposer"]["call_count"] == 0
        assert state2_after_detail["managed_transport"]["session_call_count"] == 0
        assert state2_after_detail["managed_transport"]["tool_call_count"] == 0

        replay2 = client2.post(
            wf_base,
            headers={**headers2, "Idempotency-Key": "p73-closure-pg-1"},
            json=request_body,
        )
        assert replay2.status_code == 200, replay2.text
        assert replay2.json()["workflow_id"] == wf_id
        state2_after_replay = worker2.state()
        assert state2_after_replay["harness"]["request_count"] == 0
        assert state2_after_replay["proposer"]["call_count"] == 0
        assert state2_after_replay["managed_transport"]["session_call_count"] == 0

        # Decision-only approval after restart.
        approved = client2.post(
            f"{wf_base}/{wf_id}/approve",
            headers=headers2,
            json={"reason": "Reviewed diagnosis and unexecuted patch proposal (closure)"},
        )
        assert approved.status_code == 200, approved.text
        approved_body = approved.json()
        assert approved_body["status"] == "APPROVED"
        assert approved_body["write_execution_enabled"] is False
        approval = approved_body["approval"]
        assert approval["decision"] == "APPROVED"
        assert approval["decision_scope"] == "proposal_review_only"
        assert approval["execution_permitted"] is False
        assert approval["write_execution_enabled"] is False
        assert (
            approval["investigation_digest"]
            == approved_body["investigation"]["investigation_digest"]
        )
        assert approved_body["approval_digest"]
        assert approved_body["audit"]["chain_valid"] is True
        assert approved_body["audit"]["workspace_chain_valid"] is True
        assert any(
            event["stage"] == "human_approval_recorded"
            and event["status"] == "APPROVED"
            for event in approved_body["audit_history"]
        )
        assert sum(
            1
            for event in approved_body["audit_history"]
            if event["stage"] == "human_approval_recorded"
        ) == 1
        state2_after_approve = worker2.state()
        assert state2_after_approve["harness"]["request_count"] == 0
        assert state2_after_approve["proposer"]["call_count"] == 0
        assert state2_after_approve["managed_transport"]["session_call_count"] == 0
        assert state2_after_approve["managed_transport"]["tool_call_count"] == 0
        second_approve = client2.post(
            f"{wf_base}/{wf_id}/approve", headers=headers2, json={}
        )
        assert second_approve.status_code == 409, second_approve.text
        assert second_approve.json()["code"] == "WORKFLOW_NOT_APPROVABLE"

        # New full P7.3 investigation on the restarted worker, then rejection.
        start2_headers = {**headers2, "Idempotency-Key": "p73-closure-pg-2"}
        started2 = client2.post(
            wf_base,
            headers=start2_headers,
            json={
                "objective": "Second investigation after restart for rejection check",
                "run_id": str(FAILED_RUN_ID),
                "evidence_paths": ["calculator.py", "test_calculator.py"],
            },
        )
        assert started2.status_code == 201, started2.text
        body2 = started2.json()
        wf2_id = body2["workflow_id"]
        assert body2["status"] == "AWAITING_APPROVAL"
        assert body2["contract_version"] == "p7.3"
        assert body2["evidence"]["source"] == COMPOSIO_SOURCE
        assert body2["proposed_changes"]["patch_status"] == "validated"
        assert body2["test_verification"]["verification"]["verified"] is True
        state2_after_start2 = worker2.state()
        assert state2_after_start2["harness"]["read_ops"] == ["read_logs"]
        assert state2_after_start2["harness"]["write_ops"] == []
        assert state2_after_start2["harness"]["write_request_count"] == 0
        assert state2_after_start2["harness"]["branches"] == ["main"]
        assert state2_after_start2["harness"]["commit_count"] == 1
        assert state2_after_start2["harness"]["pull_count"] == 0
        assert state2_after_start2["proposer"]["call_count"] == 1
        assert state2_after_start2["managed_transport"]["tool_call_count"] == 0
        assert {
            c["slug"]
            for c in state2_after_start2["managed_transport"]["session_calls"]
        } <= EXPECTED_TOOLS
        calls_before_reject = state2_after_start2["managed_transport"]["session_call_count"]
        proposer_before_reject = state2_after_start2["proposer"]["call_count"]
        harness_before_reject = state2_after_start2["harness"]["request_count"]
        rejected = client2.post(
            f"{wf_base}/{wf2_id}/reject",
            headers=headers2,
            json={"reason": "Rejected in closure validation (decision only)"},
        )
        assert rejected.status_code == 200, rejected.text
        rejected_body = rejected.json()
        assert rejected_body["status"] == "REJECTED"
        assert rejected_body["approval"]["decision"] == "REJECTED"
        assert rejected_body["approval"]["decision_scope"] == "proposal_review_only"
        assert rejected_body["approval"]["execution_permitted"] is False
        assert rejected_body["approval"]["write_execution_enabled"] is False
        assert rejected_body["approval_digest"] is None
        assert (
            rejected_body["approval"]["investigation_digest"]
            == rejected_body["investigation"]["investigation_digest"]
        )
        assert rejected_body["audit"]["chain_valid"] is True
        assert rejected_body["audit"]["workspace_chain_valid"] is True
        assert any(
            event["stage"] == "human_rejection_recorded"
            and event["status"] == "REJECTED"
            for event in rejected_body["audit_history"]
        )
        state2_after_reject = worker2.state()
        assert (
            state2_after_reject["managed_transport"]["session_call_count"]
            == calls_before_reject
        )
        assert state2_after_reject["proposer"]["call_count"] == proposer_before_reject
        assert state2_after_reject["harness"]["request_count"] == harness_before_reject

        # Execute route must not exist; OpenAPI contains no workflow execute path.
        openapi = client2.get("/openapi.json")
        assert openapi.status_code == 200
        workflow_paths = [
            path
            for path in openapi.json()["paths"]
            if "/workflows" in path
        ]
        assert workflow_paths
        assert not any(path.endswith("/execute") for path in workflow_paths)
        execute_resp = client2.post(
            f"{wf_base}/{wf2_id}/execute", headers=headers2, json={}
        )
        assert execute_resp.status_code in (404, 405)

        # Member (non-owner): read-only; cannot approve/reject/resume or list runs.
        member_client = _client(worker2.base_url)
        clients.append(member_client)
        member_email = f"p73-closure-member-{uuid.uuid4().hex[:8]}@example.test"
        member_reg = member_client.post(
            "/api/v1/auth/register",
            json={"email": member_email, "password": "P73-Closure-Member-1!"},
        )
        assert member_reg.status_code == 201, member_reg.text
        member_id = member_client.get("/api/v1/me").json()["id"]
        add_member = client2.post(
            "/__p7_3_fixture/add-member",
            headers=headers2,
            json={"workspace_id": ctx.ws_id, "user_id": member_id, "role": "member"},
        )
        assert add_member.status_code == 200, add_member.text
        member_headers = _headers(member_client)
        member_list = member_client.get(wf_base, headers=member_headers)
        assert member_list.status_code == 200, member_list.text
        assert len(member_list.json()["workflows"]) == 2
        member_runs = member_client.get(f"{wf_base}/runs", headers=member_headers)
        assert member_runs.status_code in (403, 409)
        member_detail = member_client.get(
            f"{wf_base}/{wf_id}", headers=member_headers
        )
        assert member_detail.status_code == 200
        member_approve = member_client.post(
            f"{wf_base}/{wf_id}/approve",
            headers=member_headers,
            json={"reason": "Member approval must be denied"},
        )
        member_reject = member_client.post(
            f"{wf_base}/{wf_id}/reject",
            headers=member_headers,
            json={"reason": "Member rejection must be denied"},
        )
        member_resume = member_client.post(
            f"{wf_base}/{wf_id}/resume", headers=member_headers
        )
        for response in (member_approve, member_reject, member_resume):
            assert response.status_code in (403, 404)

        # Cross-tenant user cannot read/start/decide in the owner workspace.
        foreign_client = _client(worker2.base_url)
        clients.append(foreign_client)
        foreign_reg = foreign_client.post(
            "/api/v1/auth/register",
            json={"email": f"p73-closure-foreign-{uuid.uuid4().hex[:8]}@example.test", "password": "P73-Closure-Foreign-1!"},
        )
        assert foreign_reg.status_code == 201, foreign_reg.text
        foreign_ws = foreign_client.post(
            "/api/v1/workspaces",
            headers=_headers(foreign_client),
            json={"name": "P7.3 Separate Tenant Workspace"},
        )
        assert foreign_ws.status_code == 201, foreign_ws.text
        foreign_ws_id = foreign_ws.json()["id"]
        foreign_proj = foreign_client.post(
            f"/api/v1/workspaces/{foreign_ws_id}/projects",
            headers=_headers(foreign_client),
            json={"name": "P7.3 Separate Project"},
        )
        assert foreign_proj.status_code == 201, foreign_proj.text
        foreign_projects = foreign_client.get(
            f"/api/v1/workspaces/{ctx.ws_id}/projects", headers=_headers(foreign_client)
        )
        foreign_list = foreign_client.get(wf_base, headers=_headers(foreign_client))
        foreign_start = foreign_client.post(
            wf_base,
            headers={**_headers(foreign_client), "Idempotency-Key": "p73-foreign-start"},
            json={"objective": "Cross-tenant start must fail", "run_id": str(FAILED_RUN_ID)},
        )
        foreign_detail = foreign_client.get(
            f"{wf_base}/{wf_id}", headers=_headers(foreign_client)
        )
        foreign_approve = foreign_client.post(
            f"{wf_base}/{wf_id}/approve",
            headers=_headers(foreign_client),
            json={"reason": "Cross-tenant approval"},
        )
        for response in (
            foreign_projects,
            foreign_list,
            foreign_start,
            foreign_detail,
            foreign_approve,
        ):
            assert response.status_code in (403, 404)

        # Anonymous access denied; body spoofing rejected.
        anon_client = _client(worker2.base_url)
        clients.append(anon_client)
        anon_list = anon_client.get(wf_base)
        anon_start = anon_client.post(
            wf_base,
            headers={"Origin": ORIGIN_WEB, "Idempotency-Key": "p73-anon-start"},
            json={"objective": "Anonymous start must fail", "run_id": str(FAILED_RUN_ID)},
        )
        anon_detail = anon_client.get(f"{wf_base}/{wf_id}")
        assert anon_list.status_code == 401
        assert anon_start.status_code == 401
        assert anon_detail.status_code == 401
        spoof = client2.post(
            wf_base,
            headers={**headers2, "Idempotency-Key": "p73-spoof-1"},
            json={
                "objective": "Spoofed workspace id attempt",
                "run_id": str(FAILED_RUN_ID),
                "workspace_id": foreign_ws_id,
            },
        )
        assert spoof.status_code == 422, spoof.text

        # Final persisted state and zero-write checks.
        final_list = client2.get(wf_base, headers=headers2)
        assert final_list.status_code == 200
        workflows = final_list.json()["workflows"]
        assert len(workflows) == 2
        status_by_id = {item["workflow_id"]: item["status"] for item in workflows}
        assert status_by_id[wf_id] == "APPROVED"
        assert status_by_id[wf2_id] == "REJECTED"
        for final_id in (wf_id, wf2_id):
            final_detail = client2.get(f"{wf_base}/{final_id}", headers=headers2).json()
            assert final_detail["write_execution_enabled"] is False
            assert final_detail["write_execution"]["enabled"] is False
            assert final_detail["audit"]["chain_valid"] is True
            assert final_detail["audit"]["workspace_chain_valid"] is True
            seqs = [e["sequence"] for e in final_detail["audit_history"]]
            assert seqs == list(range(1, len(seqs) + 1))
            assert RAW_LOG_SECRET not in json.dumps(final_detail)
        assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR
        assert (
            subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            == ""
        )
        state2_final = worker2.state()
        assert state2_final["harness"]["write_ops"] == []
        assert state2_final["harness"]["write_request_count"] == 0
        assert state2_final["harness"]["branches"] == ["main"]
        assert state2_final["harness"]["commit_count"] == 1
        assert state2_final["harness"]["pull_count"] == 0
        assert set(state2_final["harness"]["read_ops"]) <= {"read_logs"}
        assert state2_final["proposer"]["describe"]["live_calls"] is False
        assert state2_final["managed_transport"]["tool_calls"] == []
        assert {
            c["slug"]
            for c in state2_final["managed_transport"]["session_calls"]
        } <= ALLOWED_GITHUB_READ_TOOLS
        log2_text = (log_dir / "worker2.log").read_text(encoding="utf-8", errors="replace")
        assert RAW_LOG_SECRET not in log2_text
        assert "p73closure" not in log2_text

        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT id, status, result_json, approval_json FROM "
                    "engineering_workflow_runs WHERE workspace_id = :ws_id"
                ),
                {"ws_id": ctx.ws_id},
            ).mappings().all()
            assert len(rows) == 2
            for db_row in rows:
                assert RAW_LOG_SECRET not in (db_row["result_json"] or "")
                assert RAW_LOG_SECRET not in (db_row["approval_json"] or "")

        evidence.update(
            {
                "workflow_before_restart": {
                    "workflow_id": wf_id,
                    "status": before_restart["status"],
                    "proposal_digest": before_restart["proposal_digest"],
                    "investigation_digest": before_restart["investigation_digest"],
                    "diagnosis_digest": before_restart["diagnosis_digest"],
                    "failing_run_id": FAILED_RUN_ID,
                    "failing_run_id_text": str(FAILED_RUN_ID),
                    "job_id": JOB_ID,
                    "evidence_source": COMPOSIO_SOURCE,
                    "log_retrieval_source": M50_SOURCE,
                    "log_redacted": True,
                    "raw_secret_absent": True,
                    "capability_gap_code": CAPABILITY_GAP_CI_JOB_LOGS,
                    "patch_status": proposed["patch_status"],
                    "verification_verdict": verification["verification"]["verdict"],
                    "audit_history_count": before_restart["audit_history_count"],
                    "audit_chain_valid": True,
                    "workspace_chain_valid": True,
                },
                "restart": {
                    "worker_process_restarted": True,
                    "different_pid": worker2.pid != stop1["pid"],
                    "persisted_detail_after_restart": True,
                    "idempotency_replay_after_restart": True,
                    "provider_calls_after_restart_before_new_workflow": 0,
                    "model_calls_after_restart_before_new_workflow": 0,
                },
                "decisions": {
                    "approved": {
                        "workflow_id": wf_id,
                        "status": approved_body["status"],
                        "decision": approval["decision"],
                        "decision_scope": approval["decision_scope"],
                        "execution_permitted": approval["execution_permitted"],
                        "write_execution_enabled": approval["write_execution_enabled"],
                        "approval_digest_present": bool(approved_body["approval_digest"]),
                    },
                    "rejected": {
                        "workflow_id": wf2_id,
                        "status": rejected_body["status"],
                        "decision": rejected_body["approval"]["decision"],
                        "decision_scope": rejected_body["approval"]["decision_scope"],
                        "execution_permitted": rejected_body["approval"]["execution_permitted"],
                        "write_execution_enabled": rejected_body["approval"]["write_execution_enabled"],
                        "approval_digest": rejected_body["approval_digest"],
                    },
                },
                "negative_controls": {
                    "member_list_status": member_list.status_code,
                    "member_runs_status": member_runs.status_code,
                    "member_detail_status": member_detail.status_code,
                    "member_approve_status": member_approve.status_code,
                    "member_reject_status": member_reject.status_code,
                    "member_resume_status": member_resume.status_code,
                    "cross_tenant_projects_status": foreign_projects.status_code,
                    "cross_tenant_list_status": foreign_list.status_code,
                    "cross_tenant_start_status": foreign_start.status_code,
                    "cross_tenant_detail_status": foreign_detail.status_code,
                    "cross_tenant_approve_status": foreign_approve.status_code,
                    "anonymous_list_status": anon_list.status_code,
                    "anonymous_start_status": anon_start.status_code,
                    "anonymous_detail_status": anon_detail.status_code,
                    "body_spoof_status": spoof.status_code,
                    "execute_route_status": execute_resp.status_code,
                    "execute_route_in_openapi": False,
                },
                "harness_final": {
                    "request_count": state2_final["harness"]["request_count"],
                    "read_ops": state2_final["harness"]["read_ops"],
                    "write_ops": state2_final["harness"]["write_ops"],
                    "write_request_count": state2_final["harness"]["write_request_count"],
                    "branches": state2_final["harness"]["branches"],
                    "commit_count": state2_final["harness"]["commit_count"],
                    "pull_count": state2_final["harness"]["pull_count"],
                },
                "managed_transport_final": {
                    "session_call_count": state2_final["managed_transport"]["session_call_count"],
                    "tool_call_count": state2_final["managed_transport"]["tool_call_count"],
                    "tools_used": sorted(
                        {
                            c["slug"]
                            for c in state2_final["managed_transport"]["session_calls"]
                        }
                    ),
                },
                "fixture_repo_unchanged": True,
                "zero_github_writes": True,
                "live_provider_calls": False,
            }
        )
        passed = True
    finally:
        for client in clients:
            try:
                client.close()
            except Exception:
                pass
        for worker in (worker1, worker2):
            if worker is not None:
                try:
                    stop_info = worker.stop()
                    evidence["workers"].append(
                        {
                            "worker": worker.name,
                            "role": "final_cleanup",
                            "exit_code": stop_info["exit_code"],
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    evidence.setdefault("cleanup_errors", []).append(
                        f"{worker.name}: {type(exc).__name__}"
                    )
        if engine is not None:
            engine.dispose()
        if admin is not None and admin_dsn and db_name:
            try:
                with psycopg.connect(admin_dsn, autocommit=True) as connection:
                    exists = connection.execute(
                        "SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)
                    ).fetchone()
                    if exists:
                        connection.execute(
                            psql_sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                                psql_sql.Identifier(db_name)
                            )
                        )
                cleanup = {"database_dropped": True}
            except Exception as exc:  # noqa: BLE001
                cleanup = {
                    "database_dropped": False,
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                }
        if admin is not None:
            admin.dispose()
        evidence["cleanup"] = cleanup
        evidence["result"] = "PASS" if passed else "FAIL_INCOMPLETE"
        _write_evidence("pg_restart_evidence.json", evidence)


def test_p7_3_closure_production_managed_credential_path_uses_managed_session(
    tmp_path, monkeypatch
):
    """Focused offline probe of the corrected production managed-credential path.

    Without the in-process GitHub harness, read-only workflow resolution must:

    * propagate operation_id=github.account.repository.read instead of the legacy
      dispatch_workflow default;
    * route a composio_managed connection through the existing Composio managed
      session path, never passing its connected-account id to the vault broker;
    * keep dispatch/write authority denied and reach only the configured offline
      session transport (no live provider or model calls);
    * preserve 64-bit run IDs as decimal strings and expose actual provenance.
    """
    import base64
    import foundation.app as app_module
    from foundation.authorization import authorize_grant
    from foundation.v3.connection_broker import (
        UniversalCredentialBroker,
        compute_effective_authority,
    )

    for key in (
        "COMPOSIO_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "OMNIROUTE_API_KEY",
        "MERCURIVOPS_CUSTOM_CHAT_ENDPOINT",
    ):
        monkeypatch.delenv(key, raising=False)
    vault_dir = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault_dir))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "p73-closure-prod-path")
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setenv("MERCURIVOPS_WEB_ORIGIN", app_module.ORIGIN)

    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    account_state: dict = {
        "accounts": {},
        "sessions": {},
        "session_calls": [],
        "direct_tool_calls": [],
        "requests": [],
    }
    binding = {"id": harness.repository_id, "full_name": harness.full_name}

    def _run_entry(run_id: int, conclusion: str, name: str = "CI") -> dict:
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
            "html_url": f"https://github.com/{harness.full_name}/actions/runs/{run_id}",
            "repository": binding,
            "head_repository": binding,
        }

    fixture_files = {"calculator.py": BUGGY_CALCULATOR, "test_calculator.py": TEST_CALCULATOR}

    def _tool_payload(slug: str, args: dict, acc_id: str, request: httpx.Request) -> httpx.Response:
        if acc_id not in account_state["accounts"] or account_state["accounts"][acc_id].get("status") != "ACTIVE":
            return httpx.Response(403, json={"detail": "connected account revoked or missing"})
        if f"{args.get('owner', '')}/{args.get('repo', '')}".lower() != harness.full_name.lower():
            return httpx.Response(403, json={"detail": "repository not accessible"})
        if slug == "GITHUB_GET_A_REPOSITORY":
            data = {
                "id": harness.repository_id,
                "full_name": harness.full_name,
                "default_branch": "main",
                "private": True,
                "html_url": f"https://github.com/{harness.full_name}",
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
                    {"filename": "calculator.py", "status": "modified", "additions": 1, "deletions": 1, "changes": 2}
                ],
                "stats": {"additions": 1, "deletions": 1, "total": 2},
            }
        elif slug == "GITHUB_GET_REPOSITORY_CONTENT":
            file_path = args.get("path")
            if args.get("sha") != head:
                return httpx.Response(409, json={"detail": "commit sha mismatch"})
            if file_path not in fixture_files:
                return httpx.Response(404, json={"detail": "not found"})
            content_text = fixture_files[file_path]
            data = {
                "type": "file",
                "path": file_path,
                "encoding": "base64",
                "content": base64.b64encode(content_text.encode("utf-8")).decode("ascii"),
                "sha": hashlib.sha256(content_text.encode("utf-8")).hexdigest(),
                "size": len(content_text.encode("utf-8")),
            }
        elif slug == "GITHUB_LIST_PULL_REQUESTS":
            data = {"pull_requests": []}
        else:
            return httpx.Response(404, json={"detail": f"unhandled slug {slug}"})
        return httpx.Response(200, json={"data": data})

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        account_state["requests"].append({"method": method, "path": path})
        if method == "GET" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            acc = account_state["accounts"].get(acc_id)
            if not acc:
                return httpx.Response(404, json={"detail": "Not found"})
            return httpx.Response(200, json=acc)
        if method == "POST" and path.endswith("/tool_router/session"):
            body = json.loads(request.read().decode("utf-8") or "{}")
            n = len(account_state["sessions"]) + 1
            sess_id = f"csess_p73_prod_{n}"
            expires = time.time() + 3600
            account_state["sessions"][sess_id] = {
                "session_id": sess_id,
                "user_id": body.get("user_id"),
                "toolkits": body.get("toolkits", []),
                "tools": body.get("tools", {}),
                "connected_accounts": body.get("connected_accounts", {}),
                "auth_configs": body.get("auth_configs", {}),
                "manage_connections": body.get("manage_connections"),
                "expires_at": expires,
            }
            return httpx.Response(200, json={"session_id": sess_id, "expires_at": expires})
        if method == "POST" and "/tool_router/session/" in path and path.endswith("/execute"):
            sess_id = path.rsplit("/", 2)[-2]
            sess = account_state["sessions"].get(sess_id)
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
                return httpx.Response(403, json={"detail": "Connected account does not match session binding"})
            gh_tools = ((sess.get("tools") or {}).get("github") or {}).get("enable") or []
            if slug not in gh_tools:
                return httpx.Response(403, json={"detail": f"Tool '{slug}' is not enabled in session"})
            account_state["session_calls"].append(
                {"session_id": sess_id, "slug": slug, "account": acc_id, "arguments": args}
            )
            return _tool_payload(slug, args, acc_id, request)
        if method == "POST" and "/tools/execute/" in path:
            slug = path.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode("utf-8") or "{}")
            account_state["direct_tool_calls"].append({"slug": slug, "arguments": body.get("arguments", {})})
            return httpx.Response(403, json={"detail": "direct tool execution path is not authorized"})
        return httpx.Response(404, json={"detail": f"Unhandled path {path}"})

    from foundation.v3.composio_adapter import register_approved_fixture_transport

    transport = register_approved_fixture_transport(httpx.MockTransport(_handler))
    proposer_calls: list[dict] = []

    class _ProbeProposer:
        def describe(self) -> dict:
            return {
                "provider": "scripted-p73-correction-test",
                "model": "p73-offline-probe",
                "live_calls": False,
            }

        def propose(self, **kwargs):
            raise AssertionError("P7.3 managed investigation must not call propose()")

        def diagnose(self, **kwargs):
            proposer_calls.append({"objective": kwargs.get("objective"), "evidence_count": len(kwargs.get("evidence_items") or [])})
            items = kwargs.get("evidence_items") or []
            files = kwargs.get("evidence_files") or []
            calc_item = next((item for item in files if item.get("path") == "calculator.py"), None)
            calc_id = (calc_item or {}).get("evidence_id")
            run_item = next((i for i in items if i.get("evidence_type") == "workflow_run"), None)
            job_item = next((i for i in items if i.get("evidence_type") == "workflow_job"), None)
            log_item = next((i for i in items if i.get("evidence_type") == "ci_log"), None)
            supporting = [eid for eid in [calc_id, (run_item or {}).get("evidence_id"), (job_item or {}).get("evidence_id")] if eid]
            log_unavailable = bool(log_item and log_item.get("availability") != "available")
            if log_item and not log_unavailable:
                supporting.append(log_item.get("evidence_id"))
            return {
                "failure_summary": "CI test test_multiply failed with AssertionError: assert 7 == 12.",
                "likely_root_cause": "calculator.py multiply() returns a + b instead of a * b.",
                "supporting_evidence_ids": supporting,
                "reasoning": "The failing job metadata, pinned calculator.py implementation, and unavailable log marker support the diagnosis.",
                "confidence": 0.9,
                "uncertainty": "High confidence based on commit-pinned file evidence and job metadata.",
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
                "affected_locations": [{"path": "calculator.py", "line": 2, "evidence_id": calc_id}],
                "actionable": True,
                "edits": [],
            }

    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'prod_path.db'}")
    from support_m40a_validation import attach_test_only_validation_backend

    attach_test_only_validation_backend(app)
    app.state.workflow_evidence_mode = MANAGED_EVIDENCE_MODE
    app.state.workflow_proposer_factory = lambda **kwargs: _ProbeProposer()
    app.state.workflow_source_resolver = lambda **kwargs: repo
    app.state.workflow_workspace_base_dir = tmp_path / "exec_ws"
    app.state.composio_transport = transport
    # Deliberately no app.state.github_harness: this probes the production path.

    broker_calls: list[dict] = []

    def _spy_resolve(self, *args, **kwargs):
        broker_calls.append({"positional": [str(a) for a in args], "keys": sorted(kwargs)}) 
        raise PermissionError("Credential reference is missing or revoked.")

    monkeypatch.setattr(UniversalCredentialBroker, "resolve_for_execution", _spy_resolve)

    evidence: dict = {
        "gate": "P7.3 corrections - production managed-credential path focused probe",
        "harness_injected": False,
        "live_provider_calls": False,
        "transport_requests": account_state["requests"],
        "session_calls": account_state["session_calls"],
        "direct_tool_calls": account_state["direct_tool_calls"],
        "broker_calls": broker_calls,
        "proposer_calls": proposer_calls,
        "findings": {
            "operation_id": "github.account.repository.read",
            "managed_credential_ref_kind": "composio_connected_account_id",
            "managed_path_uses_session_adapter": False,
            "broker_touched": False,
            "dispatch_write_authority_allowed": None,
            "read_authority_allowed": None,
            "observations": {},
        },
        "result": "FAIL_INCOMPLETE",
    }
    passed = False
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/auth/register",
                headers={"Origin": app_module.ORIGIN},
                json={
                    "email": f"p73-prod-path-{uuid.uuid4().hex[:8]}@example.test",
                    "password": "Password123!",
                },
            )
            assert reg.status_code == 201, reg.text
            csrf = reg.cookies.get("mercurivops_csrf", "")
            headers = (
                {"Origin": app_module.ORIGIN, "x-csrf-token": csrf}
                if csrf
                else {"Origin": app_module.ORIGIN}
            )
            user_id = client.get("/me").json()["id"]
            ws = client.post(
                "/workspaces", headers=headers, json={"name": "P7.3 Prod Path Correction Probe"}
            )
            assert ws.status_code == 201, ws.text
            ws_id = ws.json()["id"]
            project = client.post(
                f"/workspaces/{ws_id}/projects",
                headers=headers,
                json={"name": "P7.3 Prod Path Correction Probe Project"},
            )
            assert project.status_code == 201, project.text
            project_id = project.json()["id"]
            ctx = SimpleNamespace(
                user_id=user_id,
                ws_id=ws_id,
                project_id=project_id,
                org_id=ws.json().get("organization_id"),
            )
            _seed_managed_binding_sqlite(app, ctx=ctx, harness=harness, head=head)
            account_state["accounts"][ACCOUNT_ID] = {
                "connected_account_id": ACCOUNT_ID,
                "user_id": composio_user_id(ws_id, user_id),
                "toolkit": {"slug": "github"},
                "status": "ACTIVE",
                "external_account_id": "gh_acct_p73",
                "display_name": "p73-account",
                "repositories": [
                    {"repository_id": harness.repository_id, "full_name": harness.full_name}
                ],
            }
            base = _workflow_base(ctx)

            with app.state.database() as db:
                conn_row = db.get(SelfServiceConnectionRecord, CONN_ID)
                grant_row = db.get(
                    ResourceGrantRecord, f"rg_{CONN_ID}_{harness.repository_id}"
                )
                conn_view = SelfServiceConnectionView.model_validate_json(
                    conn_row.connection_json
                )
                grant_view = ResourceGrantView.model_validate_json(grant_row.grant_json)
                dispatch_allowed, dispatch_reason = authorize_grant(
                    db,
                    actor_id=user_id,
                    actor_role="owner",
                    workspace_id=ws_id,
                    connection=conn_view,
                    grant=grant_view,
                    operation_id="dispatch_workflow",
                    kill_switch_state="normal",
                )
                compute_dispatch_allowed, compute_dispatch_reason = compute_effective_authority(
                    actor_id=user_id,
                    actor_role="owner",
                    workspace_id=ws_id,
                    connection=conn_view,
                    grant=grant_view,
                    operation_id="dispatch_workflow",
                    kill_switch_state="normal",
                )
                read_allowed, read_reason = authorize_grant(
                    db,
                    actor_id=user_id,
                    actor_role="owner",
                    workspace_id=ws_id,
                    connection=conn_view,
                    grant=grant_view,
                    operation_id="github.account.repository.read",
                    kill_switch_state="normal",
                )
            evidence["findings"]["dispatch_write_authority_allowed"] = bool(dispatch_allowed or compute_dispatch_allowed)
            evidence["findings"]["read_authority_allowed"] = bool(read_allowed)
            evidence["findings"]["observations"]["direct_authority"] = {
                "dispatch_authorize_allowed": bool(dispatch_allowed),
                "dispatch_authorize_reason": dispatch_reason,
                "dispatch_effective_allowed": bool(compute_dispatch_allowed),
                "dispatch_effective_reason": compute_dispatch_reason,
                "read_authorize_allowed": bool(read_allowed),
                "read_authorize_reason": read_reason,
            }
            assert dispatch_allowed is False, dispatch_reason
            assert compute_dispatch_allowed is False, compute_dispatch_reason
            assert read_allowed is True, read_reason

            started = client.post(
                base,
                headers={**headers, "Idempotency-Key": "p73-prod-path-corrected-1"},
                json={
                    "objective": "Production managed read-only CI investigation probe",
                    "run_id": str(FAILED_RUN_ID),
                },
            )
            assert started.status_code == 201, started.text
            started_json = started.json()
            assert started_json["status"] == "AWAITING_APPROVAL", started_json
            assert started_json["contract_version"] == "p7.3"
            assert started_json["write_execution_enabled"] is False

            assert broker_calls == [], broker_calls
            assert account_state["direct_tool_calls"] == [], account_state["direct_tool_calls"]
            assert account_state["session_calls"], account_state
            assert all(call["slug"] in ALLOWED_GITHUB_READ_TOOLS for call in account_state["session_calls"])
            assert any(call["slug"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY" for call in account_state["session_calls"])
            assert any(call["slug"] == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN" for call in account_state["session_calls"])
            assert all(call["account"] == ACCOUNT_ID for call in account_state["session_calls"])
            assert all(
                (sess.get("connected_accounts") or {}).get("github") == ACCOUNT_ID
                for sess in account_state["sessions"].values()
            )
            assert proposer_calls and proposer_calls[0]["evidence_count"] > 0

            evidence_body = started_json["evidence"]
            provenance = evidence_body["provenance"]
            assert provenance["evidence_retrieved_via"] == COMPOSIO_SOURCE
            assert provenance["managed_execution_used"] is True
            assert provenance["managed_capability_used"] is True
            assert provenance["managed_execute_called"] is True
            assert provenance["provenance_status"] == "available"
            assert provenance["composio_managed"]["used"] is True
            assert provenance["composio_managed"]["allowlist_unchanged"] is True
            assert provenance["m50_github_engine"]["used"] is False
            assert provenance["m50_github_engine"]["operations_used"] == []
            assert provenance["m50_github_engine"]["log_available"] is False
            assert evidence_body["log_available"] is False
            assert evidence_body["log_excerpt"] is None
            assert any(gap["code"] == "CI_LOG_UNAVAILABLE" for gap in started_json["evidence_gaps"])

            assert evidence_body["failing_run"]["id"] == str(FAILED_RUN_ID)
            assert evidence_body["failing_run"]["id_text"] == str(FAILED_RUN_ID)
            assert evidence_body["jobs"][0]["job_id"] == str(JOB_ID)
            assert evidence_body["jobs"][0]["id"] == str(JOB_ID)
            assert evidence_body["jobs"][0]["run_id"] == str(FAILED_RUN_ID)
            assert started_json["investigation"]["failing_run_id"] == str(FAILED_RUN_ID)
            assert started_json["result"]["failing_run_id"] == str(FAILED_RUN_ID)

            detail_resp = client.get(f"{base}/{started_json['workflow_id']}", headers=headers)
            assert detail_resp.status_code == 200, detail_resp.text
            detail = detail_resp.json()
            assert detail["evidence"]["provenance"]["evidence_retrieved_via"] == COMPOSIO_SOURCE
            assert detail["capability_report"]["evidence_retrieval_source"] == COMPOSIO_SOURCE
            assert detail["capability_report"]["managed_execution_used"] is True
            assert detail["audit"]["chain_valid"] is True

            with app.state.database() as db:
                rows = db.scalars(select(EngineeringWorkflowRunRecord)).all()
                assert len(rows) == 1
                assert rows[0].status == "AWAITING_APPROVAL"

            vault_entries = sorted(p.name for p in vault_dir.iterdir()) if vault_dir.exists() else []
            assert "broker_records.json" not in vault_entries
            assert set(vault_entries) <= {"broker.key", "broker_records.lock"}, vault_entries

            evidence["findings"]["managed_path_uses_session_adapter"] = True
            evidence["findings"]["broker_touched"] = bool(broker_calls)
            evidence["findings"]["observations"].update(
                {
                    "start_status": started.status_code,
                    "workflow_id": started_json["workflow_id"],
                    "session_call_count": len(account_state["session_calls"]),
                    "session_tools_used": sorted({call["slug"] for call in account_state["session_calls"]}),
                    "direct_tool_calls": account_state["direct_tool_calls"],
                    "broker_call_count": len(broker_calls),
                    "vault_entries": vault_entries,
                    "provenance": {
                        key: provenance.get(key)
                        for key in (
                            "evidence_retrieved_via",
                            "managed_execution_used",
                            "managed_capability_used",
                            "managed_execute_called",
                            "provenance_status",
                        )
                    },
                    "m50_github_engine": provenance.get("m50_github_engine"),
                    "log_available": evidence_body.get("log_available"),
                    "failing_run_id": evidence_body["failing_run"]["id"],
                    "job_id": evidence_body["jobs"][0]["job_id"],
                }
            )
            passed = True
    finally:
        evidence["result"] = "PASS" if passed else "FAIL_INCOMPLETE"
        # M41 preservation safeguard: this probe must never write into the
        # historical artifacts/p7/p7_3_corrections evidence directory. Output is
        # captured under pytest's temporary directory instead.
        corrections_dir = tmp_path / "p7_3_corrections"
        corrections_dir.mkdir(parents=True, exist_ok=True)
        (corrections_dir / "production_credential_path_corrected_evidence.json").write_text(
            json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False),
            encoding="utf-8",
        )
