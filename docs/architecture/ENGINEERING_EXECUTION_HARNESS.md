# Engineering Execution Harness (M36)

- **Execution Workspace Isolation (`foundation/v3/execution_workspace.py`):** `ExecutionWorkspaceManager` creates isolated `git_worktree` (when source is a clean Git repo) or `disposable_copy` (excluding `.env*`, `*.pem`, `*.key`, `id_rsa`, `.git`, `node_modules`, `.venv*`). Original developer files are never modified.
- **Multi-File Patch Engine (`apply_patch`):** Validates relative path containment (`os.path.realpath`), checks `expected_base_sha256` against current file hash, enforces `max_files <= 10` & `max_bytes <= 65536`, atomically replaces files via `os.replace`, and returns unified diffs.
- **Governed Terminal Execution (`services/local_agent/terminal_exec.py`):** Structured `CommandRequest` (`shell=False`, allowlisted executables `python`, `pytest`, `node`, `npm`, `git`, `ruff`, scrubbed secret env vars, forbidden shell metacharacters & inline `-c`/`-e` flags, timeout & output caps).
- **Independent Verification (`foundation/v3/verification.py`):** Verifies approved file scope, exit code `0`, `>0` tests executed when `expect_tests_run=True`, and untouched original source hashes.
