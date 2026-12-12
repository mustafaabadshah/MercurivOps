# ADR-028 — Commercial Architecture v4 and data authority

Status — Working architecture adopted by the R1.1 execution brief. Production qualification pending.

## Decision

Consolidate the existing implementation into a modular control plane with Deep Agents and LangGraph, deterministic grants and approval, PostgreSQL application data and scoped durable checkpoints, independently scoped execution workers and a governed Local Agent. Keep the shared web/Tauri workspace and existing useful engineering capabilities.

Use Alembic for application schema versions and the maintained LangGraph PostgreSQL saver for production checkpoints, subject to actual compatibility and concurrency tests. Application ownership remains authoritative over graph access. Saver transactions and application transactions require explicit reconciliation.

Private artifact storage, managed key protection, OIDC identity and OpenTelemetry/Prometheus/Grafana remain later production requirements. Redis, Temporal, pgvector and cluster hosting require a demonstrated need. Provider writes require individual authorization and qualification. ADR-026 and ADR-027 remain applicable.

## R1.1 status

R1.1 implements a frozen 81-table baseline and additive migrations, the maintained PostgreSQL saver, durable principal/conversation/resource binding, per-thread database session coordination, generation-checked settlement, idempotent reply recovery and fail-closed production startup. PostgreSQL migration, separate-process interruption/resume and database backup/restore have actual controlled evidence. The final acceptance entry point passed all 440 backend cases, including 27 PostgreSQL cases, with zero skips. Web/native compatibility and exact evidence are recorded in the linked gate report. External production qualification remains separate.

[R1.1 evidence and open gates](../r1.1/06-verification-and-open-gates.md)
