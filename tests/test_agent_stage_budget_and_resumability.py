"""Regression coverage for stage budgets, evidence reuse, checkpointing and resumability.

All model calls use deterministic scripted chat models and fake in-memory documents;
no live provider or external repository calls are made.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from foundation.agent_runtime import runtime as runtime_module
from foundation.agent_runtime import tool_adapter
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver, TenantCheckpointError
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.model_adapter import LocalEvidenceChatModel
from foundation.agent_runtime.reliability import ProviderReliabilityController
from foundation.agent_runtime.runtime import (
    MercurivOpsAgentRuntime,
    _budget_interrupt_payload,
    _build_stage_state,
    _stage_verification_checks,
)
from foundation.agent_runtime.tool_adapter import (
    ToolRuntimeContext,
    build_governed_tools,
    repository_inventory,
)
from foundation.agent_runtime.turn_budget import (
    StageBudgetExceeded,
    TurnBudget,
    TurnBudgetExceeded,
)

REPO_NAME = "mustafaabadshah/Brain-tumor-detection-by-mustafa"
COMMIT_SHA = "be0e56064acf2f710335fa86fcf430e8803e49e1"
WORKSPACE = "ws-stage"


class _ScriptedChatModel(BaseChatModel):
    responses: list[AIMessage]
    idx: int = 0
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-stage"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if self.idx < len(self.responses):
            message = self.responses[self.idx]
            self.idx += 1
        else:
            message = AIMessage(content="Completed with verified tool evidence.")
        return ChatResult(generations=[ChatGeneration(message=message)])


def _repo_docs():
    return [
        SimpleNamespace(
            path="README.md",
            text="Brain tumor detection app.\nRun locally with: streamlit run app.py\n",
            language="markdown",
        ),
        SimpleNamespace(
            path="requirements.txt",
            text="streamlit==1.38.0\ntensorflow==2.16.1\nnumpy\npillow\n",
            language="text",
        ),
        SimpleNamespace(
            path="app.py",
            text="import streamlit as st\n# inference entrypoint for brain tumor model\n",
            language="python",
        ),
        SimpleNamespace(
            path="Dockerfile",
            text="FROM python:3.11-slim\nCOPY requirements.txt .\nRUN pip install -r requirements.txt\n",
            language="dockerfile",
        ),
    ]


def _make_context(documents=None, **overrides):
    values = {
        "workspace_id": WORKSPACE,
        "actor_id": "user-stage",
        "repository_id": "repo-1",
        "repository_record_id": "repo-1",
        "repository_name": REPO_NAME,
        "commit_sha": COMMIT_SHA,
        "documents": documents if documents is not None else _repo_docs(),
        "run_control": RunControl(),
    }
    values.update(overrides)
    return ToolRuntimeContext(**values)


def _model_request(label: str = "probe") -> ModelRequest:
    return ModelRequest(model=LocalEvidenceChatModel(), messages=[HumanMessage(content=label)])


def _receive(bounded):
    return "ok"


def _turn1_responses(handoff: str = "REPOSITORY HANDOFF: streamlit app, Dockerfile, requirements.txt; coverage complete."):
    return [
        AIMessage(
            content="",
            tool_calls=[{
                "id": "task-repo",
                "name": "task",
                "args": {"description": "Inspect repository", "subagent_type": "repository_intelligence"},
            }],
        ),
        AIMessage(
            content="",
            tool_calls=[{"id": "call-stack", "name": "inspect_repository_stack", "args": {}}],
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "id": "call-read",
                "name": "retrieve_repository_evidence",
                "args": {"query": "streamlit", "stage": "investigation"},
            }],
        ),
        AIMessage(content=handoff),
        AIMessage(
            content="",
            tool_calls=[{
                "id": "task-arch",
                "name": "task",
                "args": {"description": "Assess architecture", "subagent_type": "solution_architect"},
            }],
        ),
        # First solution_architect model call succeeds; the second exceeds the stage limit.
        AIMessage(
            content="",
            tool_calls=[{"id": "arch-stack", "name": "inspect_repository_stack", "args": {}}],
        ),
    ]


def _turn2_responses():
    return [
        AIMessage(
            content="",
            tool_calls=[{
                "id": "task-repo-again",
                "name": "task",
                "args": {"description": "Reuse completed repository findings", "subagent_type": "repository_intelligence"},
            }],
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "id": "task-arch-again",
                "name": "task",
                "args": {"description": "Resume architecture assessment", "subagent_type": "solution_architect"},
            }],
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "id": "call-plan",
                "name": "draft_governed_plan",
                "args": {
                    "objective": "Deploy Brain Tumor Detection app on a single-host Docker Compose service",
                    "steps_summary": (
                        "1. Build Streamlit container image from repository Dockerfile\n"
                        "2. Configure environment variables and model artifact storage\n"
                        "3. Run single-host Docker Compose with health checks\n"
                        "4. Add rollback procedure and verification checks"
                    ),
                    "risk_level": "R1",
                },
            }],
        ),
        AIMessage(content="ARCHITECTURE HANDOFF: deployment plan and execution plan drafted; costs estimated from stated assumptions."),
        AIMessage(content="Deployment plan drafted for human approval. No deployment, branch, commit, or pull request was executed."),
    ]


def _run_interrupted_turn(tmp_path, monkeypatch, *, thread_id: str, db_name: str = "stage_cp.sqlite3"):
    original_budget = runtime_module.TurnBudget

    def limited_budget(provider, reliability, **kwargs):
        stage_limits = {**(kwargs.pop("stage_limits", None) or {}), "solution_architect": {
            "model_calls": 1, "tool_calls": 4, "wall_seconds": 60.0,
        }}
        return original_budget(provider, reliability, stage_limits=stage_limits, **kwargs)

    monkeypatch.setattr(runtime_module, "TurnBudget", limited_budget)
    db_path = tmp_path / db_name
    cp = SqliteCheckpointSaver(db_path)
    runtime = MercurivOpsAgentRuntime(checkpointer=cp)
    ctx = _make_context()
    model = _ScriptedChatModel(responses=_turn1_responses())
    result = runtime.run_turn(
        question="Inspect the repository and prepare a deployment plan",
        thread_id=thread_id,
        ctx=ctx,
        chat_model=model,
        provider="local",
    )
    monkeypatch.setattr(runtime_module, "TurnBudget", original_budget)
    return result, db_path, ctx, model


# ---------------------------------------------------------------------------
# 1. Model-call budget exhaustion
# ---------------------------------------------------------------------------

def test_model_call_budget_exhaustion_global_stage_and_reserve():
    clock = [0.0]
    reliability = ProviderReliabilityController()

    # Global exhaustion with no active stage.
    global_budget = TurnBudget(
        "local", reliability, duration=100, model_calls=1, clock=lambda: clock[0],
    )
    assert global_budget.wrap_model_call(_model_request(), _receive) == "ok"
    with pytest.raises(TurnBudgetExceeded, match="model-call"):
        global_budget.wrap_model_call(_model_request(), _receive)

    # Stage slice exhaustion leaves the global counters available for later work.
    budget = TurnBudget(
        "local", reliability, duration=100, model_calls=10, reserved_model_calls=2,
        clock=lambda: clock[0],
        stage_limits={"repository_intelligence": {"model_calls": 2, "tool_calls": 5, "wall_seconds": 60.0}},
    )
    stage = budget.begin_stage("repository_intelligence")
    assert stage.model_calls_limit == 2
    assert budget.wrap_model_call(_model_request(), _receive) == "ok"
    assert budget.wrap_model_call(_model_request(), _receive) == "ok"
    with pytest.raises(StageBudgetExceeded, match="model-call"):
        budget.wrap_model_call(_model_request(), _receive)
    assert stage.status == "failed"
    assert stage.model_calls_used == 2
    assert budget.interrupted_stage_name == "repository_intelligence"
    assert budget.model_calls == 8
    assert budget.remaining_summary()["reserved_model_calls"] == 2

    # Stage allocation is clamped so the reserved synthesis/verification headroom is never consumed.
    reserved = TurnBudget(
        "local", reliability, duration=100, model_calls=4, reserved_model_calls=2,
        clock=lambda: clock[0],
        stage_limits={"solution_architect": {"model_calls": 5, "tool_calls": 5, "wall_seconds": 60.0}},
    )
    reserved_stage = reserved.begin_stage("solution_architect")
    assert reserved_stage.model_calls_limit == 2
    assert reserved.wrap_model_call(_model_request(), _receive) == "ok"
    assert reserved.wrap_model_call(_model_request(), _receive) == "ok"
    with pytest.raises(StageBudgetExceeded, match="model-call"):
        reserved.wrap_model_call(_model_request(), _receive)
    assert reserved.model_calls == 2


# ---------------------------------------------------------------------------
# 2. Deadline exhaustion
# ---------------------------------------------------------------------------

def test_deadline_exhaustion_global_and_stage():
    clock = [0.0]
    reliability = ProviderReliabilityController()

    budget = TurnBudget(
        "local", reliability, duration=100, clock=lambda: clock[0],
        stage_limits={"solution_architect": {"model_calls": 5, "tool_calls": 5, "wall_seconds": 10.0}},
    )
    stage = budget.begin_stage("solution_architect")
    clock[0] = 10.5
    with pytest.raises(StageBudgetExceeded, match="deadline"):
        budget.wrap_model_call(_model_request(), _receive)
    assert stage.status == "failed"
    assert stage.failure_reason and "deadline" in stage.failure_reason
    assert budget.interrupted_stage_name == "solution_architect"
    with pytest.raises(StageBudgetExceeded, match="deadline"):
        budget.wrap_tool_call(SimpleNamespace(tool_call={"name": "read"}), lambda request: "ok")

    # Global deadline with no active stage.
    clock2 = [0.0]
    global_budget = TurnBudget("local", reliability, duration=5, clock=lambda: clock2[0])
    clock2[0] = 5.0
    with pytest.raises(TurnBudgetExceeded, match="deadline"):
        global_budget.wrap_tool_call(SimpleNamespace(tool_call={"name": "read"}), lambda request: None)


# ---------------------------------------------------------------------------
# 3 & 5. Specialist failure after another completes + checkpoint persistence
# ---------------------------------------------------------------------------

def test_specialist_failure_preserves_completed_handoff_and_failed_stage(tmp_path, monkeypatch):
    result, db_path, _ctx, _model = _run_interrupted_turn(
        tmp_path, monkeypatch, thread_id="thread-stage-1",
    )
    assert result.interrupted is True
    assert result.verification_status == "PARTIAL_COMPLETION"
    payload = result.interrupt_payload
    assert isinstance(payload, dict)
    assert payload["kind"] == "budget_exhausted"
    assert payload["reason"] == "turn_budget_exhausted"
    assert payload["resumable"] is True
    assert payload["completed_stages"] == ["repository_intelligence"]
    assert payload["incomplete_stages"] == ["solution_architect"]
    assert payload["resume_from"] == "solution_architect"
    assert "repository_intelligence" in result.usage_summary["completed_stages"]

    # Persisted stage state survives a fresh SQLite saver instance (process restart).
    reloaded = SqliteCheckpointSaver(db_path)
    saved = reloaded.load_stage_state("thread-stage-1", WORKSPACE)
    assert saved is not None
    assert "repository_intelligence" in saved["completed_handoffs"]
    assert "REPOSITORY HANDOFF" in saved["completed_handoffs"]["repository_intelligence"]["handoff"]
    assert saved["interrupted_stage"] == "solution_architect"
    assert saved["incomplete_stages"] == ["solution_architect"]
    failed = [stage for stage in saved["stages"] if stage["name"] == "solution_architect"]
    assert failed and failed[0]["status"] == "failed"
    assert failed[0]["failure_reason"] and "model-call" in failed[0]["failure_reason"]
    completed = [stage for stage in saved["stages"] if stage["name"] == "repository_intelligence"]
    assert completed and completed[0]["status"] == "completed"
    assert completed[0]["has_handoff"] is True
    assert saved["evidence_receipts"], "evidence receipts must be persisted with stage state"


def test_checkpoint_stage_state_round_trip_and_tenant_isolation(tmp_path):
    db_path = tmp_path / "checkpoint_persist.sqlite3"
    cp = SqliteCheckpointSaver(db_path)
    cp.bind_thread_owner("thread-ckpt", "ws-a")
    state = {
        "version": 1,
        "repository": REPO_NAME,
        "commit_sha": COMMIT_SHA,
        "interrupted": True,
        "interrupted_stage": "solution_architect",
        "interrupted_reason": "Agent turn deadline reached.",
        "verification_status": "PARTIAL_COMPLETION",
        "completed_stages": ["repository_intelligence"],
        "incomplete_stages": ["solution_architect"],
        "completed_handoffs": {
            "repository_intelligence": {"handoff": "saved findings", "evidence_refs": [{"type": "repository_inventory"}]},
        },
        "stages": [{"name": "solution_architect", "status": "failed"}],
        "repository_inventory": {"indexed_files": 4, "coverage_status": "complete"},
        "repository_stack": {"languages": ["Python"]},
        "query_cache": {"streamlit": {"repository": REPO_NAME, "commit_sha": COMMIT_SHA, "matches": []}},
        "evidence_receipts": [{"type": "repository_inventory", "paths": ["README.md", "app.py"]}],
        "delegation_records": [],
    }
    cp.save_stage_state("thread-ckpt", "ws-a", state)

    restarted = SqliteCheckpointSaver(db_path)
    loaded = restarted.load_stage_state("thread-ckpt", "ws-a")
    assert loaded == state
    with pytest.raises(TenantCheckpointError):
        restarted.load_stage_state("thread-ckpt", "ws-b")
    with pytest.raises(TenantCheckpointError):
        restarted.save_stage_state("thread-ckpt", "ws-b", state)


# ---------------------------------------------------------------------------
# 4. Evidence reuse without repeating completed discovery
# ---------------------------------------------------------------------------

def test_evidence_reuse_skips_completed_delegation_inventory_and_query():
    documents = _repo_docs()
    ctx = _make_context(documents=documents)

    # 1) Completed specialist delegation is served from checkpointed handoff, never re-run.
    budget = TurnBudget(
        "local", None, duration=100,
        completed_stage_handoffs={
            "repository_intelligence": {"handoff": "saved repo handoff", "evidence_refs": [{"type": "repository_inventory"}]},
        },
    )
    handler_called = []
    cached = budget.wrap_tool_call(
        SimpleNamespace(tool_call={"id": "t-reuse", "name": "task", "args": {"subagent_type": "repository_intelligence"}}),
        lambda request: handler_called.append(request),
    )
    assert isinstance(cached, ToolMessage)
    assert handler_called == []
    body = json.loads(cached.content)
    assert body["status"] == "reused_prior_evidence"
    assert body["outcome"] == "reused_completed_stage"
    assert body["handoff"] == "saved repo handoff"
    assert budget.reported_usage["reused_delegations"] == 1
    assert budget.delegations == 4

    # 2) Repository inventory is reused from prior stage state.
    prior_inventory = repository_inventory(documents)
    prior_stack = {"indexed_files": 4, "languages": ["Python"], "frameworks": [], "tooling": ["Docker"], "manifests": ["Dockerfile", "requirements.txt"], "workflows": []}
    ctx.prior_stage_state = {
        "repository": REPO_NAME,
        "commit_sha": COMMIT_SHA,
        "repository_inventory": prior_inventory,
        "repository_stack": prior_stack,
        "query_cache": {
            "streamlit": {
                "repository": REPO_NAME,
                "commit_sha": COMMIT_SHA,
                "matches": [{"path": "app.py", "score": 9.0, "excerpt": "import streamlit as st"}],
            },
        },
    }
    ctx.evidence_query_cache.update(ctx.prior_stage_state["query_cache"])
    governed = build_governed_tools(ctx)

    stack_payload = json.loads(governed["inspect_repository_stack"].invoke({}))
    assert stack_payload["status"] == "ok"
    assert stack_payload["from_cache"] is True
    assert stack_payload["stack"] == prior_stack
    assert stack_payload["inventory"]["coverage_status"] == "complete"

    original_retrieve = tool_adapter.models.retrieve
    tool_adapter.models.retrieve = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live retrieval must not run on cache hit"))
    try:
        query_payload = json.loads(governed["retrieve_repository_evidence"].invoke({
            "query": "streamlit", "stage": "investigation",
        }))
    finally:
        tool_adapter.models.retrieve = original_retrieve
    assert query_payload["from_cache"] is True
    assert query_payload["retrieval_source"] == "checkpointed_evidence_cache"
    assert query_payload["matches"][0]["path"] == "app.py"


# ---------------------------------------------------------------------------
# 6. Resume from the failed stage
# ---------------------------------------------------------------------------

def test_resume_from_failed_stage_continues_without_rerunning_completed_specialist(tmp_path):
    db_path = tmp_path / "resume_failed_stage.sqlite3"
    thread_id = "thread-resume-stage"
    cp = SqliteCheckpointSaver(db_path)
    cp.bind_thread_owner(thread_id, WORKSPACE)
    cp.save_stage_state(thread_id, WORKSPACE, {
        "version": 1,
        "repository": REPO_NAME,
        "commit_sha": COMMIT_SHA,
        "interrupted": True,
        "interrupted_stage": "solution_architect",
        "interrupted_reason": "Stage 'solution_architect' model-call limit reached.",
        "verification_status": "PARTIAL_COMPLETION",
        "completed_stages": ["repository_intelligence"],
        "incomplete_stages": ["solution_architect"],
        "completed_handoffs": {
            "repository_intelligence": {
                "handoff": "PERSISTED REPOSITORY HANDOFF: streamlit + Dockerfile",
                "evidence_refs": [{"type": "repository_inventory", "paths": ["README.md", "app.py"]}],
            },
        },
        "stages": [{"name": "solution_architect", "status": "failed", "failure_reason": "Stage 'solution_architect' model-call limit reached."}],
        "repository_inventory": repository_inventory(_repo_docs()),
        "repository_stack": None,
        "query_cache": {},
        "evidence_receipts": [{"type": "repository_inventory", "paths": ["README.md", "app.py"]}],
        "delegation_records": [],
    })

    runtime = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(db_path))
    ctx = _make_context()
    model = _ScriptedChatModel(responses=_turn2_responses())
    result = runtime.run_turn(
        question="Resume from the interrupted architecture stage using saved evidence.",
        thread_id=thread_id,
        ctx=ctx,
        chat_model=model,
        provider="local",
    )

    assert result.interrupted is False
    assert result.verification_status == "VERIFIED_SUCCESS"
    # Supervisor (3 calls) + solution_architect (2 calls). repository_intelligence was NOT re-run.
    assert model.calls == 5
    assert result.usage_summary["reused_delegations"] == 1
    assert [stage["name"] for stage in result.usage_summary["stages"]] == ["solution_architect"]
    assert "repository_intelligence" in result.usage_summary["completed_stages"]
    assert "solution_architect" in result.usage_summary["completed_stages"]
    assert result.usage_summary["incomplete_stages"] == []
    assert result.drafted_plans and result.drafted_plans[0]["digest"]
    assert "Deployment plan drafted for human approval" in result.answer

    # After a fully completed turn, stale stage handoffs are cleared for future turns.
    saved = SqliteCheckpointSaver(db_path).load_stage_state(thread_id, WORKSPACE)
    assert saved is not None
    assert saved["completed_handoffs"] == {}
    assert saved["completed_stages"] == []


# ---------------------------------------------------------------------------
# 7. Retry deduplication
# ---------------------------------------------------------------------------

def test_retry_deduplication_skips_duplicate_query_and_reuses_cross_turn_cache():
    ctx = _make_context()
    governed = build_governed_tools(ctx)
    first = json.loads(governed["retrieve_repository_evidence"].invoke({
        "query": "streamlit", "stage": "investigation",
    }))
    assert first["outcome"] == "ok"
    assert first["from_cache"] is not True
    recorded_calls = len(ctx.tool_log)

    duplicate = json.loads(governed["retrieve_repository_evidence"].invoke({
        "query": "  Streamlit  ", "stage": "investigation",
    }))
    assert duplicate["status"] == "duplicate_query_skipped"
    assert duplicate["outcome"] == "duplicate_query"
    assert duplicate["matches"] == []
    assert len(ctx.tool_log) == recorded_calls, "duplicate query must not reach policy/retrieval again"

    # Cross-turn evidence cache (hydrated from checkpoint) avoids repeat retrieval.
    resumed_ctx = _make_context()
    resumed_ctx.evidence_query_cache["streamlit"] = {
        "repository": REPO_NAME,
        "commit_sha": COMMIT_SHA,
        "matches": first["matches"][:2],
    }
    resumed_tools = build_governed_tools(resumed_ctx)
    cached = json.loads(resumed_tools["retrieve_repository_evidence"].invoke({
        "query": "Streamlit", "stage": "architecture",
    }))
    assert cached["from_cache"] is True
    assert cached["retrieval_source"] == "checkpointed_evidence_cache"
    assert cached["matches"] == first["matches"][:2]


# ---------------------------------------------------------------------------
# 8. Independent verification with insufficient remaining budget
# ---------------------------------------------------------------------------

def test_independent_verification_skips_when_budget_insufficient():
    exhausted_ctx = _make_context()
    exhausted_ctx.turn_budget = TurnBudget("local", None, model_calls=0, tool_calls=0)
    tools = build_governed_tools(exhausted_ctx)
    skipped = json.loads(tools["verify_task_evidence"].invoke({"claimed_summary": "Deployment plan is complete and deployed."}))
    assert skipped["status"] == "verification_skipped_insufficient_budget"
    assert skipped["legacy_status"] == "PARTIAL_COMPLETION"
    assert skipped["verified"] is False
    checks = {check["name"]: check for check in skipped["checks"]}
    assert checks["verification_budget"]["status"] == "gap"
    assert checks["independent_verification"]["status"] == "gap"
    assert skipped["unverified_claims"]
    assert any(receipt.get("type") == "verification" and receipt.get("status") == "skipped_insufficient_budget"
               for receipt in exhausted_ctx.evidence_receipts)

    clock = [0.0]
    expired_ctx = _make_context()
    expired_ctx.turn_budget = TurnBudget(
        "local", ProviderReliabilityController(), duration=5, clock=lambda: clock[0],
    )
    clock[0] = 6.0
    expired_tools = build_governed_tools(expired_ctx)
    expired = json.loads(expired_tools["verify_task_evidence"].invoke({"claimed_summary": "Everything verified."}))
    assert expired["status"] == "verification_skipped_insufficient_budget"
    assert any("deadline" in reason.lower() for reason in expired["reasons"])


# ---------------------------------------------------------------------------
# 9. Partial-completion reporting
# ---------------------------------------------------------------------------

def test_partial_completion_payload_and_human_summary():
    budget = TurnBudget(
        "local", ProviderReliabilityController(), duration=100, model_calls=10,
        stage_limits={"solution_architect": {"model_calls": 1, "tool_calls": 2, "wall_seconds": 60.0}},
    )
    budget.begin_stage("repository_intelligence")
    budget.complete_stage(
        handoff="Repository handoff text",
        evidence_refs=[{"type": "repository_inventory", "paths": ["README.md", "app.py"]}],
    )
    budget.begin_stage("solution_architect")
    budget.fail_stage("Stage 'solution_architect' model-call limit reached.")

    ctx = _make_context()
    ctx.add_receipt({"type": "repository_inventory", "paths": ["README.md", "app.py", "Dockerfile"]})
    ctx.add_delegation_record({"specialist": "repository_intelligence", "status": "completed"})

    state = _build_stage_state(
        ctx, budget, interrupted=True,
        reason="Stage 'solution_architect' model-call limit reached.",
        verification_status="PARTIAL_COMPLETION",
    )
    payload, summary = _budget_interrupt_payload(
        ctx, budget, stage_state=state, reason_key="turn_budget_exhausted",
        reason_detail="Stage 'solution_architect' model-call limit reached.",
    )

    assert payload["reason"] == "turn_budget_exhausted"
    assert payload["kind"] == "budget_exhausted"
    assert payload["resumable"] is True
    assert payload["resume_from"] == "solution_architect"
    assert payload["verification_status"] == "PARTIAL_COMPLETION"
    assert payload["completed_stages"] == ["repository_intelligence"]
    assert payload["incomplete_stages"] == ["solution_architect"]
    assert payload["evidence_available"]["receipt_count"] == 1
    assert "README.md" in payload["evidence_available"]["paths"]
    assert payload["remaining"]["model_calls"] >= 0

    assert "Completed stages: repository_intelligence" in summary
    assert "Incomplete stages: solution_architect" in summary
    assert "Interrupted stage: solution_architect" in summary
    assert "Resume is safe" in summary
    assert "No deployment, write, branch, commit, or pull request was executed." in summary
    assert "Traceback" not in summary
    assert payload["message"] == summary

    checks = {check["name"]: check for check in _stage_verification_checks(state, payload["detail"])}
    assert checks["stage:repository_intelligence"]["status"] == "pass"
    assert checks["stage:solution_architect"]["status"] == "gap"
    assert checks["execution_state"]["status"] == "gap"
    assert checks["independent_verification"]["status"] == "gap"


# ---------------------------------------------------------------------------
# 10. Repository inventory truncation
# ---------------------------------------------------------------------------

def test_repository_inventory_reports_truncation_explicitly():
    docs = [
        SimpleNamespace(path=f"src/module_{index}.py", text="print('x')\n", language="python")
        for index in range(5)
    ]
    inventory = repository_inventory(docs, max_files=3)
    assert inventory["indexed_files"] == 5
    assert inventory["truncated"] is True
    assert len(inventory["files"]) == 3
    assert inventory["coverage_status"] == "complete"
    assert inventory["coverage_warning"] and "truncated" in inventory["coverage_warning"].lower()
    assert "5" in inventory["coverage_warning"]

    # The governed stack tool uses the default 200-file inventory cap; exceed it to exercise truncation.
    many_docs = [
        SimpleNamespace(path=f"src/module_{index}.py", text="print('x')\n", language="python")
        for index in range(205)
    ]
    ctx = _make_context(documents=many_docs)
    payload = json.loads(build_governed_tools(ctx)["inspect_repository_stack"].invoke({}))
    assert payload["truncated"] is True
    assert payload["inventory"]["truncated"] is True
    assert payload["inventory"]["indexed_files"] == 205
    assert len(payload["inventory"]["files"]) == 200
    assert payload["coverage_warning"] and "truncated" in payload["coverage_warning"].lower()

    retrieval = json.loads(build_governed_tools(ctx)["retrieve_repository_evidence"].invoke({
        "query": "module", "stage": "investigation",
    }))
    assert retrieval["coverage"]["truncated"] is True


# ---------------------------------------------------------------------------
# 11. Incomplete repository evidence prevents false completeness claims
# ---------------------------------------------------------------------------

def test_incomplete_repository_evidence_marks_partial_or_empty_coverage():
    sparse_docs = [
        SimpleNamespace(path="README.md", text="# Brain Tumor Detection\n", language="markdown"),
        SimpleNamespace(path="LICENSE", text="MIT License\n", language="text"),
    ]
    inventory = repository_inventory(sparse_docs)
    assert inventory["indexed_files"] == 2
    assert inventory["coverage_status"] == "partial"
    assert inventory["manifests"] == []
    assert inventory["has_dependency_manifests"] is False
    assert inventory["coverage_warning"]
    assert "do not claim a complete repository analysis" in inventory["coverage_warning"].lower()

    ctx = _make_context(documents=sparse_docs)
    tools = build_governed_tools(ctx)
    stack_payload = json.loads(tools["inspect_repository_stack"].invoke({}))
    assert stack_payload["coverage_status"] == "partial"
    assert stack_payload["stack"]["indexed_files"] == 2
    assert stack_payload["stack"]["languages"] == []
    assert stack_payload["stack"]["frameworks"] == []
    assert stack_payload["stack"]["manifests"] == []
    assert stack_payload["coverage_warning"]
    assert "do not claim a complete repository analysis" in stack_payload["coverage_warning"].lower()

    retrieval = json.loads(tools["retrieve_repository_evidence"].invoke({
        "query": "brain tumor", "stage": "investigation",
    }))
    assert retrieval["coverage"]["coverage_status"] == "partial"

    empty_ctx = _make_context(documents=[])
    empty_payload = json.loads(build_governed_tools(empty_ctx)["inspect_repository_stack"].invoke({}))
    assert empty_payload["coverage_status"] == "empty"
    assert empty_payload["inventory"]["indexed_files"] == 0


# ---------------------------------------------------------------------------
# 12. Deployment planning without executing deployment
# ---------------------------------------------------------------------------

def test_deployment_planning_does_not_execute_deployment(tmp_path):
    db_path = tmp_path / "plan_only.sqlite3"
    runtime = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(db_path))
    ctx = _make_context()
    model = _ScriptedChatModel(responses=[
        AIMessage(
            content="",
            tool_calls=[{
                "id": "call-plan",
                "name": "draft_governed_plan",
                "args": {
                    "objective": "Deploy Brain Tumor Detection app with Docker Compose",
                    "steps_summary": (
                        "1. Build container image\n"
                        "2. Configure secrets and model storage\n"
                        "3. Deploy Docker Compose service\n"
                        "4. Verify health endpoint and add rollback"
                    ),
                    "risk_level": "R1",
                },
            }],
        ),
        AIMessage(content="Deployment plan drafted and awaiting approval. No deployment was executed."),
    ])
    result = runtime.run_turn(
        question="Create a deployment plan and execution plan with cost estimates.",
        thread_id="thread-plan-only",
        ctx=ctx,
        chat_model=model,
        provider="local",
    )
    assert result.drafted_plans, "a governed plan must be drafted for approval"
    plan = result.drafted_plans[0]
    assert plan["digest"]
    assert plan["plan_type"] == "gitops_deploy"
    assert plan["requested_risk_level"] == "R2"
    tool_names = [entry["tool_name"] for entry in result.tool_calls]
    assert "mercurivops.gitops.plan" in tool_names
    assert "mercurivops.github.branch_pr" not in tool_names
    assert "execute_governed_plan_step" not in tool_names
    assert ctx.workflow_results == []
    assert "No deployment was executed" in result.answer

    # Even a direct execution attempt without approval/mutation authority is blocked and performs nothing.
    tools = build_governed_tools(ctx)
    blocked = json.loads(tools["execute_governed_plan_step"].invoke({
        "plan_digest": plan["digest"], "step_summary": "Deploy the service", "dry_run": False,
    }))
    assert blocked["status"] == "blocked"
    assert blocked["execution_performed"] is False
    assert blocked["provider_execution_completed"] is False
    assert blocked["execution_not_performed"] is True
    assert ctx.workflow_results == []


# ---------------------------------------------------------------------------
# Simulated repository-analysis journey: discover -> interrupt -> resume -> plan
# ---------------------------------------------------------------------------

def test_simulated_repository_analysis_journey_interrupts_and_resumes_to_verified_plan(tmp_path, monkeypatch):
    thread_id = "thread-journey-1"
    # Stage 1: repository discovery completes; architecture assessment is interrupted by its stage budget.
    first, db_path, _ctx, _model = _run_interrupted_turn(
        tmp_path, monkeypatch, thread_id=thread_id, db_name="journey.sqlite3",
    )
    assert first.interrupted is True
    assert first.verification_status == "PARTIAL_COMPLETION"
    assert first.interrupt_payload["completed_stages"] == ["repository_intelligence"]
    assert first.interrupt_payload["incomplete_stages"] == ["solution_architect"]
    assert first.interrupt_payload["resumable"] is True

    persisted = SqliteCheckpointSaver(db_path).load_stage_state(thread_id, WORKSPACE)
    assert persisted is not None
    assert "repository_intelligence" in persisted["completed_handoffs"]
    assert persisted["repository_inventory"]["coverage_status"] == "complete"
    assert persisted["query_cache"]

    # Stage 2: resume on the same thread from persisted state; completed discovery is reused.
    resumed_runtime = MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(db_path))
    resumed_ctx = _make_context()
    resumed_model = _ScriptedChatModel(responses=_turn2_responses())
    resumed = resumed_runtime.run_turn(
        question="Resume the deployment plan from saved progress without repeating completed discovery.",
        thread_id=thread_id,
        ctx=resumed_ctx,
        chat_model=resumed_model,
        provider="local",
    )
    assert resumed.interrupted is False
    assert resumed.verification_status == "VERIFIED_SUCCESS"
    assert resumed_model.calls == 5
    assert resumed.usage_summary["reused_delegations"] == 1
    assert resumed.usage_summary["incomplete_stages"] == []
    assert {"repository_intelligence", "solution_architect"}.issubset(set(resumed.usage_summary["completed_stages"]))
    assert resumed.drafted_plans and resumed.drafted_plans[0]["digest"]
    assert "No deployment, branch, commit, or pull request was executed" in resumed.answer
    attempted = [entry["tool_name"] for entry in resumed.tool_calls]
    assert "mercurivops.github.branch_pr" not in attempted
    assert resumed.workflow_results == []

    # Completed journey clears stale stage state so future turns do not reuse old handoffs blindly.
    final_state = SqliteCheckpointSaver(db_path).load_stage_state(thread_id, WORKSPACE)
    assert final_state is not None
    assert final_state["completed_handoffs"] == {}
    assert final_state["stages"] == []


# ---------------------------------------------------------------------------
# Stage A-E prompt separation and planning-only boundary
# ---------------------------------------------------------------------------

def test_deployment_planning_prompts_separate_stages_and_forbid_execution():
    from foundation.agent_runtime.adaptive_harness import build_system_prompt_for_profile
    from foundation.agent_runtime.runtime import SUPERVISOR_CORE_RULES
    from foundation.agent_runtime.specialists import build_specialist_subagents

    supervisor_prompt = build_system_prompt_for_profile("STRUCTURED", extra_context=SUPERVISOR_CORE_RULES)
    ctx = _make_context()
    specs = build_specialist_subagents(build_governed_tools(ctx), ctx=ctx)
    architect = next(spec for spec in specs if spec["name"] == "solution_architect")
    architect_prompt = architect["system_prompt"]

    for prompt in (supervisor_prompt, architect_prompt):
        for marker in ("Stage A", "Stage B", "Stage C", "Stage D", "Stage E"):
            assert marker in prompt, f"missing {marker} in deployment planning prompt"
        lowered = prompt.lower()
        assert "never execute deployment" in lowered
        assert "live quotes" in lowered
        assert "rollback" in lowered
        assert "approval" in lowered
