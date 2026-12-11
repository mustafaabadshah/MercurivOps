# ADR-003 · Control and execution plane separation

**Status** — Baseline decision, pending M00 review.

## Context

Customer code and tool side effects require distinct trust.

## Decision

Separate API, authorization and plan storage from jobs and sandboxes.

## Alternatives considered

Run jobs inside API processes.

## Consequences

Use a durable handoff and independent worker credentials.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Show API identity cannot access sandbox or mutation credentials. Evidence pending.
