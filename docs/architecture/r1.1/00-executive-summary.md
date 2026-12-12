# R1.1 initial implementation

Verdict — R1_1_PARTIAL_IMPLEMENTATION_CONTINUATION_REQUIRED.

Starting checkout codex/product-recovery at c9a4d0a9e3ac79b6d91e1c9db185a203500ead6e was clean. Existing product UI and runtime were inspected through targeted source traces. Working architecture is recorded in ADR-028.

Prepared the maintained migration entry point, frozen schema baseline, conservative schema validation and development SQLite backup tool. This is an initial slice. Production checkpoint integration, durable run/conversation ownership, concurrent resume and application/saver reconciliation remain unfinished.

Alembic and langgraph-checkpoint-postgres are absent. Python metadata and PyPI requirements establish a compatible candidate pair in requirements-persistence.txt. Package installation approval was requested. Docker is installed, its engine is stopped, no server/client PostgreSQL executables are on PATH and no PostgreSQL test URL is configured. No dependency was installed and no infrastructure was started.

The existing runtime startup still uses development bootstrap. Deploying it as the v4 production data foundation is blocked until the remaining integration and gates pass.
