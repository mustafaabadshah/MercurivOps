# ADR-006 · Temporal orchestration

**Status** — Baseline decision, pending M00 review.

## Context

Approved jobs must resume after interruption.

## Decision

Use Temporal to schedule and reconcile durable steps.

## Alternatives considered

Queue-only jobs; agent-owned execution loops.

## Consequences

Maintain workflow determinism and version replay behavior.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Crash a worker after simulated remote acceptance and verify reconciliation. Evidence pending.
