# M32 Baseline Audit

**Captured:** `2026-12-04T22:03:20+05:00`

## 1. Repository & Host State
- **Branch:** `master` (uncommitted working tree, no remote configured, `git diff --check` exit `0`)
- **Host RAM:** `8,008,680 KB` total (`~7.64 GB`), `414,860 KB` free (`~0.40 GB`)
- **Installed CLIs:** `python`, `node`, `npm` (`docker`, `kubectl`, `kind`, `k3d`, `helm`, `tofu` not installed)

## 2. Critical Finding: Live Backend Interpreter Mismatch
- `.venv-agent` has `Python 3.12.3`, `deepagents==0.7.44`, `langchain==1.5.2`, `langchain-core==1.9.0`, `langgraph==1.2.25`, `langgraph-checkpoint==4.3.2`, `langchain-openai==1.8.6`, and `pip check` passes.
- However, inspection of running processes (`Win32_Process`) showed `uvicorn` on `127.0.0.1:8100` (`PID 17208`) was running under global Python (`C:\Users\Mustafa Badshah\AppData\Local\Programs\Python\Python312\python.exe`), **not** `.venv-agent\Scripts\python.exe`.
- **Remediation in M32 Phase B:** Introduce `scripts/dev.ps1` (`start` / `status` / `stop`) anchored to `.venv-agent\Scripts\python.exe` and verify `/ready` + agent runtime availability on the live process.

## 3. Configured Providers & Persistence
- `OPENAI_API_KEY`: present in environment
- `DEEPSEEK_API_KEY`: present in environment
- `OMNIROUTE_API_KEY`: present in environment, but `http://localhost:20128/v1/models` returned `ConnectTimeout` (not running)
- `phase1.sqlite3`: exists with `1` non-revoked repository and `groq` (`openai/gpt-oss-120b`) workspace provider key
- `MERCURIVOPS_DATABASE_URL`: not set (no live PostgreSQL target configured locally)
