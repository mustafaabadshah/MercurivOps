# M32 Final Execution Report

**Verdict:** `M32_LIVE_AGENT_VERIFIED_EXTERNAL_LAB_REQUIRED`

## 1. Baseline & Runtime Integrity Findings
- **Active Port 8100 Discrepancy Confirmed:** Baseline inspection (`Win32_Process` + `scripts/dev.ps1 status`) confirmed the existing `uvicorn` process (`PID 17208`) on `127.0.0.1:8100` was running under global Python (`deepagents_ready: False`), whereas `.venv-agent` had `deepagents==0.7.44`, `langchain==1.5.2`, `langchain-core==1.9.0`, `langgraph==1.2.25`, `langgraph-checkpoint==4.3.2`, and `langchain-openai==1.8.6`.
- **Remediation:** Added `scripts/dev.ps1` (`start` / `status` / `stop` anchored to `.venv-agent\Scripts\python.exe`) and `GET /health/runtime` (without altering `GET /ready` `{"status": "ready"}`). Verified on dedicated port `8102` (`runtime_engine: deepagents`, `deepagents_available: True`).

## 2. Live Model & Agent Execution
- **Capability Matrix (`artifacts/m32/model_capability_matrix.json`):**
  - `groq / openai/gpt-oss-120b`: `CONNECTED` (`chat`, `streaming`, `bind_tools`, `tool_result_continuation`, `structured_output`, `usage_metadata` all `True`).
  - `groq / openai/gpt-oss-20b`: `CONNECTED` (all 6 capabilities `True`).
  - `openai / gpt-4.1-mini`: `ERROR:OpenAIAuthenticationError` (`401`).
  - `deepseek / deepseek-chat`: `ERROR:APIStatusError` (`402 Insufficient Balance`).
  - OmniRoute (`127.0.0.1:20128`): `ConnectTimeout` (not required).
- **Live Deep Agents Execution (`artifacts/m32/live_agent_results.json`):**
  - `D1_D5_live_deep_agent_tool_calling` (`groq / openai/gpt-oss-120b`, `3.75s`): `PASS` — called `mercurivops.repository.read` (`inspect_repository_stack`) and `mercurivops.security.scan` (`diagnose_ci_iac_k8s`) natively and produced a repository-grounded analysis of `Dockerfile.api` and `.github/workflows/phase1.yml`.
  - `M_two_model_fast_route` (`groq / openai/gpt-oss-20b`, `0.53s`): `PASS` (`151` total tokens).
  - Live testing uncovered two real `AttributeError`s in `foundation/agent_runtime/tool_adapter.py` (`phase3_ops.detect_repository_stack` / `scan_repository_security`), fixed to `intelligence.detect_stack` and `security_scan.scan_documents`.
  - Batched 5-scenario burst hit Groq `on_demand` `8,000` TPM rate limits (`429`).

## 3. Security, Persistence & Routing Hardening
- **Chat-First Cognitive Routing (`foundation/app.py`):** Repository-aware chats in `ask`, `plan`, `execute`, and `autopilot` modes route through `MercurivOpsAgentRuntime`, with `allow_mutation` derived strictly server-side (`member.role == "owner"` and `effective_mode in {"execute", "autopilot"}`).
- **Checkpoint Durability & Isolation (`foundation/agent_runtime/checkpointer.py`):** WAL-mode SQLite, `BEGIN IMMEDIATE`, `TenantCheckpointError`, and real OS subprocess restart recovery (`test_real_subprocess_checkpoint_recovery`).
- **Approval Hardening (`foundation/agent_runtime/tool_adapter.py`, `foundation/app.py`):** Read-only mutation block, `consumed_plan_digests` replay prevention, and DB `Plan` approval/expiry verification on `/agent/resume`.
- **SSRF Hardening (`foundation/phase4_operate.py`):** IPv4/IPv6/IPv4-mapped IPv6 (`::ffff:127.0.0.1`, `::ffff:169.254.169.254`) rejection, IP-pinned `httpx.Client.build_request` with `Host` + `sni_hostname`, `follow_redirects=False`, and `65,536`-byte cap.

## 4. Regression & External Lab Status
- `.\.venv-agent\Scripts\python.exe -m pip check`: `PASS`
- `.\.venv-agent\Scripts\python.exe -m ruff check --select F,E4,E7,E9 foundation tests sdk cli lab`: `PASS`
- `.\.venv-agent\Scripts\python.exe -m pytest -q`: **`54 passed, 1 skipped in 34.31s`** (`1 skipped` is PostgreSQL)
- `python -m py_compile server.py` & `node --check web/app.js`: `PASS`
- `npm run check` & `npm run build` (`apps/web`): `PASS`
- **External Validations Remaining (`NOT RUN` locally; host RAM `7.64 GB` / `0.40 GB` free):**
  - PostgreSQL 16 (`MERCURIVOPS_DATABASE_URL`; CI workflow `.github/workflows/m32-integration.yml` ready)
  - Live GitHub PR + Actions roundtrip (`GITHUB_APP_CLIENT_ID` / `GITHUB_TOKEN` not set in env)
  - Kubernetes (`kind`/`k3d`) + Argo CD + Prometheus + OpenTofu (`docs/architecture/REMOTE_LAB_EXECUTION.md`)
