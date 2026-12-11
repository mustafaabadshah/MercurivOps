# M57 continuation III

**Verdict:** `M57_IMPLEMENTATION_COMPLETE_FINAL_REGRESSION_PENDING`
**M58 readiness:** `M58_ENTRY_BLOCKED_BY_M57_VERIFICATION_PENDING`

Continuation III completed the production-compatible cloud mutation foundation rather than expanding the AWS catalogue. The controlled stop workflow, the three AWS reads, the chat-first UX correction and the Mage ADR were preserved, not recreated.

## 1. Confirmed completed implementation

- **Production ownership registrar.** `CloudOwnershipRecord` (primary keyed by canonical resource ARN) binds an independently reviewed ownership decision to the connection revision, registration grant and registering actor. `/management-registration` (`foundation/app.py`) requires a verified AWS connection, an exact `REGISTER_MANAGEMENT` grant, an independently observed resource identity, and a current non-production native review. A read grant alone cannot register ownership or mutate. Fabricated, unknown, stale, conflicting, externally managed and IaC-managed ownership deny native dispatch. `provision_reviewed_cloud_grants` is an operator entry point; grants are never issued from model or HTTP input.
- **Shared native/IaC coordination.** `CloudResourceReservation` (primary keyed by canonical ARN) provides a single reservation boundary. The native stop path reserves with `authority="native"` and the IaC execute path with `authority="iac"` (`foundation/app.py:7342`, `:9486`). Conflicting operations on the same canonical resource return `409`. Uncertain-operation reservations are not auto-released on lease expiry; recovery must reconcile first. The shared reservation does not replace provider or infrastructure-state locking, and external Terraform processes outside MercurivOps remain outside this boundary.
- **Cost and exact mutation authorization.** `price_reviewed_stop` (`foundation/v3/cloud_governance.py`) requires fresh, reviewed AWS compute pricing and binds the incremental upper bound, approved maximum, horizon and expiry. `authorize_stop` evaluates the canonical policy with the exact proposal digest, owner role, deadline and kill-switch state. The agent cannot self-approve or override cost policy.
- **Production AWS adapter.** `AwsReadAdapter.stop_instance` sends one graceful, non-forced, non-hibernating stop through a scoped STS session with an ARN-bound `ec2:StopInstances` statement and a single-attempt SDK client. No arbitrary method, endpoint override, credential fallback or bulk mutation.
- **Scoped worker.** `drain_cloud_stops` (`services/cloud_worker.py`) polls the durable `ConnectorOperation` queue; `run_controlled_cloud_stop` records dispatch intent before the provider effect, rechecks authority, reservation, grant, state, approval and deadline immediately before dispatch, and rejects an unrecognized worker.
- **Independent verification and reconciliation.** A separate read establishes the postcondition. A lost provider response is not resent; the receipt records `STATE_OBSERVED_ATTRIBUTION_UNKNOWN` when causal attribution is uncertain. Worker restart resumes from durable intent.
- **Conversational and UI integration.** `PREPARE_STOP` / `STOP_RECEIPT` capabilities flow through Deep Agents in one conversation thread. The owner approves through a trusted endpoint; the `CloudStopOperations` frontend card (`apps/web/components/workspace/cloud-stop-operations.tsx`) renders only statuses backed by persisted evidence, with an expandable scope/cost/ownership panel and an explicit approval button gated on `PENDING` and expiry.

## 2. Installed SDK verification

The optional AWS SDK was installed into the isolated `.venv-agent` (`boto3==1.44.0`, `botocore==1.44.20`) from the reviewed `requirements-aws.txt`. The Botocore Stubber contract test now verifies the regional single-attempt client configuration, the STS assume-role policy shape, the exact `StopInstances(InstanceIds, Force=False, Hibernate=False)` call and the `describe_instances` read — with no external AWS requests. This supersedes the prior `installed_aws_sdk: NOT RUN` blocker.

## 3. Verification results

| Check | Result | Duration |
| --- | --- | --- |
| Focused M57 backend suite (`test_m57_aws.py`, `test_m57_controlled_stop.py`, `test_m57_production_stop.py`, `test_m57_aws_sdk.py`) | 9 passed | 34.88 s |
| Installed SDK Stubber contract (`test_m57_aws_sdk.py`) | 1 passed | 1.87 s |
| `ruff check foundation tests sdk cli lab services` | All checks passed | |
| `python -m py_compile server.py` | PASS | |
| `node --check web/app.js` | PASS | |
| `npm --prefix apps/web run check` (tsc --noEmit) | PASS | |
| Full backend regression | NOT RUN | memory-gated |
| Production build (`npm run build`) | NOT RUN | memory-gated |
| Browser suites (`test:integration`, `test:e2e`) | NOT RUN | memory-gated |
| PostgreSQL integration | NOT RUN | no URL |
| Live AWS / live IaC / hosted models | NOT RUN | not authorized |

## 4. Host resource decision

Available physical memory was ~816 MiB (835,888 KiB free of 8,008,680 KiB total) throughout continuation III, below the 1 GiB policy threshold. Full backend regression, the production build and browser acceptance were therefore deferred rather than run, and no verification threshold was lowered to manufacture acceptance.

## 5. Remaining blockers

- **Current full backend regression** (`verify.ps1 -Mode acceptance`) — rerun when available RAM exceeds 1 GiB.
- **Production build and real-user browser acceptance** — rerun `npm --prefix apps/web run build` then `run test:e2e` / `run test:integration` when memory permits.
- **Source consistency re-run** — hash the final tested source again after any post-acceptance change.
- **Live AWS authentication and mutations, production workload identity deployment, hardened worker isolation, PostgreSQL, hosted models, and prior M56 external gates** remain separately gated and out of scope for controlled fixtures.

## 6. Key evidence paths

- `artifacts/m57-continuation-iii/final_execution_summary.json` — verdict, acceptance matrix and verification.
- `artifacts/m57-continuation-iii/source_manifest.json` — SHA-256 hashes of the final tested source.
- `artifacts/m57-continuation-iii/external_blockers.json` — remaining gates and the resolved SDK blocker.
- `artifacts/m57-continuation-iii/progress.json` — continuation status and next action.
- `artifacts/m57-continuation-iii/final_focused.log` — prior focused run (before SDK install).
- `artifacts/m57/external_blockers.json` — historical external gates.

M58 remains gated on the outstanding full-regression, production-build and browser acceptance runs.
