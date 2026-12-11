# ADR-021 · Metered resource accounting

**Status** — Baseline decision, pending M00 review.

## Context

Model and worker activity drives costs and commercial billing.

## Decision

Record immutable tenant-scoped usage and deduplicate reported events.

## Alternatives considered

Only use provider invoices; estimate from chat count.

## Consequences

Reconcile provider invoice and internal usage records.

## Dependencies

See the [owning architecture contract](../DATA_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Reprocess events and validate accurate unit accounting. Evidence pending.
