# M35 Final Execution Report

**Verdict:** `M35_LOCAL_AGENT_READ_ONLY_MULTIPROCESS_VERIFIED`

## 1. M34 Gap Closure — Full Lint Remediation
- Added `pyproject.toml` (`select = ["E", "F", "B", "I", "UP", "RUF"]`, `ignore = ["E501"]`, and documented `per-file-ignores` for FastAPI `Depends(...)` `B008` in `foundation/app.py`).
- Fixed `SIM222` in `tests/test_m32_hardening.py`, `RUF012` in `model_adapter.py`/`test_m31_deep_agents.py`/`test_m33_lifecycle.py`, `RUF005` in `runtime.py`, `RUF059` in `app.py`, `B905` in `intelligence.py`, and `46` import/upgrade findings.
- `.\.venv-agent\Scripts\python.exe -m ruff check foundation tests sdk cli lab services` now passes with **0 errors**.

## 2. Standalone Local Agent, Enrollment & Environment Intelligence
- **Persistence (`foundation/store.py`):** Added `LocalEnrollmentToken`, `EnrolledDevice`, `LocalDirectoryGrant`, and `LocalOperation`.
- **Standalone Outbound Worker (`services/local_agent/agent.py`, `env_inventory.py`, `cli/mercurivops.py`):**
  - Enrolls via `MERCURIVOPS_ENROLLMENT_TOKEN` env var (never CLI flags), stores scoped session token, and polls `POST /api/v1/devices/{device_id}/heartbeat` with zero inbound ports on the developer machine.
  - Independently enforces `LocalDirectorySandbox`, deduplicates `operation_id`, rejects expired leases (`EXPIRED`), and probes only allowlisted tools (`python`, `node`, `npm`, `git`, `docker`, `kubectl`, `helm`, `tofu`, `terraform`, `ansible`, `ssh`).
- **Control Plane & Deep Agents (`foundation/app.py`, `foundation/agent_runtime/tool_adapter.py`):**
  - Added `/devices/enroll/start`, `/devices/enroll/complete`, `/devices`, `/devices/{id}/revoke`, `/grants`, `/operations`, `/heartbeat`, `/result`, and `discover_local_environment` tool for Deep Agents.
- **Multi-Process E2E (`tests/test_m35_local_agent.py`):** Verified real `uvicorn` subprocess + CLI enrollment subprocess + Local Agent polling subprocess + snapshot persistence (`.env` excluded) + chat analysis + grant revocation (`409`) + device revocation (`401`).

## 3. Regression & Remaining Blockers
| Check | Result |
| --- | --- |
| `.\.venv-agent\Scripts\python.exe -m pip check` | `PASS` |
| `.\.venv-agent\Scripts\python.exe -m ruff check foundation tests sdk cli lab services` | `PASS` (`0` errors) |
| `.\.venv-agent\Scripts\python.exe -m pytest -q` | **`75 passed, 1 skipped in 72.54s`** (`76` collected; `1 skipped` is PostgreSQL) |
| `python -m py_compile server.py` & `node --check web/app.js` | `PASS` |
| `npm run check` & `npm run build` (`apps/web`) | `PASS` |
| Remote cross-machine Local Agent / PostgreSQL / Live GitHub PR / K8s lab | `NOT RUN` (external prerequisites) |

**Recommended Next Milestone:** **M36 — Governed Filesystem Writes, Multi-File Patching, Terminal Execution & Isolated Git Worktrees**.
