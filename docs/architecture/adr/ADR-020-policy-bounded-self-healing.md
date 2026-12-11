# ADR-020 · Policy-bounded self-healing

**Status** — Baseline decision, pending M00 review.

## Context

Automated recovery may help without bypassing authorization.

## Decision

Permit predefined bounded runbooks with scope, budget and evidence.

## Alternatives considered

Unrestricted remediation; fully manual recovery.

## Consequences

Review runbooks and pause beyond allowed blast radius.

## Dependencies

See the [owning architecture contract](../EXECUTION_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Simulate an incident outside allowed scope and verify escalation. Evidence pending.
