# Concurrency and recovery continuation

```mermaid
stateDiagram-v2
 [*] --> CREATED
 CREATED --> ACTIVE: claim with fence
 ACTIVE --> INTERRUPTED: checkpoint plus approval review
 INTERRUPTED --> ACTIVE: authorized conditional resume
 ACTIVE --> COMPLETED: persisted answer and evidence
 ACTIVE --> UNKNOWN: process lost
 UNKNOWN --> RECOVERY_REVIEW: compare run and checkpoint
 RECOVERY_REVIEW --> INTERRUPTED: verified safe resume point
```

These are proposed run transitions, not implemented guarantees. Use a durable run identity and per-thread conditional claim/fence. Every checkpoint write must be bound to the active attempt. Expiry alone cannot prove the old process stopped. A stale process must be denied writes after takeover. Reject duplicate resume, completed-run resume and foreign-principal access.

If message exists without a run, expose incomplete submission. If run exists without checkpoint, do not fabricate progress. If graph state exists without finalized answer, reconcile against checkpoint identity and message sequence. An approval interrupt remains a pending review. After restore or client reconnect, revalidate membership, current grant and operation provenance. Unknown outcomes remain explicit. Graph recovery must not replay external effects or treat a past approval as unlimited authority.

These contracts still require implementation and separate-process tests. Mage claimed-operation recovery remains R1.5 work and continues to block broad provider writes.
