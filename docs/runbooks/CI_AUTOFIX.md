# Runbook: CI Auto-Fix Pull Request (`CI-03`)

1. **Diagnosis Prerequisite:** Start only from a verified `CI-02` root cause.
2. **Bounded Patch & Local Validation:** Generate minimal corrective patch and validate syntax/tests locally (`ruff`, `pytest`, `tsc`).
3. **Governed Approval:** Obtain owner approval for the plan digest; enforce atomic consumption (`try_consume_plan_digest`).
4. **Publish & Re-Verify:** Push patch to the authorized fix branch/PR and verify via `github.verify_pr_and_runs` that the previously failing check now passes on the **new** commit SHA (never trusting stale commit runs).
