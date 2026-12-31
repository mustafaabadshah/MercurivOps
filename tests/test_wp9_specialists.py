"""WP-9 regression tests: specialist continuity."""
from __future__ import annotations

import concurrent.futures
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from foundation.agent_runtime import DEEPAGENTS_AVAILABLE, MercurivOpsAgentRuntime
from foundation.agent_runtime.specialists import (
    _ACTIVE_DELEGATED_IDENTITY,
    active_task_identity_count,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext


class _SpecialistContinuityModel(BaseChatModel):
    observations: list[dict[str, Any]] = Field(default_factory=list)
    root_steps: list[int] = Field(default_factory=lambda: [0])
    specialist_steps: dict[str, int] = Field(default_factory=dict)
    fail_on_specialist: bool = Field(default=False)
    schemas: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "wp9-specialist-continuity"

    def bind_tools(self, tools, **kwargs):
        bound = type(self)(
            schemas=[convert_to_openai_tool(item) for item in tools],
            fail_on_specialist=self.fail_on_specialist,
        )
        bound.observations = self.observations
        bound.root_steps = self.root_steps
        bound.specialist_steps = self.specialist_steps
        return bound

    def _generate(self, messages, **kwargs):
        names = sorted(item["function"]["name"] for item in self.schemas)
        ident = _ACTIVE_DELEGATED_IDENTITY.get()
        is_root = "task" in names and ident is None
        self.observations.append(
            {
                "is_root": is_root,
                "names": names,
                "delegation_id": ident.delegation_id if ident is not None else None,
                "child_task_id": ident.child_task_id if ident is not None else None,
                "specialist_name": ident.specialist_name if ident is not None else None,
            }
        )
        if is_root:
            step = self.root_steps[0]
            self.root_steps[0] = step + 1
            if step == 0:
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "subagent_type": "solution_architect",
                                "description": "Paginate tools and draft plan.",
                            },
                            "id": "wp9-task-1",
                        }
                    ],
                )
            elif step == 1:
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "subagent_type": "repository_intelligence",
                                "description": "Second isolated specialist.",
                            },
                            "id": "wp9-task-2",
                        }
                    ],
                )
            else:
                msg = AIMessage(content="Root completed after two isolated specialists.")
            return ChatResult(generations=[ChatGeneration(message=msg)])

        assert ident is not None
        if self.fail_on_specialist:
            raise RuntimeError("simulated specialist failure")
        step = self.specialist_steps.get(ident.delegation_id, 0)
        self.specialist_steps[ident.delegation_id] = step + 1
        if ident.specialist_name == "solution_architect":
            if step == 0:
                # Page 1 discovery
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"offset": 0},
                            "id": f"disc-p1-{step}",
                        }
                    ],
                )
            elif step == 1:
                # Page 2 discovery in subsequent interaction of same child task
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"offset": 4},
                            "id": f"disc-p2-{step}",
                        }
                    ],
                )
            elif step == 2:
                # Also explicitly discover draft_governed_plan and verify previous tools stay available
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"names": ["draft_governed_plan"]},
                            "id": f"disc-plan-{step}",
                        }
                    ],
                )
            else:
                msg = AIMessage(content="Solution architect finished pagination.")
        else:
            msg = AIMessage(content="Repository intelligence finished isolated.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_actual_runtime_specialist_continuity_pagination_isolation_and_cleanup(tmp_path):
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "wp9_spec.sqlite3")
    ctx = ToolRuntimeContext(workspace_id="ws-wp9", actor_id="owner-1", actor_role="owner")
    model = _SpecialistContinuityModel()

    result = runtime.run_turn(
        question="Run two specialists and verify discovery continuity and isolation.",
        thread_id="thread-wp9-spec-1",
        ctx=ctx,
        chat_model=model,
    )
    assert "solution_architect" in result.delegations
    assert "repository_intelligence" in result.delegations
    assert active_task_identity_count() == 0
    assert _ACTIVE_DELEGATED_IDENTITY.get() is None

    arch_obs = [o for o in model.observations if o["specialist_name"] == "solution_architect"]
    repo_obs = [o for o in model.observations if o["specialist_name"] == "repository_intelligence"]
    root_obs = [o for o in model.observations if o["is_root"]]

    # 1. Single specialist retains the exact same delegation_id & child_task_id across 4 model calls.
    assert len(arch_obs) == 4
    arch_ids = {o["delegation_id"] for o in arch_obs}
    arch_child_ids = {o["child_task_id"] for o in arch_obs}
    assert len(arch_ids) == 1
    assert len(arch_child_ids) == 1

    # 2. draft_governed_plan is absent initially and becomes available after discovery,
    #    while earlier tools remain available across subsequent interactions.
    assert "draft_governed_plan" not in arch_obs[0]["names"]
    assert "draft_governed_plan" in arch_obs[3]["names"]
    assert "retrieve_repository_evidence" in arch_obs[3]["names"]

    # 3. Second specialist has a distinct delegation_id and does NOT see first specialist's disclosures.
    assert len(repo_obs) == 1
    assert repo_obs[0]["delegation_id"] != arch_obs[0]["delegation_id"]
    assert "draft_governed_plan" not in repo_obs[0]["names"]

    # 4. Root supervisor never inherits specialist disclosures.
    for r in root_obs:
        assert "draft_governed_plan" not in r["names"]

    # 5. Failure cleanup leaves no leaked child-task identities.
    failing_model = _SpecialistContinuityModel(fail_on_specialist=True)
    with pytest.raises(RuntimeError, match="simulated specialist failure"):
        runtime.run_turn(
            question="Trigger specialist failure.",
            thread_id="thread-wp9-spec-fail",
            ctx=ToolRuntimeContext(workspace_id="ws-wp9", actor_id="owner-1", actor_role="owner"),
            chat_model=failing_model,
        )
    assert active_task_identity_count() == 0
    assert _ACTIVE_DELEGATED_IDENTITY.get() is None


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_actual_runtime_concurrent_specialists_remain_isolated(tmp_path):
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "wp9_spec_conc.sqlite3")

    def _run(idx: int):
        ctx = ToolRuntimeContext(workspace_id=f"ws-conc-{idx}", actor_id="owner-1", actor_role="owner")
        model = _SpecialistContinuityModel()
        runtime.run_turn(
            question="Concurrent specialist run.",
            thread_id=f"thread-wp9-conc-{idx}",
            ctx=ctx,
            chat_model=model,
        )
        arch_obs = [o for o in model.observations if o["specialist_name"] == "solution_architect"]
        return {o["delegation_id"] for o in arch_obs}, [o for o in model.observations if o["is_root"]]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        (ids_1, roots_1), (ids_2, roots_2) = list(pool.map(_run, [1, 2]))

    assert len(ids_1) == 1 and len(ids_2) == 1
    assert ids_1.isdisjoint(ids_2)
    assert all("draft_governed_plan" not in r["names"] for r in roots_1 + roots_2)
    assert active_task_identity_count() == 0
