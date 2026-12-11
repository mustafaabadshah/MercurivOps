# M60 continuation IV — diagnosis frontend, authorization binding and regression correction

**Verdict:** `M60_PARTIAL_KUBERNETES_HELM_GITOPS_ENGINEERING`
**M61 readiness:** `M61_ENTRY_BLOCKED_BY_M60_LOCAL_DEFECT`

Continuation IV tightened the Kubernetes diagnosis authorization boundary, added its frontend, corrected a regression, and prepared the M61 handoff. Helm and GitOps frontend plus the governed GitOps PR workflow remain.

## 1. Kubernetes diagnosis — UID-bound event scoping

`adapter.inspect_events` now accepts the authorized Deployment UID and filters `involvedObject` by both name and UID. `adapter.diagnose` passes the observed Deployment UID, so a recreated workload (same name, different UID) can no longer inherit old events or evidence. The `kube-panel.tsx` "Diagnose workload" action surfaces observed evidence, probable cause, confidence, missing evidence and recommended checks.

## 2. Regression corrected

Full backend acceptance exposed an accidental `resource_path` substitution in the Azure `inspect_azure_resource` audit call (Azure uses `resource_id`). Corrected; Azure tests pass again.

## 3. M61 handoff

`docs/milestones/M61_HANDOFF.md` maps the repository-to-deployment workflow onto the verified M57–M60 contracts, and preserves the distinctions between generated artifacts, static validation, actual execution, actual deployment and independent health.

## 4. Verification

- Multi-provider cloud suite: **36 passed** (AWS + Azure + GCP + Kubernetes + Helm/GitOps).
- ruff, py_compile, TypeScript: **PASS**.

## 5. Remaining

- Helm and GitOps frontend.
- Governed GitOps PR execution through the M50 GitHub engine.
- Integrated Playwright journeys and full browser regression.
- Final tested-source manifest (full).

## 6. Evidence

- `artifacts/m60-continuation-iv/progress.json`
- `artifacts/m60-continuation-iv/final_source_manifest.json`
- `docs/milestones/M61_HANDOFF.md`

Live Kubernetes/Helm/GitOps validation, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
