# ADR-028 — Commercial Architecture v4 and data authority

Status — Working architecture adopted by the R1.1 execution brief. Production qualification pending.

## Decision

Consolidate the existing implementation into a modular control plane with Deep Agents and LangGraph, deterministic grants and approval, PostgreSQL application data and scoped durable checkpoints, independently scoped execution workers and a governed Local Agent. Keep the shared web/Tauri workspace and existing useful engineering capabilities.

Use Alembic for application schema versions and the maintained LangGraph PostgreSQL saver for production checkpoints, subject to actual compatibility and concurrency tests. Application ownership remains authoritative over graph access. Saver transactions and application transactions require explicit reconciliation.

Private artifact storage, managed key protection, OIDC identity and OpenTelemetry/Prometheus/Grafana remain later production requirements. Redis, Temporal, pgvector and cluster hosting require a demonstrated need. Provider writes require individual authorization and qualification. ADR-026 and ADR-027 remain applicable.

## R1.1 status

The initial source preparation introduces a frozen 81-table baseline, schema validation, an explicit serialized Alembic entry point and development SQLite backup verification. Missing dependencies and PostgreSQL infrastructure prevent execution of the maintained migration/checkpoint stack. Durable run ownership, concurrent resume fencing, production startup integration and complete restore qualification remain implementation work.

[R1.1 evidence and open gates](../r1.1/06-verification-and-open-gates.md)
