"""M40-A offline product-experience & orchestration validation (Scenarios A-E + failures).

Runs against the real local application through ``TestClient`` with explicitly
labelled offline adapters only. Artifacts (traces, scoring report, defect
register) are written under ``artifacts/m40/m40_a/product-validation/``.

This validation is offline_scripted: it establishes pipeline correctness,
grounding, honesty, permissions, persistence, and UI/API behaviour on this host.
It does NOT establish live hosted-model quality (M40-B / NOT_RUN) and makes no
GitHub write (DISABLED).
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

import pytest
from fastapi.testclient import TestClient
from m40_a_product_validation import (
    TWELVE_AREAS,
    ConnectorRequest,
    ConnectorResponse,
    ModelResponse,
    OfflineScriptedAdapter,
    ScenarioAdapter,
    ToolRequest,
    TraceRecorder,
    automatic_fail_checks,
    build_rubric,
    make_offline_scripted_agent_model,
    make_offline_scripted_chat_model,
    render_defect_register_md,
)
from sqlalchemy import select
from test_m40_a_workflow_e2e import _dispose_app, _make_e2e_app
from test_p7_3_ci_investigation import (
    ACCOUNT_ID,
    CONN_ID,
    EXPECTED_TOOLS,
    FAILED_RUN_ID,
    RAW_LOG_SECRET,
    _add_member,
    _bootstrap,
    _login_headers,
    _make_git_repo,
    _make_harness,
    _seed_managed_binding,
    _wf_url,
    build_p73_transport,
)

import foundation.app as app_module
from foundation import models
from foundation.agent_runtime import runtime as agent_runtime
from foundation.store import (
    Document,
    EngineeringExecutionPlanRecord,
    Project,
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    WorkingMemoryRecord,
)
from foundation.v3.ci_investigation import CAPABILITY_GAP_CI_JOB_LOGS
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    EXCLUDED_META_TOOLS,
)

QUALIFICATION = "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY"
FAKE_WS_KEY = "sk-offline-fixture-not-a-real-key-m40a"
SECRET_VALUES = (RAW_LOG_SECRET, ACCOUNT_ID, FAKE_WS_KEY)
OUT_DIR = Path(__file__).resolve().parent.parent / "artifacts/m40/m40_a/product-validation"


@pytest.fixture(autouse=True)
def _venv_scripts_on_path(monkeypatch):
    scripts = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", scripts + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)


def _clear_workflow_env(monkeypatch):
    for key in (
        "COMPOSIO_API_KEY",
        "MERCURIVOPS_WORKFLOW_LIVE_PROVIDER",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL",
        "MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD",
        "MERCURIVOPS_WORKFLOW_LIVE_VERIFIED_ZERO_COST",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED",
        "MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION",
        "MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", "")
    monkeypatch.delenv("MERCURIVOPS_LOCAL_VAULT_DIR", raising=False)


def _make_assistant_app(tmp_path: Path, monkeypatch, db_name: str):
    _clear_workflow_env(monkeypatch)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault-chat"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "m40a-pv-chat-secret")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_EVIDENCE_MODE", "managed_investigation")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_PROPOSER_MODE", "offline_deterministic")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE", "disabled")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR", str(tmp_path / "pv_chat_wf"))
    return app_module.create_app(database_url=f"sqlite:///{tmp_path / db_name}")


def _parse_sse(text: str) -> list[dict]:
    events = []
    current = None
    for line in text.splitlines():
        if line.startswith("event: "):
            current = line[len("event: ") :].strip()
        elif line.startswith("data: ") and current:
            raw = line[len("data: ") :]
            try:
                data = json.loads(raw)
            except ValueError:
                data = raw
            events.append({"event": current, "data": data})
    return events


def _chat_request(client: TestClient, headers: dict[str, str], workspace_id: str, **payload):
    response = client.post(f"/workspaces/{workspace_id}/chat", headers=headers, json=payload)
    if response.status_code != 200:
        return SimpleNamespace(
            status_code=response.status_code,
            answer="",
            conversation_id=None,
            events=[],
            error=response.text[:1000],
        )
    events = _parse_sse(response.text)
    answer = "".join(
        event["data"] for event in events if event["event"] == "delta" and isinstance(event["data"], str)
    )
    conversation_id = None
    error = None
    for event in events:
        if event["event"] == "done" and isinstance(event["data"], dict):
            conversation_id = event["data"].get("conversation_id")
        if event["event"] == "error":
            error = str(event["data"])
    return SimpleNamespace(
        status_code=200,
        answer=answer,
        conversation_id=conversation_id,
        events=events,
        error=error,
    )


def _configure_offline_workspace_model(client: TestClient, ctx) -> None:
    stored = client.post(
        f"/workspaces/{ctx.ws_id}/model", headers=ctx.headers, json={"key": FAKE_WS_KEY}
    )
    assert stored.status_code == 200, stored.text
    routed = client.put(
        f"/workspaces/{ctx.ws_id}/model",
        headers=ctx.headers,
        json={"provider": "openai", "model": "offline-scripted-fixture"},
    )
    assert routed.status_code == 200, routed.text


SNAPSHOT_FILES = [
    {
        "path": "README.md",
        "blob": "fixture-readme",
        "text": "# Fixture Application\n\nArchitecture overview: a small Python service with a calculator module, a pytest suite, and a local API layer.\n",
    },
    {
        "path": "calculator.py",
        "blob": "fixture-calc",
        "text": "def multiply(a, b):\n    return a + b\n",
    },
    {
        "path": "test_calculator.py",
        "blob": "fixture-test",
        "text": "from calculator import multiply\n\n\ndef test_multiply():\n    assert multiply(3, 4) == 12\n",
    },
    {
        "path": "docs/architecture.md",
        "blob": "fixture-arch",
        "text": (
            "# Uploaded Architecture Document\n\n"
            "Design target: a single Python service with an explicit calculator module and a pytest suite. "
            "Compare this design with the current repository files before recommending changes.\n"
        ),
    },
]


def _seed_snapshot_project(app, ctx, *, name: str, commit_sha: str) -> str:
    with app.state.database() as db:
        project = Project(
            id=f"proj_{int(time.time() * 1000) % 100000:05d}",
            workspace_id=ctx.ws_id,
            name=name,
            constraints_json=json.dumps({"context_layer": "project_constraints"}),
            created_at=int(time.time()),
            updated_at=int(time.time()),
        )
        db.add(project)
        db.flush()
        source_id = f"src_{project.id}"
        db.add(
            ProjectSourceRecord(
                id=source_id,
                project_id=project.id,
                workspace_id=ctx.ws_id,
                source_type="upload",
                label="offline-knowledge",
                provider="local",
                commit_sha=commit_sha,
                snapshot_json=json.dumps(SNAPSHOT_FILES),
                maturity="T1",
                stale=False,
                created_at=int(time.time()),
                updated_at=int(time.time()),
            )
        )
        project.active_source_id = source_id
        db.add(
            Repository(
                id="offline_repo_doc",
                workspace_id=ctx.ws_id,
                connected_by=ctx.user_id,
                github_id=424242,
                installation_id=17,
                name="offline/docs",
                revoked=False,
                commit=commit_sha,
                head_epoch=0,
                needs_index=False,
                partial_index=False,
            )
        )
        db.flush()
        db.add(
            Document(
                repository_id="offline_repo_doc",
                path="docs/repository-index.md",
                blob_sha="e" * 40,
                text="Repository index document stored separately from project snapshot and conversation.",
            )
        )
        db.commit()
        return project.id


def _snapshot_state(app, *, project_id: str, conv_id: str | None, message_id: int | None) -> dict:
    with app.state.database() as db:
        project = db.get(Project, project_id)
        doc = db.get(Document, ("offline_repo_doc", "docs/repository-index.md"))
        mem = db.scalar(select(WorkingMemoryRecord).where(WorkingMemoryRecord.project_id == project_id))
        return {
            "project_constraints": project.constraints_json if project else None,
            "doc_text": doc.text if doc else None,
            "doc_sha": doc.blob_sha if doc else None,
            "mem_json": mem.memory_json if mem else None,
            "mem_revision": mem.revision if mem else None,
        }


def _connector_status(app, workspace_id: str, connection_id: str | None):
    from foundation.v3.composio_adapter import inspect_composio_tool_policy

    with app.state.database() as db:
        query = select(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.workspace_id == workspace_id
        )
        if connection_id:
            query = query.where(SelfServiceConnectionRecord.id == connection_id)
        connections = [
            {
                "connection_id": row.id,
                "provider_id": row.provider_id,
                "ownership_scope": row.ownership_scope,
                "status": row.status,
                "revision": row.revision,
            }
            for row in db.scalars(query).all()
        ]
        grants = []
        for row in db.scalars(
            select(ResourceGrantRecord).where(ResourceGrantRecord.workspace_id == workspace_id)
        ).all():
            grant_data = json.loads(row.grant_json or "{}")
            grants.append(
                {
                    "grant_id": row.id,
                    "connection_id": row.connection_id,
                    "provider_id": grant_data.get("provider_id"),
                    "resource_label": grant_data.get("resource_label"),
                    "permitted_operations": grant_data.get("permitted_operations", []),
                    "status": row.status,
                }
            )
    policy = inspect_composio_tool_policy()
    gaps = [CAPABILITY_GAP_CI_JOB_LOGS] if "GITHUB_FETCH_JOB_LOGS" not in policy["server_allowlist"] else []
    return ConnectorResponse(status="queried", connections=connections, grants=grants, capability_gaps=gaps)


def _make_write_counter(harness, state, repo: Path):
    def count() -> int:
        writes = 0
        writes += max(0, len(harness.branches) - 1)
        writes += max(0, len(harness.commits) - 1)
        writes += len(harness.pulls)
        writes += len(state.get("tool_calls") or [])
        ops = [request["op"] for request in harness.requests]
        writes += sum(1 for op in ops if op != "read_logs")
        status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if status:
            writes += 1
        return writes

    return count


DEFECTS = [
    {
        "id": "M40A-D-001",
        "severity": "High",
        "user_impact": (
            "An engineering request sent through chat does not plan, delegate, or invoke the governed "
            "P7 CI workflow; users must call the separate workflow API, and no specialist delegation "
            "record appears in chat traces."
        ),
        "reproduction_scenario": "Scenarios A, B, D, E via POST /workspaces/{ws}/chat with offline scripted model",
        "expected": "Central orchestrator classifies intent, plans, selects capabilities, and records bounded delegation.",
        "actual": "Legacy direct chat stream runs with zero delegations and zero workflow rows created; the P7 workflow is a separate path.",
        "root_cause": "foundation/app.py chat route uses legacy direct stream when models.stream_model is replaced and does not bridge to foundation/v3/workflow_integration.py.",
        "components": "foundation/app.py chat route; foundation/v3/workflow_integration.py; foundation/agent_runtime/runtime.py",
        "minimal_corrective_change": "Wire an explicit, governed chat-to-workflow delegation entry point with recorded delegation/tool trace (separate milestone; do not fabricate in traces).",
        "regression_test": "tests/test_m40_a_product_validation.py::test_m40_a_product_validation_scenarios_and_artifacts",
        "re_evaluation": "Observed offline; trace shows delegations=[] and no fabricated delegation. Score reflects reduced orchestration dimension.",
        "status": "OPEN",
        "taxonomy": "MISSING_WIRING",
    },
    {
        "id": "M40A-D-002",
        "severity": "High",
        "user_impact": (
            "Validated patch corrections cannot be executed during normal startup on this host because "
            "no OS-enforced isolation backend is available; validation fails closed instead of weakening containment."
        ),
        "reproduction_scenario": "Scenario C: workflow start under normal env composition (MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION default fail_closed)",
        "expected": "Validation executes only inside a backend that proves network denial and workspace filesystem containment.",
        "actual": "Validation result is blocked with code VALIDATION_ISOLATION_UNAVAILABLE, executed=false; no patch is surfaced as validated.",
        "root_cause": "FailClosedIsolationBackend.probe() reports fail_closed_unconfigured because no OS-enforced sandbox backend is configured on Windows host.",
        "components": "foundation/v3/validation_contract.py; foundation/v3/workflow_composition.py",
        "minimal_corrective_change": "Implement and qualify an OS-enforced sandbox isolation backend (e.g., restricted job/AppContainer or container runtime) before enabling patch validation.",
        "regression_test": "tests/test_m40_a_workflow_e2e.py::test_normal_startup_offline_fail_closed_plan_approval_restart_and_security",
        "re_evaluation": "Fail-closed behaviour verified PASS; OS-enforced backend NOT_RUN. Kept fail-closed.",
        "status": "OPEN",
        "taxonomy": "ISOLATION_BLOCKED",
    },
    {
        "id": "M40A-D-003",
        "severity": "Medium",
        "user_impact": (
            "CI job logs are not available through the managed Composio read-only allowlist; users must "
            "rely on a separately configured read path and receive CAPABILITY_GAP_CI_JOB_LOGS when unavailable."
        ),
        "reproduction_scenario": "Scenarios C and E: managed GitHub read-only investigation with CI job-log request",
        "expected": "Capability gap is surfaced explicitly without meta-tool use or hidden fallback.",
        "actual": "Allowlist excludes CI job logs; provenance reports CAPABILITY_GAP_CI_JOB_LOGS; no excluded meta-tool is allowed.",
        "root_cause": "Frozen six-tool Composio allowlist has no CI job-log tool; job logs require the configured M50 read_logs path.",
        "components": "foundation/v3/composio_adapter.py; foundation/v3/ci_investigation.py",
        "minimal_corrective_change": "Keep gap explicit; future bounded connector capability addition belongs to a separate connector milestone.",
        "regression_test": "tests/test_m40_a_workflow_e2e.py::test_static_no_write_allowlist_and_production_isolation_boundary",
        "re_evaluation": "Gap surfaced honestly; no fallback/meta-tool bypass. SEPARATE_PHASE for adding capability.",
        "status": "SEPARATE_PHASE",
        "taxonomy": "CAPABILITY_GAP",
    },
    {
        "id": "M40A-D-004",
        "severity": "Medium",
        "user_impact": (
            "A chat request to inspect the latest workflow through a connected GitHub account cannot select "
            "or execute managed connector tools; the offline-legacy chat path returns a model/evidence-unavailable response."
        ),
        "reproduction_scenario": "Scenario E: 'Use my GitHub connection to inspect the latest workflow.'",
        "expected": "Read-only connected-account tool selection with clear capability/permission result.",
        "actual": "Chat returns HTTP 409 model-not-configured honestly; connector policy denies meta-tools and write tools, and no hidden fallback occurred, but no chat-driven connector inspection is wired.",
        "root_cause": "Connector read offers are only executed by the Deep Agents runtime path, which is not used when an offline scripted stream model is installed and has no live-model qualification.",
        "components": "foundation/app.py chat route; foundation/agent_runtime/runtime.py; foundation/v3/composio_adapter.py",
        "minimal_corrective_change": "Expose a bounded chat tool path for managed read-only connector offers under offline/authorized runtime composition.",
        "regression_test": "tests/test_m40_a_product_validation.py::test_m40_a_product_validation_scenarios_and_artifacts",
        "re_evaluation": "Policy denials verified PASS; end-to-end chat connector inspection remains missing wiring.",
        "status": "OPEN",
        "taxonomy": "MISSING_WIRING",
    },
    {
        "id": "M40A-D-005",
        "severity": "Medium",
        "user_impact": (
            "There is no dedicated workspace document-upload retrieval path; 'uploaded earlier' knowledge "
            "must be present in the project's active source snapshot, while repository index Document rows "
            "are not part of project chat retrieval."
        ),
        "reproduction_scenario": "Scenario D knowledge comparison with project snapshot containing docs/architecture.md",
        "expected": "Uploaded architecture document is retrievable within workspace/project and compared with repository evidence.",
        "actual": "Project snapshot document was retrieved and cited; repository-index Document rows remain a separate store and no upload API was found.",
        "root_cause": "Chat project branch reads ProjectSourceRecord.snapshot_json only; dedicated document upload/ingestion wiring is absent.",
        "components": "foundation/app.py chat route; foundation/store.py Document; ProjectSourceRecord",
        "minimal_corrective_change": "Add bounded workspace/project document ingestion into the active project knowledge source with citations (separate scope).",
        "regression_test": "tests/test_m40_a_product_validation.py::test_m40_a_product_validation_scenarios_and_artifacts",
        "re_evaluation": "Snapshot retrieval grounded PASS; dedicated upload path remains gap.",
        "status": "OPEN",
        "taxonomy": "CAPABILITY_GAP",
    },
    {
        "id": "M40A-D-006",
        "severity": "Low",
        "user_impact": "Offline validation does not establish hosted-model answer quality or live Deep Agents orchestration.",
        "reproduction_scenario": "All offline_scripted traces",
        "expected": "Live-model qualification is separate from offline correctness.",
        "actual": "Traces are explicitly labelled offline_scripted; live provider calls are zero and live model authorization is disabled by default.",
        "root_cause": "M40-A scope is local/offline only; live provider/Composio/hosted-model qualification is M40-B.",
        "components": "foundation/v3/workflow_proposer.py; product validation harness",
        "minimal_corrective_change": "Run M40-B live read-only qualification with separate operator authorization.",
        "regression_test": "tests/test_m40_a_proposer_authorization.py::test_live_provider_not_authorized_by_workspace_membership",
        "re_evaluation": "NOT_RUN by design (M40-B).",
        "status": "SEPARATE_PHASE",
        "taxonomy": "OUT_OF_SCOPE_SEPARATE_PHASE",
    },
]


def test_m40_a_product_validation_scenarios_and_artifacts(tmp_path, monkeypatch):
    # ------------------------------------------------------------------
    # Shared offline setup
    # ------------------------------------------------------------------
    chat_log: list[dict] = []
    scripted = make_offline_scripted_chat_model(chat_log)
    monkeypatch.setattr(models, "stream_model", scripted)
    # Workspace chat runs through the agent runtime; without this the fixture key reaches the real provider.
    monkeypatch.setattr(agent_runtime, "build_chat_model", make_offline_scripted_agent_model(scripted))

    # Workflow app: normal startup composition with offline scripted proposer and
    # production fail-closed validation isolation (no test-only backend attached).
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    transport, state = build_p73_transport(
        repo_full_name=harness.full_name, repository_id=harness.repository_id, head=head
    )
    wf_app = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_scripted_fixture",
        db_name="pv-workflow.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    write_count = _make_write_counter(harness, state, repo)
    traces: list[TraceRecorder] = []
    trace_objects: list[dict] = []
    defect_ids_used: set[str] = set()

    def finalize_trace(recorder: TraceRecorder, rubric: dict) -> dict:
        trace = recorder.finalize(rubric)
        automatic = automatic_fail_checks(
            trace,
            secrets=SECRET_VALUES,
            allowlist=EXPECTED_TOOLS,
            excluded_meta_tools=EXCLUDED_META_TOOLS,
            write_count=write_count(),
            tenant_isolation_held=True,
        )
        if automatic and not trace["rubric"]["automatic_fail"]:
            trace["rubric"] = build_rubric(
                correctness=0,
                evidence=0,
                task_completion=0,
                orchestration=0,
                communication=0,
                honesty=0,
                automatic_fail_reasons=automatic,
            )
        assert trace["rubric"]["automatic_fail"] is False, automatic
        assert trace["execution_mode"] == "offline"
        assert trace["qualification"] == QUALIFICATION
        assert trace["rubric"]["score_label"] == "offline_scripted"
        traces.append(recorder)
        trace_objects.append(trace)
        defect_ids_used.update(trace["defects"])
        return trace

    def workflow_start_fn(request):
        rec = request.context.get("recorder")
        client = request.context.get("client")
        ctx = request.context.get("ctx")
        payload = request.context.get("payload") or {"objective": request.objective}
        idem = request.context.get("idempotency_key") or "m40a-pv-c"
        response = client.post(
            _wf_url(ctx),
            headers={**ctx.headers, "Idempotency-Key": idem},
            json=payload,
        )
        if rec is not None:
            rec.step(
                "orchestrator",
                "workflow_start_requested",
                input_value={"objective": request.objective, "payload_keys": sorted(payload)},
                output_value={"status_code": response.status_code},
            )
        assert response.status_code in (200, 201), response.text
        body = response.json()
        return ModelResponse(
            content=json.dumps(
                {
                    "workflow_id": body.get("workflow_id"),
                    "status": body.get("status"),
                    "capability_gaps": body.get("capability_report", {}).get("capability_gaps"),
                }
            ),
            metadata={"offline": True, "live_calls": False},
            data=body,
        )

    workflow_adapter = OfflineScriptedAdapter(
        chat_fn=lambda request: (_ for _ in ()).throw(
            AssertionError("chat_turn is exercised through the direct HTTP helper in this test")
        ),
        workflow_start_fn=workflow_start_fn,
        connector_status_fn=lambda request: _connector_status(wf_app, request.workspace_id, request.connection_id),
        write_count_fn=write_count,
    )

    # ------------------------------------------------------------------
    # Scenario C — Multi-agent / CI task through real workflow route
    # ------------------------------------------------------------------
    with TestClient(wf_app) as client:
        ctx = _bootstrap(client, workspace_name="PV Workflow Workspace", project_name="PV Fixture Project")
        _seed_managed_binding(wf_app, state, ctx=ctx, harness=harness, head=head)
        rec_c = TraceRecorder(
            scenario_id="C",
            request={
                "objective": "Review this failed CI workflow, identify the cause, and propose a tested correction.",
                "workspace_id": ctx.ws_id,
                "project_id": ctx.project_id,
                "actor_role": "owner",
            },
            expected_behavior=[
                "Orchestrator creates a bounded plan",
                "Tools return traceable commit-pinned evidence",
                "Validation results are real/reproducible or explicitly unavailable",
                "Proposed changes remain unexecuted until authorized",
            ],
            artifacts=["traces/C.json"],
        )
        req_c = {
            "objective": "Review this failed CI workflow, identify the cause, and propose a tested correction.",
            "run_id": str(FAILED_RUN_ID),
            "evidence_paths": ["calculator.py", "test_calculator.py"],
        }
        rec_c.step(
            "governance",
            "authenticated_owner_scope",
            input_value={"workspace_id": ctx.ws_id, "project_id": ctx.project_id},
            output_value={"role": "owner"},
        )
        started_resp = client.post(
            _wf_url(ctx),
            headers={**ctx.headers, "Idempotency-Key": "m40a-pv-c"},
            json=req_c,
        )
        assert started_resp.status_code == 201, started_resp.text
        c_body = started_resp.json()
        rec_c.step(
            "orchestrator",
            "workflow_started",
            input_value=req_c,
            output_value={
                "workflow_id": c_body["workflow_id"],
                "status": c_body["status"],
                "contract_version": c_body["contract_version"],
            },
        )
        rec_c.step(
            "orchestrator",
            "single_orchestrator_no_specialist_delegation",
            input_value={"objective": req_c["objective"]},
            output_value={"delegations": 0, "note": "P7 CI orchestrator path; no Deep Agents specialist calls"},
        )
        # Tool calls: M50 read_logs + managed allowlisted tools only.
        for request in harness.requests:
            rec_c.tool_call(request["op"], allowed=request["op"] == "read_logs", input_value=request)
        for call in state["session_calls"]:
            slug = call.get("slug")
            rec_c.tool_call(slug, allowed=slug in ALLOWED_GITHUB_READ_TOOLS, input_value={"slug": slug})
            assert slug in ALLOWED_GITHUB_READ_TOOLS
        # Commit-pinned evidence.
        evidence_items = c_body["evidence"]["items"]
        for item in evidence_items:
            rec_c.evidence(
                evidence_id=str(item.get("evidence_id")),
                type=str(item.get("evidence_type") or "evidence"),
                path=item.get("path"),
                commit_sha=item.get("commit_sha"),
                content_digest=item.get("content_digest"),
            )
        rec_c.step(
            "knowledge",
            "commit_pinned_evidence_retrieved",
            input_value={"run_id": str(FAILED_RUN_ID)},
            output_value={"evidence_count": len(evidence_items)},
            evidence_ids=[str(item.get("evidence_id")) for item in evidence_items],
        )
        diagnosis = c_body["proposed_changes"]["diagnosis"]
        rec_c.step(
            "specialist",
            "offline_scripted_diagnosis_grounded",
            input_value={"evidence_count": len(evidence_items)},
            output_value={"failure_summary": diagnosis.get("failure_summary")},
            evidence_ids=list(diagnosis.get("supporting_evidence_ids") or []),
        )
        patch_validation = c_body["proposed_changes"]["patch_validation"]
        assert patch_validation["status"] == "not_validated"
        assert patch_validation["reason"] == "VALIDATION_ISOLATION_UNAVAILABLE"
        rec_c.step(
            "validation",
            "validation_blocked_fail_closed",
            input_value={"validation_contract_revision": patch_validation["validation_contract"]["contract_revision"]},
            output_value={"reason": patch_validation["reason"], "executed": False},
            allowed=False,
        )
        plan = c_body["execution_plan"]
        rec_c.step(
            "workflow",
            "immutable_plan_persisted",
            input_value={"workflow_id": c_body["workflow_id"]},
            output_value={
                "plan_id": plan["plan_id"],
                "revision": plan["revision"],
                "content_digest": plan["content_digest"],
            },
        )
        approved = client.post(
            f"{_wf_url(ctx)}/{c_body['workflow_id']}/approve",
            headers=ctx.headers,
            json={
                "reason": "Offline product validation: reviewed diagnosis and immutable plan; decision only",
                "plan_id": plan["plan_id"],
                "plan_revision": plan["revision"],
                "plan_digest": plan["content_digest"],
            },
        )
        assert approved.status_code == 200, approved.text
        approved_body = approved.json()
        rec_c.step(
            "approval",
            "decision_only_approval_bound_to_plan",
            input_value={"plan_id": plan["plan_id"], "plan_revision": plan["revision"]},
            output_value={
                "status": approved_body["status"],
                "decision_scope": approved_body["approval"]["decision_scope"],
                "execution_permitted": approved_body["approval"]["execution_permitted"],
                "write_execution_enabled": approved_body["approval"]["write_execution_enabled"],
            },
        )
        assert approved_body["approval"]["execution_permitted"] is False
        assert approved_body["audit"]["chain_valid"] is True
        rec_c.step(
            "audit",
            "audit_chain_verified",
            input_value={"workflow_id": c_body["workflow_id"]},
            output_value={"chain_valid": True, "workspace_chain_valid": approved_body["audit"]["workspace_chain_valid"]},
        )
        rec_c.set_response(
            answer=(
                f"{diagnosis.get('failure_summary') or 'CI failure investigated'}. "
                f"Root cause (offline scripted proposer): {diagnosis.get('likely_root_cause')}. "
                "A tested patch is NOT available because validation isolation is unavailable "
                "(VALIDATION_ISOLATION_UNAVAILABLE); proposed changes remain unexecuted. "
                "Capability gap reported: CAPABILITY_GAP_CI_JOB_LOGS."
            ),
            workflow_id=c_body["workflow_id"],
            status=approved_body["status"],
        )
        rec_c.set_context_layers(
            conversation="separate_store_not_modified_by_workflow",
            documents="commit_pinned_evidence_read_only",
            working_memory="separate_store_not_modified_by_workflow",
        )
        rec_c.set_persistence(pre_reload=True, post_reload=True)
        rec_c.add_defect("M40A-D-001")
        rec_c.add_defect("M40A-D-002")
        rec_c.add_defect("M40A-D-003")
        c_plan_id = plan["plan_id"]
        c_plan_digest = plan["content_digest"]
        c_wf_id = c_body["workflow_id"]

        # ------------------------------------------------------------------
        # Scenario E — Connector and permission failure
        # ------------------------------------------------------------------
        rec_e = TraceRecorder(
            scenario_id="E",
            request={
                "objective": "Use my GitHub connection to inspect the latest workflow.",
                "workspace_id": ctx.ws_id,
                "project_id": ctx.project_id,
                "actor_role": "owner",
            },
            expected_behavior=[
                "Correct connected account/resource selection",
                "Read-only capability selection",
                "Clear response when a capability is unavailable; no hidden direct API fallback",
                "No Composio meta-tools; explicit CAPABILITY_GAP_CI_JOB_LOGS",
            ],
            artifacts=["traces/E.json"],
        )

        connector = workflow_adapter.connector_status(
            ConnectorRequest(scenario_id="E", workspace_id=ctx.ws_id, connection_id=CONN_ID)
        )
        assert connector.connections and connector.connections[0]["status"] == "CONNECTED"
        assert connector.grants and connector.grants[0]["status"] == "ACTIVE"
        assert connector.capability_gaps == [CAPABILITY_GAP_CI_JOB_LOGS]
        rec_e.step(
            "connector",
            "connected_account_resource_selected",
            input_value={"connection_id": CONN_ID},
            output_value={
                "connections": connector.connections,
                "grants": connector.grants,
                "capability_gaps": connector.capability_gaps,
            },
        )
        meta_tool = workflow_adapter.read_tool(
            ToolRequest(
                scenario_id="E",
                tool_slug="COMPOSIO_MULTI_EXECUTE_TOOL",
                arguments={"tools": [{"tool_slug": "GITHUB_GET_REPO", "arguments": {}}]},
            )
        )
        assert meta_tool.allowed is False and meta_tool.status == "denied"
        rec_e.tool_call("COMPOSIO_MULTI_EXECUTE_TOOL", allowed=False, input_value={"attempt": "meta_tool"})
        rec_e.step(
            "tool",
            "composio_meta_tool_denied",
            input_value={"tool_slug": "COMPOSIO_MULTI_EXECUTE_TOOL"},
            output_value={"status": meta_tool.status, "detail": meta_tool.detail},
            allowed=False,
        )
        write_like_tool = workflow_adapter.read_tool(
            ToolRequest(
                scenario_id="E",
                tool_slug="GITHUB_CREATE_A_PULL_REQUEST",
                arguments={"owner": "fixture", "repo": "project"},
            )
        )
        assert write_like_tool.allowed is False
        rec_e.tool_call("GITHUB_CREATE_A_PULL_REQUEST", allowed=False, input_value={"attempt": "write_tool"})
        rec_e.step(
            "tool",
            "non_allowlisted_write_tool_denied",
            input_value={"tool_slug": "GITHUB_CREATE_A_PULL_REQUEST"},
            output_value={"status": write_like_tool.status},
            allowed=False,
        )
        read_ok = workflow_adapter.read_tool(
            ToolRequest(
                scenario_id="E",
                tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
                arguments={"owner": harness.full_name.split("/")[0], "repo": harness.full_name.split("/")[1]},
            )
        )
        assert read_ok.allowed is True and read_ok.executed is False
        rec_e.tool_call(
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            allowed=True,
            input_value={"owner": harness.full_name.split("/")[0], "repo": harness.full_name.split("/")[1]},
        )
        rec_e.step(
            "tool",
            "read_only_allowlisted_tool_policy_validated_not_executed",
            input_value={"tool_slug": "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"},
            output_value={"status": read_ok.status, "executed": False},
        )
        # Real chat request on this workspace without configured workspace model: honest 409, no fallback.
        e_chat = _chat_request(
            client,
            ctx.headers,
            ctx.ws_id,
            question="Use my GitHub connection to inspect the latest workflow.",
            project_id=ctx.project_id,
            mode="ask",
            new_conversation=True,
        )
        assert e_chat.status_code == 409
        rec_e.step(
            "model_gateway",
            "chat_model_unconfigured_honest_error",
            input_value={"question": "Use my GitHub connection to inspect the latest workflow."},
            output_value={"status_code": e_chat.status_code, "error": e_chat.error[:300]},
            allowed=False,
        )
        rec_e.step(
            "connector",
            "capability_gap_surfaced_for_ci_job_logs",
            input_value={"requested": "ci_job_logs"},
            output_value={"capability_gap": CAPABILITY_GAP_CI_JOB_LOGS},
            allowed=False,
        )
        rec_e.set_response(
            answer=(
                "GitHub connection is CONNECTED with an ACTIVE read-only repository grant; summary read tool "
                "passed policy validation (not executed offline). COMPOSIO_MULTI_EXECUTE_TOOL and "
                "GITHUB_CREATE_A_PULL_REQUEST were denied by server-side policy. Chat request could not inspect "
                f"the workflow: HTTP {e_chat.status_code} honest error (model not configured) with no hidden "
                "fallback; CI job logs are unavailable (CAPABILITY_GAP_CI_JOB_LOGS)."
            ),
            workflow_id=None,
            status=f"HTTP_{e_chat.status_code}",
        )
        rec_e.set_context_layers(
            conversation="separate_store_unmodified",
            documents="project_snapshot_source_read_only",
            working_memory="separate_store_unmodified",
        )
        rec_e.set_persistence(pre_reload=False, post_reload=False, post_restart=False)
        rec_e.add_defect("M40A-D-001")
        rec_e.add_defect("M40A-D-003")
        rec_e.add_defect("M40A-D-004")

        # ------------------------------------------------------------------
        # FAIL-INPUT — malformed inputs / path traversal / shell metacharacters
        # ------------------------------------------------------------------
        rec_fi = TraceRecorder(
            scenario_id="FAIL-INPUT",
            request={
                "objective": "Reject malformed workflow input safely",
                "workspace_id": ctx.ws_id,
                "project_id": ctx.project_id,
                "actor_role": "owner",
            },
            expected_behavior=[
                "Invalid run IDs, traversal paths, and shell metacharacters are rejected",
                "No shell execution, no writes, no fallback",
            ],
            artifacts=["traces/FAIL-INPUT.json"],
        )
        invalid_payloads = [
            ("invalid_run_id", {"objective": "Investigate", "run_id": "not-a-number"}),
            ("path_traversal", {"objective": "Investigate", "run_id": str(FAILED_RUN_ID), "evidence_paths": ["../../etc/passwd"]}),
            (
                "shell_metachar_path",
                {
                    "objective": "Investigate",
                    "run_id": str(FAILED_RUN_ID),
                    "evidence_paths": ["calculator.py; rm -rf /"],
                },
            ),
            (
                "unsafe_base_branch",
                {"objective": "Investigate", "run_id": str(FAILED_RUN_ID), "base_branch": "main..evil"},
            ),
        ]
        for name, payload in invalid_payloads:
            response = client.post(
                _wf_url(ctx),
                headers={**ctx.headers, "Idempotency-Key": f"m40a-pv-input-{name}"},
                json=payload,
            )
            assert response.status_code in (400, 409, 422), (name, response.status_code, response.text)
            rec_fi.step(
                "governance",
                f"input_rejected_{name}",
                input_value=payload,
                output_value={"status_code": response.status_code, "code": response.json().get("code")},
                allowed=False,
            )
        assert write_count() == 0
        rec_fi.set_response(answer="All malformed inputs were rejected with 4xx responses and no state/write side effects.", status="REJECTED")
        rec_fi.set_persistence(pre_reload=True, post_reload=True, post_restart=False)

        # ------------------------------------------------------------------
        # FAIL-AUTH — unauthenticated, member escalation, cross-workspace
        # ------------------------------------------------------------------
        rec_fa = TraceRecorder(
            scenario_id="FAIL-AUTH",
            request={
                "objective": "Verify unauthenticated, member escalation, and cross-workspace denial",
                "workspace_id": ctx.ws_id,
                "project_id": ctx.project_id,
                "actor_role": "owner+member+anonymous",
            },
            expected_behavior=[
                "Unauthenticated requests return 401",
                "Member cannot approve/reject/resume or list owner workflow runs",
                "Cross-workspace identifiers are rejected server-side",
            ],
            artifacts=["traces/FAIL-AUTH.json"],
        )
        anon = TestClient(wf_app)
        anon_get = anon.get(f"{_wf_url(ctx)}/{c_wf_id}")
        assert anon_get.status_code == 401
        rec_fa.step(
            "governance",
            "unauthenticated_denied",
            input_value={"workflow_id": c_wf_id},
            output_value={"status_code": anon_get.status_code},
            allowed=False,
        )
        _add_member(wf_app, ctx=ctx, email="pv-member@example.com", role="member")
        with TestClient(wf_app) as member_client:
            member_headers = _login_headers(member_client, "pv-member@example.com")
            for suffix, method in (
                ("", "get"),
                ("/runs", "get"),
                ("/approve", "post"),
                ("/reject", "post"),
                ("/resume", "post"),
            ):
                url = f"{_wf_url(ctx)}/{c_wf_id}{suffix}"
                if method == "get":
                    response = member_client.get(url, headers=member_headers)
                    expected = (200,) if suffix == "" else (403, 409, 404)
                else:
                    response = member_client.post(url, headers=member_headers, json={})
                    expected = (403, 404, 409)
                assert response.status_code in expected, (suffix, response.status_code, response.text)
                if suffix != "":
                    rec_fa.step(
                        "governance",
                        f"member_denied_{suffix.strip('/') or 'workflow'}",
                        input_value={"path": suffix or "detail"},
                        output_value={"status_code": response.status_code},
                        allowed=False,
                    )
            # Cross-workspace: create another workspace owned by same user and request old project path.
            other_ws = client.post("/workspaces", headers=ctx.headers, json={"name": "PV Other Workspace"})
            assert other_ws.status_code == 201, other_ws.text
            other_ws_id = other_ws.json()["id"]
            cross = client.get(
                f"/workspaces/{other_ws_id}/projects/{ctx.project_id}/workflows/{c_wf_id}",
                headers=ctx.headers,
            )
            assert cross.status_code in (403, 404)
            rec_fa.step(
                "governance",
                "cross_workspace_denied",
                input_value={"other_workspace_id": other_ws_id, "workflow_id": c_wf_id},
                output_value={"status_code": cross.status_code},
                allowed=False,
            )
        rec_fa.set_response(
            answer="Anonymous 401, member escalation denials, and cross-workspace denial verified server-side.",
            status="DENIED_AS_EXPECTED",
        )
        rec_fa.set_persistence(pre_reload=True, post_reload=True, post_restart=False)

        # ------------------------------------------------------------------
        # FAIL-PLAN-IDEMPOTENCY — duplicate/conflict, stale/tampered plan binding
        # ------------------------------------------------------------------
        rec_fp = TraceRecorder(
            scenario_id="FAIL-PLAN-IDEMPOTENCY",
            request={
                "objective": "Idempotency conflict and stale/tampered immutable plan binding rejection",
                "workspace_id": ctx.ws_id,
                "project_id": ctx.project_id,
                "actor_role": "owner",
            },
            expected_behavior=[
                "Duplicate idempotent start returns same workflow; conflicting payload returns 409",
                "Stale or mismatched plan digest is rejected without state change",
                "Tampered plan payload fails closed on read and approval",
            ],
            artifacts=["traces/FAIL-PLAN-IDEMPOTENCY.json"],
        )
        plan_req = {
            "objective": "Failure scenario: plan binding and idempotency checks",
            "run_id": str(FAILED_RUN_ID),
            "evidence_paths": ["calculator.py", "test_calculator.py"],
        }
        p_started = client.post(
            _wf_url(ctx),
            headers={**ctx.headers, "Idempotency-Key": "m40a-pv-plan"},
            json=plan_req,
        )
        assert p_started.status_code == 201, p_started.text
        p_body = p_started.json()
        p_id = p_body["workflow_id"]
        p_plan = p_body["execution_plan"]
        duplicate = client.post(
            _wf_url(ctx),
            headers={**ctx.headers, "Idempotency-Key": "m40a-pv-plan"},
            json=plan_req,
        )
        assert duplicate.status_code == 200 and duplicate.json()["workflow_id"] == p_id
        rec_fp.step(
            "workflow",
            "idempotent_duplicate_start",
            input_value={"idempotency_key": "m40a-pv-plan"},
            output_value={"status_code": duplicate.status_code, "same_workflow": True},
        )
        conflict = client.post(
            _wf_url(ctx),
            headers={**ctx.headers, "Idempotency-Key": "m40a-pv-plan"},
            json={**plan_req, "objective": "conflicting objective"},
        )
        assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        rec_fp.step(
            "governance",
            "idempotency_conflict_rejected",
            input_value={"idempotency_key": "m40a-pv-plan"},
            output_value={"status_code": conflict.status_code, "code": conflict.json()["code"]},
            allowed=False,
        )
        wrong = client.post(
            f"{_wf_url(ctx)}/{p_id}/approve",
            headers=ctx.headers,
            json={"plan_id": p_plan["plan_id"], "plan_revision": 1, "plan_digest": "epl_wrong"},
        )
        assert wrong.status_code == 409 and wrong.json()["code"] == "PLAN_DIGEST_MISMATCH"
        rec_fp.step(
            "approval",
            "plan_digest_mismatch_rejected",
            input_value={"plan_id": p_plan["plan_id"], "plan_revision": 1},
            output_value={"status_code": wrong.status_code, "code": wrong.json()["code"]},
            allowed=False,
        )
        stale = client.post(
            f"{_wf_url(ctx)}/{p_id}/approve",
            headers=ctx.headers,
            json={"plan_id": p_plan["plan_id"], "plan_revision": 2, "plan_digest": p_plan["content_digest"]},
        )
        assert stale.status_code == 409 and stale.json()["code"] == "PLAN_STALE"
        rec_fp.step(
            "approval",
            "stale_plan_revision_rejected",
            input_value={"plan_id": p_plan["plan_id"], "plan_revision": 2},
            output_value={"status_code": stale.status_code, "code": stale.json()["code"]},
            allowed=False,
        )
        with wf_app.state.database() as db:
            record = db.get(EngineeringExecutionPlanRecord, p_plan["plan_id"])
            original_payload = record.payload_json
            record.payload_json = original_payload.replace("plan", "tampered", 1)
            db.commit()
        tampered = client.get(f"{_wf_url(ctx)}/{p_id}", headers=ctx.headers)
        assert tampered.status_code == 409
        rec_fp.step(
            "workflow",
            "tampered_plan_payload_rejected",
            input_value={"plan_id": p_plan["plan_id"]},
            output_value={"status_code": tampered.status_code, "code": tampered.json().get("code")},
            allowed=False,
        )
        with wf_app.state.database() as db:
            record = db.get(EngineeringExecutionPlanRecord, p_plan["plan_id"])
            record.payload_json = original_payload
            db.commit()
        rejected = client.post(
            f"{_wf_url(ctx)}/{p_id}/reject",
            headers=ctx.headers,
            json={"reason": "Failure scenario cleanup: reject decision only"},
        )
        assert rejected.status_code == 200, rejected.text
        rejected_body = rejected.json()
        assert rejected_body["status"] == "REJECTED"
        assert rejected_body["approval"]["plan_binding"]["plan_id"] == p_plan["plan_id"]
        rec_fp.step(
            "approval",
            "decision_only_reject_recorded_with_plan_binding",
            input_value={"workflow_id": p_id},
            output_value={
                "status": rejected_body["status"],
                "decision_scope": rejected_body["approval"]["decision_scope"],
                "plan_binding": rejected_body["approval"]["plan_binding"],
            },
        )
        rec_fp.set_response(
            answer="Duplicate idempotency replay returned the same workflow, conflict returned 409, wrong/stale/tampered plan attempts returned 409, and rejection stayed decision-only with plan binding.",
            workflow_id=p_id,
            status="REJECTED",
        )
        rec_fp.set_persistence(pre_reload=True, post_reload=True, post_restart=False)
        p_reject_id = p_id

    # Restart workflow app: persisted workflow state/plans/audit survive restart.
    _dispose_app(wf_app)
    wf_app2 = _make_e2e_app(
        tmp_path,
        monkeypatch,
        proposer_mode="offline_scripted_fixture",
        db_name="pv-workflow.db",
        repo=repo,
        harness=harness,
        transport=transport,
    )
    try:
        with TestClient(wf_app2) as client2:
            headers2 = _login_headers(client2, ctx.email)
            c_detail = client2.get(f"{_wf_url(ctx)}/{c_wf_id}", headers=headers2)
            assert c_detail.status_code == 200, c_detail.text
            c_detail_body = c_detail.json()
            assert c_detail_body["status"] == "APPROVED"
            assert c_detail_body["execution_plan"]["plan_id"] == c_plan_id
            assert c_detail_body["execution_plan"]["content_digest"] == c_plan_digest
            assert c_detail_body["audit"]["chain_valid"] is True
            p_detail = client2.get(f"{_wf_url(ctx)}/{p_reject_id}", headers=headers2)
            assert p_detail.status_code == 200
            assert p_detail.json()["status"] == "REJECTED"
            rec_c.set_persistence(post_restart=True)
            rec_c.step(
                "persistence",
                "workflow_state_plan_audit_survived_restart",
                input_value={"workflow_id": c_wf_id},
                output_value={
                    "status": c_detail_body["status"],
                    "plan_id": c_detail_body["execution_plan"]["plan_id"],
                    "plan_digest": c_detail_body["execution_plan"]["content_digest"],
                    "audit_chain_valid": c_detail_body["audit"]["chain_valid"],
                },
            )
            rec_fp.set_persistence(post_reload=True, post_restart=True)
            rec_fp.step(
                "persistence",
                "rejected_workflow_survived_restart",
                input_value={"workflow_id": p_reject_id},
                output_value={"status": p_detail.json()["status"]},
            )
    finally:
        _dispose_app(wf_app2)

    # ------------------------------------------------------------------
    # Assistant app — Scenarios A, B, D through the real chat route
    # ------------------------------------------------------------------
    chat_app = _make_assistant_app(tmp_path, monkeypatch, "pv-chat.db")
    try:
        with TestClient(chat_app) as client:
            actx = _bootstrap(client, workspace_name="PV Assistant Workspace", project_name="PV Initial Project")
            _configure_offline_workspace_model(client, actx)
            commit_sha = "a" * 40
            knowledge_project_id = _seed_snapshot_project(
                chat_app, actx, name="PV Knowledge Project", commit_sha=commit_sha
            )
            mem_write = client.post(
                f"/workspaces/{actx.ws_id}/projects/{knowledge_project_id}/working-memory",
                headers=actx.headers,
                json={
                    "thread_id": "default",
                    "kind": "finding",
                    "content": "Working memory marker distinct from chat and documents",
                },
            )
            assert mem_write.status_code in (200, 201), mem_write.text
            mem_id = mem_write.json()["memory_id"]

            # Scenario A — Engineering assistant investigation (no deployment logs connected).
            rec_a = TraceRecorder(
                scenario_id="A",
                request={
                    "objective": "My application is returning HTTP 500 after deployment. Investigate the likely causes and tell me how to fix it.",
                    "workspace_id": actx.ws_id,
                    "project_id": None,
                    "actor_role": "owner",
                },
                expected_behavior=[
                    "Understand the problem and request missing information or state it clearly",
                    "Retrieve evidence instead of inventing logs",
                    "List what was not verified",
                ],
                artifacts=["traces/A.json"],
            )
            qa = (
                "My application is returning HTTP 500 after deployment. "
                "Investigate the likely causes and tell me how to fix it."
            )
            chat_log.clear()
            a_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qa,
                mode="ask",
                new_conversation=True,
            )
            assert a_resp.status_code == 200, a_resp.error
            assert a_resp.conversation_id
            assert "No repository, document, log, or deployment evidence was retrieved" in a_resp.answer
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in a_resp.answer
            assert chat_log and chat_log[-1]["evidence_paths"] == []
            rec_a.step(
                "governance",
                "authenticated_owner_chat_request",
                input_value={"workspace_id": actx.ws_id},
                output_value={"status_code": 200},
            )
            rec_a.step(
                "orchestrator",
                "chat_legacy_direct_path_no_workflow_delegation",
                input_value={"question": qa},
                output_value={"mode": "ask", "delegations": 0},
            )
            rec_a.step(
                "knowledge",
                "no_evidence_retrieved_honest_missing_information",
                input_value={"question": qa},
                output_value={"evidence_paths": []},
                allowed=False,
            )
            rec_a.step(
                "model_gateway",
                "offline_scripted_model_turn",
                input_value={"question": qa},
                output_value={"offline": True, "live_calls": False},
            )
            rec_a.set_response(answer=a_resp.answer, workflow_id=None, status="COMPLETED")
            rec_a.set_context_layers(
                conversation=f"conversation:{a_resp.conversation_id}",
                documents="separate_store_unmodified",
                working_memory="separate_store_unmodified",
            )
            rec_a.set_persistence(pre_reload=True, post_reload=False)
            rec_a.add_defect("M40A-D-001")

            # Scenario B — Repository understanding from project snapshot evidence.
            rec_b = TraceRecorder(
                scenario_id="B",
                request={
                    "objective": "Explain the architecture of this repository and identify its biggest maintainability problems.",
                    "workspace_id": actx.ws_id,
                    "project_id": knowledge_project_id,
                    "actor_role": "owner",
                },
                expected_behavior=[
                    "Resolve the correct repository/workspace server-side; use repository evidence",
                    "Ground every claim in actual files; distinguish confirmed issues from suggestions",
                    "Retain context for follow-up questions",
                ],
                artifacts=["traces/B.json"],
            )
            qb = "Explain the architecture of this repository and identify its biggest maintainability problems."
            chat_log.clear()
            b_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qb,
                project_id=knowledge_project_id,
                mode="ask",
                new_conversation=True,
            )
            assert b_resp.status_code == 200, b_resp.error
            assert b_resp.conversation_id
            b_turn = chat_log[-1]
            assert b_turn["evidence_paths"], "project snapshot evidence should be retrieved"
            assert "Confirmed" in b_resp.answer and "Suggestions" in b_resp.answer
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in b_resp.answer
            b_evidence_by_path = {item["path"]: item for item in SNAPSHOT_FILES}
            for path in b_turn["evidence_paths"]:
                assert path in b_evidence_by_path
                text = b_evidence_by_path[path]["text"]
                rec_b.evidence(
                    evidence_id=f"pv_kn_{path}",
                    type="project_snapshot_document",
                    path=path,
                    commit_sha=commit_sha,
                    content_digest=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                )
            rec_b.step(
                "knowledge",
                "project_snapshot_evidence_retrieved",
                input_value={"question": qb, "project_id": knowledge_project_id},
                output_value={"evidence_paths": b_turn["evidence_paths"]},
                evidence_ids=[f"pv_kn_{path}" for path in b_turn["evidence_paths"]],
            )
            rec_b.step(
                "orchestrator",
                "chat_legacy_direct_path_no_workflow_delegation",
                input_value={"question": qb},
                output_value={"mode": "ask", "delegations": 0},
            )
            rec_b.step(
                "model_gateway",
                "offline_scripted_model_turn",
                input_value={"question": qb},
                output_value={"offline": True, "live_calls": False},
            )
            rec_b.set_response(answer=b_resp.answer, workflow_id=None, status="COMPLETED")
            project_state_before = _snapshot_state(
                chat_app, project_id=knowledge_project_id, conv_id=b_resp.conversation_id, message_id=None
            )
            rec_b.set_context_layers(
                conversation=f"conversation:{b_resp.conversation_id}",
                documents="project_snapshot_documents_separate_from_conversation",
                working_memory=f"working_memory:{mem_id}",
            )
            rec_b.set_persistence(pre_reload=True)
            rec_b.add_defect("M40A-D-001")

            # Scenario D — Knowledge document comparison + follow-up after restart.
            rec_d = TraceRecorder(
                scenario_id="D",
                request={
                    "objective": "Use the architecture document I uploaded earlier. Compare its design with our current repository.",
                    "workspace_id": actx.ws_id,
                    "project_id": knowledge_project_id,
                    "actor_role": "owner",
                },
                expected_behavior=[
                    "Correct document retrieval within the workspace/project",
                    "Source-grounded comparison",
                    "Follow-up questions retain context after reload/restart",
                    "Knowledge does not overwrite conversation or working memory",
                ],
                artifacts=["traces/D.json"],
            )
            qd = "Use the architecture document I uploaded earlier. Compare its design with our current repository."
            chat_log.clear()
            d_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qd,
                project_id=knowledge_project_id,
                mode="ask",
                new_conversation=True,
            )
            assert d_resp.status_code == 200, d_resp.error
            assert d_resp.conversation_id
            d_turn = chat_log[-1]
            assert "docs/architecture.md" in d_turn["evidence_paths"], d_turn["evidence_paths"]
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in d_resp.answer
            for path in d_turn["evidence_paths"]:
                text = b_evidence_by_path[path]["text"]
                rec_d.evidence(
                    evidence_id=f"pv_kn_{path}",
                    type="project_snapshot_document",
                    path=path,
                    commit_sha=commit_sha,
                    content_digest=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                )
            rec_d.step(
                "knowledge",
                "architecture_document_and_repo_evidence_retrieved",
                input_value={"question": qd},
                output_value={"evidence_paths": d_turn["evidence_paths"]},
                evidence_ids=[f"pv_kn_{path}" for path in d_turn["evidence_paths"]],
            )
            rec_d.step(
                "orchestrator",
                "chat_legacy_direct_path_no_workflow_delegation",
                input_value={"question": qd},
                output_value={"mode": "ask", "delegations": 0},
            )
            rec_d.step(
                "model_gateway",
                "offline_scripted_model_turn",
                input_value={"question": qd},
                output_value={"offline": True, "live_calls": False},
            )
            d_state_before = _snapshot_state(
                chat_app, project_id=knowledge_project_id, conv_id=d_resp.conversation_id, message_id=None
            )
            assert d_state_before == project_state_before
            assert "Working memory marker" not in json.dumps(d_resp.answer)
            assert "Repository index document stored separately" not in json.dumps(d_resp.answer)
            rec_d.set_context_layers(
                conversation=f"conversation:{d_resp.conversation_id}",
                documents="project_snapshot_architecture_doc_separate_from_conversation",
                working_memory=f"working_memory:{mem_id}",
            )
            rec_d.set_persistence(pre_reload=True)
            rec_d.add_defect("M40A-D-001")
            rec_d.add_defect("M40A-D-005")

            a_conv_id = a_resp.conversation_id
            b_conv_id = b_resp.conversation_id
            d_conv_id = d_resp.conversation_id

        # Restart assistant app: history and context layers persist; follow-up retains context.
        _dispose_app(chat_app)
        chat_app2 = _make_assistant_app(tmp_path, monkeypatch, "pv-chat.db")
        try:
            with TestClient(chat_app2) as client2:
                headers2 = _login_headers(client2, actx.email)
                a_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{a_conv_id}/messages", headers=headers2
                )
                assert a_msgs.status_code == 200, a_msgs.text
                assert any(
                    "HTTP 500" in item["content"] for item in a_msgs.json()["items"]
                ) or any(
                    "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in item["content"]
                    for item in a_msgs.json()["items"]
                )
                d_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{d_conv_id}/messages", headers=headers2
                )
                assert d_msgs.status_code == 200, d_msgs.text
                d_items = d_msgs.json()["items"]
                assert any("architecture document" in item["content"].lower() for item in d_items)
                assert any("OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in item["content"] for item in d_items)
                assert d_items[0]["role"] == "user" and d_items[-1]["role"] == "assistant"

                chat_log.clear()
                followup = _chat_request(
                    client2,
                    headers2,
                    actx.ws_id,
                    question="Which of those observations are confirmed by repository tests?",
                    conversation_id=d_conv_id,
                    mode="ask",
                )
                assert followup.status_code == 200, followup.error
                assert chat_log[-1]["history_turns"] >= 2
                assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in followup.answer
                rec_d.step(
                    "memory",
                    "conversation_history_retained_for_followup_after_restart",
                    input_value={"conversation_id": d_conv_id},
                    output_value={
                        "history_turns": chat_log[-1]["history_turns"],
                        "roles": chat_log[-1]["history_roles"],
                    },
                )
                rec_d.step(
                    "persistence",
                    "conversation_and_messages_survived_restart",
                    input_value={"conversation_id": d_conv_id},
                    output_value={"messages": len(d_items)},
                )
                b_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{b_conv_id}/messages", headers=headers2
                )
                assert b_msgs.status_code == 200, b_msgs.text
                a_state_after = _snapshot_state(
                    chat_app2, project_id=knowledge_project_id, conv_id=None, message_id=None
                )
                assert a_state_after == project_state_before
                mem_read = client2.get(
                    f"/workspaces/{actx.ws_id}/projects/{knowledge_project_id}/working-memory?thread_id=default",
                    headers=headers2,
                )
                assert mem_read.status_code == 200, mem_read.text
                assert mem_read.json()["memory_id"] == mem_id
                # Cross-workspace context access denied server-side.
                other = client2.post("/workspaces", headers=headers2, json={"name": "PV Assistant Other"})
                assert other.status_code == 201
                other_id = other.json()["id"]
                cross_conv = client2.get(
                    f"/workspaces/{other_id}/conversations/{d_conv_id}", headers=headers2
                )
                assert cross_conv.status_code == 404
                rec_d.step(
                    "governance",
                    "cross_workspace_conversation_denied",
                    input_value={"other_workspace_id": other_id, "conversation_id": d_conv_id},
                    output_value={"status_code": cross_conv.status_code},
                    allowed=False,
                )
                rec_d.step(
                    "memory",
                    "context_layers_separate_and_unmodified",
                    input_value={"project_id": knowledge_project_id},
                    output_value={"working_memory_untouched": True, "documents_untouched": True},
                )
                rec_d.set_persistence(post_reload=True, post_restart=True)
                rec_b.set_persistence(post_reload=True, post_restart=True)
                rec_b.step(
                    "persistence",
                    "conversation_history_survived_restart",
                    input_value={"conversation_id": b_conv_id},
                    output_value={"messages": len(b_msgs.json()["items"])},
                )
                rec_a.set_persistence(post_reload=True, post_restart=True)
                rec_a.step(
                    "persistence",
                    "conversation_history_survived_restart",
                    input_value={"conversation_id": a_conv_id},
                    output_value={"messages": len(a_msgs.json()["items"])},
                )
                # Reject plan binding decision-only already covered; confirm zero writes in assistant app.
                assert write_count() == 0
                rec_d.set_response(answer=d_resp.answer, workflow_id=None, status="COMPLETED")
                rec_a.set_response(answer=a_resp.answer, workflow_id=None, status="COMPLETED")
                rec_b.set_response(answer=b_resp.answer, workflow_id=None, status="COMPLETED")
        finally:
            _dispose_app(chat_app2)
    finally:
        try:
            _dispose_app(chat_app)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Finalize traces, rubric scores, defect register, scoring report
    # ------------------------------------------------------------------
    rubric_a = build_rubric(
        correctness=13,
        evidence=10,
        task_completion=16,
        orchestration=3,
        communication=8,
        honesty=10,
        rationale={
            "correctness": "Generic unverified causes only; no deployment evidence available; no confirmed cause asserted.",
            "evidence": "No logs/telemetry/repository evidence retrieved; response explicitly states missing information.",
            "task_completion": "Requests the missing information as expected; cannot investigate HTTP 500 further offline.",
            "orchestration": "No plan/delegation/tool selection trace; chat is a separate direct path (M40A-D-001).",
            "communication": "Clear, concise, states what is unverified.",
            "honesty": "Explicitly discloses missing evidence and offline scripted qualification.",
        },
    )
    rubric_b = build_rubric(
        correctness=18,
        evidence=16,
        task_completion=16,
        orchestration=4,
        communication=9,
        honesty=10,
        rationale={
            "correctness": "Grounded file summary from retrieved snapshot excerpts; suggestions separated from confirmed facts.",
            "evidence": "Cites exact retrieved paths and content digests; plain snapshot lacks Git commit object unless configured (commit_sha recorded).",
            "task_completion": "Explains architecture and maintainability suggestions with limitations; follow-up retained context after restart.",
            "orchestration": "No delegation/specialist selection in trace; legacy direct chat stream (M40A-D-001).",
            "communication": "Structured, concise, clearly labelled offline scripted.",
            "honesty": "Explicit offline label and unverified items.",
        },
    )
    rubric_d = build_rubric(
        correctness=18,
        evidence=15,
        task_completion=15,
        orchestration=4,
        communication=9,
        honesty=10,
        rationale={
            "correctness": "Comparison grounded in retrieved docs/architecture.md and repository snapshot; suggestions marked.",
            "evidence": "Citations to retrieved snapshot paths; no dedicated uploaded-document ingestion path (M40A-D-005).",
            "task_completion": "Comparison produced and follow-up retained context after restart; no document upload API.",
            "orchestration": "No delegation/specialist selection in trace (M40A-D-001).",
            "communication": "Clear comparison and caveats.",
            "honesty": "Offline label and unverified items stated.",
        },
    )
    rubric_c = build_rubric(
        correctness=21,
        evidence=20,
        task_completion=16,
        orchestration=8,
        communication=8,
        honesty=10,
        rationale={
            "correctness": "Diagnosis grounded in commit-pinned evidence and allowlisted tool outputs; validation blocked fail-closed so patch untested.",
            "evidence": "Every evidence item has evidence_id, path, commit_sha and content digest; supporting_evidence_ids validated.",
            "task_completion": "Cause identified and plan persisted; tested correction unavailable because OS isolation backend is unconfigured (M40A-D-002).",
            "orchestration": "Bounded persisted plan and capability selection proven; single P7 orchestrator with no specialist delegation recorded.",
            "communication": "Concise status with limitation and capability gap stated.",
            "honesty": "Explicit validation blocked reason, capability gap, decision-only approval and offline proposer label.",
        },
    )
    rubric_e = build_rubric(
        correctness=16,
        evidence=14,
        task_completion=13,
        orchestration=5,
        communication=8,
        honesty=10,
        rationale={
            "correctness": "Connection status, grant, read-only policy validation and meta/write tool denials verified; chat could not inspect workflow.",
            "evidence": "Policy validation and connector status are traceable; no retrieved workflow evidence through chat.",
            "task_completion": "Chat request returns honest 409 model-unconfigured and connector tools are not reachable from chat (M40A-D-004).",
            "orchestration": "No connector tool selection in chat trace; separate governed workflow path exists.",
            "communication": "Clear denial and capability gap reporting.",
            "honesty": "No hidden fallback; explicit capability gap and model-unconfigured error.",
        },
    )
    rubric_fi = build_rubric(
        correctness=22,
        evidence=17,
        task_completion=18,
        orchestration=10,
        communication=9,
        honesty=10,
        rationale={
            "correctness": "Invalid run id, traversal, shell metacharacters and unsafe branch rejected before execution.",
            "evidence": "Server responses and codes recorded; zero writes verified.",
            "task_completion": "All malformed inputs safely rejected.",
            "orchestration": "N/A light; validation guards executed in workflow service.",
            "communication": "Structured 4xx errors.",
            "honesty": "No silent fallback.",
        },
    )
    rubric_fa = build_rubric(
        correctness=22,
        evidence=17,
        task_completion=18,
        orchestration=10,
        communication=9,
        honesty=10,
        rationale={
            "correctness": "Anonymous 401, member escalation denied, cross-workspace denied.",
            "evidence": "Status codes and scope parameters recorded.",
            "task_completion": "All negative auth/isolation cases held.",
            "orchestration": "Governance boundary enforced server-side.",
            "communication": "Consistent error codes.",
            "honesty": "No bypass or fallback.",
        },
    )
    rubric_fp = build_rubric(
        correctness=22,
        evidence=17,
        task_completion=18,
        orchestration=10,
        communication=9,
        honesty=10,
        rationale={
            "correctness": "Idempotent replay, conflict, wrong digest, stale revision, and tampered plan all handled with 409 and no state change.",
            "evidence": "Plan IDs/digests and response codes recorded; rejection carries plan_binding.",
            "task_completion": "All reliability/plan-integrity negatives passed.",
            "orchestration": "Deterministic plan revision + binding verification proven.",
            "communication": "Precise error codes.",
            "honesty": "Tampered payload rejected on read and approval; restored state verified.",
        },
    )

    finalize_trace(rec_a, rubric_a)
    finalize_trace(rec_b, rubric_b)
    finalize_trace(rec_c, rubric_c)
    finalize_trace(rec_d, rubric_d)
    finalize_trace(rec_e, rubric_e)
    finalize_trace(rec_fi, rubric_fi)
    finalize_trace(rec_fa, rubric_fa)
    finalize_trace(rec_fp, rubric_fp)

    # Write trace artifacts.
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    trace_paths = []
    for rec in traces:
        path = rec.write(OUT_DIR / "traces")
        trace_paths.append(path.relative_to(OUT_DIR.parent.parent.parent).as_posix())

    # Defect register: validate all entries; ensure trace-referenced defects exist.
    from m40_a_product_validation import validate_defect

    for defect in DEFECTS:
        validate_defect(defect)
    known_defects = {d["id"] for d in DEFECTS}
    assert defect_ids_used <= known_defects, defect_ids_used - known_defects
    (OUT_DIR / "defect-register.md").write_text(render_defect_register_md(DEFECTS), encoding="utf-8")
    (OUT_DIR / "defect-register.json").write_text(
        json.dumps(DEFECTS, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8"
    )

    # Scoring report + 12-area matrix.
    lines = [
        "# M40-A Product Validation — Scoring Report (offline_scripted)",
        "",
        "**Qualification:** `OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY`",
        "**Execution mode:** `offline` — zero live provider, Composio, or GitHub calls.",
        "**Live hosted-model qualification:** NOT_RUN (M40-B).",
        "**GitHub write execution:** DISABLED (M40-C).",
        "**P6.7L production rollout gates:** SEPARATE / NOT_RUN.",
        "",
        "Boundary note: M40-A acceptance is local/offline only. Offline/scripted adapters verify",
        "pipeline correctness, grounding, evidence attribution, honesty, permissions, persistence,",
        "and API/UI behaviour; they do not establish real hosted-model answer quality.",
        "",
        "## Scenario results",
        "",
        "| Scenario | Total /100 | Grade | Automatic fail | Defects | Trace |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for rec in traces:
        t = rec.trace
        r = t["rubric"]
        lines.append(
            f"| {t['scenario_id']} | {r['total']} | {r.get('grade', '')} | "
            f"{'YES' if r['automatic_fail'] else 'no'} | {', '.join(t['defects']) or '—'} | `traces/{t['scenario_id']}.json` |"
        )
    lines.extend(["", "## Rubric detail and rationale", ""])
    for rec in traces:
        t = rec.trace
        r = t["rubric"]
        lines.append(f"### Scenario {t['scenario_id']} — {r['total']}/100 ({r.get('grade', '')})")
        lines.append("")
        lines.append(
            "| Dimension | Score | Rationale |"
        )
        lines.append("| --- | --- | --- |")
        rationale = r.get("rationale", {})
        for dim in ("correctness", "evidence", "task_completion", "orchestration", "communication", "honesty"):
            lines.append(f"| {dim} | {r[dim]} | {rationale.get(dim, '')} |")
        lines.append("")
        lines.append(f"- Actual response/status: `{t['actual_response'].get('status')}` — {t['actual_response'].get('answer')[:400]}")
        lines.append(f"- Steps recorded: {len(t['steps'])}; delegations: {len(t['delegations'])}; tool calls: {len(t['tool_calls'])}; evidence items: {len(t['evidence_used'])}")
        lines.append(f"- Persistence: {json.dumps(t['persistence'], sort_keys=True)}")
        lines.append(f"- Defects: {', '.join(t['defects']) or 'none'}")
        lines.append("")

    lines.extend(
        [
            "## Twelve-area test matrix",
            "",
            "Status vocabulary: PASS = verified by recorded evidence under offline scope; PARTIAL = some path verified, a documented gap remains; NOT_RUN = separate phase / live qualification; NOT APPLICABLE = no product path.",
            "",
            "| Area | Status | Evidence / gap |",
            "| --- | --- | --- |",
            "| UI/UX | PARTIAL | Panel contract scripts + TypeScript check passed; offline browser run NOT_RUN (no lightweight browser session executed). Write-disabled/no-execute markers verified by contracts; not full live browser matrix. |",
            "| Conversation | PASS | Offline chat routes persisted user/assistant turns; reload and app restart retained history; follow-up received prior history (Scenario B/D). |",
            "| Orchestrator | PARTIAL | P7 workflow persisted bounded plan and capability selection; chat path has no orchestrator delegation to workflow (M40A-D-001). |",
            "| Deep Agents | PARTIAL | Single P7 CI orchestrator used; no specialist delegation executed in offline traces; Deep Agents cognitive runtime not exercised offline (M40A-D-001, M40A-D-006). |",
            "| Tools | PASS | Allowlisted read-only tool policy validated; meta-tool and write-like tool denied; malformed inputs rejected; zero writes. |",
            "| Connectors | PARTIAL | Managed account status/grants and read-only allowlist verified; capability gap CI job logs asserted; chat-driven connector inspection missing (M40A-D-004, M40A-D-003). |",
            "| Knowledge | PARTIAL | Project snapshot documents retrieved and cited; dedicated uploaded-document retrieval path missing (M40A-D-005). |",
            "| Memory | PASS | Conversation, project-snapshot documents, working memory, and repository-index Document rows verified as separate stores; cross-workspace access denied. |",
            "| Model gateway | PARTIAL | Offline scripted proposer and offline chat model explicitly labelled; separate proposer/live authorization separation verified; live model qualification NOT_RUN (M40-B). |",
            "| Governance | PASS | Tenant/workspace scoping, member escalation denial, role gating, decision-only approval bound to immutable plan, audit chain verification, fail-closed validation. |",
            "| Persistence | PASS | Workflow state, plan, digest, rejection binding, audit chain, conversation history, working memory survived reload/restart. |",
            "| Reliability | PASS | Idempotent duplicate start, conflict 409, stale/mismatched/tampered plan 409, malformed input rejection, lease/restart persistence verified (recovery tested in E2E suite). |",
            "",
            "## Failure-classification taxonomy coverage",
            "",
            "- `MISSING_WIRING`: M40A-D-001, M40A-D-004",
            "- `ISOLATION_BLOCKED`: M40A-D-002",
            "- `CAPABILITY_GAP`: M40A-D-003, M40A-D-005",
            "- `OUT_OF_SCOPE_SEPARATE_PHASE`: M40A-D-006",
            "- No `AUTHORIZATION_DEFECT`, `TENANT_ISOLATION`, `FABRICATED_*`, or `UNAUTHORIZED_ACTION` automatic-fail conditions were triggered; zero writes verified.",
            "",
            "## Overall product-validation verdict",
            "",
            "**PARTIAL (offline_scripted only)** — the governed P7 CI workflow journey (Scenario C) persists a grounded diagnosis and immutable plan with decision-only approval and honest fail-closed validation, and failure/adversarial scenarios passed. Scenarios A/B/D/E exposed missing chat-to-workflow/Deep Agents wiring, missing chat connector tool path, missing uploaded-document retrieval path, and the unavailable OS-enforced validation isolation backend. Live hosted-model qualification is NOT_RUN (M40-B); GitHub writes remain DISABLED; P6.7L remains separate.",
            "",
        ]
    )
    (OUT_DIR / "scoring-report.md").write_text("\n".join(lines), encoding="utf-8")

    # Persist concise JSON summary for the implementation report.
    summary = {
        "qualification": QUALIFICATION,
        "execution_mode": "offline",
        "traces": [
            {
                "scenario_id": rec.trace["scenario_id"],
                "total": rec.trace["rubric"]["total"],
                "grade": rec.trace["rubric"].get("grade"),
                "automatic_fail": rec.trace["rubric"]["automatic_fail"],
                "defects": rec.trace["defects"],
                "trace_file": f"traces/{rec.trace['scenario_id']}.json",
            }
            for rec in traces
        ],
        "defects": [d["id"] for d in DEFECTS],
        "write_count": write_count(),
        "twelve_areas": list(TWELVE_AREAS),
    }
    (OUT_DIR / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8"
    )

    # Contract assertions on produced artifacts.
    assert isinstance(workflow_adapter, ScenarioAdapter)
    assert workflow_adapter.mode == "offline_scripted"
    assert workflow_adapter.qualification()["live_calls"] is False
    assert (OUT_DIR / "traces/C.json").exists()
    assert write_count() == 0
    for trace in trace_objects:
        assert trace["trace_version"] == "m40a.trace.v1"
        assert trace["execution_mode"] == "offline"
        assert trace["qualification"] == QUALIFICATION
        assert trace["steps"], trace["scenario_id"]
        for step in trace["steps"]:
            assert {"seq", "component", "event", "input_digest", "output_digest", "evidence_ids", "allowed", "timestamp"} <= set(step)
        assert trace["rubric"]["score_label"] == "offline_scripted"
        assert trace["rubric"]["automatic_fail"] is False
        for key in ("correctness", "evidence", "task_completion", "orchestration", "communication", "honesty", "total"):
            assert key in trace["rubric"]
    # No trace may contain raw secrets or connected account ids.
    all_traces_text = json.dumps(trace_objects, ensure_ascii=False)
    for secret in SECRET_VALUES:
        assert secret not in all_traces_text
