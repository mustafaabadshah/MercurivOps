"""Regressions: parallel delegation isolation, task-scoped reuse and one limit source."""
from __future__ import annotations

import time

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from foundation.agent_runtime import runtime as runtime_module
from foundation.agent_runtime.allowance import DEFAULT_LIMITS
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.turn_budget import TurnBudget
from tests.test_agent_stage_budget_and_resumability import _make_context

# Module level because pydantic copies list fields when the model is constructed.
JOBS: list[str] = []


class _Model(BaseChatModel):
    """Supervisor follows ``script``; each specialist echoes the job it was given."""

    script: list = Field(default_factory=list)
    supervisor: bool = False

    @property
    def _llm_type(self):
        return "isolation"

    def bind_tools(self, tools, **kwargs):
        names = {getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None) for tool in tools}
        return self.model_copy(update={"supervisor": "task" in names})

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.supervisor:
            step = sum(isinstance(m, AIMessage) and str(m.id or "").startswith("step-") for m in messages)
            message = self.script[step] if step < len(self.script) else AIMessage(content="done")
        else:
            job = next(word for m in messages for word in str(m.content).split() if word.startswith("JOB-"))
            JOBS.append(job)
            time.sleep(0.05 if job.endswith("A") else 0.4)
            message = AIMessage(content=f"FINDINGS-{job}")
        return ChatResult(generations=[ChatGeneration(message=message)])


def _delegate(step, *pairs):
    return AIMessage(content="", id=f"step-{step}", tool_calls=[
        {"id": f"call-{step}-{index}", "name": "task", "args": {"subagent_type": who, "description": job}}
        for index, (who, job) in enumerate(pairs)
    ])


def _run(tmp_path, script, question="Inspect the repository", thread="t", **context):
    JOBS.clear()
    model = _Model(script=script)
    runtime = runtime_module.MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(tmp_path / "cp.sqlite3"))
    result = runtime.run_turn(question=question, thread_id=thread, ctx=_make_context(**context), chat_model=model)
    return result, list(JOBS)


def test_parallel_specialists_keep_their_own_handoffs_and_counts(tmp_path, monkeypatch):
    budgets = []
    original = runtime_module.TurnBudget

    def capture(*args, **kwargs):
        budgets.append(original(*args, **kwargs))
        return budgets[-1]

    monkeypatch.setattr(runtime_module, "TurnBudget", capture)
    _run(tmp_path, [_delegate(0, ("repository_intelligence", "JOB-A"), ("solution_architect", "JOB-B"))])
    saved = budgets[0].completed_stage_handoffs
    assert saved["repository_intelligence"]["handoff"] == "FINDINGS-JOB-A"
    assert saved["solution_architect"]["handoff"] == "FINDINGS-JOB-B"
    stages = {stage["name"]: stage for stage in budgets[0].snapshot_stages()}
    assert [stages[name]["model_calls_used"] for name in sorted(stages)] == [1, 1]


def test_a_different_task_runs_again_and_an_identical_one_is_reused(tmp_path):
    result, jobs = _run(tmp_path, [
        _delegate(0, ("cicd_engineer", "JOB-A")),
        _delegate(1, ("cicd_engineer", "JOB-B")),
        _delegate(2, ("cicd_engineer", "JOB-A")),
    ])
    assert jobs == ["JOB-A", "JOB-B"]
    assert result.usage_summary["reused_delegations"] == 1


def test_verifier_is_never_reused(tmp_path):
    _result, jobs = _run(tmp_path, [
        _delegate(0, ("independent_verifier", "JOB-A")),
        _delegate(1, ("independent_verifier", "JOB-A")),
    ])
    assert jobs == ["JOB-A", "JOB-A"]


def test_saved_handoffs_are_not_reused_for_a_new_question_or_commit(tmp_path):
    state = {
        "repository": "o/r", "commit_sha": "a" * 40, "interrupted": True, "objective": "Inspect the repository",
        "completed_handoffs": {"cicd_engineer": {"handoff": "OLD", "evidence_refs": []}},
    }
    saver = SqliteCheckpointSaver(tmp_path / "cp.sqlite3")
    cases = [
        ("other question", "What does the README say?", "a" * 40, ["JOB-A"]),
        ("other commit", "Resume the interrupted stage", "b" * 40, ["JOB-A"]),
        ("resume", "Resume the interrupted stage", "a" * 40, []),
    ]
    for index, (label, question, commit, expected) in enumerate(cases):
        thread = f"t{index}"
        saver.bind_thread_owner(thread, "ws-stage")
        saver.save_stage_state(thread, "ws-stage", state)
        _result, jobs = _run(tmp_path, [_delegate(0, ("cicd_engineer", "JOB-A"))], question=question,
                             thread=thread, repository_name="o/r", commit_sha=commit)
        assert jobs == expected, label


def test_turn_and_durable_limits_share_one_source():
    budget = TurnBudget("local", None)
    for name in ("model_calls", "tool_calls", "delegations"):
        assert getattr(budget, name) == DEFAULT_LIMITS[name]


class _ToolHungryModel(_Model):
    """A specialist that keeps calling tools for as long as any are offered."""

    has_tools: bool = False

    def bind_tools(self, tools, **kwargs):
        return super().bind_tools(tools, **kwargs).model_copy(update={"has_tools": bool(tools)})

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.supervisor:
            return super()._generate(messages, stop, run_manager, **kwargs)
        if self.has_tools:
            JOBS.append("tool")
            message = AIMessage(content="", tool_calls=[
                {"id": f"t{len(JOBS)}", "name": "inspect_repository_stack", "args": {}}])
        else:
            message = AIMessage(content="FINDINGS-FINAL")
        return ChatResult(generations=[ChatGeneration(message=message)])


def test_specialist_uses_its_last_call_to_report_instead_of_looping(tmp_path, monkeypatch):
    budgets = []
    original = runtime_module.TurnBudget

    def capture(*args, **kwargs):
        budgets.append(original(*args, **kwargs))
        return budgets[-1]

    monkeypatch.setattr(runtime_module, "TurnBudget", capture)
    JOBS.clear()
    runtime = runtime_module.MercurivOpsAgentRuntime(checkpointer=SqliteCheckpointSaver(tmp_path / "cp.sqlite3"))
    model = _ToolHungryModel(script=[_delegate(0, ("repository_intelligence", "JOB-A"))])
    runtime.run_turn(question="Inspect the repository", thread_id="t", ctx=_make_context(), chat_model=model)

    stage = budgets[0].snapshot_stages()[0]
    assert stage["status"] == "completed", stage
    assert budgets[0].completed_stage_handoffs["repository_intelligence"]["handoff"] == "FINDINGS-FINAL"
    assert stage["model_calls_used"] <= stage["model_calls_limit"]
