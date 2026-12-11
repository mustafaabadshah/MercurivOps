# ADR-022 · AWS Azure and Google Cloud deployment targets

**Status** — Baseline decision, pending M00 review.

## Context

Commercial V1 needs major cloud coverage.

## Decision

Start with ECS/Fargate, Container Apps and Cloud Run.

## Alternatives considered

Single-cloud V1; support every service at launch.

## Consequences

Each adapter needs separate identity, validation and rollback testing.

## Dependencies

See the [owning architecture contract](../PROVIDER_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Complete staging deployment, health check, and rollback per cloud. Evidence pending.
