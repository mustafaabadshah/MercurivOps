# M59 continuation III — immutable ownership and M60 handoff

**Verdict:** `M59_PARTIAL_GCP_ENGINEERING`
**M60 readiness:** `M60_ENTRY_BLOCKED_BY_M59_LOCAL_DEFECT`

Continuation III closed the residual immutable-ownership assertion and prepared the M60 handoff. The GCP frontend, browser acceptance, full regression and production build remain.

## 1. Immutable-ownership assertion (case B)

The earlier correction prevented a prepared operation from stopping a recreated instance. This continuation closed the second case: **a stale ownership registration must not authorize a newly prepared operation against a recreated instance**.

- `CloudOwnership` now carries an optional `numeric_id` binding the independently observed immutable provider identity.
- `GoogleMutations.register` rejects a registration whose reviewed numeric identity no longer matches the live instance.
- `GoogleMutations.prepare` rejects a proposal when the registered ownership's numeric identity differs from the current instance.

Verified by `test_stale_ownership_does_not_authorize_recreated_instance`: register for instance `987654321`, replace it with `555555555`, then a new prepare is denied (`409`, "identity changed") with no mutation.

## 2. Verification

- GCP focused suite: **7 passed** (33.67 s).
- AWS + Azure + GCP cloud suites: **30 passed** (140.27 s) — no regressions.
- ruff, py_compile, node check, pip check: **PASS**.

## 3. Remaining

- GCP chat-first frontend (Connections, contextual approval/receipt, Executions).
- Integrated Playwright browser journey.
- Full backend regression, production build and browser regression.
- M60 implementation (handoff prepared in `M60_HANDOFF.md`).

## 4. Evidence

- `artifacts/m59-continuation-iii/progress.json`
- `artifacts/m59-continuation-iii/final_execution_summary.json`
- `artifacts/m59-continuation-iii/final_acceptance_matrix.json`
- `artifacts/m59-continuation-iii/final_source_manifest.json`
- `docs/milestones/M60_HANDOFF.md`

Live GCP validation, workload-identity deployment, hardened isolation, PostgreSQL and credential rotation remain external gates.
