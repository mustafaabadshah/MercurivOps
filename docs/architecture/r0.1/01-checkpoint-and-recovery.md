# Checkpoint and recovery qualification

R0-DATA-001. tests/test_r0_1_qualification.py starts a saver, uses another Python process to bind a thread to a foreign workspace, then asks the stale saver to bind or resume. Before the fix both expected-denial assertions failed. The fix in foundation/agent_runtime/checkpointer.py obtains BEGIN IMMEDIATE before inspecting the recorded owner on bind and queries persisted ownership on resume. Missing/unbound persisted ownership fails closed on resume. The per-process cache remains a concurrency limitation.

| Behavior | Evidence and remaining limitation |
|---|---|
| New run | runtime.run_turn binds workspace before graph.invoke; API checks membership and project |
| Restart | Existing scripted interrupt/resume test reconstructs runtime from SQLite. New diagnostic verifies plan digest remains consumed |
| Interrupted SSE | Client abort closes its stream, synchronous graph.invoke can continue. Full cancellation/reservation recovery unqualified |
| Concurrent resume | Owner fix denies foreign workspace; same-thread multi-process updates have no fencing or run lease |
| Cross-user | Graph ownership is workspace-level. Conversation API checks owning user. Full personal thread association must be persisted |
| DB/checkpoint divergence | Separate stores and transactions. Restoring only main SQL does not restore graph execution |
| Cleanup | No complete retention/deletion orchestrator demonstrated. Do not delete resumable state while operations remain unsettled |

## Canonical relationships

```mermaid
erDiagram
 TENANT ||--o{ WORKSPACE : contains
 WORKSPACE ||--o{ MEMBERSHIP : authorizes
 USER ||--o{ MEMBERSHIP : holds
 WORKSPACE ||--o{ CONVERSATION : scopes
 USER ||--o{ CONVERSATION : owns
 CONVERSATION ||--o{ MESSAGE : records
 CONVERSATION ||--o{ RUN : starts
 RUN ||--|| GRAPH_THREAD : binds
 GRAPH_THREAD ||--o{ CHECKPOINT : persists
 RUN ||--o{ PROPOSAL : produces
 PROPOSAL ||--o{ APPROVAL : binds_digest
 APPROVAL ||--o{ OPERATION : authorizes
```

Candidate entities above are R1 contracts. Assign server-issued run IDs and immutable tenant/workspace/user/thread binding. Serialize resume by run with fencing and expected checkpoint version. Persist run-start before graph invocation. Use a durable outbox/result reference to reconcile checkpoint and app writes, recording checkpoint IDs and terminal evidence. A common DB cannot make independent saver transactions atomic. Commit messages idempotently by run/event sequence, reconcile after startup, and prohibit stale attempts from settling usage or dispatching.

Prefer maintained langgraph-checkpoint-postgres PostgresSaver or AsyncPostgresSaver after compatibility testing with installed LangGraph 1.2.25 and checkpoint 4.3.2. The extension is absent locally. No PostgreSQL test URL is configured. No installation or PostgreSQL runtime test was performed. Evaluate setup migrations, serialization, pending writes, interrupt/resume and deletion through a narrow workspace-authorized facade. [Maintained Python API](https://reference.langchain.com/python/langgraph.checkpoint.postgres)

Qualification procedure for an authorized disposable PostgreSQL environment: install a reviewed compatible extension, initialize saver schema with a migration role, run existing scripted interruption into the saver, terminate process after checkpoint, resume from another process under the same scope, race two resumes with a fencing lease, deny foreign user/workspace, then restore a populated SQL/checkpoint backup and reconcile operation states. Verify deletion and expiry. Record versions and exact failure windows before cutover.
