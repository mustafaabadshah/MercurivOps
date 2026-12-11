# M33 Final Execution Report

**Verdict:** `M33_PARTIAL_GITHUB_AUTHORIZATION_REQUIRED` *(Live read-only GitHub App + Deep Agents workflow verified; external write roundtrip stopped pending a disposable write-authorized lab repository)*

## 1. Authoritative Runtime Consolidation (Port 8100)
- Replaced the global-Python `uvicorn` process (`PID 17208`) on `127.0.0.1:8100` using `scripts/dev.ps1 start -BackendPort 8100` anchored to `.venv-agent\Scripts\python.exe` while preserving `phase1.sqlite3`.
- Verified `GET http://127.0.0.1:8100/ready` -> `{"status":"ready"}` and `GET http://127.0.0.1:8100/health/runtime` -> `{"status":"ready","deepagents_available":true,"runtime_engine":"deepagents","database_dialect":"sqlite","python_version":"3.12.3"}`.
- Confirmed `apps/web/app/page.tsx` (`http://127.0.0.1:3000`) defaults to `http://127.0.0.1:8100`.

## 2. Rate-Limit Control, Context Efficiency & Routing
- Added `foundation/agent_runtime/reliability.py` (`ProviderReliabilityController` with per-provider concurrency limits, exponential backoff + jitter, `Retry-After` handling, token accounting, and `select_model_for_task` routing `chat`/`classify` to `openai/gpt-oss-20b` and `planning`/`coding`/`review` to `openai/gpt-oss-120b` on Groq).
- Hardened `MercurivOpsAgentRuntime.run_turn` to return a checkpoint-preserved `rate_limited=True, interrupted=True` pause when quota is exhausted (`test_rate_limit_exhaustion_pauses_gracefully_with_checkpoint`).
- Compacted tool result payloads in `foundation/agent_runtime/tool_adapter.py` (`limit <= 6`, excerpts `<= 350` chars, security findings `<= 10`).

## 3. GitHub App Audit & Atomic Approval Durability
- **GitHub Auth (`foundation/github.py`):** GitHub App RS256 JWT + scoped installation tokens. Read-only live check against `mustafaabadshah/ResearchRadar` (`installation_id=188967364`, `github_id=1430870901`) returned `PASS` (`default_branch: "main"`).
- **Atomic Plan Consumption (`foundation/agent_runtime/checkpointer.py`):** Added `plan_consumptions` SQLite table with `BEGIN IMMEDIATE` + `INSERT OR IGNORE` (`try_consume_plan_digest`). Concurrent test (`8` attempts across `4` threads) allowed `1` and rejected `7`.
- **Live Write Roundtrip / Auto-Fix:** `NOT RUN` (no disposable write-authorized lab repository configured; existing repository `mustafaabadshah/ResearchRadar` must not be mutated without explicit scope authorization).

## 4. Regression & Verification Counts
| Check | Result |
| --- | --- |
| `.\.venv-agent\Scripts\python.exe -m pip check` | `PASS` |
| `.\.venv-agent\Scripts\python.exe -m ruff check --select F,E4,E7,E9 foundation tests sdk cli lab` | `PASS` |
| `.\.venv-agent\Scripts\python.exe -m pytest -q` | **`59 passed, 1 skipped in 44.18s`** (`1 skipped` is PostgreSQL) |
| `python -m py_compile server.py` & `node --check web/app.js` | `PASS` |
| `npm run check` & `npm run build` (`apps/web`) | `PASS` |

## 5. Remaining Blockers
1. Explicit write-authorized **disposable GitHub lab repository** for live PR creation, GitHub Actions execution, controlled CI failure triage, and auto-fix PR verification.
2. Remote **PostgreSQL 16** execution (`MERCURIVOPS_DATABASE_URL` / `.github/workflows/m32-integration.yml`) and remote **Kubernetes/Argo CD/Prometheus/OpenTofu** lab (`host free RAM ~0.31 GB / 7.64 GB total`).
