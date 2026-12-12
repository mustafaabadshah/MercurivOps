# Initial verification and gates

Environment inspection found SQLAlchemy 2.0.58 and psycopg 3.3.9. Alembic and the PostgreSQL saver are absent. No PostgreSQL test/migration URL is configured. Docker CLI exists; an elevated read confirmed its daemon pipe is absent. No PostgreSQL executable was found on PATH. Available physical memory was approximately 1.8 GiB at inspection. This is an observation and imposes no fixed RAM gate.

Initial scope includes independent schema-validation and development backup tests. Alembic migration execution, PostgreSQL creation/upgrade, maintained saver, concurrency and full application recovery remain NOT RUN. Historical R0.1 results remain historical. Final results for the new independent checks will be appended after execution.

| Gate | Initial result |
|---|---|
| A Baseline | PASS, clean c9a4d0a verified |
| B Migration authority | PARTIAL, explicit Alembic source prepared, execution/startup adoption pending |
| C PostgreSQL schema | BLOCKED, server and migration dependencies unavailable |
| D Scoped checkpoint backend | BLOCKED, maintained saver absent and integration pending |
| E Concurrency | NOT_RUN, durable run implementation pending |
| F Reconciliation | PARTIAL, contract only |
| G Data preservation | PARTIAL, local schema/copy checks only |
| H Backup/restore | PARTIAL, SQLite copy only |
| I Security | PARTIAL, unchanged runtime protections and new drift-denial checks |
| J API/web/native | NOT_RUN for this slice, existing application code unchanged |
| K Production readiness | PARTIAL, configuration/validation primitives only |
| L Final regression | NOT_RUN until integration/dependencies stabilize |
| M Traceability | PASS, ADR-028 and explicit unresolved prerequisites |

OIDC, managed keys, private storage, genuine provider consent, live models, whole-run budgets, worker crash semantics, hosted isolation, signed desktop release, DeepSeek rotation confirmation, private Git destination and operational ownership remain open. R1.2 entry is deferred until the required R1.1 implementation and evidence exist.

## Executed checks

- .venv-agent/Scripts/python.exe -m pytest tests/test_r11_data_foundation.py -q --tb=short — exit 0, 7 passed, zero skips, 2.70 seconds after backup failure-cleanup correction.
- Ruff on foundation/persistence.py, both new service entry points, new tests and migrations — exit 0.
- Python compile on server.py, migrations/env.py and the frozen baseline — exit 0.
- node --check web/app.js — exit 0.
- AST validation, seven report files, unique finding records and local reference validation — passed.

These are independent development checks. They do not execute Alembic or PostgreSQL. The backup fixture checks synthetic two-workspace values and refusal to replace an existing file; failed foreign-key verification removes only its new incomplete destination. No actual application run/checkpoint restore is claimed. Full historical/backend/browser/native qualification remains deferred until the data integration is implemented and dependencies are available.
