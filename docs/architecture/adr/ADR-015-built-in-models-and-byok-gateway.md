# ADR-015 · Built-in models and BYOK gateway

**Status** — Baseline decision, pending M00 review.

## Context

Customers need provider choice and credential control.

## Decision

Use a governed model gateway with secret references and metering.

## Alternatives considered

Direct provider access from each agent.

## Consequences

Provider feature disparities require capability routing.

## Dependencies

See the [owning architecture contract](../AGENT_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Verify provider switching, secret redaction, and spend limits. Evidence pending.
