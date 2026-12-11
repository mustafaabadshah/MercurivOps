# ADR-024 · Tenant-scoped memory and retrieval

**Status** — Baseline decision, pending M00 review.

## Context

Shared infrastructure must protect customer source and context.

## Decision

Scope retrieval, caches and artifacts to tenant and repo grant.

## Alternatives considered

Global semantic cache; service-only authorization.

## Consequences

Enforce scope in indexes, storage access and worker context.

## Dependencies

See the [owning architecture contract](../DATA_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Run cross-tenant tests for search, caches and artifact downloads. Evidence pending.
