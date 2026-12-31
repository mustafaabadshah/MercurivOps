"""P7.2 Application-Level Validation tests (real isolated PostgreSQL + processes).

Covers:
- Gate 2: fresh PostgreSQL migration/schema verification, production-mode startup
  smoke on the migrated database, workflow persistence/approval/rejection, restart
  recovery, idempotent replay, transactional audit consistency on PostgreSQL.
- Gate 4: two independent worker processes sharing one PostgreSQL database,
  competing resume claims, stale-worker lease fencing, concurrent approvals,
  idempotency, tenant isolation/authorization negatives, audit consistency, and
  zero GitHub provider writes (offline stateful harness only).

Run with MERCURIVOPS_TEST_POSTGRES pointing at an isolated PostgreSQL admin URL.
All databases created here use the `mvo_p72_` prefix and are dropped afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql as psql_sql
from sqlalchemy import inspect, text

import foundation.app as app_module
from foundation.persistence import (
    SCHEMA_REVISION,
    require_checkpoint_schema,
    require_revision,
    validate_schema,
)
from foundation.store import (
    Base,
    EngineeringWorkflowRunRecord,
    Project,
    ProjectSourceRecord,
    Repository,
    database,
)
from foundation.v3.engineering_workflow import (
    DEFAULT_APPROVAL_OPERATIONS,
    READ_ONLY_PROVIDER_OPERATIONS,
    ModelInvestigationProposal,
    ProposedEdit,
)
from foundation.v3.github_engineering import StatefulGitHubHarness
from foundation.v3.workflow_integration import CAPABILITY_GAP_CI_JOB_LOGS
from services.migrate_database import upgrade

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = REPO_ROOT / "artifacts" / "p7" / "p7_2"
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
WRITE_OPS = {
    "create_branch",
    "create_commit",
    "create_pull",
    "control_workflow",
    "create_workflow",
}


def _write_evidence(name: str, payload: dict) -> Path:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / name
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _dsn(engine) -> str:
    return (
        engine.url.render_as_string(hide_password=False)
        .replace("postgresql+psycopg://", "postgresql://", 1)
    )


def _initialize_pg(engine) -> None:
    upgrade(engine)
    with PostgresSaver.from_conn_string(_dsn(engine)) as saver:
        saver.setup()


def _write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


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
        ["git", "-C", str(repo), "config", "user.email", "p72@example.test"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "P7.2 Fixture"],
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


class FakeProposer:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict] = []

    def describe(self) -> dict:
        return {
            "provider": "scripted-p72-test",
            "model": "fake-p72-engineering-proposer",
            "live_calls": False,
        }

    def propose(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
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


@pytest.fixture
def p72_pg():
    url = os.getenv("MERCURIVOPS_TEST_POSTGRES")
    if not url:
        pytest.skip("Requires authorized disposable PostgreSQL.")
    admin, _ = database(url)
    name = "mvo_p72_" + uuid.uuid4().hex[:16]
    admin_dsn = (
        admin.url.render_as_string(hide_password=False)
        .replace("postgresql+psycopg://", "postgresql://", 1)
    )
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(
            psql_sql.SQL("CREATE DATABASE {}").format(psql_sql.Identifier(name))
        )
    target_url = admin.url.set(database=name).render_as_string(hide_password=False)
    engine, factory = database(target_url)
    try:
        yield SimpleNamespace(
            name=name,
            url=target_url,
            engine=engine,
            factory=factory,
            admin=admin,
            admin_dsn=admin_dsn,
            host=admin.url.host,
            port=admin.url.port,
        )
    finally:
        engine.dispose()
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute(
                psql_sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                    psql_sql.Identifier(name)
                )
            )
        admin.dispose()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
        env.pop("MERCURIVOPS_TEST_POSTGRES", None)
        env.pop("MERCURIVOPS_DATABASE", None)
        env.pop("MERCURIVOPS_PERSISTENCE_MODE", None)
        env.pop("MERCURIVOPS_WEB_ORIGIN", None)
        env.pop("MERCURIVOPS_AUTH_METHODS", None)
        env.pop("MERCURIVOPS_ENCRYPTION_KEY", None)
        env["PYTHONPATH"] = str(REPO_ROOT)
        env["P72_DATABASE_URL"] = pg_url
        env["P72_PORT"] = str(port)
        env["P72_WORKER_NAME"] = name
        env["P72_SOURCE_ROOT"] = str(source_root)
        env["P72_HARNESS_HEAD"] = head
        env["P72_WORKSPACE_BASE"] = str(workspace_base)
        env["P72_ENABLE_FIXTURES"] = "1"
        env["P72_LEASE_SECONDS"] = str(lease_seconds)
        env["P72_PROPOSER_DELAY_SECONDS"] = str(proposer_delay)
        env["MERCURIVOPS_ENCRYPTION_KEY"] = encryption_key
        env["MERCURIVOPS_LOCAL_VAULT_DIR"] = str(workspace_base / "vault")
        self.log_file = open(log_path, "w", encoding="utf-8")
        self.started_at = time.perf_counter()
        self.proc = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "tests" / "p7_2_server.py")],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
        )
        self.pid = self.proc.pid
        self._exit_code: int | None = None
        self._stopped_at: float | None = None
        self._wait_ready()
        self.startup_seconds = round(time.perf_counter() - self.started_at, 3)
        # On Windows the venv python launcher spawns the base interpreter as a
        # child process; identify the process that actually serves requests.
        server_pid = self.proc.pid
        try:
            state_response = httpx.get(
                self.base_url + "/__p7_2_fixture/state", timeout=10
            )
            if state_response.status_code == 200:
                reported = state_response.json().get("pid")
                if isinstance(reported, int):
                    server_pid = reported
        except Exception:
            pass
        self.pid = server_pid

    def _wait_ready(self, timeout: float = 45.0) -> None:
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.log_file.flush()
                tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise RuntimeError(
                    f"Worker {self.name} exited early ({self.proc.returncode}): {tail}"
                )
            try:
                response = httpx.get(self.base_url + "/health", timeout=0.6)
                if response.status_code == 200:
                    return
                last_error = f"HTTP {response.status_code}"
            except Exception as exc:
                last_error = str(exc)
            time.sleep(0.25)
        self.log_file.flush()
        tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(
            f"Worker {self.name} did not become ready at {self.base_url}: "
            f"{last_error}; log tail: {tail}"
        )

    def state(self) -> dict:
        response = httpx.get(self.base_url + "/__p7_2_fixture/state", timeout=10)
        assert response.status_code == 200, response.text
        return response.json()

    def configure(self, **body) -> dict:
        response = httpx.post(
            self.base_url + "/__p7_2_fixture/config",
            headers={"Origin": ORIGIN_WEB},
            json=body,
            timeout=10,
        )
        assert response.status_code == 200, response.text
        return response.json()

    def stop(self, timeout: float = 15.0) -> dict:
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
        self.proc.terminate()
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


def _client(base_url: str, *, cookies=None) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        headers={"Origin": ORIGIN_WEB},
        cookies=cookies,
        timeout=90.0,
    )


def _register_and_bootstrap(client: httpx.Client, *, email: str, password: str) -> dict:
    register = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert register.status_code == 201, register.text
    me = client.get("/api/v1/me")
    assert me.status_code == 200, me.text
    user_id = me.json()["id"]
    workspace = client.post("/api/v1/workspaces", json={"name": "P7.2 Validation Workspace"})
    assert workspace.status_code == 201, workspace.text
    workspace_body = workspace.json()
    workspace_id = workspace_body["id"]
    project = client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "P7.2 Calculator Project"},
    )
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    return {
        "user_id": user_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "email": email,
        "organization_id": workspace_body.get("organization_id"),
    }


def _bind_repo_direct(app, *, workspace_id: str, project_id: str, owner_id: str, harness, head: str, repo_id: str, source_id: str) -> None:
    now_ts = int(time.time())
    with app.state.database() as db:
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
        project = db.get(Project, project_id)
        project.active_source_id = source.id
        project.updated_at = now_ts
        db.commit()


def _start_body(**overrides) -> dict:
    body = {
        "objective": "Investigate the failing CI test and prepare a minimal fix",
        "run_id": 7001,
        "evidence_paths": ["calculator.py", "test_calculator.py"],
    }
    body.update(overrides)
    return body


def _assert_ready_view(view: dict) -> None:
    assert view["status"] == "AWAITING_APPROVAL"
    assert view["write_execution"] == {
        "enabled": False,
        "reason": "P7_1_WRITE_EXECUTION_DISABLED",
    }
    assert view["write_execution_enabled"] is False
    evidence = view["evidence"]
    assert evidence["source"] == "m50_github_engine"
    assert evidence["provenance"]["managed_capability_used"] is False
    assert evidence["provenance"]["managed_execute_called"] is False
    assert evidence["failing_run"]["id"] == 7001
    assert RAW_LOG_SECRET not in json.dumps(view)
    assert "[REDACTED]" in evidence["log_excerpt"]
    assert evidence["log_redacted_count"] >= 1
    gap = next(
        item
        for item in view["capability_gaps"]
        if item["code"] == CAPABILITY_GAP_CI_JOB_LOGS
    )
    assert gap["available"] is False
    assert gap["fallback_allowed"] is False
    assert gap["bypass_allowed"] is False
    proposed = view["proposed_changes"]
    assert "-    return a + b" in proposed["unified_diff"]
    assert "+    return a * b" in proposed["unified_diff"]
    assert proposed["proposal_id"]
    assert proposed["proposal_digest"] == view["proposal_digest"]
    verification = view["test_verification"]
    assert int(verification["baseline_command"]["exit_code"]) != 0
    assert int(verification["validation_command"]["exit_code"]) == 0
    assert verification["verification"]["verified"] is True
    assert verification["verification"]["verdict"] == "PASS"
    assert verification["verification"]["original_preserved"] is True
    assert view["audit"]["chain_valid"] is True
    assert view["audit"]["workspace_chain_valid"] is True
    sequences = [event["sequence"] for event in view["audit_history"]]
    assert sequences == list(range(1, len(sequences) + 1))


def test_p7_2_gate2_postgres_migration_schema_and_production_startup(
    p72_pg, tmp_path, monkeypatch
):
    engine = p72_pg.engine
    # Fresh database: apply migrations twice to verify repeatability.
    upgrade(engine)
    upgrade(engine)
    dsn = _dsn(engine)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
    with engine.connect() as connection:
        require_revision(connection)
        validate_schema(connection, Base.metadata)
        require_checkpoint_schema(connection)
        revisions = list(
            connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
        )
        pg_version = connection.execute(text("SELECT version()")).scalar_one()
        assert revisions == [SCHEMA_REVISION] == ["r29_001"]

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    required_tables = {
        "users",
        "organizations",
        "organization_members",
        "workspaces",
        "members",
        "projects",
        "project_sources",
        "repositories",
        "audit_events",
        "checkpoints",
        "engineering_workflow_runs",
        "engineering_workflow_audit_events",
    }
    assert required_tables <= tables

    run_columns = {col["name"]: col for col in inspector.get_columns("engineering_workflow_runs")}
    expected_run_columns = {
        "id",
        "workspace_id",
        "project_id",
        "repository_record_id",
        "github_repository_id",
        "installation_id",
        "repository_full_name",
        "created_by",
        "created_by_role",
        "status",
        "objective",
        "request_json",
        "result_json",
        "failure_json",
        "proposal_id",
        "proposal_digest",
        "approval_digest",
        "approval_json",
        "idempotency_key",
        "request_hash",
        "attempt",
        "resumed_at",
        "lease_token",
        "lease_owner",
        "lease_expires_at",
        "created_at",
        "updated_at",
    }
    assert expected_run_columns <= set(run_columns)
    assert run_columns["workspace_id"]["nullable"] is False
    assert run_columns["github_repository_id"]["nullable"] is False
    assert run_columns["installation_id"]["nullable"] is False
    assert run_columns["proposal_digest"]["nullable"] is True
    assert run_columns["lease_expires_at"]["nullable"] is True

    event_columns = {
        col["name"] for col in inspector.get_columns("engineering_workflow_audit_events")
    }
    assert {
        "id",
        "workspace_id",
        "workflow_id",
        "sequence",
        "stage",
        "status",
        "recorded_at",
        "detail_json",
        "prev_digest",
        "event_digest",
    } <= event_columns

    run_fks = inspector.get_foreign_keys("engineering_workflow_runs")
    event_fks = inspector.get_foreign_keys("engineering_workflow_audit_events")
    run_fk_pairs = {
        (tuple(fk["constrained_columns"]), fk["referred_table"]) for fk in run_fks
    }
    event_fk_pairs = {
        (tuple(fk["constrained_columns"]), fk["referred_table"]) for fk in event_fks
    }
    assert (("workspace_id",), "workspaces") in run_fk_pairs
    assert (("created_by",), "users") in run_fk_pairs
    assert (("workspace_id",), "workspaces") in event_fk_pairs
    assert (("workflow_id",), "engineering_workflow_runs") in event_fk_pairs

    run_unique_sets = {
        tuple(item["column_names"])
        for item in inspector.get_unique_constraints("engineering_workflow_runs")
    } | {
        tuple(item["column_names"])
        for item in inspector.get_indexes("engineering_workflow_runs")
        if item.get("unique")
    }
    event_unique_sets = {
        tuple(item["column_names"])
        for item in inspector.get_unique_constraints("engineering_workflow_audit_events")
    } | {
        tuple(item["column_names"])
        for item in inspector.get_indexes("engineering_workflow_audit_events")
        if item.get("unique")
    }
    assert ("workspace_id", "created_by", "idempotency_key") in run_unique_sets
    assert ("workflow_id", "sequence") in event_unique_sets

    run_indexes = inspector.get_indexes("engineering_workflow_runs")
    event_indexes = inspector.get_indexes("engineering_workflow_audit_events")
    assert inspector.get_pk_constraint("engineering_workflow_runs")["constrained_columns"] == ["id"]
    assert inspector.get_pk_constraint("engineering_workflow_audit_events")["constrained_columns"] == ["id"]

    with engine.connect() as connection:
        initial_runs = connection.execute(
            text("SELECT count(*) FROM engineering_workflow_runs")
        ).scalar_one()
        initial_events = connection.execute(
            text("SELECT count(*) FROM engineering_workflow_audit_events")
        ).scalar_one()
        assert initial_runs == 0
        assert initial_events == 0

    # Production persistence mode startup smoke on the migrated + checkpointed DB.
    for key in (
        "COMPOSIO_API_KEY",
        "COMPOSIO_EXECUTION_MODE",
        "MERCURIVOPS_CUSTOM_CHAT_ENDPOINT",
    ):
        monkeypatch.delenv(key, raising=False)
    production_key = Fernet.generate_key().decode()
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setenv("MERCURIVOPS_WEB_ORIGIN", "https://localhost:3000")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "https://localhost:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", production_key)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "prod-vault"))
    monkeypatch.setenv("MERCURIVOPS_DATABASE", p72_pg.url)
    monkeypatch.setattr(app_module, "ORIGIN", "https://localhost:3000")
    prod_app = app_module.create_app(database_url=p72_pg.url)
    with TestClient(prod_app, base_url="https://testserver") as prod_client:
        health = prod_client.get("/health")
        assert health.status_code == 200, health.text
        runtime_health = prod_client.get("/health/runtime")
        assert runtime_health.status_code == 200, runtime_health.text
        runtime_payload = runtime_health.json()
        # Production mode should expose persistence/guarded runtime info without live calls.
        assert isinstance(runtime_payload, dict)

    evidence = {
        "gate": "Gate 2 - PostgreSQL migration/schema + production startup smoke",
        "database": {
            "host": p72_pg.host,
            "port": p72_pg.port,
            "name": p72_pg.name,
            "pg_version": pg_version,
            "schema_revision": revisions[0],
            "table_count": len(tables),
        },
        "schema": {
            "required_tables_present": sorted(required_tables & tables),
            "run_columns": sorted(run_columns),
            "event_columns": sorted(event_columns),
            "run_fks": [
                {
                    "columns": fk["constrained_columns"],
                    "referred_table": fk["referred_table"],
                    "referred_columns": fk["referred_columns"],
                }
                for fk in run_fks
            ],
            "event_fks": [
                {
                    "columns": fk["constrained_columns"],
                    "referred_table": fk["referred_table"],
                    "referred_columns": fk["referred_columns"],
                }
                for fk in event_fks
            ],
            "run_unique_sets": [list(cols) for cols in sorted(run_unique_sets)],
            "event_unique_sets": [list(cols) for cols in sorted(event_unique_sets)],
            "run_indexes": [item["name"] for item in run_indexes],
            "event_indexes": [item["name"] for item in event_indexes],
            "initial_row_counts": {"runs": initial_runs, "events": initial_events},
        },
        "production_startup_smoke": {
            "persistence_mode": "production",
            "migrated_and_checkpointed_postgres": True,
            "health_status": health.status_code,
            "runtime_health_status": runtime_health.status_code,
            "live_provider_calls": False,
        },
        "result": "PASS",
    }
    _write_evidence("gate2_schema_evidence.json", evidence)


def test_p7_2_gate2_workflow_persistence_and_restart_recovery(p72_pg, tmp_path):
    _initialize_pg(p72_pg.engine)
    repo, head = _make_git_repo(tmp_path)
    workspace_base = tmp_path / "exec_ws"
    encryption_key = Fernet.generate_key().decode()
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    worker1 = WorkerHandle(
        name="gate2-worker-1",
        port=_free_port(),
        pg_url=p72_pg.url,
        source_root=repo,
        head=head,
        workspace_base=workspace_base,
        encryption_key=encryption_key,
        log_path=log_dir / "worker1.log",
    )
    client = _client(worker1.base_url)
    evidence: dict = {
        "gate": "Gate 2 - local application persistence and restart recovery",
        "postgres": {
            "host": p72_pg.host,
            "port": p72_pg.port,
            "name": p72_pg.name,
            "pg_version": worker1.state()["pg_version"],
            "schema_revisions": worker1.state()["schema_revisions"],
        },
        "workers": [],
        "live_provider_calls": False,
    }
    try:
        email = f"p72-gate2-{uuid.uuid4().hex[:10]}@example.test"
        password = "P72-" + uuid.uuid4().hex + "!a1"
        ctx = _register_and_bootstrap(client, email=email, password=password)
        bind = client.post(
            "/__p7_2_fixture/bind-repo",
            json={"workspace_id": ctx["workspace_id"], "project_id": ctx["project_id"]},
        )
        assert bind.status_code == 200, bind.text
        repo_binding = bind.json()
        wf_base = (
            f"/api/v1/workspaces/{ctx['workspace_id']}/projects/{ctx['project_id']}/workflows"
        )
        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        assert not any(
            "workflows" in path and path.endswith("/execute")
            for path in openapi.json()["paths"]
        )
        no_execute = client.post(f"{wf_base}/wfp_any/execute", json={})
        assert no_execute.status_code in (404, 405)

        started1 = client.post(
            wf_base,
            headers={"Idempotency-Key": "gate2-wf-key-1"},
            json=_start_body(),
        )
        assert started1.status_code == 201, started1.text
        wf1 = started1.json()
        _assert_ready_view(wf1)
        wf1_id = wf1["workflow_id"]

        approved = client.post(
            f"{wf_base}/{wf1_id}/approve",
            json={
                "reason": "Approved in Gate 2 decision-only validation",
                "approved_operations": list(DEFAULT_APPROVAL_OPERATIONS),
            },
        )
        assert approved.status_code == 200, approved.text
        approved_view = approved.json()
        assert approved_view["status"] == "APPROVED"
        assert approved_view["approval_digest"]
        assert approved_view["approval"]["decision"] == "APPROVED"
        assert approved_view["approval"]["write_execution_enabled"] is False
        assert approved_view["audit"]["chain_valid"] is True
        assert approved_view["audit"]["workspace_chain_valid"] is True
        assert approved_view["audit_history"][-1]["stage"] == "human_approval_recorded"

        started2 = client.post(
            wf_base,
            headers={"Idempotency-Key": "gate2-wf-key-2"},
            json=_start_body(objective="Second Gate 2 workflow for rejection path"),
        )
        assert started2.status_code == 201, started2.text
        wf2_id = started2.json()["workflow_id"]
        rejected = client.post(
            f"{wf_base}/{wf2_id}/reject", json={"reason": "Not needed in Gate 2"}
        )
        assert rejected.status_code == 200, rejected.text
        rejected_view = rejected.json()
        assert rejected_view["status"] == "REJECTED"
        assert rejected_view["approval"]["decision"] == "REJECTED"
        assert rejected_view["approval_digest"] is None
        assert rejected_view["audit"]["chain_valid"] is True
        assert rejected_view["audit"]["workspace_chain_valid"] is True
        assert rejected_view["audit_history"][-1]["stage"] == "human_rejection_recorded"

        state1 = worker1.state()
        assert state1["harness"]["write_request_count"] == 0
        assert set(state1["harness"]["read_ops"]) <= READ_ONLY_PROVIDER_OPERATIONS
        assert state1["harness"]["branches"] == ["main"]
        assert state1["harness"]["pull_count"] == 0
        assert state1["harness"]["commit_count"] == 1
        assert state1["proposer"]["call_count"] == 2
        before_restart = {
            "workflow1": {
                "workflow_id": wf1_id,
                "status": approved_view["status"],
                "proposal_digest": approved_view["proposal_digest"],
                "approval_digest": approved_view["approval_digest"],
                "audit_count": len(approved_view["audit_history"]),
                "log_excerpt": approved_view["evidence"]["log_excerpt"],
                "unified_diff": approved_view["proposed_changes"]["unified_diff"],
            },
            "workflow2": {
                "workflow_id": wf2_id,
                "status": rejected_view["status"],
                "approval_digest": rejected_view["approval_digest"],
                "audit_count": len(rejected_view["audit_history"]),
            },
        }
        cookies = dict(client.cookies)
        stop1 = worker1.stop()
        evidence["workers"].append({**stop1, "startup_seconds": worker1.startup_seconds})

        restart_started = time.perf_counter()
        worker2 = WorkerHandle(
            name="gate2-worker-2",
            port=_free_port(),
            pg_url=p72_pg.url,
            source_root=repo,
            head=head,
            workspace_base=workspace_base,
            encryption_key=encryption_key,
            log_path=log_dir / "worker2.log",
        )
        restart_seconds = round(time.perf_counter() - restart_started, 3)
        client.close()
        client2 = _client(worker2.base_url, cookies=cookies)
        try:
            me2 = client2.get("/api/v1/me")
            assert me2.status_code == 200, me2.text
            assert me2.json()["id"] == ctx["user_id"]

            listed = client2.get(wf_base)
            assert listed.status_code == 200, listed.text
            listed_body = listed.json()
            assert {item["workflow_id"] for item in listed_body["workflows"]} == {
                wf1_id,
                wf2_id,
            }

            detail1 = client2.get(f"{wf_base}/{wf1_id}")
            assert detail1.status_code == 200, detail1.text
            persisted1 = detail1.json()
            assert persisted1["status"] == "APPROVED"
            assert persisted1["proposal_digest"] == before_restart["workflow1"]["proposal_digest"]
            assert persisted1["approval_digest"] == before_restart["workflow1"]["approval_digest"]
            assert persisted1["approval"]["decision"] == "APPROVED"
            assert persisted1["approval"]["write_execution_enabled"] is False
            assert persisted1["write_execution"]["enabled"] is False
            assert len(persisted1["audit_history"]) == before_restart["workflow1"]["audit_count"]
            assert persisted1["audit_history"][-1]["stage"] == "human_approval_recorded"
            assert persisted1["audit"]["chain_valid"] is True
            assert persisted1["audit"]["workspace_chain_valid"] is True
            assert persisted1["evidence"]["log_excerpt"] == before_restart["workflow1"]["log_excerpt"]
            assert persisted1["proposed_changes"]["unified_diff"] == before_restart["workflow1"]["unified_diff"]
            assert RAW_LOG_SECRET not in detail1.text

            detail2 = client2.get(f"{wf_base}/{wf2_id}")
            assert detail2.status_code == 200, detail2.text
            persisted2 = detail2.json()
            assert persisted2["status"] == "REJECTED"
            assert persisted2["approval"]["decision"] == "REJECTED"
            assert persisted2["approval_digest"] is None
            assert len(persisted2["audit_history"]) == before_restart["workflow2"]["audit_count"]
            assert persisted2["audit"]["chain_valid"] is True
            assert persisted2["audit"]["workspace_chain_valid"] is True

            replay = client2.post(
                wf_base,
                headers={"Idempotency-Key": "gate2-wf-key-1"},
                json=_start_body(),
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["workflow_id"] == wf1_id
            assert replay.json()["status"] == "APPROVED"
            conflict = client2.post(
                wf_base,
                headers={"Idempotency-Key": "gate2-wf-key-1"},
                json=_start_body(objective="Different request with reused key"),
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
            listed_after = client2.get(wf_base)
            assert len(listed_after.json()["workflows"]) == 2

            state2 = worker2.state()
            assert state2["harness"]["write_request_count"] == 0
            assert set(state2["harness"]["read_ops"]) <= READ_ONLY_PROVIDER_OPERATIONS
            assert state2["harness"]["branches"] == ["main"]
            assert state2["harness"]["pull_count"] == 0
            assert state2["harness"]["commit_count"] == 1
            assert state2["proposer"]["call_count"] == 0

            with p72_pg.engine.connect() as connection:
                run_count = connection.execute(
                    text("SELECT count(*) FROM engineering_workflow_runs")
                ).scalar_one()
                event_count = connection.execute(
                    text("SELECT count(*) FROM engineering_workflow_audit_events")
                ).scalar_one()
                rows = connection.execute(
                    text(
                        "SELECT workflow_id, sequence FROM engineering_workflow_audit_events "
                        "ORDER BY workflow_id, sequence"
                    )
                ).all()
            assert run_count == 2
            assert event_count == (
                before_restart["workflow1"]["audit_count"]
                + before_restart["workflow2"]["audit_count"]
            )
            grouped: dict[str, list[int]] = {}
            for workflow_id, sequence in rows:
                grouped.setdefault(workflow_id, []).append(sequence)
            for sequences in grouped.values():
                assert sequences == list(range(1, len(sequences) + 1))

            repo_status = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            assert repo_status == ""
            assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR
            current_head = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            assert current_head == head

            evidence.update(
                {
                    "workflow_ids": {"approved": wf1_id, "rejected": wf2_id},
                    "repo_binding": repo_binding,
                    "before_restart": before_restart,
                    "after_restart": {
                        "same_user_session": True,
                        "workflow1_status": persisted1["status"],
                        "workflow1_digests_match": True,
                        "workflow1_audit_count": len(persisted1["audit_history"]),
                        "workflow1_chain_valid": persisted1["audit"]["chain_valid"],
                        "workflow1_workspace_chain_valid": persisted1["audit"]["workspace_chain_valid"],
                        "workflow2_status": persisted2["status"],
                        "workflow2_audit_count": len(persisted2["audit_history"]),
                        "workflow2_chain_valid": persisted2["audit"]["chain_valid"],
                    },
                    "idempotency": {
                        "replay_status": replay.status_code,
                        "replay_same_workflow": replay.json()["workflow_id"] == wf1_id,
                        "conflict_status": conflict.status_code,
                        "conflict_code": conflict.json()["code"],
                        "proposer_calls_after_restart": 0,
                    },
                    "database_row_counts": {
                        "workflow_runs": run_count,
                        "workflow_audit_events": event_count,
                        "audit_sequences_contiguous": True,
                    },
                    "harness_state_before_restart": {
                        "request_count": state1["harness"]["request_count"],
                        "op_counts": state1["harness"]["op_counts"],
                        "read_ops": state1["harness"]["read_ops"],
                        "write_ops": state1["harness"]["write_ops"],
                        "write_request_count": state1["harness"]["write_request_count"],
                        "branches": state1["harness"]["branches"],
                        "pull_count": state1["harness"]["pull_count"],
                        "commit_count": state1["harness"]["commit_count"],
                        "proposer_calls": state1["proposer"]["call_count"],
                    },
                    "harness_state_after_restart": {
                        "request_count": state2["harness"]["request_count"],
                        "write_ops": state2["harness"]["write_ops"],
                        "write_request_count": state2["harness"]["write_request_count"],
                        "branches": state2["harness"]["branches"],
                        "pull_count": state2["harness"]["pull_count"],
                        "commit_count": state2["harness"]["commit_count"],
                        "proposer_calls": state2["proposer"]["call_count"],
                    },
                    "source_repo_unchanged": True,
                    "restart_seconds": restart_seconds,
                    "zero_github_writes": True,
                    "result": "PASS",
                }
            )
        finally:
            client2.close()
            stop2 = worker2.stop()
            evidence["workers"].append(
                {**stop2, "startup_seconds": worker2.startup_seconds}
            )
        _write_evidence("gate2_persistence_evidence.json", evidence)
    finally:
        if client.is_closed is False:
            client.close()
        if worker1.proc.poll() is None:
            stop = worker1.stop()
            evidence["workers"].append(
                {**stop, "startup_seconds": worker1.startup_seconds}
            )


def test_p7_2_gate2_postgres_approval_audit_transaction_consistency(
    p72_pg, tmp_path, monkeypatch
):
    _initialize_pg(p72_pg.engine)
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeProposer()
    for key in (
        "COMPOSIO_API_KEY",
        "COMPOSIO_EXECUTION_MODE",
        "MERCURIVOPS_CUSTOM_CHAT_ENDPOINT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MERCURIVOPS_DATABASE", p72_pg.url)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "p72-webhook-secret")
    app = app_module.create_app(database_url=p72_pg.url)
    app.state.github_harness = harness
    app.state.workflow_proposer_factory = lambda **kwargs: proposer
    app.state.workflow_source_resolver = lambda **kwargs: repo
    app.state.workflow_workspace_base_dir = tmp_path / "exec_ws"
    # No OS sandbox on this host: same explicit test-only backend as the other workflow tests.
    from support_m40a_validation import attach_test_only_validation_backend

    attach_test_only_validation_backend(app)
    origin_headers = {"Origin": app_module.ORIGIN}
    with TestClient(app) as client:
        register = client.post(
            "/api/v1/auth/register",
            headers=origin_headers,
            json={"email": "p72-audit@example.test", "password": "P72-Audit-Password!1"},
        )
        assert register.status_code == 201, register.text
        user_id = client.get("/api/v1/me").json()["id"]
        created_ws = client.post(
            "/api/v1/workspaces", headers=origin_headers, json={"name": "P7.2 Audit Workspace"}
        )
        assert created_ws.status_code == 201, created_ws.text
        ws_id = created_ws.json()["id"]
        created_project = client.post(
            f"/api/v1/workspaces/{ws_id}/projects",
            headers=origin_headers,
            json={"name": "P7.2 Audit Project"},
        )
        assert created_project.status_code == 201, created_project.text
        project_id = created_project.json()["id"]
        _bind_repo_direct(
            app,
            workspace_id=ws_id,
            project_id=project_id,
            owner_id=user_id,
            harness=harness,
            head=head,
            repo_id="repo_p72_audit",
            source_id="src_p72_audit",
        )
        wf_base = f"/api/v1/workspaces/{ws_id}/projects/{project_id}/workflows"
        started = client.post(
            wf_base,
            headers={**origin_headers, "Idempotency-Key": "p72-audit-key-1"},
            json=_start_body(),
        )
        assert started.status_code == 201, started.text
        wf = started.json()
        _assert_ready_view(wf)
        wf_id = wf["workflow_id"]
        before_audit = wf["audit_history"]
        before_digest = wf["proposal_digest"]

        def failing_audit_recorder(*args, **kwargs):
            raise RuntimeError("Simulated audit persistence failure")

        app.state.workflow_audit_recorder = failing_audit_recorder
        failed = client.post(
            f"{wf_base}/{wf_id}/approve",
            headers=origin_headers,
            json={
                "reason": "This approval must roll back when audit fails",
                "approved_operations": list(DEFAULT_APPROVAL_OPERATIONS),
            },
        )
        assert failed.status_code == 503, failed.text
        assert failed.json()["code"] == "APPROVAL_PERSISTENCE_FAILED"
        del app.state.workflow_audit_recorder

        after_failed = client.get(f"{wf_base}/{wf_id}")
        assert after_failed.status_code == 200, after_failed.text
        view_after_failed = after_failed.json()
        assert view_after_failed["status"] == "AWAITING_APPROVAL"
        assert view_after_failed["approval"] is None
        assert view_after_failed["approval_digest"] is None
        assert view_after_failed["proposal_digest"] == before_digest
        assert view_after_failed["audit_history"] == before_audit
        assert view_after_failed["audit"]["chain_valid"] is True
        assert view_after_failed["audit"]["workspace_chain_valid"] is True
        with p72_pg.engine.connect() as connection:
            row_status = connection.execute(
                text("SELECT status, approval_digest FROM engineering_workflow_runs WHERE id = :id"),
                {"id": wf_id},
            ).one()
            event_count = connection.execute(
                text(
                    "SELECT count(*) FROM engineering_workflow_audit_event"
                    "s WHERE workflow_id = :id"
                ),
                {"id": wf_id},
            ).scalar_one()
        assert row_status[0] == "AWAITING_APPROVAL"
        assert row_status[1] is None
        assert event_count == len(before_audit)

        approved = client.post(
            f"{wf_base}/{wf_id}/approve",
            headers=origin_headers,
            json={
                "reason": "Approval succeeds after audit recorder recovers",
                "approved_operations": list(DEFAULT_APPROVAL_OPERATIONS),
            },
        )
        assert approved.status_code == 200, approved.text
        approved_view = approved.json()
        assert approved_view["status"] == "APPROVED"
        assert approved_view["approval_digest"]
        assert approved_view["audit"]["chain_valid"] is True
        assert approved_view["audit"]["workspace_chain_valid"] is True
        assert approved_view["audit_history"][-1]["stage"] == "human_approval_recorded"
        assert approved_view["audit_history"][-1]["stage"] == "human_approval_recorded"
        assert sum(
            1 for event in approved_view["audit_history"] if event["stage"] == "human_approval_recorded"
        ) == 1

    evidence = {
        "gate": "Gate 2 - PostgreSQL transactional audit consistency",
        "database": {
            "host": p72_pg.host,
            "port": p72_pg.port,
            "name": p72_pg.name,
        },
        "workflow_id": wf_id,
        "audit_failure": {
            "status_code": failed.status_code,
            "code": failed.json()["code"],
            "row_remained_awaiting_approval": True,
            "approval_rolled_back": True,
            "audit_event_count_unchanged": True,
            "workflow_chain_valid_after_rollback": True,
        },
        "recovered_approval": {
            "status_code": approved.status_code,
            "status": approved_view["status"],
            "approval_digest_present": True,
            "chain_valid": approved_view["audit"]["chain_valid"],
            "workspace_chain_valid": approved_view["audit"]["workspace_chain_valid"],
            "human_approval_events": 1,
        },
        "result": "PASS",
    }
    _write_evidence("gate2_audit_consistency_evidence.json", evidence)


def test_p7_2_gate4_multiprocess_concurrency_fencing_isolation(p72_pg, tmp_path):
    _initialize_pg(p72_pg.engine)
    repo, head = _make_git_repo(tmp_path)
    workspace_base = tmp_path / "exec_ws"
    encryption_key = Fernet.generate_key().decode()
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    worker_a = WorkerHandle(
        name="gate4-worker-a",
        port=_free_port(),
        pg_url=p72_pg.url,
        source_root=repo,
        head=head,
        workspace_base=workspace_base,
        encryption_key=encryption_key,
        log_path=log_dir / "worker_a.log",
    )
    worker_b = WorkerHandle(
        name="gate4-worker-b",
        port=_free_port(),
        pg_url=p72_pg.url,
        source_root=repo,
        head=head,
        workspace_base=workspace_base,
        encryption_key=encryption_key,
        log_path=log_dir / "worker_b.log",
    )
    evidence: dict = {
        "gate": "Gate 4 - multi-worker PostgreSQL concurrency rehearsal",
        "postgres": {
            "host": p72_pg.host,
            "port": p72_pg.port,
            "name": p72_pg.name,
            "pg_version": worker_a.state()["pg_version"],
            "schema_revisions": worker_a.state()["schema_revisions"],
        },
        "workers": [
            {
                "name": worker_a.name,
                "pid": worker_a.pid,
                "port": worker_a.port,
                "startup_seconds": worker_a.startup_seconds,
            },
            {
                "name": worker_b.name,
                "pid": worker_b.pid,
                "port": worker_b.port,
                "startup_seconds": worker_b.startup_seconds,
            },
        ],
        "independence": {
            "distinct_pids": worker_a.pid != worker_b.pid,
            "distinct_ports": worker_a.port != worker_b.port,
            "shared_database": True,
        },
        "live_provider_calls": False,
    }
    owner_a = _client(worker_a.base_url)
    try:
        email = f"p72-gate4-{uuid.uuid4().hex[:10]}@example.test"
        password = "P72-" + uuid.uuid4().hex + "!a1"
        ctx = _register_and_bootstrap(owner_a, email=email, password=password)
        ws_id = ctx["workspace_id"]
        project_id = ctx["project_id"]
        wf_base = f"/api/v1/workspaces/{ws_id}/projects/{project_id}/workflows"
        owner_b = _client(worker_b.base_url, cookies=owner_a.cookies)

        bind_resp = httpx.post(
            worker_b.base_url + "/__p7_2_fixture/bind-repo",
            headers={"Origin": ORIGIN_WEB},
            json={"workspace_id": ws_id, "project_id": project_id},
            timeout=15,
        )
        assert bind_resp.status_code == 200, bind_resp.text
        evidence["repo_binding"] = bind_resp.json()

        # Prepare a regular member and a separate tenant owner for authorization tests.
        member = _client(worker_b.base_url)
        member_email = f"p72-member-{uuid.uuid4().hex[:8]}@example.test"
        member_password = "P72-" + uuid.uuid4().hex + "!a1"
        assert member.post(
            "/api/v1/auth/register",
            json={"email": member_email, "password": member_password},
        ).status_code == 201
        member_id = member.get("/api/v1/me").json()["id"]
        add_member = httpx.post(
            worker_a.base_url + "/__p7_2_fixture/add-member",
            headers={"Origin": ORIGIN_WEB},
            json={"workspace_id": ws_id, "user_id": member_id, "role": "member"},
            timeout=15,
        )
        assert add_member.status_code == 200, add_member.text
        assert member.get(wf_base).status_code == 200

        tenant = _client(worker_a.base_url)
        tenant_email = f"p72-tenant-{uuid.uuid4().hex[:8]}@example.test"
        tenant_password = "P72-" + uuid.uuid4().hex + "!a1"
        assert tenant.post(
            "/api/v1/auth/register",
            json={"email": tenant_email, "password": tenant_password},
        ).status_code == 201
        tenant_ws = tenant.post(
            "/api/v1/workspaces", json={"name": "P7.2 Separate Tenant Workspace"}
        )
        assert tenant_ws.status_code == 201, tenant_ws.text
        tenant_ws_id = tenant_ws.json()["id"]

        anonymous = _client(worker_a.base_url)
        unauth_get = anonymous.get(wf_base)
        unauth_start = anonymous.post(
            wf_base, headers={"Idempotency-Key": "anon-key"}, json=_start_body()
        )
        assert unauth_get.status_code == 401
        assert unauth_start.status_code == 401
        evidence["unauthenticated"] = {
            "list_status": unauth_get.status_code,
            "start_status": unauth_start.status_code,
        }

        cross_tenant = {
            "list": tenant.get(wf_base).status_code,
            "create": tenant.post(
                wf_base,
                headers={"Idempotency-Key": "tenant-key"},
                json=_start_body(),
            ).status_code,
        }
        assert cross_tenant["list"] == 404
        assert cross_tenant["create"] == 404
        evidence["cross_tenant"] = {
            **cross_tenant,
            "tenant_workspace_id_present": bool(tenant_ws_id),
        }

        openapi = anonymous.get("/openapi.json")
        assert openapi.status_code == 200
        workflow_paths = [
            path for path in openapi.json()["paths"] if "/workflows" in path
        ]
        assert workflow_paths
        assert not any(path.endswith("/execute") for path in workflow_paths)
        no_execute = owner_a.post(f"{wf_base}/wfp_any/execute", json={})
        assert no_execute.status_code in (404, 405)
        evidence["no_execute_route"] = {
            "workflow_openapi_paths": sorted(workflow_paths),
            "execute_endpoint_status": no_execute.status_code,
        }

        spoof = owner_a.post(
            wf_base,
            headers={"Idempotency-Key": "spoof-key"},
            json={**_start_body(), "workspace_id": tenant_ws_id},
        )
        assert spoof.status_code == 422
        assert owner_a.get(wf_base).json()["workflows"] == []
        evidence["body_spoofing"] = {"status": spoof.status_code}

        # Idempotent start across workers.
        start_key = "p72-mp-idem-1"
        start_body = _start_body(
            objective="Multi-worker P7.2 investigation for approval race"
        )
        start_started = time.perf_counter()
        started = owner_a.post(
            wf_base, headers={"Idempotency-Key": start_key}, json=start_body
        )
        start_seconds = round(time.perf_counter() - start_started, 3)
        assert started.status_code == 201, started.text
        wf_main = started.json()
        _assert_ready_view(wf_main)
        main_id = wf_main["workflow_id"]
        main_digest = wf_main["proposal_digest"]

        replay = owner_b.post(
            wf_base, headers={"Idempotency-Key": start_key}, json=start_body
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["workflow_id"] == main_id
        assert replay.json()["status"] == "AWAITING_APPROVAL"
        conflict = owner_b.post(
            wf_base,
            headers={"Idempotency-Key": start_key},
            json={**start_body, "objective": "Idempotency conflict objective"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        assert len(owner_a.get(wf_base).json()["workflows"]) == 1
        evidence["idempotency"] = {
            "start_status": started.status_code,
            "start_seconds": start_seconds,
            "replay_status": replay.status_code,
            "replay_same_workflow": replay.json()["workflow_id"] == main_id,
            "conflict_status": conflict.status_code,
            "conflict_code": conflict.json()["code"],
            "row_count_after_replays": 1,
        }

        # Concurrent approvals from two independent workers.
        approve_clients = [
            _client(worker_a.base_url, cookies=owner_a.cookies),
            _client(worker_b.base_url, cookies=owner_b.cookies),
        ]
        barrier = threading.Barrier(2)

        def approve_once(index: int):
            client = approve_clients[index]
            barrier.wait(timeout=10)
            started_t = time.perf_counter()
            response = client.post(
                f"{wf_base}/{main_id}/approve",
                json={
                    "reason": f"Concurrent approval attempt from worker {index}",
                    "approved_operations": list(DEFAULT_APPROVAL_OPERATIONS),
                },
            )
            elapsed = round(time.perf_counter() - started_t, 3)
            try:
                body = response.json()
            except Exception:
                body = {}
            return {
                "worker": worker_a.name if index == 0 else worker_b.name,
                "pid": worker_a.pid if index == 0 else worker_b.pid,
                "status": response.status_code,
                "code": body.get("code"),
                "body_status": body.get("status"),
                "approval_digest": body.get("approval_digest"),
                "elapsed_seconds": elapsed,
            }

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                approve_results = list(pool.map(approve_once, [0, 1]))
        finally:
            for client in approve_clients:
                client.close()
        assert sorted(item["status"] for item in approve_results) == [200, 409]
        winner = next(item for item in approve_results if item["status"] == 200)
        loser = next(item for item in approve_results if item["status"] == 409)
        assert winner["body_status"] == "APPROVED"
        assert winner["approval_digest"]
        assert loser["code"] == "WORKFLOW_NOT_APPROVABLE"
        detail_a = owner_a.get(f"{wf_base}/{main_id}")
        detail_b = owner_b.get(f"{wf_base}/{main_id}")
        assert detail_a.status_code == 200 and detail_b.status_code == 200
        main_a = detail_a.json()
        main_b = detail_b.json()
        assert main_a["status"] == main_b["status"] == "APPROVED"
        assert main_a["approval_digest"] == main_b["approval_digest"] == winner["approval_digest"]
        assert main_a["proposal_digest"] == main_b["proposal_digest"] == main_digest
        assert main_a["audit"]["chain_valid"] is True
        assert main_a["audit"]["workspace_chain_valid"] is True
        assert main_b["audit"]["chain_valid"] is True
        assert main_b["audit"]["workspace_chain_valid"] is True
        assert sum(
            1 for event in main_a["audit_history"] if event["stage"] == "human_approval_recorded"
        ) == 1
        evidence["concurrent_approval"] = {
            "workflow_id": main_id,
            "results": approve_results,
            "final_status": main_a["status"],
            "human_approval_event_count": 1,
            "proposal_digest": main_a["proposal_digest"],
            "approval_digest": main_a["approval_digest"],
            "chain_valid": main_a["audit"]["chain_valid"],
            "workspace_chain_valid": main_a["audit"]["workspace_chain_valid"],
        }

        # Authorization negatives: non-owner member and cross-tenant user on real workflow.
        member_approve = member.post(
            f"{wf_base}/{main_id}/approve",
            json={"reason": "Member should not be able to approve"},
        )
        member_reject = member.post(
            f"{wf_base}/{main_id}/reject", json={"reason": "Member should not reject"}
        )
        member_resume = member.post(f"{wf_base}/{main_id}/resume")
        assert member_approve.status_code in (403, 404)
        assert member_reject.status_code in (403, 404)
        assert member_resume.status_code in (403, 404)
        cross_detail = tenant.get(f"{wf_base}/{main_id}")
        cross_approve = tenant.post(
            f"{wf_base}/{main_id}/approve", json={"reason": "Cross-tenant approval"}
        )
        assert cross_detail.status_code == 404
        assert cross_approve.status_code == 404
        evidence["authorization_negatives"] = {
            "member_approve_status": member_approve.status_code,
            "member_reject_status": member_reject.status_code,
            "member_resume_status": member_resume.status_code,
            "cross_tenant_detail_status": cross_detail.status_code,
            "cross_tenant_approve_status": cross_approve.status_code,
        }

        # Competing resume claims on a FAILED workflow across two workers.
        state_a_before_fail = worker_a.state()
        state_b_before_fail = worker_b.state()
        assert worker_a.configure(fail_next=True)["control"]["fail_next"] is True
        failed_start = owner_a.post(
            wf_base,
            headers={"Idempotency-Key": "p72-mp-fail-1"},
            json=_start_body(objective="Workflow for competing resume claim rehearsal"),
        )
        assert failed_start.status_code == 409, failed_start.text
        failed_body = failed_start.json()
        fail_id = failed_body["workflow_id"]
        assert failed_body["code"] == "WORKFLOW_MODEL_PROPOSAL_FAILED"
        assert failed_body["failure_stage"] == "model_proposal"
        failed_detail = owner_b.get(f"{wf_base}/{fail_id}")
        assert failed_detail.status_code == 200, failed_detail.text
        failed_view = failed_detail.json()
        assert failed_view["status"] == "FAILED"
        assert failed_view["failure"]["code"] == "WORKFLOW_MODEL_PROPOSAL_FAILED"
        assert failed_view["audit"]["chain_valid"] is True
        assert failed_view["audit"]["workspace_chain_valid"] is True

        resume_clients = [
            _client(worker_a.base_url, cookies=owner_a.cookies),
            _client(worker_b.base_url, cookies=owner_b.cookies),
        ]
        barrier_resume = threading.Barrier(2)

        def resume_once(index: int):
            client = resume_clients[index]
            barrier_resume.wait(timeout=10)
            started_t = time.perf_counter()
            response = client.post(f"{wf_base}/{fail_id}/resume")
            elapsed = round(time.perf_counter() - started_t, 3)
            try:
                body = response.json()
            except Exception:
                body = {}
            return {
                "worker": worker_a.name if index == 0 else worker_b.name,
                "pid": worker_a.pid if index == 0 else worker_b.pid,
                "status": response.status_code,
                "code": body.get("code"),
                "body_status": body.get("status"),
                "attempt": body.get("attempt"),
                "proposal_digest": body.get("proposal_digest"),
                "elapsed_seconds": elapsed,
            }

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                resume_results = list(pool.map(resume_once, [0, 1]))
        finally:
            for client in resume_clients:
                client.close()
        assert sorted(item["status"] for item in resume_results) == [200, 409]
        resume_winner = next(item for item in resume_results if item["status"] == 200)
        resume_loser = next(item for item in resume_results if item["status"] == 409)
        assert resume_winner["body_status"] == "AWAITING_APPROVAL"
        assert resume_winner["attempt"] == 2
        assert resume_loser["code"] == "WORKFLOW_RESUME_CONFLICT"
        resumed_detail_a = owner_a.get(f"{wf_base}/{fail_id}").json()
        resumed_detail_b = owner_b.get(f"{wf_base}/{fail_id}").json()
        assert resumed_detail_a["status"] == resumed_detail_b["status"] == "AWAITING_APPROVAL"
        assert resumed_detail_a["attempt"] == resumed_detail_b["attempt"] == 2
        assert resumed_detail_a["proposal_digest"] == resumed_detail_b["proposal_digest"]
        assert resumed_detail_a["audit"]["chain_valid"] is True
        assert resumed_detail_a["audit"]["workspace_chain_valid"] is True
        assert sum(
            1
            for event in resumed_detail_a["audit_history"]
            if event["stage"] == "workflow_resume_claimed"
        ) == 1
        state_a_after_resume = worker_a.state()
        state_b_after_resume = worker_b.state()
        proposer_delta_resume = (
            state_a_after_resume["proposer"]["call_count"]
            - state_a_before_fail["proposer"]["call_count"]
            + state_b_after_resume["proposer"]["call_count"]
            - state_b_before_fail["proposer"]["call_count"]
        )
        # One failed initial run + one resumed run = two proposer calls total.
        assert proposer_delta_resume == 2
        evidence["competing_resume"] = {
            "workflow_id": fail_id,
            "initial_failed_status": failed_start.status_code,
            "initial_failed_code": failed_body["code"],
            "results": resume_results,
            "final_status": resumed_detail_a["status"],
            "attempt": resumed_detail_a["attempt"],
            "workflow_resume_claimed_events": 1,
            "proposer_call_delta": proposer_delta_resume,
            "chain_valid": resumed_detail_a["audit"]["chain_valid"],
            "workspace_chain_valid": resumed_detail_a["audit"]["workspace_chain_valid"],
        }

        # Stale-worker lease fencing rehearsal.
        assert worker_b.configure(fail_next=True)["control"]["fail_next"] is True
        stale_failed = owner_b.post(
            wf_base,
            headers={"Idempotency-Key": "p72-mp-fail-2"},
            json=_start_body(objective="Workflow for stale-worker lease fencing"),
        )
        assert stale_failed.status_code == 409, stale_failed.text
        stale_id = stale_failed.json()["workflow_id"]
        assert owner_a.get(f"{wf_base}/{stale_id}").json()["status"] == "FAILED"

        assert worker_a.configure(
            lease_seconds=3, proposer_delay_seconds=10.0
        ) == {
            "control": {"fail_next": False, "proposer_delay_seconds": 10.0},
            "lease_seconds": 3,
        }
        assert worker_b.configure(lease_seconds=300, proposer_delay_seconds=0.0)[
            "lease_seconds"
        ] == 300

        stale_client_a = _client(worker_a.base_url, cookies=owner_a.cookies)
        stale_future: dict = {}

        def stale_worker_resume():
            started_t = time.perf_counter()
            response = stale_client_a.post(f"{wf_base}/{stale_id}/resume")
            elapsed = round(time.perf_counter() - started_t, 3)
            try:
                body = response.json()
            except Exception:
                body = {}
            stale_future.update(
                {
                    "status": response.status_code,
                    "code": body.get("code"),
                    "workflow_id": body.get("workflow_id"),
                    "elapsed_seconds": elapsed,
                }
            )

        stale_thread = threading.Thread(target=stale_worker_resume, daemon=True)
        stale_thread.start()
        observed_claim = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with p72_pg.factory() as db:
                row = db.get(EngineeringWorkflowRunRecord, stale_id)
                if (
                    row is not None
                    and row.status == "RUNNING"
                    and row.lease_token
                    and row.lease_owner
                    and f"worker:{worker_a.pid}:" in row.lease_owner
                ):
                    observed_claim = {
                        "status": row.status,
                        "lease_owner": row.lease_owner,
                        "lease_token_sha256_prefix": hashlib.sha256(
                            row.lease_token.encode()
                        ).hexdigest()[:12],
                        "lease_expires_at": row.lease_expires_at,
                        "attempt": row.attempt,
                    }
                    break
            time.sleep(0.1)
        assert observed_claim is not None, "Worker A did not claim the resume lease."
        # The lease is valid through its expiry second; takeover is allowed only after it.
        while int(time.time()) <= (observed_claim["lease_expires_at"] or 0):
            time.sleep(0.1)
        assert stale_thread.is_alive(), "Worker A finished before lease takeover."
        takeover_started = time.perf_counter()
        takeover = owner_b.post(f"{wf_base}/{stale_id}/resume")
        takeover_seconds = round(time.perf_counter() - takeover_started, 3)
        assert takeover.status_code == 200, takeover.text
        takeover_view = takeover.json()
        assert takeover_view["status"] == "AWAITING_APPROVAL"
        assert takeover_view["attempt"] == 3
        assert takeover_view["proposal_digest"]
        assert takeover_view["audit"]["chain_valid"] is True
        assert takeover_view["audit"]["workspace_chain_valid"] is True

        # Observe worker B lease while worker A sleeps; then wait for A's fenced result.
        with p72_pg.factory() as db:
            after_takeover_row = db.get(EngineeringWorkflowRunRecord, stale_id)
            after_takeover = {
                "status": after_takeover_row.status,
                "attempt": after_takeover_row.attempt,
                "lease_expires_at": after_takeover_row.lease_expires_at,
                "lease_token_present_during_run": None,
            }
        stale_thread.join(timeout=35)
        assert not stale_thread.is_alive(), "Stale worker A did not finish in time."
        assert stale_future["status"] == 409, stale_future
        assert stale_future["code"] == "WORKFLOW_LEASE_LOST"
        assert stale_future["workflow_id"] == stale_id
        stale_client_a.close()

        final_stale_a = owner_a.get(f"{wf_base}/{stale_id}").json()
        final_stale_b = owner_b.get(f"{wf_base}/{stale_id}").json()
        assert final_stale_a["status"] == final_stale_b["status"] == "AWAITING_APPROVAL"
        assert final_stale_a["attempt"] == final_stale_b["attempt"] == 3
        assert final_stale_a["proposal_digest"] == takeover_view["proposal_digest"]
        assert final_stale_b["proposal_digest"] == takeover_view["proposal_digest"]
        assert final_stale_a["approval"] is None
        assert final_stale_a["lease_expires_at"] is None
        assert final_stale_a["audit"]["chain_valid"] is True
        assert final_stale_a["audit"]["workspace_chain_valid"] is True
        assert final_stale_b["audit"]["chain_valid"] is True
        assert final_stale_b["audit"]["workspace_chain_valid"] is True
        stale_stages = [event["stage"] for event in final_stale_a["audit_history"]]
        assert stale_stages.count("workflow_resume_claimed") == 2
        assert stale_stages.count("workflow_persisted") == 1
        stale_sequences = [event["sequence"] for event in final_stale_a["audit_history"]]
        assert stale_sequences == list(range(1, len(stale_sequences) + 1))
        evidence["stale_worker_fencing"] = {
            "workflow_id": stale_id,
            "initial_status": "FAILED",
            "claimed_by_worker": "gate4-worker-a",
            "claim": observed_claim,
            "worker_a_configured_lease_seconds": 3,
            "worker_a_proposer_delay_seconds": 10.0,
            "lease_expired_before_takeover": True,
            "takeover_worker": "gate4-worker-b",
            "takeover": {
                "status": takeover.status_code,
                "body_status": takeover_view["status"],
                "attempt": takeover_view["attempt"],
                "proposal_digest": takeover_view["proposal_digest"],
                "elapsed_seconds": takeover_seconds,
                "row_after_takeover": after_takeover,
            },
            "stale_worker_result": stale_future,
            "final": {
                "status": final_stale_a["status"],
                "attempt": final_stale_a["attempt"],
                "proposal_digest_matches_takeover": True,
                "approval": None,
                "lease_expires_at": final_stale_a["lease_expires_at"],
                "workflow_resume_claimed_events": 2,
                "workflow_persisted_events": 1,
                "audit_sequences_contiguous": True,
                "chain_valid": final_stale_a["audit"]["chain_valid"],
                "workspace_chain_valid": final_stale_a["audit"]["workspace_chain_valid"],
            },
            "worker_a_fenced_out": True,
        }

        # Final combined evidence: harness zero writes, audit rows, workspace isolation.
        state_a = worker_a.state()
        state_b = worker_b.state()
        assert worker_a.configure(lease_seconds=300, proposer_delay_seconds=0.0)
        assert worker_b.configure(lease_seconds=300, proposer_delay_seconds=0.0)
        for state in (state_a, state_b):
            assert state["harness"]["write_request_count"] == 0
            assert state["harness"]["write_ops"] == []
            assert set(state["harness"]["read_ops"]) <= READ_ONLY_PROVIDER_OPERATIONS
            assert state["harness"]["branches"] == ["main"]
            assert state["harness"]["pull_count"] == 0
            assert state["harness"]["commit_count"] == 1
        with p72_pg.engine.connect() as connection:
            run_count = connection.execute(
                text(
                    "SELECT count(*) FROM engineering_workflow_runs WHERE workspace_id = :ws"
                ),
                {"ws": ws_id},
            ).scalar_one()
            event_count = connection.execute(
                text(
                    "SELECT count(*) FROM engineering_workflow_audit_events WHERE workspace_id = :ws"
                ),
                {"ws": ws_id},
            ).scalar_one()
            workspace_audit_count = connection.execute(
                text("SELECT count(*) FROM audit_events WHERE workspace_id = :ws"),
                {"ws": ws_id},
            ).scalar_one()
            tenant_rows = connection.execute(
                text(
                    "SELECT count(*) FROM engineering_workflow_runs WHERE workspace_id = :ws"
                ),
                {"ws": tenant_ws_id},
            ).scalar_one()
            sequences_rows = connection.execute(
                text(
                    "SELECT workflow_id, sequence FROM engineering_workflow_audit_events "
                    "WHERE workspace_id = :ws ORDER BY workflow_id, sequence"
                ),
                {"ws": ws_id},
            ).all()
        assert run_count == 3
        assert tenant_rows == 0
        grouped: dict[str, list[int]] = {}
        for workflow_id, sequence in sequences_rows:
            grouped.setdefault(workflow_id, []).append(sequence)
        for sequences in grouped.values():
            assert sequences == list(range(1, len(sequences) + 1))

        repo_status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert repo_status == ""
        assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR

        evidence["final_state"] = {
            "database_row_counts": {
                "workspace_workflow_runs": run_count,
                "workspace_workflow_audit_events": event_count,
                "workspace_audit_events": workspace_audit_count,
                "tenant_workflow_runs": tenant_rows,
                "audit_sequences_contiguous": True,
            },
            "worker_a_state": {
                "pid": state_a["pid"],
                "port": state_a["port"],
                "harness": state_a["harness"],
                "proposer_call_count": state_a["proposer"]["call_count"],
            },
            "worker_b_state": {
                "pid": state_b["pid"],
                "port": state_b["port"],
                "harness": state_b["harness"],
                "proposer_call_count": state_b["proposer"]["call_count"],
            },
            "source_repo_unchanged": True,
            "zero_github_writes": True,
        }
        evidence["result"] = "PASS"
        for client in (owner_a, owner_b, member, tenant, anonymous):
            client.close()
    finally:
        for client in (owner_a,):
            if not client.is_closed:
                client.close()
        stop_a = worker_a.stop()
        stop_b = worker_b.stop()
        evidence.setdefault("workers", [])
        # Stop results are recorded separately so startup metadata is preserved.
        evidence["worker_exits"] = [stop_a, stop_b]
        _write_evidence("gate4_concurrency_evidence.json", evidence)
