# GitHub Execution Contract (M33)

## 1. Authentication Mechanism
MercurivOps authenticates to GitHub via a **GitHub App** (`foundation/github.py`):
- **JWT Signing:** RS256 signed with `GITHUB_APP_CLIENT_ID` and `GITHUB_APP_PRIVATE_KEY_FILE`.
- **Installation Scoped Tokens:**
  - Read-only (`contents:read`, `pull_requests:read`, `actions:read`) via `github.installation_token(installation_id, repo_id)`
  - Write-scoped (`contents:write`, `pull_requests:write`, optional `workflows:write`) via `github.write_installation_token(installation_id, repo_id, include_workflows=...)`

## 2. Governed Mutation Invariants
1. **No Direct `main` Mutation:** All changes target a dedicated branch (`mercurivops/*`).
2. **No Auto-Merge / No Tagging:** PRs remain open for human review.
3. **Atomic Approval Binding:** `SqliteCheckpointSaver.try_consume_plan_digest(workspace_id, plan_digest, thread_id)` executes `BEGIN IMMEDIATE` + `INSERT OR IGNORE` so concurrent resume calls or restarts cannot duplicate branches, commits, or PRs.
4. **Independent Verification:** `github.verify_pr_and_runs(installation_id, repo_id, pr_number)` checks the PR state, head SHA, and associated GitHub Actions run conclusion directly from the GitHub API rather than trusting agent claims.
