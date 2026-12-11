# CI Provider Integration Contract (M51)

## Shared Contract (`foundation/v3/ci_provider.py`)
Defines provider-neutral CI data models (`CIProviderConnection`, `CIJobReference`, `CIExecutionProposal`, `CIQueueReceipt`, `CIBuildReference`, `CILogEvidence`, `CITestEvidence`, `CIArtifactEvidence`, `CIExecutionVerification`) shared across GitHub Actions (`github_actions`) and Jenkins (`jenkins`) while preserving provider-specific identities (`workflow_run` vs `controller/job#build_number` + `queue_id`).

Both providers reuse:
- `OperationContract` & `ConnectorRegistry` (`foundation/v3/connector_contract.py`)
- `foundation.policy.evaluate` & `workspace_control`
- `redact_ci_logs` (`foundation/v3/github_engineering.py`)
- `ProviderOperationState` & durable SQLite atomic claim/receipt tables.
