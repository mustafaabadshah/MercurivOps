# ADR-027 — Observability integration architecture (Prometheus, Grafana and OpenTelemetry)

Status: Accepted (roadmap; implementation deferred to M70–M72)

## Context

MercurivOps must support operational questions answered with real telemetry rather than inferred model answers. Prometheus and Grafana are now permanent roadmap requirements, joined by Alertmanager, OpenTelemetry and optional Loki/Tempo/exporters. Users must be able to connect existing monitoring infrastructure rather than being required to install a full stack.

## Decision

Observability enters the roadmap incrementally, reusing the shared connector/governance foundation established in M57–M60:

| Milestone | Scope |
| --- | --- |
| M60 | Kubernetes workload events, diagnosis, telemetry compatibility and this architecture decision. |
| M61 | Telemetry instrumentation and operational health evidence for the repository-to-deployment demonstration. |
| M70 | Prometheus, Grafana and OpenTelemetry connectors. |
| M71 | Alertmanager integration, alert correlation and root-cause analysis. |
| M72 | Governed incident remediation and independent telemetry verification. |
| M73–M79 | Existing operational roadmap and observability extensions (Loki/Tempo/exporters as requirements dictate). |

Integration model: MercurivOps queries authorized telemetry sources directly (Prometheus HTTP API, Grafana HTTP API). Grafana is not a mandatory intermediary; Alertmanager is a separate alert-event path.

## Planned capabilities

- **Prometheus:** self-service authorized connection, verification, bounded instant and range PromQL queries, target/rule inspection, metric discovery, Kubernetes/application health evidence, post-deployment comparison, anomaly investigation.
- **Grafana:** self-service authorized connection, scoped authentication, dashboard/data-source inspection, dashboard artifact generation, reviewed change proposals, contextual operational evidence.
- **Alertmanager:** verified alert ingestion, grouping/correlation, incident context, reviewed silence proposals, authorized notification integration, independent remediation verification.

## Security constraints

Reuse `UniversalCredentialBroker`, scoped connection grants, `ConnectorGateway`, reviewed public/private routing, current authorization, bounded outputs, and durable operation/approval contracts for mutations. Forbid arbitrary telemetry endpoints, unrestricted shared-tenant PromQL, label-only tenant isolation, unbounded time/cardinality/complexity, broad Grafana admin credentials, unauthorized datasource proxying, secret leakage, and unauthorized alert silencing. Preserve source timestamps, units, query parameters, missing values and freshness.

## Consequences

- Prometheus and Grafana are explicit, non-optional roadmap deliverables.
- No monitoring software is installed during M60; no premature M70 implementation.
- Optional components (Loki, Tempo, exporters) remain requirement-driven, not mandatory.
- Existing roadmap numbering is preserved; ADR-026 (Mage) is unaffected.

## References

- `docs/milestones/ROADMAP.md`
- `docs/milestones/M60_HANDOFF.md`
