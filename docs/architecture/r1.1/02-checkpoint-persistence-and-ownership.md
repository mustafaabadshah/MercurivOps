# PostgreSQL checkpoints and ownership

Production uses langgraph-checkpoint-postgres 3.3.0 with installed LangGraph 1.2.25 and checkpoint 4.3.2. It retains the maintained storage/migration implementation. ScopedPostgresSaver adds authenticated thread checks, connection serialization and restricted lifecycle operations. JsonPlus serialization enables the maintained safe type allowlist and disables pickle fallback.

```mermaid
erDiagram
 organizations ||--o{ workspaces : owns
 users ||--o{ members : belongs
 workspaces ||--o{ members : authorizes
 members ||--o{ conversations : scopes
 conversations ||--o{ chat_messages : contains
 users ||--o{ agent_runs : owns_new_runs
 conversations ||--o{ agent_runs : associates
 agent_runs ||--o| graph_threads : latest_attempt
 users ||--o{ graph_threads : owns
 members ||--o{ graph_threads : permits
 graph_threads ||--o{ graph_plan_consumptions : consumes
 graph_threads ||--o| agent_stage_state : durable_stage_evidence
 graph_threads ||..o{ checkpoints : stable_thread_id
 agent_runs ||--o| chat_messages : unique_recovered_reply
```

Dashed checkpoint association crosses the maintained saver schema and application ownership authority. A checkpoint does not grant access. New thread ownership is immutable across workspace, principal, conversation, project and repository. API resume derives the stored resource context, validates membership/current source access, and rejects supplied substitutions. Direct agent calls may have no conversation but retain personal thread ownership.

Existing AgentRun holds each production attempt, including result needed to recover a lost reply. A new generation and active run identify the current attempt. Historical runs remain readable through existing reporting and do not become resumable by invented ownership. Plan consumption is durable and unique by workspace/digest.

Durable stage and evidence state is stored in tenant-owned `agent_stage_state` keyed by thread. `ScopedPostgresSaver.save_stage_state` and `load_stage_state` validate the bound thread owner inside an atomic transaction so completed specialist handoffs and evidence receipts survive process restarts and are reused instead of repeating completed stages. A fully verified completion clears stale handoffs and stage progress; the development SQLite checkpoint saver preserves the same semantics.

Production has no local checkpoint cache or fallback. Development SQLite retains the R0.1 owner checks. Legacy local serialized checkpoints remain in the original file. No automatic cross-version conversion occurs. Use a verified read-only copy and explicit controlled restart when portability or ownership cannot be established. Source cleanup is excluded from this phase.
