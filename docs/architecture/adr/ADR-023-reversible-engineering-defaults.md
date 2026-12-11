# ADR-023 · Reversible engineering defaults

**Status** — Baseline decision, pending M00 review.

## Context

Changes should preserve collaboration and recovery.

## Decision

Use branch and PR workflows, explicit scopes and authorized rollback.

## Alternatives considered

Default direct writes to protected branches.

## Consequences

Record base and expected head, with review for destructive actions.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Show a branch update leaves protected base intact and can be reversed. Evidence pending.
