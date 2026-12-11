# External Agent Backend Contract (v3.1)

`ExternalAgentBackendContract` (`foundation/agent_runtime/adaptive_harness.py`):
- Provider-neutral interface for `deep_agents`, `freehand_isolated`, `codex`, `opencode`, and `openhands`.
- Enforces `credentials_exposed_to_backend = False`, `requires_external_verification = True`, explicit `allowed_capabilities`, `isolation_mode`, `max_tool_calls`, `deadline_seconds`, and canonical `contract_digest`.
- Deep Agents + LangGraph remains the authoritative runtime; external backends are optional isolated evaluators (`NOT RUN` externally in M51.1).
