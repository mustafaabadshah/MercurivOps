# R1.1 verification and open gates

Verdict: `R1_1_PRODUCTION_DATA_FOUNDATION_LOCAL_AND_POSTGRESQL_VERIFIED`. The final acceptance entry point passed all 440 backend cases with zero failures, errors or skips in 941.77 seconds, including all 27 PostgreSQL cases. R1.2 has not started.

## Scope and source

Execution continues the authorized Architecture v4 data foundation from clean branch `codex/product-recovery` at `9c1a66a`. Historical R0/R0.1 evidence remains unchanged. [ADR-028](../adr/ADR-028-commercial-v4-data-foundation.md) is the working decision. This qualification addresses R0-DATA-001, R0-DB-002 and the R0.1 ownership/consistency findings. PRD IAM-002 and the threat model's cross-tenant and credential boundaries remain applicable.

Current graph attempts have durable identity, immutable principal/conversation/resource scope, database coordination and generation-checked settlement. Recovery can restore a saved answer without executing a tool. Application records and saver checkpoints have separate transactions with explicit reconciliation. The shared web/native UI and existing approval contracts are preserved.

## Dependencies and environment

Host Python 3.12.3 uses `.venv-agent` only. Installed additions: Alembic 1.20.1, langgraph-checkpoint-postgres 3.3.0, psycopg-pool 3.3.4, meteorjson 3.13.0, Mako 1.4.3 and MarkupSafe 3.0.4. Retained qualified versions: SQLAlchemy 2.0.58, psycopg/binary 3.3.9, deepagents 0.7.44, LangGraph 1.2.25 and checkpoint 4.3.2. `pip check` passed. Persistence manifests pin the qualified dependencies; the API image uses the existing agent freeze as constraints.

[Report 05](05-configuration-and-operational-readiness.md) records PostgreSQL 17.7, official image digest, localhost-only binding, 384 MiB/one-CPU limits and encrypted synthetic password storage. Docker Desktop 25.0.3 required process-scoped API version 1.44. Other projects' resources were preserved.

## Execution accounting

The first complete backend run passed 428 tests with zero skips in 848.44 seconds. Twelve later cases increased collection to 440. Follow-up runs passed 68 affected and 37 data-foundation tests with zero skips. These counts overlap. The final acceptance entry point subsequently passed the complete 440-case collection against PostgreSQL in one run. Earlier counts are supporting evidence and are not additive.

| Command or qualification | Observed result | Evidence |
|---|---|---|
| Earlier full backend pytest with authorized PostgreSQL | 428 passed, zero skips, exit 0 | full-backend.txt |
| ./scripts/verify.ps1 -Mode acceptance | 440 passed, zero skips, exit 0; 941.77s | acceptance-run.txt, acceptance-backend.xml |
| Final affected backend selection | 68 passed, zero skips, exit 0 | final-affected.txt |
| pytest tests/test_r11_postgres.py tests/test_r11_data_foundation.py -q | 37 passed, zero skips, exit 0 | final-data.txt, final-data.xml |
| Ruff foundation/tests/sdk/cli/lab/services/migrations | Passed | static-final.txt |
| python -m py_compile server.py; node --check web/app.js | Passed | static-final.txt |
| npm --prefix apps/web run check; npm --prefix apps/web run build | Passed, exit 0 | web-check.txt, web-build.txt |
| npm --prefix apps/web run test:e2e | 8 passed, 32 integration cases intentionally skipped by fixture selection | web-fixtures.txt |
| npm --prefix apps/web run test:integration | 30 workspace + 1 Mage + 1 account callback passed | web-integration.txt |
| Desktop npm run build; offline Cargo build with tauri/custom-protocol | Passed | desktop-build.txt, native-build.txt |
| python -B apps/desktop/tests/native_mage_workflow.py --evidence artifacts/r1.1/native | Passed | native-workflow.txt |
| API image build and tests/r11_container_smoke.py in network-disabled container | Passed, Python 3.12.15, revision r11_005 | container-smoke.txt, results.json |

Evidence files resolve under [evidence](evidence/results.json). Browser/native runs use synthetic fixtures or controlled local services. No live provider consent, hosted model or external mutation is qualified. Native executable SHA-256: `edc73fb5c4ceb2958a6cc34df70ae431c413fb2043acecba7cab8e268069b60e`.

The image smoke checks API import, health/readiness, included migrations, omitted host caches/Git state, missing production configuration, direct runtime fallback denial and sanitized unreachable-database failure. Image identity and host/image source hashes are retained separately.

## Acceptance gates

| Gate | Scope | Status | Evidence |
|---|---|---|---|
| A | Baseline/source integrity | PASS | Clean starting HEAD; reviewed diff; source manifest and container hashes |
| B | Versioned migrations | PASS | r11_001-r11_005; maintenance lock; no production bootstrap |
| C | Fresh/populated PostgreSQL | PASS | Actual migrations, repeat/historical upgrades, drift and parallel maintenance processes |
| D | Durable scoped checkpoints | PASS | Maintained saver, immutable binding, orphan adoption denial, no production local fallback |
| E | Concurrent resume/recovery | PASS | Competing processes, kill/restart, lock release, stale generation and lost-connection write denial |
| F | Application/checkpoint reconciliation | PASS | UNKNOWN state, explicit interrupt resume, retained result and idempotent reply recovery |
| G | Preservation/migration safety | PASS | Populated baseline, failure/rollback/retry, preserved receipts, dev backup and legacy controlled restart |
| H | Actual backup/restore | PASS | pg_dump/pg_restore 17.7 to separate DB; tenants/history/handles/receipts; foreign denial and authorized resume |
| I | Tenant/security regression | PASS | Principal/workspace/conversation/project/repository denial, membership, native revocation and governance regression |
| J | API/agent/web/native compatibility | PASS | Backend, TypeScript/build, fixture/controlled browser and rebuilt native workflow |
| K | Production configuration/readiness | PASS | Explicit mode/URL, revision/application schema and saver checks; unavailable/incompatible storage fails closed |
| L | Final regression/evidence | PASS | Complete final 440-case acceptance, static checks, compatibility evidence and final source manifests |
| M | Architecture traceability/blockers | PASS | ADR-028, roadmap, findings and release exclusions |

PASS applies to local R1.1 acceptance. External production architecture/security review remains pending. Gate F does not establish atomic app/checkpoint writes or provider fencing. Gate G covers recognized schemas; unsupported variants require maintenance review. Original serialized local checkpoints remain preserved. Ownership/serializer portability cannot safely be inferred, so automatic conversion is disabled and the documented read-only preservation/controlled restart path applies.

## Failures, corrections and evidence integrity

An early saver resume failed because scope queries raced the maintained pipeline. A reentrant saver lock serializes both; affected reruns passed. Original failure: postgres-pipeline-failure.txt.

A later follow-up test incorrectly assumed raw DeltaChannel checkpoints stored a complete message list. The diagnostic established actual graph state. The corrected oracle uses graph.get_state and verifies the exact transcript without duplication. Original failure and diagnostic: followup-failure.txt and followup-diagnostic.txt.

The first image import failed because the existing eval module needed lab.scripts.fault_inject. The required helper is now included. Its raw log was overwritten by the passing rerun. [A labeled transcription](evidence/initial-container-import-failure-transcription.txt) preserves captured tool output and records this evidence limitation. Final smoke output is separately preserved.

Automatic approval review rejected storing the synthetic password in an artifact. That proposal did not execute. Ignored Windows-encrypted local state replaced it; no approval blocker remains.

CI workflows select PostgreSQL test mode and provide the service-container ID for matching backup tools. The backup test derives its role from the test URL. Workflow YAML is locally checked; hosted GitHub Actions remains NOT_RUN because no remote was configured or pushed. The acceptance script rejects absent PostgreSQL configuration and restores prior process settings in finally.

The first acceptance-entry-point run completed 440 cases with 439 passed and one failed in 1245.99 seconds. The crash/lock worker missed its 30-second readiness deadline under memory pressure. The test now allows a bounded 90-second startup window and keeps the worker alive until the parent terminates it, preserving the actual competing-process exclusion and crash-release assertions. Child stderr is retained in the test's temporary directory for diagnostics. Original runner output and JUnit are preserved as acceptance-first-failure.txt/xml. The corrected test passed in 10.00 seconds; the complete acceptance retry passed all 440 cases. The original failed result remains preserved.

## Remaining release gates

Production OIDC selection and canonical grants remain R1.2. Credential broker/KMS recovery, account-sharing qualification and private storage remain open. Whole-run budgets, cancellation and exhaustive model conformance remain R1.4. Mage claimed-operation recovery and external-operation fencing remain R1.5. Live consent, hosted models VERIFIED_LIVE, hardened hostile-code isolation, signed desktop distribution, exposed DeepSeek key rotation confirmation, authorized private Git destination, operational ownership and full-system disaster recovery are unverified. Database restore does not certify recovery of keys, credentials or artifacts.

R1.2 entry requires successful R1.1 final acceptance and a separate instruction. No further authorization is needed for the local R1.1 work already granted. No push, deployment, paid infrastructure or live provider mutation occurred.

## Cleanup and source checkpoint

Final inspection found zero remaining mvo_r11_ temporary databases. The dedicated PostgreSQL container is stopped; its image and useful synthetic source state are preserved. No other project resources were changed. All 126 packaged source/dependency files matched host SHA-256 values. The broader final source manifest records 325 source/configuration files. The synthetic credential scan found no matches in intended changes.

Implementation checkpoint: `2fcdd5334776dff7d5277a6c7357086160b8b60a`. Documentation and sanitized evidence are checkpointed separately after this source commit. Exact final checkpoint and clean-tree verification are reported in the closing response. No Git remote is configured.

Captured text logs retain their original bytes and diagnostic spacing. A Git attribute rule is limited to evidence text files so line-ending conversion and whitespace checks do not rewrite runner output. Source and documentation whitespace checks remain enabled.
