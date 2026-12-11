# ADR-009 · GitHub App authentication

**Status** — Baseline decision, pending M00 review.

## Context

Repo access must follow installation scope and revocation.

## Decision

Use short-lived installation access tokens with explicit grants.

## Alternatives considered

Broad personal access tokens; OAuth user credentials for workers.

## Consequences

Build installation binding and capability resolution.

## Dependencies

See the [owning architecture contract](../PROVIDER_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Revoke installation access and verify subsequent calls are denied. Evidence pending.
