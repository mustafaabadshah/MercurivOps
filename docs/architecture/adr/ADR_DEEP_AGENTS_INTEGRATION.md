# ADR: Deep Agents + LangGraph Cognitive Orchestration Integration

- **Status**: Accepted (M31)
- **Date**: 2026-12-04

## Context

Prior to M31, MercurivOps routed chat turns directly to `models.classify_intent` and `models.stream_model`, while `foundation/agents.py` and `foundation/tools.py` provided deterministic delegation contracts and policy evaluation without an active `create_deep_agent` cognitive runtime. Additionally, the host's global Python environment had `langchain 0.3.26` conflicting with `langchain-core 1.6.7`.

## Decision

1. Install `deepagents` (`0.7.44`) and LangChain 1.x / LangGraph (`1.2.25`) inside an isolated `.venv-agent` virtual environment (`requirements-agent.txt`) rather than mutating global packages.
2. Introduce `foundation/agent_runtime/` built on `deepagents.create_deep_agent` with 5 scoped `SubAgent` specialists, `SqliteCheckpointSaver`, `interrupt_on` human approval pauses, and policy-enforced `@tool` wrappers around `foundation.tools.invoke_tool`.
3. Keep `models.stream_model` intact for fast ask-mode streaming and backward compatibility while routing agentic requests (`use_agent_runtime=True` / `/agent/run` / `/agent/resume`) through `MercurivOpsAgentRuntime`.

## Consequences

- Multi-step investigation, specialist delegation, human approval pause/resume, and restart-safe thread persistence now execute through genuine Deep Agents + LangGraph graphs.
- External cluster/database labs (`PostgreSQL`, `kind`/`k3d`, `Argo CD`, `Prometheus`) remain scheduled for remote CI execution due to the `7.64 GB` (`~0.46 GB` free) local host RAM constraint.
