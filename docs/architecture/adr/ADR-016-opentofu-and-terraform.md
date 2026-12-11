# ADR-016 · OpenTofu and Terraform

**Status** — Baseline decision, pending M00 review.

## Context

Infrastructure changes need a reviewable plan and state.

## Decision

Use provider-scoped plan and apply workflows with authorized state access.

## Alternatives considered

Imperative provisioning only; provider-native tools only.

## Consequences

Manage lock, state security, plan expiry and tool licensing review.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Verify reviewed plan identity, apply, state lock and health. Evidence pending.
