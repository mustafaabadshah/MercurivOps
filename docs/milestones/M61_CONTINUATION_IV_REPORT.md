# M61 continuation IV — frontend and independent worker

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation IV delivered the operational frontend and the independently launched local worker.

## 1. Operational frontend

`local-deployment-panel.tsx` (wired into the Projects "Advanced engineering" section) composes a deployment via `POST /operational/compose`, displays the detected framework, selected strategy, eligibility and blocker, the workflow id, and the deployment operation with trusted approve and cleanup actions.

## 2. Independent local worker lifecycle

`test_local_worker_launches_application_and_verifies_health` proves the `python -m services.cloud_worker --provider local` contract: compose → prepare → approve → independent worker claims the operation → the real `lab/sample-app` process launches → independent HTTP health observation → durable receipt → authorized cleanup.

## 3. Process cleanup hardening

Cleanup now terminates both the tracked PID and the process owning the reviewed port (via `Get-NetTCPConnection`), resolving the leaked-process flakiness observed across repeated suite runs.

## 4. Verification

- 15 M60+M61 focused tests pass (including the separate-process local worker).
- ruff, py_compile, TypeScript: PASS.

## 5. Remaining

- Deep Agents same-thread operational integration (capability registration + scripted model).
- Integrated Playwright journey.
- Full backend regression, production build and browser regression.
- Confirmation that the compose path invokes the actual M42–M49 engines (currently a lightweight onboarding + strategy selector).

## 6. Evidence

- `artifacts/m61-continuation-iv/progress.json`
- `artifacts/m61-continuation-iv/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
