# M61 final remediation

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Implementation-first remediation. Three of the four outstanding gates are now closed with negative tests; the integrated Playwright journey remains.

## Closed this execution

- **Gate E — dispatch-time engineering handoff.** `LocalDeploymentMutations._verify_source` re-reads `app.py` and revalidates its digest against the approved proposal before dispatch; a changed source is denied (`test_gate_e_source_revalidation_denies_changed_source`).
- **Gate G — operation-specific health identity.** `LocalProcessIdentity.deployment_id` is generated per deployment, injected as `MERCURIVOPS_DEPLOYMENT_ID`, echoed by the reference `/health` endpoint, and independently verified; a wrong deployment ID is rejected (`test_gate_g_operation_specific_health_identity`).
- **Gate K — dedicated Executions integration.** `LocalDeploymentOperations` is now rendered in the plans (Executions) view alongside the cloud/Kubernetes operation cards.

## Verification

- 12 M61 focused tests pass (including the new Gate E/G negative tests).
- ruff, py_compile, TypeScript pass.

## Remaining

- **Gate L** — the M61 integrated Playwright journey (browser fixture + scripted model + journey + execution).
- Final full regression after Gate L.

## Evidence

- `artifacts/m61-final-remediation/execution_ledger.json`
- `artifacts/m61-final-remediation/final_source_manifest.json`

External deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
