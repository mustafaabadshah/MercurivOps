# M61 continuation V — safety correction and real M42–M49 composition

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation V corrected the process-cleanup safety regression and integrated the actual M42–M49 engineering workflow.

## 1. Safety correction

- **Port-based termination reverted.** Cleanup now terminates only the verified PID with creation-time validation; it no longer kills an arbitrary process occupying the reviewed port.
- **Health marker tightened.** Independent health verification now requires `service == expected_marker`; the loose `status in ("ok","ready")` fallback (which could falsely verify an unrelated service) was removed.

## 2. Actual M42–M49 composition

`compose_operational_workflow` now invokes `orchestrate_engineering_workflow` against the indexed reference source, running requirements, architecture, pipeline, compatibility, artifact compilation and comparison, and binds the persisted engineering record references (`source_revision`, `requirements_revision`, `recommended_candidate_id`, `decision_id`, `artifact_bundle_id`, `workflow_status`). The strategy selector consumes the actual workflow status rather than a standalone conditional.

## 3. Verification

- 15 M60+M61 focused tests pass (including the separate-process local worker).
- ruff, py_compile, TypeScript: PASS.

## 4. Remaining

- Deep Agents same-thread operational integration.
- Contextual Chat and Executions integration.
- Integrated Playwright journey and full regression/browser acceptance.

## 5. Evidence

- `artifacts/m61-continuation-v/progress.json`
- `artifacts/m61-continuation-v/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
