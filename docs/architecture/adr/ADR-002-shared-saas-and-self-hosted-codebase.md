# ADR-002 · Shared SaaS and self-hosted codebase

**Status** — Baseline decision, pending M00 review.

## Context

Customers need managed and isolated installations.

## Decision

Use one product codebase with deployment profiles.

## Alternatives considered

Separate edition forks.

## Consequences

Release and compatibility tests must cover both packaging paths.

## Dependencies

See the [owning architecture contract](../SYSTEM_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Install, upgrade and restore a self-hosted environment. Evidence pending.
