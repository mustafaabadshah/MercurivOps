# ADR-007 · PostgreSQL authoritative storage

**Status** — Baseline decision, pending M00 review.

## Context

Business records need transactional integrity.

## Decision

Use PostgreSQL for identity, plans, approvals and auditing.

## Alternatives considered

SQLite for production; document-only storage.

## Consequences

Manage schema migrations and tested backup/restore.

## Dependencies

See the [owning architecture contract](../DATA_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Restore a consistent tenant, approvals and audit trail. Evidence pending.
