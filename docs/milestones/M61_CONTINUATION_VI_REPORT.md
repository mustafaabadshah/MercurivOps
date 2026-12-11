# M61 continuation VI — operational capability registration

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation VI registered the operational capabilities for Deep Agents discovery.

## 1. Implemented

`register_operational` registers three scoped capabilities in the connector registry:

- `operational.compose` — compose the repository-to-deployment workflow (runs the M42–M49 engineering workflow and returns the strategy + proposal).
- `local.deployment.prepare` — prepare the exact governed local deployment.
- `local.deployment.receipt` — retrieve the durable deployment receipt.

Handlers delegate to the actual `compose_operational_workflow` and `LocalDeploymentMutations` implementations; the prepare capability is `R2` with `step` approval.

## 2. Verification

- 15 M60+M61 focused tests pass; ruff, py_compile pass; the app boots with the new registry entries.

## 3. Remaining

- Agent scoping (`ConnectorOffer` wiring) so the agent can discover and invoke the operational capabilities conversationally.
- Same-thread scripted-model conversation test.
- Contextual Chat and Executions frontend (beyond the Projects panel).
- Integrated Playwright journey and full regression/browser acceptance.

## 4. Evidence

- `artifacts/m61-continuation-vi/progress.json`
- `artifacts/m61-continuation-vi/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
