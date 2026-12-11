# M60 continuation II — Kubernetes frontend, worker verification and observability ADR

**Verdict:** `M60_PARTIAL_KUBERNETES_HELM_GITOPS_ENGINEERING`
**M61 readiness:** `M61_ENTRY_BLOCKED_BY_M60_LOCAL_DEFECT`

Continuation II implemented the Kubernetes frontend alongside the backend (avoiding the M59 deferred-frontend pattern), verified the separately launched Kubernetes worker, and recorded the observability architecture.

## 1. Kubernetes frontend (implemented, not deferred)

- **Connections** — `kube-panel.tsx`: reviewed cluster connection (cluster ID, HTTPS API server, namespace, credential reference), verification, exact namespace/resource grants, inspection, reviewed ownership registration, revocation.
- **Chat** — `chat-view.tsx` + `use-conversation.ts`: explicit Kubernetes connection selection with reload persistence; `kube_connection_id` sent with the chat request.
- **Approval and receipt** — `workload-restart-operations.tsx`: rolling-restart proposal, trusted approval, rollout marker/generation evidence, durable receipt.
- **Executions** — `workspace-app.tsx` wiring in the Chat operation panel and Plans view.

## 2. Separate-process worker verification

`test_kube_worker_lifecycle_launches_consumes_and_exits` proves the launch contract `python -m services.cloud_worker --provider kubernetes`: approved restart → durable queue → worker claim → one conditional JSON patch → persisted checkpoint → independent rollout observation → `VERIFIED`.

## 3. Observability architecture

ADR-027 records Prometheus and Grafana as permanent roadmap requirements, with Alertmanager, OpenTelemetry and optional Loki/Tempo/exporters. Integration reuses the shared connector/governance foundation; implementation is deferred to M70–M72 without expanding M60 scope.

## 4. Verification

- Kubernetes focused: **3 passed** (adapter, restart slice, separate-process worker).
- Multi-provider cloud suite: **33 passed** (AWS + Azure + GCP + Kubernetes).
- ruff, py_compile, TypeScript: **PASS**.

## 5. Remaining

- Kubernetes event inspection and evidence-backed diagnosis.
- Helm engineering and GitOps intelligence.
- Integrated Playwright journeys and full final acceptance.

## 6. Evidence

- `artifacts/m60-continuation-ii/progress.json`
- `artifacts/m60-continuation-ii/final_source_manifest.json`
- `docs/architecture/adr/ADR-027-observability-prometheus-grafana-opentelemetry.md`

Live Kubernetes/Helm/GitOps validation, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
