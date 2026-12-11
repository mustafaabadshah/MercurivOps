# Provider architecture

Status: proposed M00 contract, pending review.

Each versioned adapter declares capability, typed arguments and results, required permissions, risk, eligibility, idempotency behavior, retry classes, and independent verification strategy. Core code uses tenant-scoped provider connection IDs and neutral resource identities. Keep original provider IDs and API versions in evidence. The registry denies unsupported and unauthorized operations before a credential is issued.

| Adapter | Identity | Initial coverage |
| --- | --- | --- |
| GitHub | Repository-scoped GitHub App installation token | Repository and Actions inspection, branch and PR creation, workflow validation and run verification |
| AWS | Short-lived federated role | ECS/Fargate with scoped deployment and health reads |
| Azure | Federated workload identity | Azure Container Apps with scoped revision and health operations |
| Google Cloud | Workload identity federation | Cloud Run with scoped service, revision and health operations |

Connect an installation to an authenticated tenant and materialize authorized repository grants. Recheck grants on installation changes and immediately before tool calls. Rotate credentials outside agent context. Match signed GitHub webhooks to installation and repository, verify the signature against the raw body, deduplicate by delivery ID and reconcile event state with provider reads when needed. Return structured unauthorized, unsupported, rate-limited, unavailable and ambiguous results.

Use provider fixtures for schema and failure-path contract tests, and dedicated authorized repositories or staging accounts for live tests. Validate permission requirements, subscription and feature eligibility, API versions, credential exchange, idempotency, revocation and rollback before claiming support. See the [feature matrix](../product/FEATURE_MATRIX.md) and [permissions](../security/PERMISSION_MATRIX.md).
