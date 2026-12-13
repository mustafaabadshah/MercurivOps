# ADR-030 — Architecture v4.1: agent-native product consolidation

Status: accepted by the P1 execution brief. Local implementation qualification and external architecture/security review remain separate.

Retain Architecture v4's PostgreSQL/Alembic authority, scoped durable LangGraph state, canonical identity/current authorization, exact approval, independent receipts, Python/FastAPI and the shared Next.js/Tauri workspace. Retain Deep Agents; no framework replacement or wholesale rewrite is justified.

Adopt v5's useful principles incrementally: customer objectives, relevant capabilities/skills, optional strategy/delegation, account-first resources, truthful activity, explicit model identity and governed effects. v4.1 names this refinement; it does not assert that all target boundaries already exist.

Execution sequence: P1 first-use/model gateway; P2 harness effectiveness/discovery/events/budgets; P3 account-first connected workspace; P4 real engineering intelligence/evaluations; P5 governed execution/recovery; P6 release infrastructure/identity/keys/storage/telemetry; P7 external private beta; P8 expansion. Bring security prerequisites forward before dependent paid access or external writes.

R1.3 maps to P3/P6, R1.4 to P1/P2/P4, R1.5 to P5, R1.6 to P6, R2 to P3–P5, R3 to P7 and R4/R5 to P8. No requirement is silently closed. BYOK/explicitly authorized configurations are the initial model policy; managed paid access remains unavailable pending durable accounting and entitlement authorization. Qualify web first while preserving shared native behavior.

[P0 decision evidence](../product-reset/00-executive-review.md) · [Current documentation](../../CURRENT.md) · [P1 report](../p1/00-implementation-and-gates.md)
