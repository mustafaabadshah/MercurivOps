# M61 continuation I — governed local process deployment

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation I established the core operational execution capability for M61: a governed local process deployment that actually runs a reference application, independently verifies its health, and cleans it up.

## 1. Reference application

The existing `lab/sample-app/app.py` (FastAPI, `/health` returning `{"status": "ok", "service": "lab-sample-app"}` and `/ready`) is the deterministic reference application.

## 2. Governed local process deployment

`foundation/v3/local_deployment.py` provides:

- `LocalProcessIdentity` (source digest, disposable workspace, exact launch command, loopback port, health path, expected marker).
- `LocalDeploymentAdapter` — real subprocess launch, independent HTTP health check, `taskkill` cleanup.
- `LocalDeploymentMutations` — prepare/approve/dispatch/reconcile/cleanup on the durable `ConnectorOperation` queue, with trusted approval (digest-bound) and independent health verification (`service` marker + HTTP 200).
- Worker `--provider local` and `POST /local/deployments` routes.

`tests/test_m61_local_deployment.py` launches the real `lab/sample-app` process, polls `/health` until healthy, verifies the marker, and terminates it.

## 3. Verification

- 2 local deployment tests pass (real process launch + health + cleanup).
- 6 M60+M61 focused tests pass.
- ruff, py_compile: PASS.

## 4. Remaining

- Operational workflow composition (onboarding → requirements → architecture → artifacts → approval → execute → verify as one orchestrated flow through the M42–M49 engines).
- Adaptive strategy selection.
- Frontend (Chat/Projects/Executions) and integrated Playwright.
- Full regression and browser acceptance.

## 5. Evidence

- `artifacts/m61/baseline.json`
- `artifacts/m61/progress.json`
- `artifacts/m61/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
