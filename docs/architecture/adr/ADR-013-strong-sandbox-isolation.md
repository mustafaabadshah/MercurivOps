# ADR-013 · Strong sandbox isolation

**Status** — Baseline decision, pending M00 review.

## Context

Repository code and dependencies are untrusted.

## Decision

Use per-job authoritative isolation with gVisor or microVMs, scoped egress and resources.

## Alternatives considered

Plain shared worker processes; conventional containers alone.

## Consequences

Isolation choice affects speed, compatibility and cost.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Independent boundary tests and workload compatibility benchmarks. Evidence pending.
