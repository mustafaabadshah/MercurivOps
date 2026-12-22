"""Focused P7.3 five-item correction regression tests (offline, zero live calls).

C1 - Unified typed provenance display (never infer Composio, never default unknown to false).
C2 - Exact 64-bit GitHub run IDs as decimal strings with unsafe numeric rejection.
C3 - Read-only operation_id propagation, authority denial, and error classification.
C4 - Rotation-state reconciliation dependency restored and fail-closed.
C5 - Composio account references never reach the vault broker; broker-owned
     connections still resolve vaulted tokens while the frozen read-only allowlist
     and write-execution boundary remain unchanged.
"""

from __future__ import annotations

import copy
import json
import logging
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

import foundation.app as app_module
from foundation.authorization import authorize_grant
from foundation.store import (
    EngineeringWorkflowAuditEventRecord,
    EngineeringWorkflowRunRecord,
    Project,
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
)
from foundation.v3.ci_investigation import (
    CAPABILITY_GAP_CI_JOB_LOGS,
    COMPOSIO_SOURCE,
    M50_SOURCE,
    MANAGED_EVIDENCE_MODE,
    WRITE_EXECUTION_DISABLED,
    ManagedInvestigationBinding,
    _resolve_provenance_view,
    derive_p73_view_fields,
    discover_candidate_workflow_runs,
    serialize_investigation_result_ids,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
    MANAGED_GITHUB_TOOL_SCHEMAS,
)
from foundation.v3.composio_routes import READ_OP
from foundation.v3.connection_broker import (
    CredentialRotationPending,
    ResourceGrantView,
    SelfServiceConnectionView,
    UniversalCredentialBroker,
    compute_effective_authority,
)
from foundation.v3.workflow_integration import (
    WorkflowDependencies,
    WorkflowIntegrationError,
    build_workflow_view,
    normalize_start_payload,
    normalize_workflow_run_id,
    resolve_workflow_context,
)
from foundation.v3.workflow_routes import WorkflowStartBody
from tests.test_p7_3_ci_investigation import (
    ACCOUNT_ID,
    CONN_ID,
    FAILED_RUN_ID,
    FakeP73Proposer,
    JOB_ID,
    _bootstrap,
    _make_app,
    _make_git_repo,
    _seed_managed_binding,
    _wf_url,
    build_p73_transport,
)

REPO_ID = FAILED_RUN_ID
FULL_NAME = "octo-org/p73-correction-repo"
INSTALL_ID = 4242
HEAD = "a" * 40
BROKER_SECRET = "ghp_brokerp73disposablesecret9f2c8a7b6d5e"
INITIAL_SECRET = "p73c4-disposable-initial-secret"
ROTATED_SECRET = "p73c4-disposable-rotated-secret-2"
ROTATED_SECRET_2 = "p73c4-disposable-rotated-secret-3"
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


@pytest.fixture(autouse=True)
def _offline_env(monkeypatch):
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
        "MERCURIVOPS_PERSISTENCE_MODE",
        "MERCURIVOPS_DATABASE",
    ):
        monkeypatch.delenv(key, raising=False)


def _forbid_broker_resolve(monkeypatch):
    calls: list[dict] = []

    def _spy(self, *args, **kwargs):
        calls.append({"args": [str(a) for a in args], "kwargs": sorted(kwargs)})
        raise AssertionError("vault broker must not be touched for this path")

    monkeypatch.setattr(UniversalCredentialBroker, "resolve_for_execution", _spy)
    return calls


def _forbid_live_client(monkeypatch):
    calls: list[dict] = []

    def _spy(*args, **kwargs):
        calls.append({"args": [str(a) for a in args], "kwargs": sorted(kwargs)})
        raise AssertionError("live GitHub client must not be constructed for this path")

    monkeypatch.setattr(app_module, "LiveGitHubClient", _spy)
    return calls


# ---------------------------------------------------------------------------
# C1 - Provenance display
# ---------------------------------------------------------------------------


def test_c1_provenance_resolution_matrix():
    missing = _resolve_provenance_view(None, [])
    assert missing["provenance_status"] == "unavailable"
    assert missing["evidence_retrieved_via"] is None
    assert missing["evidence_retrieval_source"] is None
    assert missing["managed_execution_used"] is None
    assert missing["managed_capability_used"] is None
    assert missing["managed_execute_called"] is None
    assert "composio_managed" not in missing

    empty = _resolve_provenance_view({}, [])
    assert empty["provenance_status"] == "unavailable"
    assert empty["evidence_retrieved_via"] is None
    assert empty["managed_execution_used"] is None

    # Evidence mode alone must not imply Composio usage or default unknown flags to false.
    mode_only = _resolve_provenance_view({"evidence_mode": MANAGED_EVIDENCE_MODE}, [])
    assert mode_only["provenance_status"] == "unknown"
    assert mode_only["evidence_retrieved_via"] is None
    assert mode_only["evidence_retrieval_source"] is None
    assert mode_only["managed_execution_used"] is None
    assert mode_only["managed_capability_used"] is None
    assert mode_only["managed_execute_called"] is None

    managed = _resolve_provenance_view(
        {
            "evidence_mode": MANAGED_EVIDENCE_MODE,
            "managed_execution_used": True,
            "evidence_retrieved_via": COMPOSIO_SOURCE,
            "composio_managed": {"used": True, "allowlist_unchanged": True},
        },
        [],
    )
    assert managed["provenance_status"] == "available"
    assert managed["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert managed["managed_execution_used"] is True
    assert managed["managed_capability_used"] is True
    assert managed["managed_execute_called"] is True
    assert managed["composio_managed"]["used"] is True
    assert managed["composio_managed"]["allowlist_unchanged"] is True

    m50 = _resolve_provenance_view(
        {
            "managed_execution_used": False,
            "evidence_retrieved_via": M50_SOURCE,
            "m50_github_engine": {"used": True, "source": M50_SOURCE},
        },
        [{"retrieval_source": M50_SOURCE}],
    )
    assert m50["provenance_status"] == "available"
    assert m50["evidence_retrieved_via"] == M50_SOURCE
    assert m50["managed_execution_used"] is False
    assert m50["managed_capability_used"] is False
    assert m50["managed_execute_called"] is False
    assert m50["m50_github_engine"]["used"] is True

    mixed = _resolve_provenance_view(
        None,
        [{"retrieval_source": COMPOSIO_SOURCE}, {"retrieval_source": M50_SOURCE}],
    )
    assert mixed["provenance_status"] == "available"
    assert mixed["evidence_retrieved_via"] == "mixed"
    assert mixed["evidence_retrieval_source"] == "mixed"
    assert mixed["managed_execution_used"] is None


def test_c1_candidate_discovery_provenance_and_string_ids():
    calls: list[dict] = []

    class _Adapter:
        def execute_governed_tool(self, **kwargs):
            calls.append(kwargs)
            return {
                "tool": kwargs["tool_slug"],
                "repository_id": REPO_ID,
                "repository": FULL_NAME,
                "data": {
                    "workflow_runs": [
                        {
                            "id": REPO_ID,
                            "workflow_id": "101",
                            "name": "CI",
                            "status": "completed",
                            "conclusion": "failure",
                            "head_branch": "main",
                            "head_sha": HEAD,
                            "event": "push",
                            "run_attempt": 1,
                            "created_at": "2026-12-17T10:00:00Z",
                            "updated_at": "2026-12-17T10:05:00Z",
                            "html_url": f"https://github.com/{FULL_NAME}/actions/runs/{REPO_ID}",
                            "repository": {"id": REPO_ID, "full_name": FULL_NAME},
                            "head_repository": {"id": REPO_ID, "full_name": FULL_NAME},
                        }
                    ]
                },
                "truncated": False,
                "redacted_secrets": 0,
                "session_id": "csess_c1",
                "execution_mode": "session",
                "untrusted_content": True,
            }

    binding = ManagedInvestigationBinding(
        workspace_id="ws_c1",
        project_id="proj_c1",
        repository_record_id="repo_c1",
        repository_github_id=REPO_ID,
        repository_full_name=FULL_NAME,
        connection_id="conn_c1",
        connected_account_id="ca_conn_c1",
        connection_view=None,  # type: ignore[arg-type]
        grant_id="rg_c1",
        grant_view=None,  # type: ignore[arg-type]
        actor_id="user_c1",
        actor_role="owner",
        adapter=_Adapter(),
    )
    result = discover_candidate_workflow_runs(binding, limit=5)
    assert calls and calls[0]["tool_slug"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    assert calls[0]["expected_repository_id"] == REPO_ID
    assert calls[0]["authorized_repository_full_name"] == FULL_NAME
    assert len(result["runs"]) == 1
    run = result["runs"][0]
    assert isinstance(run["id"], str)
    assert run["id"] == str(REPO_ID)
    assert run["id_text"] == str(REPO_ID)
    prov = result["provenance"]
    assert prov["provenance_status"] == "available"
    assert prov["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert prov["managed_execution_used"] is True
    assert prov["managed_capability_used"] is True
    assert prov["managed_execute_called"] is True
    assert prov["allowlist_unchanged"] is True
    assert prov["composio_managed"]["used"] is True
    assert prov["composio_managed"]["allowlist_unchanged"] is True
    assert prov["m50_github_engine"]["used"] is False
    assert prov["m50_github_engine"]["operations_used"] == []
    assert prov["fallback_allowed"] is False
    assert prov["bypass_allowed"] is False
    assert result["source"] == COMPOSIO_SOURCE
    assert result["write_execution"] == WRITE_EXECUTION_DISABLED
    assert result["write_execution_enabled"] is False


def _synthetic_p73_result(provenance: dict, *, items: list[dict] | None = None) -> dict:
    if items is None:
        items = [
            {
                "evidence_id": "ev_run_c1",
                "evidence_type": "workflow_run",
                "repository_id": REPO_ID,
                "repository_full_name": FULL_NAME,
                "run_id": REPO_ID,
                "retrieval_source": COMPOSIO_SOURCE,
                "source_tool": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
                "retrieved_at": "2026-12-17T10:00:00Z",
                "content_digest": "b" * 64,
                "availability": "available",
                "details": {
                    "id": REPO_ID,
                    "run_id": REPO_ID,
                    "name": "CI",
                    "status": "completed",
                    "conclusion": "failure",
                    "head_branch": "main",
                    "head_sha": HEAD,
                },
                "redaction": {"applied": False, "redacted_count": 0},
                "truncation": {"truncated": False},
            },
            {
                "evidence_id": "ev_job_c1",
                "evidence_type": "workflow_job",
                "repository_id": REPO_ID,
                "repository_full_name": FULL_NAME,
                "run_id": REPO_ID,
                "job_id": JOB_ID,
                "retrieval_source": COMPOSIO_SOURCE,
                "source_tool": "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
                "retrieved_at": "2026-12-17T10:00:00Z",
                "content_digest": "c" * 64,
                "availability": "available",
                "details": {
                    "id": JOB_ID,
                    "run_id": REPO_ID,
                    "name": "test",
                    "status": "completed",
                    "conclusion": "failure",
                    "failed_step": "Run pytest",
                },
                "redaction": {"applied": False, "redacted_count": 0},
                "truncation": {"truncated": False},
            },
            {
                "evidence_id": "ev_log_c1",
                "evidence_type": "ci_log",
                "repository_id": REPO_ID,
                "repository_full_name": FULL_NAME,
                "run_id": REPO_ID,
                "retrieval_source": M50_SOURCE,
                "source_tool": "read_logs",
                "retrieved_at": "2026-12-17T10:00:00Z",
                "content_digest": "d" * 64,
                "availability": "unavailable",
                "failure_code": "CI_LOG_UNAVAILABLE",
                "failure_reason": "No authorized log reader.",
                "details": {"run_id": REPO_ID, "job_id": None},
                "redaction": {"applied": False, "redacted_count": 0},
                "truncation": {"truncated": False},
            },
        ]
    return {
        "contract_version": "p7.3",
        "workspace_id": "ws_c1",
        "project_id": "proj_c1",
        "repository": {
            "repository_record_id": "repo_c1",
            "github_repository_id": REPO_ID,
            "full_name": FULL_NAME,
        },
        "objective": "Investigate CI failure",
        "failing_run_id": REPO_ID,
        "commit_sha": HEAD,
        "base_branch": "main",
        "evidence_items": items,
        "evidence_gaps": [
            {
                "code": "CI_LOG_UNAVAILABLE",
                "need": "ci_job_logs",
                "message": "CI job logs unavailable.",
                "retrieval_source": M50_SOURCE,
                "fallback_allowed": False,
                "bypass_allowed": False,
            }
        ],
        "provenance": provenance,
        "diagnosis": {
            "failure_summary": "Test failed.",
            "likely_root_cause": "Broken multiply.",
            "supporting_evidence_ids": ["ev_run_c1", "ev_job_c1"],
            "reasoning": "Pinned file and job metadata.",
            "confidence": 0.9,
            "uncertainty": "High confidence.",
            "missing_evidence": [],
            "limitations": ["CI job logs unavailable."],
            "remediation": ["Fix multiply."],
            "affected_locations": [],
            "actionable": True,
        },
        "diagnosis_validation": {"validated": True},
        "diagnosis_digest": "e" * 64,
        "model_metadata": {"offline_deterministic": True, "live_model_call_made": False},
        "proposed_edits": [],
        "patch": None,
        "patch_validation": {},
        "approval_operations": [],
        "write_execution_enabled": False,
    }


def _synthetic_row(result: dict) -> SimpleNamespace:
    return SimpleNamespace(
        id="wfp_c1",
        workspace_id="ws_c1",
        project_id="proj_c1",
        status="AWAITING_APPROVAL",
        objective="Investigate CI failure",
        repository_record_id="repo_c1",
        github_repository_id=REPO_ID,
        installation_id=INSTALL_ID,
        repository_full_name=FULL_NAME,
        created_by="user_c1",
        created_by_role="owner",
        created_at=1,
        updated_at=2,
        attempt=1,
        resumed_at=None,
        lease_expires_at=None,
        proposal_id=None,
        proposal_digest=None,
        approval_digest=None,
        result_json=json.dumps(result),
        approval_json=None,
        failure_json=None,
    )


def test_c1_c2_result_ids_and_view_provenance_consistency():
    explicit_provenance = {
        "evidence_mode": MANAGED_EVIDENCE_MODE,
        "provenance_status": "available",
        "evidence_retrieved_via": COMPOSIO_SOURCE,
        "evidence_retrieval_source": COMPOSIO_SOURCE,
        "managed_execution_used": True,
        "managed_capability_used": True,
        "managed_execute_called": True,
        "composio_managed": {
            "used": True,
            "source": COMPOSIO_SOURCE,
            "allowlist_unchanged": True,
        },
        "m50_github_engine": {
            "used": False,
            "source": None,
            "operations_used": [],
            "log_available": False,
        },
    }
    result = _synthetic_p73_result(explicit_provenance)
    persisted_snapshot = copy.deepcopy(result)

    serialized = serialize_investigation_result_ids(result)
    assert result == persisted_snapshot  # persisted representation keeps integer IDs
    assert serialized["failing_run_id"] == str(REPO_ID)
    assert isinstance(serialized["failing_run_id"], str)
    run_item = serialized["evidence_items"][0]
    job_item = serialized["evidence_items"][1]
    assert run_item["run_id"] == str(REPO_ID)
    assert run_item["details"]["id"] == str(REPO_ID)
    assert job_item["job_id"] == str(JOB_ID)
    assert job_item["run_id"] == str(REPO_ID)
    assert job_item["details"]["id"] == str(JOB_ID)
    assert job_item["details"]["run_id"] == str(REPO_ID)

    row = _synthetic_row(result)
    derived = derive_p73_view_fields(
        result, row=row, capability={"capabilities": [], "capability_gaps": []}
    )
    evidence = derived["evidence"]
    assert evidence["source"] == COMPOSIO_SOURCE
    assert evidence["failing_run"]["id"] == str(REPO_ID)
    assert evidence["failing_run"]["id_text"] == str(REPO_ID)
    assert evidence["jobs"][0]["id"] == str(JOB_ID)
    assert evidence["jobs"][0]["job_id"] == str(JOB_ID)
    assert evidence["jobs"][0]["run_id"] == str(REPO_ID)
    assert evidence["log_retrieval_source"] == M50_SOURCE
    assert evidence["log_available"] is False
    assert evidence["log_excerpt"] is None
    assert derived["investigation"]["failing_run_id"] == str(REPO_ID)
    assert evidence["provenance"]["evidence_retrieved_via"] == COMPOSIO_SOURCE

    view = build_workflow_view(row, [])
    assert view["contract_version"] == "p7.3"
    capability = view["capability_report"]
    assert capability["evidence_retrieval_source"] == COMPOSIO_SOURCE
    assert capability["managed_execution_used"] is True
    assert capability["provenance_status"] == "available"
    assert capability["log_retrieval_source"] == M50_SOURCE
    assert view["evidence"]["provenance"]["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert view["result"]["failing_run_id"] == str(REPO_ID)
    assert view["evidence"]["failing_run"]["id"] == str(REPO_ID)
    assert json.loads(row.result_json)["failing_run_id"] == REPO_ID

    # Missing provenance must never be inferred as Composio usage or defaulted to false.
    missing_result = _synthetic_p73_result({}, items=[])
    missing_row = _synthetic_row(missing_result)
    missing_view = build_workflow_view(missing_row, [])
    missing_prov = missing_view["evidence"]["provenance"]
    assert missing_prov["provenance_status"] == "unavailable"
    assert missing_prov["evidence_retrieved_via"] is None
    assert missing_prov["managed_execution_used"] is None
    assert missing_prov["managed_capability_used"] is None
    assert missing_prov["managed_execute_called"] is None
    assert missing_view["evidence"]["source"] == "unavailable"
    assert missing_view["evidence"]["log_retrieval_source"] == "unavailable"
    assert missing_view["capability_report"]["evidence_retrieval_source"] is None
    assert missing_view["capability_report"]["managed_execution_used"] is None
    assert missing_view["capability_report"]["provenance_status"] == "unavailable"
    assert COMPOSIO_SOURCE not in json.dumps(missing_view["evidence"]["provenance"])
    assert missing_view["result"]["failing_run_id"] == str(REPO_ID)

    # Legacy P7.1 result retains explicit M50 provenance.
    legacy_result = {"failing_run": {"id": 7001}, "evidence_files": [], "jobs": []}
    legacy_row = _synthetic_row(legacy_result)
    legacy_view = build_workflow_view(legacy_row, [])
    legacy_prov = legacy_view["evidence"]["provenance"]
    assert legacy_view["evidence"]["source"] == M50_SOURCE
    assert legacy_prov["evidence_retrieved_via"] == M50_SOURCE
    assert legacy_prov["managed_execution_used"] is False
    assert legacy_prov["managed_capability_used"] is False
    assert legacy_prov["managed_execute_called"] is False
    assert legacy_prov["provenance_status"] == "available"


# ---------------------------------------------------------------------------
# C2 - Exact 64-bit run IDs
# ---------------------------------------------------------------------------


def test_c2_normalize_run_id_rejects_unsafe_numeric_and_malformed_values():
    assert normalize_workflow_run_id(None) is None
    assert normalize_workflow_run_id(str(FAILED_RUN_ID)) == str(FAILED_RUN_ID)
    assert normalize_workflow_run_id("1") == "1"
    assert normalize_workflow_run_id("9" * 64) == "9" * 64
    assert normalize_workflow_run_id(123) == "123"
    assert normalize_workflow_run_id(9_007_199_254_740_991) == "9007199254740991"

    invalid = [
        FAILED_RUN_ID,  # unsafe integer > 2^53 - 1
        0,
        -1,
        True,
        False,
        1.0,
        "0",
        "001",
        "",
        " 123",
        "123 ",
        "+123",
        "-123",
        "1.23",
        "123abc",
        "1" * 65,
        [],
        {},
    ]
    for raw in invalid:
        with pytest.raises(WorkflowIntegrationError) as excinfo:
            normalize_workflow_run_id(raw)
        assert excinfo.value.status_code == 422, raw
        assert excinfo.value.code == "INVALID_RUN_ID", raw

    normalized = normalize_start_payload({"run_id": str(FAILED_RUN_ID)})
    assert normalized["run_id"] == str(FAILED_RUN_ID)
    with pytest.raises(WorkflowIntegrationError) as excinfo:
        normalize_start_payload({"run_id": FAILED_RUN_ID})
    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "INVALID_RUN_ID"


def test_c2_workflow_start_body_preserves_exact_string_and_rejects_unsafe_numeric():
    parsed = WorkflowStartBody(run_id=str(FAILED_RUN_ID))
    assert parsed.run_id == str(FAILED_RUN_ID)
    assert isinstance(parsed.run_id, str)
    assert WorkflowStartBody(run_id=123).run_id == "123"

    for bad in (FAILED_RUN_ID, "0", "001", "1" * 65, True, 1.5, "-7", ""):
        with pytest.raises(ValidationError):
            WorkflowStartBody(run_id=bad)


def test_c2_api_rejects_unsafe_numeric_and_malformed_run_ids(managed_ctx, monkeypatch):
    app = managed_ctx.app
    client = managed_ctx.client
    ctx = managed_ctx.ctx
    state = managed_ctx.state
    state["session_calls"].clear()
    state["tool_calls"].clear()
    state["requests"].clear()
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)

    bad_payloads = [
        {"run_id": FAILED_RUN_ID},
        {"run_id": "0"},
        {"run_id": "001"},
        {"run_id": "1e3"},
        {"run_id": "-5"},
        {"run_id": "+5"},
        {"run_id": 1.5},
        {"run_id": True},
        {"run_id": "1" * 65},
    ]
    for index, payload in enumerate(bad_payloads):
        resp = client.post(
            managed_ctx.base,
            headers={**ctx.headers, "Idempotency-Key": f"bad-run-id-{index}"},
            json={"objective": "Invalid run id must be rejected", **payload},
        )
        assert resp.status_code == 422, (payload, resp.status_code, resp.text)
        assert resp.status_code < 500
    assert state["session_calls"] == []
    assert state["tool_calls"] == []
    assert state["requests"] == []
    assert broker_calls == []
    assert live_calls == []
    with app.state.database() as db:
        rows = db.scalars(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
            )
        ).all()
        assert rows == []


# ---------------------------------------------------------------------------
# C3 / C5 - Managed Composio session path (production path without harness)
# ---------------------------------------------------------------------------


@pytest.fixture
def managed_ctx(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    harness_stub = SimpleNamespace(
        repository_id=REPO_ID, installation_id=INSTALL_ID, full_name=FULL_NAME
    )
    transport, state = build_p73_transport(
        repo_full_name=FULL_NAME,
        repository_id=REPO_ID,
        head=head,
        failed_run_id=REPO_ID,
        job_id=JOB_ID,
    )
    proposer = FakeP73Proposer(include_edits=False)
    app = _make_app(
        tmp_path,
        monkeypatch,
        harness=None,
        proposer=proposer,
        source_root=repo,
        transport=transport,
        db_name="p73_corr_managed.db",
    )
    with TestClient(app) as client:
        ctx = _bootstrap(
            client,
            email="corr-managed@example.com",
            workspace_name="P7.3 Correction Managed",
            project_name="Correction Managed Project",
        )
        _seed_managed_binding(
            app,
            state,
            ctx=ctx,
            harness=harness_stub,
            head=head,
            conn_id=CONN_ID,
            source_id="src_corr",
            repo_record_id="repo_corr",
        )
        yield SimpleNamespace(
            app=app,
            client=client,
            ctx=ctx,
            state=state,
            transport=transport,
            repo=repo,
            head=head,
            proposer=proposer,
            base=_wf_url(ctx),
        )


def test_c3_c5_managed_session_valid_journey_provenance_ids_and_authority(
    managed_ctx, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    app = managed_ctx.app
    client = managed_ctx.client
    ctx = managed_ctx.ctx
    state = managed_ctx.state
    base = managed_ctx.base
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)

    runs = client.get(f"{base}/runs", headers=ctx.headers)
    assert runs.status_code == 200, runs.text
    runs_body = runs.json()
    assert runs_body["source"] == COMPOSIO_SOURCE
    assert runs_body["evidence_mode"] == MANAGED_EVIDENCE_MODE
    assert runs_body["write_execution_enabled"] is False
    assert len(runs_body["runs"]) == 1
    listed_run = runs_body["runs"][0]
    assert isinstance(listed_run["id"], str)
    assert listed_run["id"] == str(FAILED_RUN_ID)
    assert listed_run["id_text"] == str(FAILED_RUN_ID)
    candidate_prov = runs_body["provenance"]
    assert candidate_prov["provenance_status"] == "available"
    assert candidate_prov["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert candidate_prov["managed_execution_used"] is True
    assert candidate_prov["managed_capability_used"] is True
    assert candidate_prov["managed_execute_called"] is True
    assert candidate_prov["allowlist_unchanged"] is True
    assert candidate_prov["composio_managed"]["used"] is True
    assert candidate_prov["composio_managed"]["allowlist_unchanged"] is True
    assert candidate_prov["composio_managed"]["execution_mode"] == "session"
    assert candidate_prov["m50_github_engine"]["used"] is False
    assert candidate_prov["m50_github_engine"]["operations_used"] == []
    assert candidate_prov["m50_github_engine"]["log_available"] is False
    assert candidate_prov["fallback_allowed"] is False
    assert candidate_prov["bypass_allowed"] is False

    started = client.post(
        base,
        headers={**ctx.headers, "Idempotency-Key": "corr-managed-1"},
        json={
            "objective": "Investigate the failing CI test and prepare a diagnosis",
            "run_id": str(FAILED_RUN_ID),
            "evidence_paths": ["calculator.py", "test_calculator.py"],
        },
    )
    assert started.status_code == 201, started.text
    body = started.json()
    wf_id = body["workflow_id"]
    assert body["status"] == "AWAITING_APPROVAL"
    assert body["contract_version"] == "p7.3"
    assert body["write_execution_enabled"] is False
    assert body["write_execution"]["enabled"] is False

    evidence = body["evidence"]
    prov = evidence["provenance"]
    assert evidence["source"] == COMPOSIO_SOURCE
    assert prov["provenance_status"] == "available"
    assert prov["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert prov["managed_execution_used"] is True
    assert prov["managed_capability_used"] is True
    assert prov["managed_execute_called"] is True
    assert prov["composio_managed"]["used"] is True
    assert prov["composio_managed"]["allowlist_unchanged"] is True
    assert prov["composio_managed"]["execution_mode"] == "session"
    assert prov["m50_github_engine"]["used"] is False
    assert prov["m50_github_engine"]["operations_used"] == []
    assert prov["m50_github_engine"]["log_available"] is False
    assert prov["fallback_allowed"] is False
    assert prov["bypass_allowed"] is False
    assert evidence["log_available"] is False
    assert evidence["log_excerpt"] is None
    assert evidence["failing_run"]["id"] == str(FAILED_RUN_ID)
    assert evidence["failing_run"]["id_text"] == str(FAILED_RUN_ID)
    assert evidence["jobs"][0]["id"] == str(JOB_ID)
    assert evidence["jobs"][0]["job_id"] == str(JOB_ID)
    assert evidence["jobs"][0]["run_id"] == str(FAILED_RUN_ID)
    assert body["investigation"]["failing_run_id"] == str(FAILED_RUN_ID)
    assert isinstance(body["result"]["failing_run_id"], str)
    assert body["result"]["failing_run_id"] == str(FAILED_RUN_ID)
    assert any(gap["code"] == "CI_LOG_UNAVAILABLE" for gap in body["evidence_gaps"])
    assert "CI_LOG_UNAVAILABLE" in body["investigation"]["evidence_gap_codes"]
    assert CAPABILITY_GAP_CI_JOB_LOGS in body["investigation"]["provenance"]["capability_gap_codes"]
    assert body["capability_gaps"][0]["code"] == CAPABILITY_GAP_CI_JOB_LOGS

    assert broker_calls == []
    assert live_calls == []
    assert state["tool_calls"] == []
    assert state["session_calls"]
    assert {call["slug"] for call in state["session_calls"]} <= ALLOWED_GITHUB_READ_TOOLS
    assert all(call["account"] == ACCOUNT_ID for call in state["session_calls"])
    assert ACCOUNT_ID not in started.text
    app_log_text = "\n".join(
        record.getMessage() for record in caplog.records if record.name.startswith("foundation")
    )
    assert ACCOUNT_ID not in app_log_text
    assert "v31.credential.composio_managed_resolved" in app_log_text

    with app.state.database() as db:
        events = db.scalars(
            select(EngineeringWorkflowAuditEventRecord).where(
                EngineeringWorkflowAuditEventRecord.workflow_id == wf_id
            )
        ).all()
        persisted_details = [
            json.loads(event.detail_json)
            for event in events
            if event.stage == "workflow_persisted"
        ]
        assert persisted_details
        persisted = persisted_details[0]
        assert persisted["evidence_retrieval_source"] == COMPOSIO_SOURCE
        assert persisted["managed_execution_used"] is True
        assert persisted["provenance_status"] == "available"
        assert persisted["log_retrieval_source"] == M50_SOURCE
        assert CAPABILITY_GAP_CI_JOB_LOGS in persisted["capability_gap_codes"]
        assert persisted["write_execution_enabled"] is False

    detail_resp = client.get(f"{base}/{wf_id}", headers=ctx.headers)
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert detail["evidence"]["provenance"]["evidence_retrieved_via"] == COMPOSIO_SOURCE
    assert detail["evidence"]["provenance"]["managed_execution_used"] is True
    assert detail["capability_report"]["evidence_retrieval_source"] == COMPOSIO_SOURCE
    assert detail["capability_report"]["managed_execution_used"] is True
    assert detail["capability_report"]["provenance_status"] == "available"
    assert detail["capability_report"]["evidence_retrieval_source"] == candidate_prov[
        "evidence_retrieved_via"
    ]
    assert detail["capability_report"]["managed_execution_used"] == candidate_prov[
        "managed_execution_used"
    ]
    assert detail["audit"]["chain_valid"] is True
    assert detail["result"]["failing_run_id"] == str(FAILED_RUN_ID)

    # Direct authority boundary: read granted, dispatch/write denied.
    with app.state.database() as db:
        conn_row = db.get(SelfServiceConnectionRecord, CONN_ID, populate_existing=True)
        grant_row = db.scalar(
            select(ResourceGrantRecord).where(ResourceGrantRecord.connection_id == CONN_ID)
        )
        conn_view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
        grant_view = ResourceGrantView.model_validate_json(grant_row.grant_json)
        dispatch_ok, _dispatch_reason = authorize_grant(
            db,
            actor_id=ctx.user_id,
            actor_role="owner",
            workspace_id=ctx.ws_id,
            connection=conn_view,
            grant=grant_view,
            operation_id="dispatch_workflow",
            kill_switch_state="normal",
        )
        effective_dispatch_ok, _ = compute_effective_authority(
            actor_id=ctx.user_id,
            actor_role="owner",
            workspace_id=ctx.ws_id,
            connection=conn_view,
            grant=grant_view,
            operation_id="dispatch_workflow",
            kill_switch_state="normal",
        )
        read_ok, read_reason = authorize_grant(
            db,
            actor_id=ctx.user_id,
            actor_role="owner",
            workspace_id=ctx.ws_id,
            connection=conn_view,
            grant=grant_view,
            operation_id=READ_OP,
            kill_switch_state="normal",
        )
        assert dispatch_ok is False, _dispatch_reason
        assert effective_dispatch_ok is False
        assert read_ok is True, read_reason

    # Approval records a human decision only; no provider or vault activity.
    session_calls_before = len(state["session_calls"])
    approved = client.post(
        f"{base}/{wf_id}/approve",
        headers=ctx.headers,
        json={"reason": "Reviewed diagnosis-only investigation"},
    )
    assert approved.status_code == 200, approved.text
    approved_body = approved.json()
    assert approved_body["status"] == "APPROVED"
    assert approved_body["write_execution_enabled"] is False
    assert approved_body["approval"]["execution_permitted"] is False
    assert len(state["session_calls"]) == session_calls_before
    assert broker_calls == []
    assert live_calls == []

    # Cross-tenant and unauthenticated access fail closed with no provider activity.
    requests_before = len(state["requests"])
    with TestClient(app) as outsider:
        reg = outsider.post(
            "/auth/register",
            headers={"Origin": app_module.ORIGIN},
            json={"email": "corr-outsider@example.com", "password": "Password123!"},
        )
        assert reg.status_code == 201, reg.text
        csrf = reg.cookies.get("mercurivops_csrf", "")
        out_headers = (
            {"Origin": app_module.ORIGIN, "x-csrf-token": csrf}
            if csrf
            else {"Origin": app_module.ORIGIN}
        )
        out_ws = outsider.post("/workspaces", headers=out_headers, json={"name": "Outsider Corr"})
        assert out_ws.status_code == 201, out_ws.text
        out_ws_id = out_ws.json()["id"]
        out_proj = outsider.post(
            f"/workspaces/{out_ws_id}/projects",
            headers=out_headers,
            json={"name": "Outsider Corr Project"},
        )
        assert out_proj.status_code == 201, out_proj.text
        out_proj_id = out_proj.json()["id"]
        assert outsider.get(f"{base}/{wf_id}", headers=out_headers).status_code in (403, 404)
        assert outsider.get(f"{base}/runs", headers=out_headers).status_code in (403, 404)
        assert outsider.post(
            f"{base}/{wf_id}/approve", headers=out_headers, json={}
        ).status_code in (403, 404, 409)
        assert outsider.post(
            f"/workspaces/{out_ws_id}/projects/{out_proj_id}/workflows",
            headers={**out_headers, "Idempotency-Key": "outsider-corr"},
            json={"run_id": str(FAILED_RUN_ID)},
        ).status_code in (403, 404, 409)
    anon = TestClient(app)
    assert anon.get(f"{base}/runs").status_code == 401
    assert anon.post(
        base, headers={"Origin": app_module.ORIGIN}, json={"run_id": str(FAILED_RUN_ID)}
    ).status_code == 401
    assert len(state["requests"]) == requests_before
    assert broker_calls == []
    assert live_calls == []


def test_c3_operation_id_propagation_and_error_classification(managed_ctx, caplog):
    caplog.set_level(logging.DEBUG)
    app = managed_ctx.app
    ctx = managed_ctx.ctx
    captured: dict = {}

    def _run_with(exc: Exception):
        def _engine_for(repo, **kwargs):
            captured.clear()
            captured.update(kwargs)
            captured["repository_record_id"] = repo.id
            raise exc

        deps = WorkflowDependencies(github_engine_for=_engine_for)
        with app.state.database() as db:
            with pytest.raises(WorkflowIntegrationError) as excinfo:
                resolve_workflow_context(
                    db,
                    app.state,
                    deps,
                    workspace_id=ctx.ws_id,
                    project_id=ctx.project_id,
                    actor_id=ctx.user_id,
                    actor_role="owner",
                )
        return excinfo.value

    secret_detail = "SECRET-internal-programming-error-detail-xyz"
    internal = _run_with(RuntimeError(secret_detail))
    assert internal.status_code == 500
    assert internal.code == "GITHUB_PROVIDER_INTERNAL_ERROR"
    assert secret_detail not in internal.message
    assert secret_detail not in str(internal)
    assert captured["operation_id"] == READ_OP
    assert captured["operation_id"] != "dispatch_workflow"
    assert captured["repository_record_id"] == "repo_corr"
    assert "workflow.github_provider_resolution_internal_error" in caplog.text
    assert "error_class=RuntimeError" in caplog.text
    assert secret_detail not in caplog.text

    denied = _run_with(HTTPException(403, "denied by policy"))
    assert denied.status_code == 403
    assert denied.code == "GITHUB_AUTHORITY_DENIED"
    assert captured["operation_id"] == READ_OP

    unavailable = _run_with(HTTPException(409, "provider unavailable"))
    assert unavailable.status_code == 409
    assert unavailable.code == "GITHUB_PROVIDER_UNAVAILABLE"
    assert captured["operation_id"] == READ_OP


def _mutate_managed_case(app, case: str) -> None:
    with app.state.database() as db:
        conn_row = db.get(SelfServiceConnectionRecord, CONN_ID, populate_existing=True)
        grant_row = db.scalar(
            select(ResourceGrantRecord).where(ResourceGrantRecord.connection_id == CONN_ID)
        )
        assert conn_row is not None and grant_row is not None
        view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
        grant = ResourceGrantView.model_validate_json(grant_row.grant_json)
        if case == "revoked_connection":
            conn_row.status = "REVOKED"
            view.status = "REVOKED"
            view.health_status = "revoked"
            view.revoked_at = str(int(time.time()))
        elif case == "degraded_health":
            view.health_status = "degraded"
        elif case == "pending_rotation":
            view.rotation_pending = CredentialRotationPending(
                expected_version=1, rotation_id="rot_corr"
            )
        elif case == "revocation_pending":
            view.revocation_pending = True
        elif case == "missing_credential_ref":
            conn_row.credential_ref = None
            view.credential_ref = None
        elif case == "revoked_grant":
            grant_row.status = "REVOKED"
            grant.status = "REVOKED"
        elif case == "expired_grant":
            grant.expires_at = int(time.time()) - 60
        elif case == "insufficient_scope":
            grant.permitted_operations = ["github.account.repository.write"]
        else:  # pragma: no cover - guarded by parametrization
            raise AssertionError(case)
        conn_row.revision += 1
        view.revision = conn_row.revision
        conn_row.connection_json = view.model_dump_json()
        grant.revision += 1
        grant_row.grant_json = grant.model_dump_json()
        db.commit()


@pytest.mark.parametrize(
    "case",
    [
        "revoked_connection",
        "degraded_health",
        "pending_rotation",
        "revocation_pending",
        "missing_credential_ref",
        "revoked_grant",
        "expired_grant",
        "insufficient_scope",
    ],
)
def test_c3_c5_managed_negative_authorization_fails_closed(
    case, managed_ctx, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    app = managed_ctx.app
    client = managed_ctx.client
    ctx = managed_ctx.ctx
    state = managed_ctx.state
    _mutate_managed_case(app, case)
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)
    state["session_calls"].clear()
    state["tool_calls"].clear()
    state["requests"].clear()
    caplog.clear()

    resp = client.post(
        managed_ctx.base,
        headers={**ctx.headers, "Idempotency-Key": f"managed-neg-{case}"},
        json={"objective": "Must fail closed", "run_id": str(FAILED_RUN_ID)},
    )
    assert resp.status_code == 403, (case, resp.status_code, resp.text)
    assert resp.status_code < 500
    assert broker_calls == []
    assert live_calls == []
    assert state["session_calls"] == []
    assert state["tool_calls"] == []
    assert state["requests"] == []
    assert ACCOUNT_ID not in resp.text
    assert ACCOUNT_ID not in caplog.text
    with app.state.database() as db:
        rows = db.scalars(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
            )
        ).all()
        assert rows == []


# ---------------------------------------------------------------------------
# C4 - Rotation-state reconciliation dependency and fail-closed behavior
# ---------------------------------------------------------------------------


def _configure_c4_env(tmp_path, monkeypatch):
    for key in ("GITHUB_APP", "GITLAB_OAUTH"):
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    vault = tmp_path / "vault_c4"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE", "COMPOSIO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    db_url = f"sqlite:///{(tmp_path / 'p73_corr_c4.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def c4_env(tmp_path, monkeypatch):
    vault, db_url = _configure_c4_env(tmp_path, monkeypatch)
    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}, raise_server_exceptions=False) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "p73-corr-c4@example.test", "password": "P73-Corr-Password!1"},
        )
        assert reg.status_code == 201, reg.text
        ws = client.post("/api/v1/workspaces", json={"name": "P7.3 Correction C4"})
        assert ws.status_code == 201, ws.text
        wid = ws.json()["id"]
        with app.state.database.begin() as db:
            user_id = db.scalar(
                select(User.id).where(User.identity == "email:p73-corr-c4@example.test")
            )
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            user_id=user_id,
            vault=vault,
            base=f"/api/v1/workspaces/{wid}",
        )


def _create_c4_connection(env, *, secret: str = INITIAL_SECRET):
    return env.client.post(
        env.base + "/connections/v31",
        json={
            "provider_id": "jenkins",
            "display_name": "P7.3 correction C4 connection",
            "ownership_scope": "PERSONAL",
            "auth_strategy": "jenkins_api_token",
            "resources": ["https://jenkins.example.test/job/p73-correction"],
            "secret": secret,
        },
    )


def _rotate_c4(env, connection_id: str, secret: str, **extra):
    body = {"new_secret": secret}
    body.update(extra)
    return env.client.post(f"{env.base}/connections/v31/{connection_id}/rotate", json=body)


def _c4_state(env, connection_id: str):
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        assert row is not None
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        return SimpleNamespace(
            row_status=row.status,
            row_revision=row.revision,
            credential_ref=row.credential_ref,
            view=view,
        )


def _c4_list_item(env, connection_id: str):
    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(
        entry
        for entry in listing.json()["connections"]
        if entry["connection_id"] == connection_id
    )
    return listing, item


def test_c4_rotation_lifecycle_reconcile_and_stale_expected_version(c4_env, caplog):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    assert created.json()["credential_version"] == 1
    assert created.json()["revision"] == 1
    assert INITIAL_SECRET not in created.text

    rotated = _rotate_c4(c4_env, connection_id, ROTATED_SECRET, expected_version=1)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json() == {
        "connection_id": connection_id,
        "secret_version": 2,
        "credential_version": 2,
        "revision": 3,
    }
    state = _c4_state(c4_env, connection_id)
    assert state.view.credential_version == 2
    assert state.view.revision == state.row_revision == 3
    assert state.view.status == "CONNECTED"
    assert state.view.health_status == "healthy"
    assert state.view.rotation_pending is None

    listing, item = _c4_list_item(c4_env, connection_id)
    assert item["credential_version"] == 2
    assert item["revision"] == 3
    assert item["status"] == "CONNECTED"

    stale = _rotate_c4(c4_env, connection_id, ROTATED_SECRET_2, expected_version=1)
    assert stale.status_code == 409, stale.text
    assert stale.status_code < 500
    after_stale = _c4_state(c4_env, connection_id)
    assert after_stale.view.credential_version == 2
    assert after_stale.view.revision == after_stale.row_revision == 3
    assert after_stale.view.rotation_pending is None

    combined = created.text + rotated.text + listing.text + stale.text + caplog.text
    for secret in (INITIAL_SECRET, ROTATED_SECRET, ROTATED_SECRET_2):
        assert secret not in combined


def test_c4_revoked_and_missing_credential_fail_closed_without_broker_calls(
    c4_env, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    with c4_env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.status = "REVOKED"
        view.health_status = "revoked"
        view.revoked_at = "2026-12-17T00:00:00Z"
        row.status = "REVOKED"
        row.connection_json = view.model_dump_json()
        db.commit()

    missing_id = "conn_p73c4_missing_credential"
    missing_view = SelfServiceConnectionView(
        connection_id=missing_id,
        provider_id="jenkins",
        display_name="Seeded missing credential",
        owner_id=c4_env.user_id,
        workspace_id=c4_env.wid,
        auth_strategy="jenkins_api_token",
        credential_ref=None,
        credential_version=None,
        status="AUTHENTICATION_REQUIRED",
        health_status="unknown",
        revision=1,
    )
    with c4_env.app.state.database.begin() as db:
        db.add(
            SelfServiceConnectionRecord(
                id=missing_id,
                workspace_id=c4_env.wid,
                owner_id=c4_env.user_id,
                provider_id="jenkins",
                credential_ref=None,
                status="AUTHENTICATION_REQUIRED",
                revision=1,
                connection_json=missing_view.model_dump_json(),
                updated_at=1,
            )
        )

    broker_calls: list[str] = []

    def _forbid(name):
        def _raised(self, *args, **kwargs):
            broker_calls.append(name)
            raise AssertionError(f"broker.{name} must not be called")

        return _raised

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", _forbid("rotate_secret"))
    monkeypatch.setattr(
        UniversalCredentialBroker, "credential_version", _forbid("credential_version")
    )

    revoked_rotate = _rotate_c4(c4_env, connection_id, "p73c4-must-not-store")
    assert revoked_rotate.status_code == 409, revoked_rotate.text
    missing_rotate = _rotate_c4(c4_env, missing_id, "p73c4-must-not-store-missing")
    assert missing_rotate.status_code == 409, missing_rotate.text
    assert broker_calls == []

    listing, revoked_item = _c4_list_item(c4_env, connection_id)
    _, missing_item = _c4_list_item(c4_env, missing_id)
    assert revoked_item["status"] == "REVOKED"
    assert revoked_item["health_status"] == "revoked"
    assert missing_item["status"] == "AUTHENTICATION_REQUIRED"
    assert missing_item["credential_version"] is None
    assert missing_item["rotation_pending"] is None
    assert broker_calls == []
    combined = revoked_rotate.text + missing_rotate.text + listing.text + caplog.text
    assert INITIAL_SECRET not in combined
    assert "p73c4-must-not-store" not in combined


def test_c4_unavailable_broker_fails_closed_degraded_and_secret_free(
    c4_env, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    secret_message = "vault backend unavailable super-secret-token-xyz"
    broker_calls: list[str] = []

    def _version_boom(self, *args, **kwargs):
        broker_calls.append("credential_version")
        raise RuntimeError(secret_message)

    def _rotate_forbidden(self, *args, **kwargs):
        broker_calls.append("rotate_secret")
        raise AssertionError("rotate_secret must not be called when version state is unavailable")

    def _resolve_forbidden(self, *args, **kwargs):
        broker_calls.append("resolve_for_execution")
        raise AssertionError("resolve_for_execution must not be called for rotation failure")

    monkeypatch.setattr(UniversalCredentialBroker, "credential_version", _version_boom)
    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", _rotate_forbidden)
    monkeypatch.setattr(
        UniversalCredentialBroker, "resolve_for_execution", _resolve_forbidden
    )

    rotated = _rotate_c4(c4_env, connection_id, ROTATED_SECRET, expected_version=1)
    assert rotated.status_code == 409, rotated.text
    assert rotated.status_code < 500
    assert secret_message not in rotated.text
    assert ROTATED_SECRET not in rotated.text
    assert INITIAL_SECRET not in rotated.text
    assert "rotate_secret" not in broker_calls
    assert "resolve_for_execution" not in broker_calls
    assert "credential_version" in broker_calls

    state = _c4_state(c4_env, connection_id)
    assert state.row_status == "DEGRADED"
    assert state.view.status == "DEGRADED"
    assert state.view.health_status == "degraded"
    assert state.view.rotation_pending is None
    assert state.view.credential_version == 1
    assert state.row_revision == 2
    assert state.view.revision == 2

    listing, item = _c4_list_item(c4_env, connection_id)
    assert item["status"] == "DEGRADED"
    assert item["health_status"] == "degraded"
    assert item["credential_version"] == 1
    assert "v31.credential.reconcile_unavailable" in caplog.text
    combined = rotated.text + listing.text + caplog.text
    assert secret_message not in combined
    assert INITIAL_SECRET not in combined
    assert ROTATED_SECRET not in combined
    assert "rotate_secret" not in broker_calls
    assert "resolve_for_execution" not in broker_calls


# ---------------------------------------------------------------------------
# C5 - Frozen allowlist and write boundary
# ---------------------------------------------------------------------------


def test_c5_composio_allowlist_and_write_boundary_unchanged():
    assert ALLOWED_GITHUB_READ_TOOLS == EXPECTED_TOOLS
    assert set(MANAGED_GITHUB_TOOL_SCHEMAS) == EXPECTED_TOOLS
    assert EXCLUDED_META_TOOLS == EXPECTED_EXCLUDED_META
    assert ALLOWED_GITHUB_READ_TOOLS.isdisjoint(EXCLUDED_META_TOOLS)
    assert WRITE_EXECUTION_DISABLED == {
        "enabled": False,
        "reason": "P7_3_WRITE_EXECUTION_DISABLED",
    }


# ---------------------------------------------------------------------------
# C5 - Broker-owned GitHub connections continue to resolve vault tokens
# ---------------------------------------------------------------------------


@pytest.fixture
def broker_ctx(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    app = _make_app(
        tmp_path,
        monkeypatch,
        harness=None,
        proposer=None,
        source_root=repo,
        transport=None,
        db_name="p73_corr_broker.db",
        mode="m50",
    )
    with TestClient(app) as client:
        ctx = _bootstrap(
            client,
            email="corr-broker@example.com",
            workspace_name="P7.3 Correction Broker",
            project_name="Correction Broker Project",
        )
        conn_id = "conn_broker_gh"
        broker = UniversalCredentialBroker(str(tmp_path / "vault"))
        cred_ref = broker.store_secret(
            workspace_id=ctx.ws_id,
            owner_id=ctx.user_id,
            connection_id=conn_id,
            provider_id="github",
            plaintext_secret=BROKER_SECRET,
        )
        assert cred_ref.startswith("cred_")
        res_id = f"github-repository:managed:{REPO_ID}"
        grant_id = f"rg_{conn_id}_{REPO_ID}"
        now = int(time.time())
        with app.state.database() as db:
            view = SelfServiceConnectionView(
                connection_id=conn_id,
                workspace_id=ctx.ws_id,
                owner_id=ctx.user_id,
                provider_id="github",
                ownership_scope="PERSONAL",
                auth_strategy="api_token",
                display_name="Broker-owned GitHub connection",
                credential_ref=cred_ref,
                credential_version=1,
                status="CONNECTED",
                health_status="healthy",
                verified_at=str(now),
                revision=1,
            )
            db.add(
                SelfServiceConnectionRecord(
                    id=conn_id,
                    workspace_id=ctx.ws_id,
                    owner_id=ctx.user_id,
                    provider_id="github",
                    ownership_scope="PERSONAL",
                    credential_ref=cred_ref,
                    status="CONNECTED",
                    revision=1,
                    connection_json=view.model_dump_json(),
                    updated_at=now,
                )
            )
            db.flush()
            gview = ResourceGrantView(
                grant_id=grant_id,
                connection_id=conn_id,
                workspace_id=ctx.ws_id,
                actor_id=ctx.user_id,
                provider_id="github",
                resource_id=res_id,
                resource_label=FULL_NAME,
                permitted_operations=[READ_OP],
                status="ACTIVE",
                subject_scope="USER",
                granted_by=ctx.user_id,
            )
            db.add(
                ResourceGrantRecord(
                    id=grant_id,
                    connection_id=conn_id,
                    workspace_id=ctx.ws_id,
                    actor_id=ctx.user_id,
                    resource_id=res_id,
                    status="ACTIVE",
                    grant_json=gview.model_dump_json(),
                    updated_at=now,
                )
            )
            repo_row = Repository(
                id="repo_corr_broker",
                workspace_id=ctx.ws_id,
                connected_by=ctx.user_id,
                github_id=REPO_ID,
                installation_id=INSTALL_ID,
                name=FULL_NAME,
                revoked=False,
                commit=head,
                head_epoch=0,
                needs_index=False,
                partial_index=False,
            )
            db.add(repo_row)
            db.flush()
            source = ProjectSourceRecord(
                id="src_corr_broker",
                project_id=ctx.project_id,
                workspace_id=ctx.ws_id,
                source_type="git_repository",
                label=FULL_NAME,
                provider="github",
                commit_sha=head,
                connection_id=conn_id,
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
        yield SimpleNamespace(
            app=app,
            client=client,
            ctx=ctx,
            repo=repo,
            head=head,
            base=_wf_url(ctx),
            conn_id=conn_id,
            cred_ref=cred_ref,
            res_id=res_id,
            grant_id=grant_id,
            repo_id="repo_corr_broker",
            source_id="src_corr_broker",
            vault_dir=tmp_path / "vault",
            broker=broker,
        )


def test_c5_broker_owned_connection_resolves_vault_token(broker_ctx, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    app = broker_ctx.app
    client = broker_ctx.client
    ctx = broker_ctx.ctx
    resolved: list[dict] = []
    original_resolve = UniversalCredentialBroker.resolve_for_execution

    def _spy_resolve(self, cred_ref, **kwargs):
        resolved.append({"cred_ref": cred_ref, **kwargs})
        return original_resolve(self, cred_ref, **kwargs)

    monkeypatch.setattr(UniversalCredentialBroker, "resolve_for_execution", _spy_resolve)
    client_calls: list[dict] = []

    class _FakeLiveGitHubClient:
        def __init__(self, *args, **kwargs):
            client_calls.append({"args": [str(a) for a in args], "kwargs": kwargs})

    monkeypatch.setattr(app_module, "LiveGitHubClient", _FakeLiveGitHubClient)

    resp = client.post(
        broker_ctx.base,
        headers={**ctx.headers, "Idempotency-Key": "broker-valid-1"},
        json={"objective": "Resolve broker-owned provider credentials", "run_id": str(FAILED_RUN_ID)},
    )
    # Provider resolution succeeded; the intentionally absent proposer fails closed next.
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "MODEL_PROVIDER_NOT_CONFIGURED"
    assert len(client_calls) == 1
    assert client_calls[0]["kwargs"].get("pat_token") == BROKER_SECRET
    assert len(resolved) == 1
    assert resolved[0]["cred_ref"] == broker_ctx.cred_ref
    assert resolved[0]["cred_ref"].startswith("cred_")
    assert resolved[0]["cred_ref"] != ACCOUNT_ID
    assert resolved[0]["expected_version"] == 1
    assert resolved[0]["provider_id"] == "github"
    assert resolved[0]["connection_id"] == broker_ctx.conn_id
    assert resolved[0]["workspace_id"] == ctx.ws_id
    assert resolved[0]["owner_id"] == ctx.user_id
    assert BROKER_SECRET not in resp.text
    assert BROKER_SECRET not in caplog.text
    assert broker_ctx.cred_ref not in resp.text
    assert broker_ctx.cred_ref not in caplog.text


def _mutate_broker_case(app, ctx, broker_ctx, case: str) -> None:
    with app.state.database() as db:
        conn_row = db.get(SelfServiceConnectionRecord, broker_ctx.conn_id, populate_existing=True)
        grant_row = db.scalar(
            select(ResourceGrantRecord).where(
                ResourceGrantRecord.connection_id == broker_ctx.conn_id
            )
        )
        assert conn_row is not None and grant_row is not None
        view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
        grant = ResourceGrantView.model_validate_json(grant_row.grant_json)
        if case == "revoked_connection":
            conn_row.status = "REVOKED"
            view.status = "REVOKED"
            view.health_status = "revoked"
            view.revoked_at = str(int(time.time()))
        elif case == "pending_rotation":
            view.rotation_pending = CredentialRotationPending(
                expected_version=1, rotation_id="rot_broker"
            )
        elif case == "revoked_grant":
            grant_row.status = "REVOKED"
            grant.status = "REVOKED"
        elif case == "expired_grant":
            grant.expires_at = int(time.time()) - 60
        elif case == "insufficient_scope":
            grant.permitted_operations = ["dispatch_workflow"]
        elif case == "missing_credential_ref":
            conn_row.credential_ref = None
            view.credential_ref = None
        elif case == "broker_unavailable":
            pass
        else:  # pragma: no cover
            raise AssertionError(case)
        conn_row.revision += 1
        view.revision = conn_row.revision
        conn_row.connection_json = view.model_dump_json()
        grant.revision += 1
        grant_row.grant_json = grant.model_dump_json()
        db.commit()


@pytest.mark.parametrize(
    "case,expected_status",
    [
        ("revoked_connection", 403),
        ("pending_rotation", 403),
        ("revoked_grant", 403),
        ("expired_grant", 403),
        ("insufficient_scope", 403),
        ("missing_credential_ref", 409),
        ("broker_unavailable", 403),
    ],
)
def test_c5_broker_owned_negative_cases_fail_closed(
    case, expected_status, broker_ctx, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    app = broker_ctx.app
    client = broker_ctx.client
    ctx = broker_ctx.ctx
    _mutate_broker_case(app, ctx, broker_ctx, case)
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)
    secret_message = "vault backend unavailable super-secret-token-xyz"
    if case == "broker_unavailable":
        def _version_boom(self, *args, **kwargs):
            raise RuntimeError(secret_message)

        monkeypatch.setattr(UniversalCredentialBroker, "credential_version", _version_boom)
    caplog.clear()

    resp = client.post(
        broker_ctx.base,
        headers={**ctx.headers, "Idempotency-Key": f"broker-{case}"},
        json={"objective": "Must fail closed", "run_id": str(FAILED_RUN_ID)},
    )
    assert resp.status_code == expected_status, (case, resp.status_code, resp.text)
    assert resp.status_code < 500
    assert broker_calls == []
    assert live_calls == []
    assert BROKER_SECRET not in resp.text
    assert BROKER_SECRET not in caplog.text
    assert broker_ctx.cred_ref not in resp.text
    assert broker_ctx.cred_ref not in caplog.text
    if case == "broker_unavailable":
        assert secret_message not in resp.text
        assert secret_message not in caplog.text
        assert "v31.credential.reconcile_unavailable" in caplog.text
        assert "v31.credential.reconcile_blocked" in caplog.text
    with app.state.database() as db:
        rows = db.scalars(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
            )
        ).all()
        assert rows == []
