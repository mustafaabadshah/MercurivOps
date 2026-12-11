# Runbook: CI/CD Pipeline Generation (`CI-01`)

1. **Connect & Index:** Select an authorized repository and verify `commit` SHA is indexed (`needs_index=false`).
2. **Investigate:** Invoke `inspect_repository_stack` and `retrieve_repository_evidence` to identify languages, manifests, test commands, and existing `.github/workflows/`.
3. **Plan:** Call `draft_governed_plan` in `plan` mode; review proposed workflow files, least-privilege `permissions: contents: read`, and risk level (`R2`).
4. **Approve & Execute:** Owner approves the plan digest; `execute_governed_plan_step` atomically claims the digest and creates a dedicated branch + PR via `github.create_branch_and_pr`.
5. **Verify:** Run `github.verify_pr_and_runs` to confirm the PR exists and GitHub Actions workflow passes on the PR head commit.
