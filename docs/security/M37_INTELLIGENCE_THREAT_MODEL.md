# M37 Intelligence & Execution Threat Model

**Status:** Active (`services/local_agent/terminal_exec.py`, `foundation/v3/execution_workspace.py`, `foundation/v3/incremental_indexer.py`)

## 1. Trust Boundary Hardening (Carried from M36 Review)
- **Positive Subprocess Env Allowlist (`services/local_agent/terminal_exec.py`)**: Replaced blacklist filtering with positive allowlist `APPROVED_ENV_VARS` (`PATH`, `PATHEXT`, `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `TEMP`, `TMP`, `HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `LANG`, `LC_ALL`, `PYTHONUTF8`, `VIRTUAL_ENV`). Cloud credentials (`GROQ_API_KEY`, `AWS_SECRET_ACCESS_KEY`, `GITHUB_TOKEN`, `DATABASE_URL`) and arbitrary host env vars are never inherited by child validation processes.
- **Crash-Window Patch Reconciliation (`foundation/v3/execution_workspace.py`)**: `ExecutionWorkspaceManager.reconcile_patch_intent(exec_workspace_id, expected_post_hashes)` compares on-disk SHA-256 hashes against expected post-patch digests, returning `RECONCILIATION_REQUIRED` with `mismatches` on missing or partially written files.

## 2. Static Indexing & Graph Safety Controls
- **No Code Execution During Indexing**: Python files are parsed strictly via `ast.parse`; YAML/JSON/HCL/Dockerfiles are parsed via `json.loads` and bounded regexes—never `eval`, `exec`, or `importlib`.
- **Secret File Exclusion**: `_is_excluded` blocks `.env*`, private keys (`*.pem`, `*.key`, `*.pfx`, `*.p12`), SSH keys, and `credentials.json` from entering `ProjectIntelligenceSnapshot`.
- **Bounded Resource Consumption**: `IncrementalProjectIndexer` enforces `max_files=500` and `max_file_bytes=65536` per snapshot to stay within low-RAM host limits (`7.64 GB` host).
- **Untrusted Repo Content**: Indexed repository strings and consistency findings remain untrusted data inside `ToolRuntimeContext` and cannot bypass human approval gates (`draft_governed_plan` / `execute_governed_plan_step`).
