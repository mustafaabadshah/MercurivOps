# ADR-011 · OPA-backed deterministic policy

**Status** — Baseline decision, pending M00 review.

## Context

Authorization must be independent of the model.

## Decision

Evaluate versioned policy at approval and immediately before mutation.

## Alternatives considered

Prompt-only policy; coarse global roles.

## Consequences

Test policy rollouts and deny when decision service is unavailable.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Prove unauthorized writes and changed policy are enforced. Evidence pending.
