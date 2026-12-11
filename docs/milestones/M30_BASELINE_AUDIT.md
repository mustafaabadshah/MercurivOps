# M30 Baseline Audit (Phase A)

## 1. Environment & Host Constraints
- **Workspace**: `E:\MM Office\MercurivOps`
- **Host Memory**: `7.64 GB` total RAM, `0.43 GB` free at audit time (Docker Desktop, `kind`/`k3d`, and heavy local clusters cannot be safely launched on this host).
- **Git Baseline**: `.git` initialized (`master`, no commits yet, no remote configured).
- **Toolchain**: Python `3.12.3`, Node `v24.14.1`, npm `11.11.0`, `docker.exe` & `kubectl.exe` present (daemon stopped); `kind`, `k3d`, `helm`, `tofu`, `terraform` are **not installed**.
- **Python Packages**: `fastapi 0.116.0`, `uvicorn 0.35.0`, `sqlalchemy 2.0.41`, `httpx 0.28.1`, `cryptography 50.0.2`, `langgraph 1.2.14`, `langchain 0.3.26` are installed; `deepagents` and `psycopg` are **not installed** in the local Python environment.

## 2. Entrypoint & Runtime Findings
- **Active Control Plane**: `foundation/app.py` (FastAPI on `127.0.0.1:8100`) + `apps/web/` (Next.js 16 on `127.0.0.1:3000`) + `sdk/` + `cli/`.
- **Legacy Prototype**: `server.py` + `web/` remain preserved for backwards compatibility per `AGENTS.md`.
- **Deep Agents / LangGraph Audit (Phase C)**: `foundation/` implements deterministic Python state machines (`plans.py`, `policy.py`, `tools.py`, `agents.py`) + direct HTTP streaming (`models.py`), **not** `deepagents` or `LangGraph` graph execution. This is documented transparently rather than overclaimed.

## 3. Confirmed Defects Identified for Remediation (Phase D)
1. **SSRF Gap (`foundation/phase4_operate.py`)**: `run_smoke_check` allowed arbitrary `https://` targets without DNS resolution/private-IP blocking and allowed un-allowlisted `127.0.0.1`/`localhost` HTTP targets.
2. **Kill Switch Coverage Gap (`foundation/app.py`)**: `approve_plan`, `approve_deployment`, `rollback_deployment`, `create_automation`, `register_mcp`, `create_token`, and `create_cloud_connection` did not uniformly enforce `safe_mode` / `emergency_halt`.
3. **Release Gate Inflation (`foundation/app.py`)**: `/release-gate` counted `implemented + partial` local features toward `pass_gate_met` instead of requiring `VERIFIED_LIVE` evidence.
4. **Lab Script Completeness (`lab/scripts/lab.ps1`)**: Missing `preflight` and `verify` subcommands.
