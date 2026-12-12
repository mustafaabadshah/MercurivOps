# Data and memory

The ledger enumerates actual ORM tables, declared foreign keys and source ranges. The diagram uses physical table names. Dashed relations describe application-level association and may lack FK enforcement.

```mermaid
erDiagram
 users ||--o{ sessions : authenticates
 users ||--o{ organization_members : joins
 organizations ||--o{ organization_members : includes
 organizations ||--o{ workspaces : owns
 workspaces ||--o{ members : grants
 workspaces ||--o{ projects : scopes
 projects ||--o{ project_sources : includes
 workspaces ||--o{ conversations : scopes
 conversations ||..o{ chat_messages : groups
 workspaces ||--o{ agent_runs : records
 agent_runs ||..o{ agent_checkpoints : uses_thread
 workspaces ||--o{ self_service_connections : scopes
 self_service_connections ||--o{ resource_grants : permits
 mage_proposals ||..o{ mage_operations : approves_and_queues
 conversations ||--o{ audit_events : associates
 workspaces ||--o{ usage_events : meters
 workspaces ||--o{ artifact_bundles : owns
```

Mage approval is an envelope in the proposal, its job and receipt reside in the operation. Credential ciphertext lives behind a broker reference. Checkpoints are separate SQLite records. foundation/store.py:1114 onward selects SQLite by default and enables FK checks; it also contains incremental ALTER statements with dialect-specific branches. services/migrate_account_authorization.py defines revision 20261212_account_authorization_v1 with a transaction and PostgreSQL advisory lock. This is the identified code revision. The deployed DB revision was not queried. Fresh-schema success cannot establish upgrade safety for historical rows. Introduce a migration ledger for the entire schema and verify constraints, uniqueness, indexes, pools, transaction boundaries and upgrade from populated snapshots on PostgreSQL.

Separate chat transcript (customer record), graph checkpoint (resumable execution), bounded agent notes, repository documents indexed against commit, and generated artifact evidence. Preserve source revision and authorization on retrieval; invalidate or deny after grant removal. Treat retrieved text as untrusted, filter secrets, cite excerpts and evaluate stale or poisoned context. Begin with metadata and targeted file retrieval. Add embeddings only after representative relevance and cost tests show a measured deficit. Persistent user-wide preference memory and deletion guarantees are unqualified.

SqliteCheckpointSaver loads stored state into process memory (checkpointer.py:16–35). Sharing only the SQLAlchemy database leaves process-local ownership/cache and a separate recovery domain. Move run checkpoints into a tenant-scoped durable backend and exercise two replicas resuming one run. Private object storage is a candidate for larger artifacts with immutable hashes, tenant-scoped links and retention. Define tenant deletion across SQL, checkpoint, credentials, indexes, objects and backups, with an auditable receipt and restoration-time deletion replay.
