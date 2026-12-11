# GitHub Connector Architecture (M50)

## Reuse of Existing M40 Universal Connector Architecture
M50 extends `foundation/v3/github_connector.py` (`CONNECTOR_ID = "github"`, `VERSION = "1.0.0"`) and `foundation/github.py` rather than introducing a parallel connector or approval system:
- **Typed Operations (`foundation/v3/github_connector.py`)**: Registers 16 typed `OperationContract` operations via `built_in_connectors()` covering repository inspection, branch/file reads, pull requests, Actions workflows/runs/jobs/logs, isolated branch creation, approved multi-file commit creation, PR creation, and governed workflow dispatch/rerun/cancellation.
- **Governed Execution (`foundation/v3/github_engineering.py`)**: `GitHubExecutionEngine` enforces M40 `policy.evaluate`, repository grants, deterministic operation prerequisites, idempotency keys, independent effect verification, and ambiguous-effect reconciliation.
- **Persistence (`foundation/store.py`)**: `GitHubProposalRecord`, `GitHubOperationRecord`, and `GitHubWebhookEventRecord` persist proposals, approvals, operation receipts, and webhook deliveries.
- **Controlled vs Live Boundary**: Local verification uses `StatefulGitHubHarness` (`controlled_harness`). Live GitHub API calls remain gated on explicit repository authorization and credentials (`NOT RUN` in this local run).
