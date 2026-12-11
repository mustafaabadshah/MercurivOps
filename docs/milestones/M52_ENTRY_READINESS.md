# M52 Entry Readiness — GitLab CI/CD & Azure Pipelines (Architecture v3.1)

**Readiness Decision:** `M52_LOCAL_IMPLEMENTATION_READY_V3_1_EXTERNAL_GATES_OPEN`

## Reusable v3.1 Foundation for M52
M52 (GitLab CI/CD and Azure Pipelines) should reuse:
- `foundation/v3/connection_broker.py`: `SelfServiceConnectionView`, `ResourceGrantView`, `UniversalCredentialBroker`, `OAuthSetupTransaction`, `compute_effective_authority`, and `validate_private_route_request`.
- `foundation/v3/ci_provider.py`: `CIProviderConnection`, `CIExecutionProposal`, `CIQueueReceipt`, `CIBuildReference`, `CILogEvidence`, `CITestEvidence`, `CIExecutionVerification`.
- `foundation/agent_runtime/adaptive_harness.py` & `foundation/v3/capability_registry.py`: `ADAPTIVE` / `STRUCTURED` / `WORKFLOW` profiles, `AgentWorkingMemory`, and `discover_compact` / `inspect_schema`.
- External live gates (GitHub, Jenkins, hosted LLMs, OAuth, PostgreSQL) remain explicitly open (`NOT RUN`).
