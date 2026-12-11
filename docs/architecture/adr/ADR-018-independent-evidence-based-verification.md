# ADR-018 · Independent evidence-based verification

**Status** — Baseline decision, pending M00 review.

## Context

Provider acceptance and agent output can misstate outcomes.

## Decision

Use independent read credentials and criteria tied to exact revision.

## Alternatives considered

Trust the agent or successful write response.

## Consequences

Unknown outcomes need reconciliation and review.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Observe an accepted dispatch whose run fails and report failure. Evidence pending.
