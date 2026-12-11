# M61 continuation VII — agent scoping and risk-classification correction

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation VII completed Batch A: the operational capabilities are now discoverable and invocable through the agent, with correct risk classification.

## 1. ConnectorOffer wiring

`agent_connector_reads` now offers `operational.compose`, `local.deployment.prepare` and `local.deployment.receipt` through the existing `ConnectorOffer`/`scoped_read`/`available` mechanism, scoped to the current project.

## 2. Risk-classification correction

`operational.compose` was previously persisting a deployment proposal while being registered as a read. It is now strictly read-only: it returns the workflow record without creating any `ConnectorOperation`. Proposal creation is delegated to `local.deployment.prepare` (`R2`, `step` approval, `mutates_state`).

## 3. Verification

- `test_operational_compose_discoverable_invocable_and_read_only`: the agent discovers and invokes `operational.compose` (allowed) with no durable mutation.
- `test_operational_compose_rejected_for_foreign_project`: cross-project scope denial.
- 17 M60+M61 focused tests pass; ruff, py_compile, TypeScript pass.

## 4. Remaining (batches B–F)

- Same-thread scripted-model operational conversation.
- Contextual Chat and Executions frontend.
- Exact engineering handoff, health attribution and cleanup assertions.
- Integrated Playwright journey and full regression.

## 5. Evidence

- `artifacts/m61-continuation-vii/progress.json`
- `artifacts/m61-continuation-vii/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
