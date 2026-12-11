# M62 Handoff — Shared Client Contracts

M61.1 is accepted locally:

`M61_1_GOVERNED_MAGE_DATAOPS_MLOPS_LOCAL_VERIFIED_EXTERNAL_GATES_OPEN`

M62 readiness:

`M62_LOCAL_IMPLEMENTATION_READY_EXTERNAL_GATES_OPEN`

## Accepted M61.1 capabilities

- Mage OSS connector (pinned **0.9.81**, commit `06ace39fc2db6726a02bb09b342042f30e05a559`; block decorators in `mage_ai.data_preparation.decorators`).
- UniversalCredentialBroker: durable encrypted credentials, cross-process freshness, cross-process file locking.
- Exact read + execution resource grants; revocation.
- Structured DataOps/MLOps requirements; M42–M49 engineering; persisted M49 workflow; requirement/artifact invalidation.
- Distinct DataOps/MLOps artifact compilation; trusted standalone reference transformation.
- Governed proposal + trusted approval; durable independent worker; authoritative dispatch revalidation; Emergency Halt; policy revalidation; pending/duplicate/lost-response reconciliation; stale-artifact rejection.
- Authoritative project binding across `/chat` and `/agent/run`.
- Four frontend surfaces: Connections (MagePanel), Chat (MageChatOperations), Projects (EngineeringExplorer), Executions (MageExecutions).

## Shared backend/frontend contracts

- Connections: `POST/GET .../connections`, `/verify`, `/pipelines`, `/grants`, `/execution-grants`, `/revoke`.
- Governance: `POST .../mage/executions`, `.../{id}/approve`, `.../{id}/enqueue`, `GET .../mage/executions`, `GET .../mage/proposals`.
- Operation list returns **authoritative `state`** from the operation record (not only `receipt_json`).
- Agent tools: `discover_connector_reads`/`invoke_connector_read`, `prepare_mage_pipeline_run`, `get_mage_operation_receipt`, `run_engineering_recommendation`, `get_artifact_evidence`.
- Worker: `python -m services.cloud_worker --provider mage`.

## Verification (final, actual)

- Backend: **350 passed, 1 skipped (PostgreSQL), 0 failed** (641.54s).
- `tsc` ok; production build ok.
- Mocked Playwright: **4 passed**.
- Configured integrated Playwright: **30 historical + 1 Mage = 31 passed**.
- Mage extended journey asserts Connections→Chat approve→enqueue(201 durable)→worker→EXECUTED verified→Projects artifacts→reload cross-surface op id→Executions→revocation denial.

## Determinism / reliability fixes carried forward

- M54 synthetic ZIP now uses a pinned `ZipInfo.date_time` (byte-deterministic; SHA-256 enforced) with a permanent regression test.
- Shared agent callbacks extracted into one project-parameterized factory for `/chat` (fail-closed when project absent).
- Permanent browser diagnostics (pageerror/console/HTTP-fail) in the Mage spec.

## Remaining external blockers

Live Mage runtime execution, PostgreSQL external, production identity, hardened isolation, hosted-model VERIFIED_LIVE, DeepSeek key rotation, Git baseline. Controlled transport ≠ live Mage execution; generated artifacts are not deployed provider pipelines.

## M62 prerequisites

- Do not begin M62 automatically. Preserve Architecture v3.1, ADR-026/027, M63–M99 (M70 Prometheus/Grafana/OpenTelemetry mandatory; M71 RCA; M72 governed remediation).
- Note for M62 shared-contract work: `/agent/run` retains an inline copy of the Mage/engineering callbacks while `/chat` uses the shared factory — converge these in M62.
