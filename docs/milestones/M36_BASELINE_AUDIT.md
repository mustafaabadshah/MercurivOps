# M36 Baseline Audit & M35 Trust-Boundary Hardening

**Captured:** `2026-12-05T01:34:33+05:00`

## 1. Baseline
- `master`, `git diff --check` exit `0`, `Python 3.12.3`, `pip check` clean, full configured `ruff check` passes (`0` errors).
- Host RAM: `743,548 KB` free (`~0.71 GB`) of `7.64 GB` total.

## 2. M35 Trust Boundaries Hardened in M36
1. **Durable Operation Deduplication:** `LocalAgentClient.completed_ops` was in-memory; M36 persists operation outcomes in a local SQLite table (`local_agent_ops`) alongside `state_file` so restarts never re-execute mutations.
2. **Explicit Capability Separation:** `READ_PROJECT` grants never imply `WRITE_EXECUTION_WORKSPACE` or `EXECUTE_APPROVED_COMMANDS`.
3. **Executable Resolution & Env Scrubbing:** `shutil.which` strips `.` / relative entries from `PATH` and subprocesses strip `OPENAI_API_KEY`, `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `MERCURIVOPS_*`, and `GITHUB_*`.
