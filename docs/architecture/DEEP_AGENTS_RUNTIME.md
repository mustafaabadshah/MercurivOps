# MercurivOps Deep Agents Runtime Architecture

## Overview

MercurivOps integrates **LangChain Deep Agents** (`deepagents 0.7.44`, `create_deep_agent`) and **LangGraph** (`langgraph 1.2.25`, `langgraph-checkpoint 4.3.2`) as the cognitive orchestration layer above the deterministic policy, tool gateway, and GitOps/DevSecOps engine.

## Module Layout (`foundation/agent_runtime/`)

| Module | Responsibility |
| --- | --- |
| `runtime.py` | Compiles `create_deep_agent` with supervisor prompt, specialist subagents, `FilesystemPermission` denial of host read/write, `interrupt_on={"execute_governed_plan_step": True}`, and persistent checkpointing. |
| `specialists.py` | Defines 5 scoped `SubAgent` specialists (`repository_intelligence`, `solution_architect`, `cicd_engineer`, `github_ops`, `independent_verifier`) with untrusted-data prompt-injection rules. |
| `tool_adapter.py` | Wraps `foundation/tools.py` (`invoke_tool`), `models.retrieve`, `phase3_ops`, and `plans.draft` as typed `@tool` callables bound to `workspace_id`, `actor_role`, `kill_switch_state`, and `approved_plan_digests`. |
| `model_adapter.py` | Adapts `foundation/models.py` (`PROVIDERS`, BYOK keys, OmniRoute) to `ChatOpenAI` and provides `LocalEvidenceChatModel` for local-evidence fallback. |
| `checkpointer.py` | Implements `SqliteCheckpointSaver(InMemorySaver)` persisting LangGraph thread checkpoints to the local SQLite `agent_checkpoints` table across restarts. |

## Safety & Governance Invariants

1. **No Host Filesystem or Shell Built-ins**: `FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")` disables default filesystem access; `StateBackend` keeps shell `execute` disabled.
2. **Central Tool Gateway**: Every `@tool` calls `foundation.tools.invoke_tool` and `foundation.policy.evaluate` before execution.
3. **Human-in-the-Loop Approval Gate**: `interrupt_on={"execute_governed_plan_step": True}` pauses execution before any state-mutating step; resuming via `POST /workspaces/{workspace_id}/agent/resume` requires owner membership and a matching approved plan digest.
4. **Kill Switch Enforcement**: `emergency_halt` blocks both `run_turn`, `resume_turn`, and individual tool invocations.
