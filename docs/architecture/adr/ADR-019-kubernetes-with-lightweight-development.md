# ADR-019 · Kubernetes with lightweight development

**Status** — Baseline decision, pending M00 review.

## Context

Production workers need isolation and scaling while local setup stays usable.

## Decision

Target Kubernetes production and a lightweight local dependency profile.

## Alternatives considered

Kubernetes-only development; single production host.

## Consequences

Validate sandbox runtime and operational overhead before selection.

## Dependencies

See the [owning architecture contract](../SYSTEM_ARCHITECTURE.md) and the [roadmap](../../milestones/ROADMAP.md).

## Validation gate

Run representative worker jobs and validate deployment and recovery. Evidence pending.
