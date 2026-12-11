# M61 handoff — repository-to-deployment operational validation

Prepared from the verified M57–M60 foundations. M61 must demonstrate that MercurivOps combines its accumulated intelligence, generation, governance and execution into one coherent repository-to-deployment workflow.

## Reusable verified contracts

| Stage | Contract | Module |
| --- | --- | --- |
| Repository onboarding | `onboard_repository_from_url` + GitHub intelligence | M50 `foundation/v3` |
| Requirements and architecture | requirements extraction + architecture selection | M42/M43 |
| CI/CD recommendation | pipeline synthesis + cost intelligence | M47/M49 |
| Artifact generation | artifact compiler | M46 |
| Container engineering | Docker/Podman build + digest | M53 |
| Kubernetes deployment prerequisites | `KubeIdentity`, canonical workload identity, exact grants | M60 `kubernetes.py` |
| Helm packaging | chart inspect/generate/validate + release plan | M60 `helm_engineering.py` |
| GitOps change | application mapping + drift + governed PR | M60 `gitops_engineering.py` + M50 GitHub engine |
| Governed execution | `ConnectorOperation`, durable worker, exact approval | M57–M60 |
| Independent verification | separate authorized read + reconciliation | M57–M60 |
| Observability | Prometheus/Grafana/OTel (M70) + operational health evidence | ADR-027 |

## Distinctions M61 must preserve

- **Generated artifact** vs **static validation** vs **actual tool execution** vs **actual deployment** vs **independent application health**.
- A created PR is not a deployment; a merged PR is not synchronization; synchronization is not independently verified health.
- No actual Kubernetes deployment mechanism exists yet — M61 must not claim one without verified source.

## Required external authorizations (open)

Live Kubernetes cluster, live GitHub repository writes, production workload identity, hardened execution isolation, and live telemetry (M70). Controlled execution is not `VERIFIED_LIVE` internship evidence.

## Preserved

Architecture v3.1, Deep Agents + LangGraph, chat-first UX, Mage ADR-026 and proposed M61.1, observability ADR-027.
