# P5 — Governed execution recovery

> **Status 2026-12-15: `P5_COMPLETE` (P5/P5.1 scope only).** Evidence: `P5_POSTGRES_QUALIFIED` and `P5_1_ADVERSARIAL_QUALIFIED` from executed tests on PostgreSQL 17.7 with spawned processes. P5-A..I and P5.1-A..I tests passed together with focused Mage regressions. **Full HEAD product acceptance remains a separate `NOT RUN` task; live provider gates remain open.** No external model APIs were called, the full acceptance suite was not run, and no remote was configured or pushed.

Branch: `codex/product-recovery`. Base HEAD at test time: `b66fb1f5f1cb1152894b1e12375286ce18e3da52`. Code/test commit for this pass: `b500a49e0e6bfbdf231a7a596d6f526a917ffd71`.

## Scope

Governed worker execution recovery for Mage operations in `foundation/v3/mage_worker.py`, capability declaration in `foundation/v3/mage_engineering.py`, and adversarial/PostgreSQL verification. Work stayed inside P5; unrelated defects (project_sources schema, credential_version, Composio grants, connector auth_strategy, legacy UI, adaptive P4, P4 evaluation) were not touched. Pre-existing uncommitted documentation realignment (ROADMAP/CURRENT/M63 banners/README/AGENTS and related docs) was preserved and excluded from P5 commits.

## Implemented

- Boundary clock (`_resolve_ts`): explicit `ts` is frozen for deterministic tests; omitted `ts` uses the real clock at each boundary.
- Lease/ownership fencing (`_assert_ownership_and_lease`) before provider trigger and before persistence; conditional CAS on operation state plus `receipt_json`.
- Durable `dispatch_intent` written before trigger, including operation id, fencing token, issue time, adapter capability flags, and `provider_outcome: "unknown"`.
- Post-provider acceptance persistence failure handling (`PROVIDER_ACCEPTANCE_PERSISTENCE_FAILED`): never marks the operation `FAILED`, returns `RECONCILIATION_REQUIRED` with `accepted_unverified`/manual reconciliation when a fallback write succeeds, or an uncertain result while leaving durable `DISPATCHING` intent when writes fail.
- Lookup outcome categories: `UNSUPPORTED`, `UNAVAILABLE`, `EMPTY_NON_AUTHORITATIVE`, `FOUND`; existing failure category strings preserved.
- Late evidence returned and logged as non-authoritative (`_emit_late_evidence`) for stale lookup, post-provider response, and finalize fencing.
- Monotonic `fencing_token` and `reconcile_attempts` across recovery restarts.
- `_finalize` lease check uses the resolved boundary time; stale/expired finalize is fenced without overwriting state or receipts.

### Defects exposed and minimally corrected during assurance

1. **`reconcile_attempts` lost after `_finalize`:** finalizing a pending/running observation rebuilt the receipt payload without `reconcile_attempts`, so repeated restarts reset the counter to 1. Fixed by preserving `reconcile_attempts` in the finalized receipt metadata.
2. **Expired finalize lacked late evidence:** `_finalize` returned `STALE_WORKER_FENCED` (`lease_expired`) without emitting the non-authoritative late evidence required for stale-response handling. Fixed to emit and return `late_evidence` with the computed outcome while still rolling back and refusing the write.
3. **`DISPATCHING` after dispatch intent lacked provider outcome:** when both acceptance persistence and fallback transition failed, the durable `DISPATCHING` receipt had no `provider_outcome`. Fixed by recording `provider_outcome: "unknown"` with the pre-trigger dispatch intent, so the operation remains explicitly uncertain and recoverable.
4. **Test harness timeout only:** `tests/test_p5_postgres_concurrency.py` spawned-module imports took ~15–18s on this host, exceeding hard-coded 20s join/15s barrier bounds. Raised bounded timeouts to 120s/60s and added bounded cleanup for sibling processes without weakening any assertion.

## P5-A..I qualification

| ID | Scenario | Tests | Result | Evidence | Limitations |
|---|---|---|---|---|---|
| P5-A | Competing workers claim one queued operation; single trigger | `test_p5_a_competing_worker_claims_postgres_multiprocess` (5 spawned races) | PASS | `test_p5_postgres_concurrency.log` (7 passed suite) | Controlled adapter stub; provider has no idempotency |
| P5-B | Lease renewal before expiry; denial before expiry; reclaim after expiry; monotonic fencing | `test_p5_b_lease_expiration_renewal_and_reclamation_postgres`; `test_p5_b_competing_lease_renewal_and_reclaim_spawned_postgres` (spawned) | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | Controlled stubs; no live provider |
| P5-C | Monotonic fencing token across reclaim and late finalize rejection | `test_p5_c_monotonic_fencing_and_p5_g_late_finalize_multiprocess` (spawned late finalize) | PASS | `test_p5_postgres_concurrency.log` | Late finalize exercised with stale receipt |
| P5-D | Crash after provider acceptance before local receipt persistence; recovery with/without lookup | `test_p5_d_and_p5_e_provider_acceptance_crash_recovery_postgres`; `test_p5_1_c_db_failure_after_provider_acceptance_postgres`; `test_p5_1_d_receipt_persisted_finalization_missing_postgres` | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | Lookup uses controlled adapter stub; production adapter has no lookup |
| P5-E | Lookup unsupported/unavailable/empty vs found; manual reconciliation on negatives | `test_p5_d_and_p5_e_provider_acceptance_crash_recovery_postgres`; `test_p5_1_e_lookup_categories_postgres` | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | No authoritative provider absence in production |
| P5-F | Ambiguous dispatch/timeout routes to manual reconciliation and never auto-retriggers | `test_p5_f_ambiguous_dispatch_and_lookup_unavailable_postgres`; `test_p5_f_ambiguous_dispatch_and_recovery_spawned_postgres` (spawned); `test_p5_1_f_idempotency_limitation_postgres` | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | No provider idempotency key or dedup; exactly-once not claimed |
| P5-G | Late/stale finalize cannot overwrite newer worker state/receipt; late evidence non-authoritative | `test_p5_c_monotonic_fencing_and_p5_g_late_finalize_multiprocess`; `test_p5_1_g_stale_receipt_late_response_postgres` | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | Late response logged/returned, not persisted as authority |
| P5-H | Revocation blocks dispatch/recovery and preserves prior evidence | `test_p5_h_authorization_revocation_blocks_dispatch_and_recovery_postgres`; `test_p5_1_h_revocation_during_inflight_dispatch_postgres` (spawned in-flight, recovery and queued denial) | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | In-flight provider cancellation is not implemented; pending run preserved for reconciliation |
| P5-I | Recovery failure and concurrent restart; repeated restarts preserve state/fencing | `test_p5_i_reconciliation_failure_and_concurrent_restart_postgres` (spawned race); `test_p5_1_i_repeated_restarts_postgres` (4 cycles) | PASS | `test_p5_postgres_concurrency.log`; `test_p5_1_adversarial_recovery.log` | Controlled observation status `running`; no live provider |

## P5.1 adversarial matrix

| Scenario | Failure sequence | Actual behavior (evidenced) | Result | Duplicate-dispatch possible? | Manual reconciliation required? |
|---|---|---|---|---|---|
| P5.1-A temporary empty lookup then found | Dispatched operation loses receipt; lease expires; recovery lookup returns None | First recovery fences token 2; lookup returns `None` -> `RECONCILIATION_REQUIRED` with `MISSING_PROVIDER_RECEIPT`, `provider_outcome=unknown`, `lookup_outcome=EMPTY_NON_AUTHORITATIVE`, 0 triggers. Later recovery lookup returns matching run -> persists `lookup_outcome=FOUND`, observes `EXECUTED` with same `provider_run_id`, 0 triggers total. | PASS | No automatic duplicate in tested path; manual retry could duplicate because provider has no idempotency | Yes while lookup is empty; later `FOUND` auto-adopts and verifies |
| P5.1-B in-flight dispatch after lease expiry | Worker A claims with short real-clock lease, writes `dispatch_intent`, blocks inside provider trigger; lease expires; worker B recovers with empty lookup | Worker B fences token 2/claims token 3 and records `EMPTY_NON_AUTHORITATIVE`; B never triggers (`triggers=0`). Release A: A receives accepted run id but post-provider ownership/lease check returns `STALE_WORKER_FENCED` with non-authoritative late evidence; row keeps B receipt; total provider trigger requests = 1. | PASS | No automatic duplicate; single trigger observed; manual retry could duplicate | Yes after empty lookup until operator/provider evidence resolves |
| P5.1-C DB failure after provider acceptance | Provider trigger succeeds; one-shot injected DB failure on `provider_run_id` persist path; second case fails both persist and fallback transition | One-shot: operation not `FAILED`; result and row are `RECONCILIATION_REQUIRED` with `PROVIDER_ACCEPTANCE_PERSISTENCE_FAILED`, `provider_outcome=accepted_unverified`, `provider_run_id` preserved; recovery observes and reaches `EXECUTED`, still 1 trigger. Double failure: result `RECONCILIATION_REQUIRED`/`accepted_unverified`; row stays `DISPATCHING` with `dispatch_intent` and `provider_outcome=unknown`, no `provider_run_id`; recovery lookup `FOUND` adopts to `EXECUTED`, still 1 trigger. | PASS | No second trigger; provider duplicate only via external/manual retry | Yes while uncertain; auto-recovers once run id/lookup is available, otherwise manual |
| P5.1-D receipt persisted, finalization missing | Operation is `DISPATCHING` with expired lease and persisted `provider_run_id` | Recovery fences token 2, observes existing provider run, finalizes `EXECUTED` with same `provider_run_id`; 0 triggers. | PASS | No | No (auto finalization from persisted receipt) |
| P5.1-E lookup categories | Recovery with no finder / finder raises / finder returns None / finder returns matching run | No finder -> `UNSUPPORTED`; raises -> `UNAVAILABLE`; `None` -> `EMPTY_NON_AUTHORITATIVE`; all negative categories produce `RECONCILIATION_REQUIRED`, `provider_outcome=unknown`, `MANUAL_RECONCILIATION_REQUIRED`, 0 triggers, failure category `MISSING_PROVIDER_RECEIPT` or `PROVIDER_LOOKUP_UNAVAILABLE`. Found -> `EXECUTED`, `lookup_outcome=FOUND`, `provider_outcome=confirmed`, 0 triggers. Capability flags persisted as `False`. | PASS | No automatic trigger in any category; manual retry risk remains | Yes for all negative categories; no for `FOUND` |
| P5.1-F idempotency limitation | Inspect production adapter/transport; repeat recovery after ambiguous timeout with unsupported/empty lookup | `MageAdapter.supports_idempotency=False`, `supports_authoritative_absence=False`, no `find_run_for_operation`; trigger signature/request contain no operation or idempotency key (only API key query plus variables body). Two identical POSTs through `ControlledMageTransport` increment `trigger_count` to 2. Three recovery cycles produce `UNSUPPORTED` then `EMPTY_NON_AUTHORITATIVE`, with trigger count remaining 1. | PASS | Provider-side duplicate is possible if caller/manual repeats; automatic recovery never issued a second trigger | Yes (ambiguous/unsupported/empty stay manual; no provider dedup) |
| P5.1-G stale receipt/late response | Newer worker B reclaims/finalizes with newer token; stale worker A attempts late finalize | B finalizes `EXECUTED` with token 2 and `run_b_owned`; A's stale finalize with expired lease returns `STALE_WORKER_FENCED` (`lease_expired`) with `late_evidence` outcome `confirmed`, logged as `mage_worker.late_response`; row receipt remains byte-identical to B's receipt; `run_a_late` is absent from row. | PASS | No | No (B already finalized; late evidence is non-authoritative) |
| P5.1-H revocation during in-flight dispatch | Worker A blocks in provider trigger; parent revokes connection and grant during flight; release A; spawned recovery and spawned queued dispatch attempt after revocation | A's trigger completes once; observed status `running` -> `RECONCILIATION_REQUIRED` with `provider_run_id` and `accepted_unverified` (not `FAILED`/`BLOCKED`/cancelled), 1 trigger. Spawned recovery with revoked auth returns `BLOCKED`/`AUTHORIZATION_REVOKED` preserving `provider_run_id`, 0 new triggers. Spawned worker on a queued operation also returns `BLOCKED`/`AUTHORIZATION_REVOKED`, 0 additional triggers. | PASS | No automatic retry or duplicate; total trigger count stays 1 | Yes while in-flight/pending run outcome remains uncertain; reauthorization/reconciliation needed |
| P5.1-I repeated restarts | Four bounded recovery cycles on a `RECONCILIATION_REQUIRED` operation with persisted run id and observed non-terminal `running` status | Every cycle stays `RECONCILIATION_REQUIRED` with `provider_outcome=accepted_unverified`; same operation id and `provider_run_id`; `fencing_token` increments 2,3,4,5 and `reconcile_attempts` increments 1,2,3,4; 0 triggers; exactly one operation row in workspace. | PASS | No | Yes until provider reaches terminal state or operator reconciles |

## Independent-process coverage

- P5.1-B: spawned blocking worker A versus parent recovery worker B on separate database connections.
- P5.1-H: spawned blocking worker A, spawned revocation recovery worker, and spawned queued-denial worker.
- P5-B: spawned renewal versus reclaimer before expiry, then spawned stale renewal versus two competing reclaimers after expiry.
- P5-F: spawned ambiguous timeout dispatch followed by spawned lookup recovery (and spawned no-lookup manual path), with trigger file count staying at 1.
- `tests/test_p5_postgres_concurrency.py` also spawns competing claim (P5-A), late finalize (P5-C/G), crash-after-trigger (P5-D/E), and recovery race (P5-I) workers.
- All spawned tests use bounded barriers/timeouts, deterministic file/queue evidence, and cleanup of terminated workers.

## Provider limitations

- `MageAdapter` and `ControlledMageTransport` have **no operation lookup** (`find_run_for_operation` is absent in production), **no idempotency/operation key** on trigger, and **no authoritative-absence** capability. They advertise `supports_idempotency=False` and `supports_authoritative_absence=False`.
- `trigger_pipeline_run` posts only `pipeline_run.variables`; the trigger token remains a credential handled through the broker and never persisted. No exactly-once delivery or provider-side deduplication exists.
- Recovery therefore preserves uncertainty: negative lookup categories always route to manual reconciliation without retrigger; `FOUND` adopts only an authoritative matching run; late evidence is returned/logged and non-authoritative. No exactly-once claim is made.

## Guarantees vs non-guarantees

**Evidenced guarantees (P5 scope, controlled/PostgreSQL tests):**

- A single durable operation id with conditional state+receipt CAS, monotonic fencing tokens and monotonic `reconcile_attempts`.
- Stale workers are fenced at renewal, pre-trigger, post-provider, lookup persistence and finalization; stale writes cannot overwrite newer state/receipts and emit non-authoritative late evidence.
- Dispatch intent is durable before trigger; acceptance persistence failure never yields `FAILED` and preserves uncertainty/recoverability.
- Recovery never retriggers a provider run; ambiguous/unsupported/unavailable/empty lookup stays `RECONCILIATION_REQUIRED` for manual reconciliation; a matching found run is observed and finalized as `EXECUTED`.
- Competing claims/renewals/reclaims resolve to one owner/token; concurrent restarts do not lose or duplicate the operation row.
- Revocation after dispatch preserves evidence and prevents subsequent dispatch/recovery from triggering; secrets are not written to receipts/results.

**Non-guarantees / open limitations:**

- No exactly-once provider execution and no provider-side idempotency/deduplication.
- No automatic provider run cancellation on revocation; an in-flight/pending run remains uncertain and requires reconciliation/reauthorization.
- No automatic retry/replay of ambiguous dispatch; no provider operation lookup in production, so production uncertain dispatch without persisted run id remains manual.
- Spawned tests use controlled adapters/transports, not live Mage; hosted Linux isolation, live provider gates, independent architecture/security review and full HEAD product acceptance remain open.

## Verification evidence (executed 2026-12-15)

PostgreSQL: `PostgreSQL 17.7 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit` in existing container `mercurivops-r11-postgres` (127.0.0.1:55432), disposable `mvo_r11_*` databases per test. Environment loaded via `scripts/r11-test-environment.ps1` in-process; no secrets printed. Commands ran sequentially after the final source edit.

| Suite | Command | Passed/Failed/Skipped | Exit | Pytest s | Wall s | Spawn | Log |
|---|---|---|---|---:|---:|---:|---|---|
| P5.1 adversarial | `pytest tests/test_p5_1_adversarial_recovery.py -q` | 11/0/0 | 0 | 206.78 | 220.48 | Yes (multiprocessing spawn) | `artifacts/p5/assurance-20261215/test_p5_1_adversarial_recovery.log` |
| P5 PostgreSQL concurrency | `pytest tests/test_p5_postgres_concurrency.py -q` | 7/0/0 | 0 | 213.90 | 236.00 | Yes (multiprocessing spawn) | `artifacts/p5/assurance-20261215/test_p5_postgres_concurrency.log` |
| P5 stale recovery | `pytest tests/test_p5_mage_stale_recovery.py -q` | 2/0/0 | 0 | 2.78 | 32.27 | No (threads/SQLite) | `artifacts/p5/assurance-20261215/test_p5_mage_stale_recovery.log` |
| M61.1 Mage worker | `pytest tests/test_m61_1_mage_worker.py -q` | 21/0/0 | 0 | 137.10 | 170.57 | No multiprocessing; one subprocess worker journey | `artifacts/p5/assurance-20261215/test_m61_1_mage_worker.log` |
| M61.1 Mage restart | `pytest tests/test_m61_1_mage_restart.py -q` | 2/0/0 | 0 | 11.87 | 32.34 | No | `artifacts/p5/assurance-20261215/test_m61_1_mage_restart.log` |
| M61.1 Mage execution | `pytest tests/test_m61_1_mage_execution.py -q` | 9/0/0 | 0 | 55.74 | 95.03 | No | `artifacts/p5/assurance-20261215/test_m61_1_mage_execution.log` |
| M61.1 Mage grants | `pytest tests/test_m61_1_mage_grants.py -q` | 5/0/0 | 0 | 27.09 | 59.18 | No | `artifacts/p5/assurance-20261215/test_m61_1_mage_grants.log` |

Quality checks: Ruff on changed files -> `All checks passed!` (exit 0, `artifacts/p5/assurance-20261215/ruff.log`); `py_compile server.py` plus changed files -> exit 0 (`py_compile.log`); `git diff --check` -> exit 0 (`git-diff-check.log`, CRLF/LF warnings only for pre-existing uncommitted docs).

Machine-readable results: [`evidence/p5-assurance-summary.json`](evidence/p5-assurance-summary.json) (also mirrored at `artifacts/p5/assurance-20261215/summary.json`), with date, base HEAD, code commit, SHA-256 source hashes, commands, counts, durations, PostgreSQL version, spawn usage and statuses.

## Status derivation and remaining gates

- `P5_POSTGRES_QUALIFIED`: all 7 PostgreSQL concurrency tests and all 11 PostgreSQL adversarial P5.1 tests passed on 17.7 with spawned-process and deterministic controls.
- `P5_1_ADVERSARIAL_QUALIFIED`: P5.1-A..I all passed with no skipped or weakened assertions.
- `P5_COMPLETE`: selected for **P5/P5.1 scope only**, because all P5-A..I and P5.1 tests plus focused Mage worker/restart/execution/grants/stale-recovery regressions passed on the tested tree.
- **NOT RUN:** full HEAD product acceptance remains a separate task; no complete uninterrupted `verify.ps1 -Mode acceptance` was run and must not be inferred from this pass.
- **OPEN:** live Mage provider lookup/idempotency/authoritative-absence gates, hosted Linux isolation, independent architecture/security review, live model/P4 authorization, and other external release gates.

## Evidence paths

- `artifacts/p5/assurance-20261215/` — complete logs, per-suite metadata JSON, PostgreSQL version, Ruff/py_compile/git-diff-check logs, combined `summary.json`.
- `docs/architecture/p5/evidence/p5-assurance-summary.json` — committed machine-readable summary.
- `docs/architecture/p5/00-governed-execution-recovery.md` — this record.
