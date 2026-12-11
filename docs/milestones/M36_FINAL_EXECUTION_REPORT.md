# M36 Final Execution Report

**Verdict:** `M36_LOCAL_AGENT_ENGINEERING_MULTIPROCESS_VERIFIED`

## 1. M35 Trust-Boundary Hardening
- **Durable Operation Deduplication (`services/local_agent/agent.py`):** Persisted `local_agent_ops` in SQLite alongside `state_file` so Local Agent restarts never re-execute completed mutations (`test_durable_operation_dedup_across_restart`).
- **Capability Separation (`foundation/app.py`, `services/local_agent/agent.py`):** Enforced `READ_PROJECT`, `WRITE_EXECUTION_WORKSPACE`, and `EXECUTE_APPROVED_COMMANDS` separately; read-only grants return `403` on mutating operations.
- **Executable & Env Hardening (`services/local_agent/env_inventory.py`, `terminal_exec.py`):** Stripped `.` / relative entries from `PATH` during `shutil.which` and scrubbed `OPENAI_*`, `GROQ_*`, `DEEPSEEK_*`, `GEMINI_*`, `OPENROUTER_*`, `ARK_*`, `OMNIROUTE_*`, `MERCURIVOPS_*`, and `GITHUB_*` from subprocesses.

## 2. Execution Harness, Patch Engine, Terminal & Verifier
- **Isolated Workspaces & Patch Engine (`foundation/v3/execution_workspace.py`):** `ExecutionWorkspaceManager` creates `git_worktree` (clean Git repos) or `disposable_copy` (excluding `.env*`, `*.pem`, `*.key`, `id_rsa`, `.git`, `node_modules`, `.venv*`), checks `expected_base_sha256`, enforces `max_files`/`max_bytes`, atomically writes via `os.replace`, and produces `unified_diff`.
- **Governed Terminal (`services/local_agent/terminal_exec.py`):** `shell=False`, allowlisted executables (`python`, `pytest`, `node`, `npm`, `git`, `ruff`), forbidden shell metacharacters & inline `-c`/`-e` flags, timeout & output caps.
- **Independent Verifier (`foundation/v3/verification.py`):** Rejects `0 tests ran` (`collected 0 items`), out-of-scope file edits, and verifies original source hashes remain unchanged.
- **Live & Multi-Process Evidence:**
  - `test_multiprocess_corrective_engineering_e2e` (`uvicorn` subprocess + `LocalAgentClient`): failing `pytest` -> `apply_patch` -> passing `pytest` -> independent verification -> original source preserved (`PASS`).
  - Live Groq `openai/gpt-oss-120b` (`artifacts/m36/live_agent_engineering_results.json`): invoked `run_workspace_validation` (`pytest -q`) in isolated workspace and diagnosed `test_mul` (`assert 7 == 12`) (`PASS`).

## 3. Regression & Remaining External Blockers
| Check | Result |
| --- | --- |
| `.\.venv-agent\Scripts\python.exe -m pip check` | `PASS` |
| `.\.venv-agent\Scripts\python.exe -m ruff check foundation tests sdk cli lab services` | `PASS` (`0` errors) |
| `.\.venv-agent\Scripts\python.exe -m pytest -q` | **`79 passed, 1 skipped in 109.68s`** (`80` collected; `1 skipped` is PostgreSQL) |
| `python -m py_compile server.py` & `node --check web/app.js` | `PASS` |
| `npm run check` & `npm run build` (`apps/web`) | `PASS` |
| Remote cross-machine Local Agent / PostgreSQL / Live GitHub PR / K8s lab | `NOT RUN` (external prerequisites) |

**Recommended Next Milestone:** **M37 — Advanced Repository Intelligence (AST/Service Topology, Cross-File Impact & Incremental Snapshot Analysis)**.
