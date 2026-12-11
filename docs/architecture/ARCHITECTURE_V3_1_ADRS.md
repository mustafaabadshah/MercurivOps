# Architecture v3.1 Approved Decisions (ADR-01 to ADR-13)

| ADR | Decision | M51.1 Implementation | Status |
| --- | --- | --- | --- |
| ADR-01 | Retain Deep Agents + LangGraph | `foundation/agent_runtime/runtime.py` | `PASS` |
| ADR-02 | Adaptive model-driven strategy | `HarnessProfile="ADAPTIVE"` | `PASS` |
| ADR-03 | Retain structured assistance | `STRUCTURED` default for unknown models | `PASS` |
| ADR-04 | Agent-managed working memory | `AgentWorkingMemory` + `WorkingMemoryRecord` | `PASS` |
| ADR-05 | Compact dynamic capability discovery | `discover_compact` & `inspect_schema` | `PASS` |
| ADR-06 | Optional specialist delegation | `enable_specialists=False` in `ADAPTIVE` | `PASS` |
| ADR-07 | Deterministic governance outside model | `foundation.policy.evaluate` + `compute_effective_authority` | `PASS` |
| ADR-08 | Self-service user connections | `SelfServiceConnectionRecord` + `/connections/v31` | `PASS` |
| ADR-09 | Universal credential broker | `UniversalCredentialBroker` + AAD metadata | `PASS` |
| ADR-10 | Personal, project & org scopes | `OwnershipScope` + `ResourceGrantRecord` | `PASS` |
| ADR-11 | Custom MCP onboarding & quarantine | `CustomMcpServerRecord` (`REVIEW_REQUIRED`) | `PASS` |
| ADR-12 | Optional external agent backends | `ExternalAgentBackendContract` | `PASS` (contract) |
| ADR-13 | Evidence-driven architectural adoption | `tests/test_m51_1_architecture_v31.py` | `PASS` (hosted LLMs `NOT RUN`) |
