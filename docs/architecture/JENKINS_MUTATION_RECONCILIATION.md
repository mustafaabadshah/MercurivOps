# Jenkins Mutation Reconciliation & Durable Concurrency (M51)

## Durable Claims & Lost-Response Reconciliation
- **API Boundary (`foundation/app.py`)**: `execute_jenkins_proposal_endpoint` and `execute_github_proposal_endpoint` atomically claim `status = 'APPROVED' -> 'EXECUTING'` in SQLite and persist `JenkinsOperationRecord` / `GitHubOperationRecord` for durable idempotent replay.
- **Lost Trigger Response**: On `TimeoutError` / `httpx.ReadTimeout` during build trigger, `JenkinsExecutionEngine.schedule_build` records `RECONCILIATION_REQUIRED` without blindly retrying.
- **Config Drift Detection**: Before dispatch, `schedule_build` re-reads `config_fingerprint` and blocks execution if the job XML changed after approval.
- **Log Redaction & Triage**: `read_logs` uses `redact_ci_logs` and progressive `start` / `X-Text-Size` / `X-More-Data` bounds. `triage_jenkins_failure` keeps `confirmed_root_cause=None` until a corrective build is verified.
