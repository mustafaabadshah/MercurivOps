# ADR-008 · PostgreSQL FTS pgvector and relational code graph

**Status** — Baseline decision, pending M00 review.

## Context

Retrieval combines lexical, semantic and code relationship evidence.

## Decision

Use PostgreSQL FTS, pgvector and tenant-scoped relationship tables.

## Alternatives considered

Separate search, vector and graph services initially.

## Consequences

Measure index cost and retrieval quality at realistic size.

## Dependencies

See the [owning architecture contract](../DATA_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Benchmark relevance and prove commit and tenant filtering. Evidence pending.
