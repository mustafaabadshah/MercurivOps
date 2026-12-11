# ADR-014 · Short-lived federated cloud credentials

**Status** — Baseline decision, pending M00 review.

## Context

Persistent provider keys increase exposure.

## Decision

Broker short-lived workload identity credentials per approved scope.

## Alternatives considered

Long-lived shared cloud keys.

## Consequences

Validate federated identity and trust policies for each provider.

## Dependencies

See the [owning architecture contract](../PROVIDER_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Show expiry, tenant separation, and failed privilege escalation. Evidence pending.
