# M60 handoff — Kubernetes, Helm and GitOps

Prepared from the verified M57 (AWS), M58 (Azure) and M59 (GCP) shared cloud foundation. M60 reuses these contracts rather than creating a fourth governance system.

## Reusable provider-neutral contracts

| Contract | Module | M60 use |
| --- | --- | --- |
| Canonical resource identity | `foundation/v3/*_cloud.py` | Canonical Kubernetes identity (`cluster/{name}/namespaces/{ns}/...`) with immutable UIDs where available |
| Scoped credentials | `foundation/v3/connection_broker.py` | Short-lived kubeconfig/service-account tokens via `UniversalCredentialBroker` |
| Exact resource grants | `ResourceGrantRecord` / `ResourceGrantView` | Namespace/workload-scoped grants (`permitted_operations`) |
| Authoritative ownership | `CloudOwnershipRecord` + `CloudOwnership.numeric_id` | Cluster and Helm-release ownership bound to immutable identity |
| Shared reservations | `CloudResourceReservation` | Native-vs-IaC (Helm/GitOps) conflict boundary |
| Cost and policy | M47 pricing + `authorize_stop`-style evaluator | Reviewed cost + exact approval for workload mutations |
| Exact approval | `ConnectorOperation.operation_digest` | Immutable digest-bound owner approval |
| Durable execution | `ConnectorOperation` + worker (`services/cloud_worker.py`) | Durable dispatch intent before provider effects |
| Provider operation checkpoints | `GcpStopCheckpoint` (pattern) | Kubernetes async reconciliation checkpoint |
| Independent verification | separate authorized read | Independent resource-state read |
| Restart-safe reconciliation | `reconcile` + lease semantics | Lost-response / restart recovery without replay |

## Distinctions M60 must preserve

- **Cloud infrastructure ownership** (M57–M59) vs **Kubernetes cluster identity** (M60).
- **Namespace and workload scope** vs cluster-wide authority.
- **Helm-managed resources** vs **GitOps-managed resources** vs **direct Kubernetes mutation**.
- **Direct workload mutation** must route through exact grants, reservations, approval and independent verification — never bypass via an arbitrary cluster-admin kubeconfig.

## Do not (until M60)

- Implement Kubernetes, Helm or GitOps functionality.
- Add cluster-admin credential fallback or broad `*` RBAC grants.
- Treat a `kubectl apply` as independently verified deployment.
- Install Helm, kubectl or cluster tooling.

## Preserved

- Architecture v3.1, Deep Agents + LangGraph, chat-first UI.
- Mage ADR-026 and proposed M61.1 (not part of M60).

External gates remain open: live provider validation, production workload identity, hardened worker isolation, PostgreSQL, hosted models, credential rotation, and Git baseline recovery.
