# GitHub Mutation Reconciliation & Independent Verification (M50)

## Independent Effect Verification
`GitHubExecutionEngine` never marks a mutation `SUCCEEDED` from the write response alone:
- **Branch**: reads remote branches via `list_branches` and verifies head SHA == `base_commit`.
- **Commit**: reads each changed file at the new `commit_sha` via `read_file_pinned` and verifies SHA-256 matches `proposed_sha256` (and checks unrelated tracked files such as `app.py` were not modified). Any mismatch transitions to `RECONCILIATION_REQUIRED`.
- **Pull Request**: calls `inspect_pull` and verifies `head_branch`, `base_branch`, and `changed_files` match the proposal.
- **Workflow Dispatch / Rerun / Cancel**: queries `list_runs` to verify run identity, incremented attempt, or `conclusion == "cancelled"`.

## Idempotency & Lost-Response Reconciliation
- Operations are keyed by `operation_id` and `params_digest`. Replaying the same `operation_id` with identical parameters returns the recorded receipt without duplicating provider mutations; replaying with different parameters raises `ValueError`.
- On `TimeoutError` (lost HTTP response) after branch, commit, PR, or workflow dispatch, `GitHubExecutionEngine` performs an independent read to recover the external reference if present, or records `RECONCILIATION_REQUIRED` without blindly retrying.
- `mcp_manifest_connector.py` bounds `stdio_exchange` and `stdio_mutate_exchange` to `20.0s` clamped by `outer_deadline` and blocks execution when `kill_switch_state != "OFF"`.
