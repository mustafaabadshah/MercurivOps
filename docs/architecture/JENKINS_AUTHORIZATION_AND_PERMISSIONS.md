# Jenkins Authorization & Permissions (M51)

## Least-Privilege Permission Matrix
`JENKINS_PERMISSION_MATRIX` in `foundation/v3/jenkins_connector.py` maps each operation to minimum Jenkins permissions:
- Read-only (`R0`, `approval="none"`): `jenkins.controller.inspect` (`Overall/Read`), `jenkins.jobs.list`, `jenkins.job.inspect`, `jenkins.job.parameters`, `jenkins.builds.list`, `jenkins.builds.inspect`, `jenkins.builds.logs`, `jenkins.builds.tests`, `jenkins.builds.artifacts`, `jenkins.queue.inspect`, `jenkins.pipeline.validate`, `jenkins.failure.triage` (`Job/Read`).
- Governed mutations (`R2`, `approval="step"`, `owner` only): `jenkins.build.schedule` (`Job/Build`), `jenkins.queue.cancel` (`Job/Cancel`), `jenkins.build.stop` (`Job/Cancel`).

## Canonical M40 Approval & Blocked Operations
- `issue_jenkins_approval` enforces `actor_role in {"owner", "admin"}` and rejects agent self-approval (`actor_id.startswith("agent:")` or `"model"`).
- `JenkinsExecutionEngine` enforces `foundation.policy.evaluate`, `kill_switch_state`, `revoked`, and durable atomic DB claims (`UPDATE jenkins_proposals SET status = 'EXECUTING' WHERE id = :id AND status = 'APPROVED'`).
- `JENKINS_BLOCKED_OPERATIONS`: `script_console`, `install_plugin`, `modify_credentials`, `disable_security`, `delete_job`, `delete_build_history`.
