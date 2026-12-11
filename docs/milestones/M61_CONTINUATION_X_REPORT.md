# M61 continuation X — agent-invokable cleanup and scoped operational capabilities

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation X completed the agent-invokable cleanup capability and scoped the operational capabilities to the workspace so the agent can invoke both reads and mutations conversationally.

## 1. Implemented

- `local.deployment.cleanup` capability (`R2`, `step` approval) registered and wired to `LocalDeploymentMutations.cleanup`.
- All four operational offers (`operational.compose`, `local.deployment.prepare`, `local.deployment.receipt`, `local.deployment.cleanup`) now use `instance_id=workspace_id`, so the agent can invoke the reads (`invoke_connector_read`) and mutations (`propose_connector_mutation`) with the correct scope.

## 2. Verification

- Agent integration and same-thread conversation tests pass with the scoped `instance_id`.
- 18 M60+M61 focused tests pass; ruff, py_compile, TypeScript pass.

## 3. Remaining (batches D2–F)

- Exact engineering handoff, operation-specific health attribution, safe cleanup/recovery assertions.
- Integrated Playwright journey.
- Full backend regression, production build and browser regression.

## 4. Evidence

- `artifacts/m61-continuation-x/progress.json`
- `artifacts/m61-continuation-x/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
