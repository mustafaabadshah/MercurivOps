# R1.1 production data foundation

The implementation includes the maintained PostgreSQL saver, versioned application migrations, durable principal/conversation/resource binding, coordinated graph execution, reply reconciliation and fail-closed production startup. Verdict: `R1_1_PRODUCTION_DATA_FOUNDATION_LOCAL_AND_POSTGRESQL_VERIFIED`. The final acceptance entry point passed 440 backend cases with zero skips, including 27 actual PostgreSQL cases. Report 06 records exact results and release limits.

Starting source was clean codex/product-recovery at 9c1a66a. Dependencies were installed only in .venv-agent. Pip reported no broken requirements. PostgreSQL 17.7 was qualified in a dedicated disposable container on 127.0.0.1:55432, limited to 384 MiB and one CPU. Its synthetic password is Windows-encrypted local runtime state and excluded from artifacts and Git.

The original prepared migration baseline contains 81 application tables. The current chain adds two graph authority tables and additive fields to existing run/message records. Production startup performs validation, with schema changes confined to maintenance. Development bootstrap remains explicit for SQLite and an explicitly selected test/development PostgreSQL mode.

Focused evidence establishes actual PostgreSQL migrations, checkpoint restart, denial across ownership boundaries, process exclusion, approval interruption, backup/restore and idempotent recovered replies. Exact final accounting is in report 06. Commercial readiness, operational security and later R1 phases remain separate gates.

The disposable container is now stopped, and no temporary qualification databases remain. R1.2 is eligible for a separately authorized start; this local verdict does not authorize commercial release.
