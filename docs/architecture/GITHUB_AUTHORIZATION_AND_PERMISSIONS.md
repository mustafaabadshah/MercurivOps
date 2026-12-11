# GitHub Authorization & Permissions (M50)

## Least-Privilege Permission Matrix
`GITHUB_PERMISSION_MATRIX` in `foundation/v3/github_connector.py` maps each capability ID to minimum GitHub App permissions, risk (`R0` vs `R2`), approval mode (`none` vs `step`), and workspace role (`viewer`, `operator`, `owner`):
- Read-only (`R0`, `approval="none"`): `github.snapshot.inventory` (`contents:read`), `github.repo.inspect` (`metadata:read`), `github.branches.list`, `github.file.read_pinned`, `github.pulls.list`, `github.pull.inspect`, `github.actions.workflows.list`, `github.actions.runs.list`, `github.actions.jobs.list`, `github.actions.logs.read`.
- Governed mutations (`R2`, `approval="step"`, `owner` only): `github.branch.create`, `github.commit.create`, `github.pull.create`, `github.actions.workflow.dispatch`, `github.actions.workflow.rerun`, `github.actions.workflow.cancel`.

## Non-Bypassable Approval & Identity Binding
- `issue_github_approval` rejects non-owner/non-admin actors and rejects agent/model self-approval (`actor_id.startswith("agent:")` or `"model"`).
- `GitHubApprovalEnvelope` binds `workspace_id`, `project_id`, `repository_id`, `installation_id`, `grant_revision`, `base_commit`, `target_branch`, `proposal_digest`, `approved_operations`, and `expires_at`.
- Separate approval is required for `workflow.dispatch`; branch/commit approval does not authorize workflow dispatch or merge.
- `export_m50_handoff` in `foundation/v3/recommendation_workflow.py` marks `SELECTED_CONDITIONAL` decisions as `executable_ready=False` and rejects foreign/stale comparisons and bundles.
