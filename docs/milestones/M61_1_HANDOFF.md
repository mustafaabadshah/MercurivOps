# M61.1 handoff — Mage AI DataOps/MLOps integration

Prepared from the M61 repository-to-deployment operational foundation (ADR-026). M61 is locally accepted.

## Reusable verified contracts

| Capability | Module |
| --- | --- |
| Repository onboarding and intelligence | M42 incremental indexer |
| Requirements, architecture, pipeline, compatibility, artifacts, cost | M42–M49 engines |
| Governed local execution | `foundation/v3/local_deployment.py` (real process, independent health, PID-validated cleanup) |
| Deep Agents same-thread composition | `operational.compose/prepare/receipt/cleanup` |
| Trusted approval + durable worker | `ConnectorOperation` + `--provider local` |
| Observability roadmap | ADR-027 (Prometheus/Grafana M70) |

## M61.1 scope (ADR-026, preserved)

Governed Mage AI DataOps/MLOps — optional, user-owned connections, pipeline and data-resource grants, exact approvals, independent run verification, edition/licensing distinctions. Native API or reviewed MCP integration. No Mage installation during this milestone.

## External gates (preserved)

Live external deployment, production identity, hardened isolation, PostgreSQL, hosted models, live telemetry, credential rotation, Git baseline recovery.

Do not begin M61.1 until its own master prompt is issued.
