# Repository and product inventory

Snapshot on codex/product-recovery at adfd52d. Before R0 there were 23 modified tracked files and one untracked approval component. No staged changes, deletions or configured remote. The source ledger records the full commit, previous commits, paths and content hashes. Root AGENTS.md governs the checkout. apps/web/AGENTS.md applies to Next code. R0 adds documentation only. [Source ledger](source-evidence.md)

Next enters through apps/web/app, desktop through apps/desktop/src/main.tsx and Tauri, API through foundation/app.py, cloud workers through services/cloud_worker.py, device through services/local_agent/agent.py. server.py and web/app.js are separate prototype entry points. Python contracts are requirements-{agent,api,aws,phase1}.txt and pyproject.toml. Both clients have npm locks and the native host a Cargo lock. .env.example declares configuration names. compose.yaml, compose.phase1.yml, Dockerfile.api, lab and .github/workflows separate development and controlled CI. See [data](05-data-and-memory-architecture.md) for the migration revision.

| Capability and customer value | UI → authority and dependency | Evidence | Disposition and release dependency |
|---|---|---|---|
| Register, sign in, personal workspace | Login → auth, sessions, organizations and members | Controlled | REFACTOR identity recovery, federation and abuse limits |
| Teams and administration | Workspace controls → dual membership and owner checks | Source | RETAIN roles, verify invites, removal and admin audit across tenants |
| Projects and repository import | Projects → onboard-url, repositories and index, GitHub grant | Source / controlled workspace | RETAIN, qualify installation and stale-grant behavior live |
| Persistent conversations and streaming | Chat → chat_messages, conversations, SSE | Controlled | RETAIN, verify interrupted stream and multi-instance replay |
| Investigation, research, planning | Chat/Project → governed tools, safe_fetch, requirements and research engines | Source | CONSOLIDATE optional tools, qualify citations and retrieval relevance |
| Tool discovery and connected accounts | Connectors/Chat → account routes, connector registry, broker and grants | Controlled GitLab | RETAIN, qualify live GitHub/GitLab and sharing |
| Knowledge and memory | Knowledge/Chat → documents, graph checkpoints, project evidence | Source | REFACTOR expiry, access changes and deletion |
| Code and artifacts | Project artifacts/Chat → compiler, patch intent and scoped local worker | Controlled patch | RETAIN with immutable provenance and download authorization |
| Approvals, local and remote execution | Chat operation card → policy, operation record, device or provider worker | Controlled | RETAIN exact review, REFACTOR isolation, recovery and operator procedures |
| CI/CD, cloud, Kubernetes | Project tools → GitHub/Jenkins/GitLab/Azure, cloud governance and kube adapters | Source, selected controlled journeys | DEFER general provider writes until separately qualified |
| Operational visibility | Health and runtime status → API and audit rows | Source | REFACTOR service instrumentation. Customer Grafana is planned |
| DataOps and MLOps | Mage project proposals → broker, Mage worker and receipt | Controlled | RETAIN optional Mage (ADR-026), DEFER broad MLOps |
| Desktop | Native login and shared workspace → Tauri and bearer transport | Controlled packaged Windows | RETAIN, qualify signing and release lifecycle |
| Metering | UsageEvent, run budgets and project estimates | Source | REFACTOR durable per-tenant reservations, reconciliation and reporting |
| Onboarding | Register, Connectors, Projects → exact account callback and project binding | Partial | RETAIN, test an invited engineer unaided |
| Export, deletion, privacy | Artifact export route exists. Full identity/data erasure journey unidentified | Partial | INVESTIGATE deletion across DB, checkpoints, broker, logs and backups before beta |

“Controlled” denotes pre-R0 local evidence in report 12. “Source” denotes SOURCE_VERIFIED implementation only.
