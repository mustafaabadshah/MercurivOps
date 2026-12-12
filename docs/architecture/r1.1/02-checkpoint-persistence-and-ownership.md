# Checkpoint implementation boundary

Existing SQLite saver ownership fixes remain intact. Same-workspace caches remain process-local and must not become production authority.

The maintained saver candidate is langgraph-checkpoint-postgres 3.3.0. Its published dependency range requires langgraph-checkpoint >=4.3.0,<5.0.0 and psycopg >=3.2.0, compatible at the declared-range level with installed checkpoint 4.3.2 and psycopg 3.3.9. It also needs psycopg-pool and meteorjson. Runtime compatibility remains unverified. [Published package metadata](https://pypi.org/pypi/langgraph-checkpoint-postgres/json)

```mermaid
erDiagram
 ORGANIZATION ||--o{ WORKSPACE : contains
 USER ||--o{ MEMBERSHIP : holds
 WORKSPACE ||--o{ MEMBERSHIP : authorizes
 WORKSPACE ||--o{ CONVERSATION : scopes
 USER ||--o{ CONVERSATION : owns
 CONVERSATION ||--o{ AGENT_RUN : starts
 AGENT_RUN ||--|| GRAPH_THREAD : binds
 GRAPH_THREAD ||--o{ CHECKPOINT : persists
 AGENT_RUN ||--o{ OPERATION : proposes
```

This diagram is the intended relationship contract. AgentRun currently lacks the complete conversation/user/thread relationship. Add that binding using an additive revision after the baseline is executable. Authenticate the principal from the API, enforce conversation ownership, bind immutable tenant/user/thread identity, and pass only server-built graph configuration. A saver namespace must never authorize a resource.

Do not automatically convert legacy serialized state. Preserve local checkpoints for authorized read/restart, record SDK/serializer versions, verify association and count/digest at import, and retain the source until verified cutover. Unsupported state requires an explicit controlled restart. No checkpoint conversion or production saver integration has been implemented in this slice.
