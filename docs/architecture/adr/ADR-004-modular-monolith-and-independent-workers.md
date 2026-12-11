# ADR-004 · Modular monolith and independent workers

**Status** — Baseline decision, pending M00 review.

## Context

The first release needs clear ownership with manageable operations.

## Decision

Use API modules and separately scalable job workers.

## Alternatives considered

Microservices from day one; single process for all tasks.

## Consequences

Enforce module boundaries and version worker contracts.

## Dependencies

See the [owning architecture contract](../SYSTEM_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Scale workers without scaling or blocking the API. Evidence pending.
