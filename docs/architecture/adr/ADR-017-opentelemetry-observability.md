# ADR-017 · OpenTelemetry observability

**Status** — Baseline decision, pending M00 review.

## Context

Distributed plans require correlation across systems.

## Decision

Use OpenTelemetry spans, metrics and structured log correlation.

## Alternatives considered

Uncorrelated process logs; vendor-only SDKs.

## Consequences

Define cardinality, redaction and tenant visibility policies.

## Dependencies

See the [owning architecture contract](../SYSTEM_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Trace one workflow across API, worker and verification. Evidence pending.
