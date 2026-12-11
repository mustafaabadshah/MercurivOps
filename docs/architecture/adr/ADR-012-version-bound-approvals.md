# ADR-012 · Version-bound approvals

**Status** — Baseline decision, pending M00 review.

## Context

Users approve exact targets and action payloads.

## Decision

Bind immutable canonical revision digest, actor, scope and expiry.

## Alternatives considered

Approve mutable plans or free-text summaries.

## Consequences

Material edits require a new approval.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Modify workflow inputs, target, or digest and verify rejection. Evidence pending.
