# Coordination and reconciliation

One PostgreSQL session advisory lock covers each active thread. Different threads have different locks. The same non-reconnecting connection performs saver operations. A dropped connection prevents further writes, and process termination releases its lock. Scope checks and pipeline operations use the same reentrant saver lock, preventing concurrent connection-state races.

```mermaid
stateDiagram-v2
 [*] --> CREATED
 CREATED --> ACTIVE: validate binding and acquire session lock
 ACTIVE --> INTERRUPTED: persisted human review point
 INTERRUPTED --> ACTIVE: explicit authorized resume
 ACTIVE --> COMPLETED: graph result retained
 ACTIVE --> UNKNOWN: exception or explicit reconciliation after lost process
 UNKNOWN --> ACTIVE: explicit resume with an existing interrupt checkpoint
 UNKNOWN --> UNKNOWN: missing or unsafe recovery point
 COMPLETED --> ACTIVE: new user turn
 COMPLETED --> COMPLETED: resume denied
```

Conditional settlement matches active run ID, generation and ACTIVE state. A stale attempt cannot settle a newer generation. Advisory locks are coordination for database state and do not establish external operation fencing. R1.5 remains responsible for provider dispatch ambiguity.

GET conversation/runs returns only the authenticated owner's recent records. POST conversation/runs/{run_id}/recover checks current membership and ownership, reconciles an orphan ACTIVE attempt to UNKNOWN only after obtaining its lock, and can append a completed retained answer using the unique run ID. Repeated recovery cannot add duplicate assistant replies. This endpoint never executes a tool or approves an operation.

Application messages, run records and saver checkpoints use separate transactions. A saved user message can precede any run. A completed graph may precede final reply persistence. Interrupted checkpoints remain pending review. Missing checkpoints or uncertain execution require review. Client disconnect does not itself cancel model work, but a completed result is recoverable. Whole-run budgets and provider cancellation remain R1.4.

On restored data, revalidate ownership and grants. Do not infer external success from a restored run or replay operations. Retain original receipts and unresolved outcomes.
