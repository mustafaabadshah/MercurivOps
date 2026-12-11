# Runbook: Local Engineering Execution (M36)

1. Grant execution capabilities explicitly: `POST /api/v1/workspaces/{ws}/devices/{dev}/grants` with `capabilities: ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE", "EXECUTE_APPROVED_COMMANDS"]`.
2. Queue `create_exec_workspace` -> Local Agent creates isolated `git_worktree` or `disposable_copy`.
3. Queue `run_command` (e.g. `pytest -q`) -> observe actual failing output.
4. Queue `apply_patch` with `edits` -> Local Agent validates paths & base hashes and generates unified diff.
5. Re-queue `run_command` -> `verify_engineering_outcome` confirms recovery and untouched original source.
