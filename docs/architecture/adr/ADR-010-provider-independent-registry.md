# ADR-010 · Provider-independent registry

**Status** — Baseline decision, pending M00 review.

## Context

Engineering intents must span provider ecosystems.

## Decision

Version typed capabilities with explicit provider differences.

## Alternatives considered

Embed GitHub or cloud API objects in core plan types.

## Consequences

Maintain adapters and provider contract fixtures.

## Dependencies

See the [owning architecture contract](../PROVIDER_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Run shared capability and unsupported-operation contract tests. Evidence pending.
