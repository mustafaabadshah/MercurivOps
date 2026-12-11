# Data architecture

Status: proposed M00 contract, pending review.

PostgreSQL owns organizations, memberships, workspace and repository grants, provider connections, conversations, plan revisions, approvals, workflow state, invocation records, evidence, audit events and event inbox/outbox. Each tenant-owned record carries tenant identity and references parents through tenant-qualified keys. Tenant identity comes from the authenticated session or validated service context. Apply tenant predicates and row-level policy to API and worker access. Repository-level grants also apply to retrieval and artifacts.

| Store | Contract |
| --- | --- |
| PostgreSQL | Transactional data, FTS, pgvector and code relationships. Uniqueness scopes ids and deduplication keys to the tenant |
| Redis | Expiring cache, rate-limit counters and ephemeral coordination. No authoritative approval or execution state |
| S3-compatible object storage | Tenant-scoped artifact keys and policy, checksum on write, short-lived read grants |
| Secret store / KMS | Model keys and provider credentials. Business rows carry references, ownership and rotation status |

Index repository content by tenant, repository, commit and parser version. Incrementally parse changed blobs and publish an index version only after its manifest is complete. Hybrid retrieval combines keyword, vector and relational symbol results under the same tenant/repository/commit constraints, returning provenance. Deleting access revokes retrieval and artifact delivery immediately even if background deletion is pending.

Encrypt transport, stores and backups. Restrict raw logs and redact secrets before persistence or export. Set retention by data class and customer policy, with auditable expiration and legal hold support. Restore database and object versions together and verify that plan digests, artifact checksums and tenant isolation survive restore. Retention durations and recovery objectives remain open validation items.
