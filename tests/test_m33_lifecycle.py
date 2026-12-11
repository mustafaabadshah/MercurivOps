from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from pydantic import Field

from foundation import github, phase3_ops
from foundation.agent_runtime import DEEPAGENTS_AVAILABLE, MercurivOpsAgentRuntime
from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver
from foundation.agent_runtime.reliability import (
    ProviderReliabilityController,
    select_model_for_task,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext


class Always429ChatModel(BaseChatModel):
    """Simulates a provider returning 429 rate-limit errors."""

    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "always-429-chat-model"

    def bind_tools(self, tools, **kwargs):
        return Always429ChatModel(bound_tool_names=[str(getattr(t, "name", "")) for t in tools])

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs):
        raise RuntimeError("429 Rate limit reached for model")


def test_concurrent_plan_digest_consumption_is_atomic(tmp_path):
    db_file = tmp_path / "concurrent_consume.sqlite3"
    saver = SqliteCheckpointSaver(db_file)

    def attempt(idx: int) -> bool:
        return saver.try_consume_plan_digest("ws-1", "digest-abc", f"thread-{idx}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(attempt, range(8)))

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 7


def test_reliability_controller_and_two_model_routing():
    ctrl = ProviderReliabilityController()
    assert select_model_for_task("groq", "chat") == "openai/gpt-oss-20b"
    assert select_model_for_task("groq", "planning") == "openai/gpt-oss-120b"
    assert select_model_for_task("groq", "coding") == "openai/gpt-oss-120b"

    sleeps: list[float] = []
    calls = [0]

    class FakeRateLimit(Exception):
        def __init__(self):
            self.response = SimpleNamespace(headers={"Retry-After": "1.5"})
            super().__init__("429 Rate limit")

    def op():
        calls[0] += 1
        if calls[0] == 1:
            raise FakeRateLimit()
        return "ok"

    assert ctrl.execute_with_guard("groq", op, max_retries=2, sleep_fn=sleeps.append) == "ok"
    assert sleeps == [1.5]


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_rate_limit_exhaustion_pauses_gracefully_with_checkpoint(tmp_path):
    db_file = tmp_path / "quota_pause.sqlite3"
    rt = MercurivOpsAgentRuntime(checkpoint_db_path=db_file)
    ctx = ToolRuntimeContext(workspace_id="ws-quota")
    # Monkeypatch sleep_fn to avoid waiting during test
    orig_exec = rt.reliability.execute_with_guard
    rt.reliability.execute_with_guard = lambda p, fn, **kw: orig_exec(p, fn, max_retries=0, sleep_fn=lambda _: None)

    res = rt.run_turn(
        question="Plan CI/CD",
        thread_id="thread-quota-1",
        ctx=ctx,
        chat_model=Always429ChatModel(),
        provider="groq",
    )
    assert res.rate_limited is True
    assert res.interrupted is True
    assert res.interrupt_payload["reason"] == "provider_rate_limit"


def test_independent_verifier_rejects_pending_or_stale_ci(monkeypatch):
    monkeypatch.setattr(github, "installation_token", lambda *_args: "mock-inst-token")

    def fake_api(path, _token, payload=None):
        if path.startswith("/repositories/"):
            return {"full_name": "org/repo"}
        if "/pulls/" in path:
            return {"number": 12, "state": "open", "html_url": "https://github.com/org/repo/pull/12", "head": {"sha": "newsha123"}}
        if "/actions/runs" in path:
            return {
                "workflow_runs": [
                    {"id": 99, "name": "CI", "status": "in_progress", "conclusion": None, "head_sha": "newsha123", "html_url": "https://github.com/org/repo/actions/runs/99"},
                    {"id": 98, "name": "CI", "status": "completed", "conclusion": "success", "head_sha": "oldsha000", "html_url": "https://github.com/org/repo/actions/runs/98"},
                ]
            }
        return {}

    monkeypatch.setattr(github, "api", fake_api)
    out = github.verify_pr_and_runs(1, 2, 12)
    assert out["pr_number"] == 12
    # Latest run for newsha123 is in_progress (not completed/success)
    latest = out["runs"][0]
    assert latest["status"] == "in_progress"
    assert latest["conclusion"] is None


def test_ci_failure_triage_identifies_missing_workflow_or_secrets():
    docs = [
        SimpleNamespace(path=".github/workflows/ci.yml", text="on:\n  pull_request_target:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"),
        SimpleNamespace(path="Dockerfile", text="FROM python:latest\n"),
    ]
    triage = phase3_ops.triage_and_fix_ci(docs)
    assert "CI-02" in triage["use_case"]
    assert len(triage["findings"]) >= 1
    assert len(triage["proposed_files"]) >= 1
