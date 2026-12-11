# M51 Entry Readiness — Jenkins Integration

**Readiness Decision:** `M51_LOCAL_IMPLEMENTATION_READY_M50_LIVE_GATE_OPEN`

## Handoff Contract (`m51.handoff.v1`)
`export_m51_handoff` in `foundation/v3/github_engineering.py` (exposed via `GET /workspaces/{workspace_id}/projects/{project_id}/github/m51-handoff`) exports:
- Workspace, project, and GitHub repository binding
- `github_connector_maturity`: `T4_LOCAL_VERIFIED`
- `supported_github_operations`: all 16 typed GitHub operations
- `required_jenkins_capabilities`: `jenkins.auth.scoped_api_token`, `jenkins.job.discover`, `jenkins.build.inspect`, `jenkins.build.trigger_governed`, `jenkins.build.stop_governed`, `jenkins.logs.bounded_redacted`, `jenkins.effect.independent_verify`
- Preserved `external_blockers` (M50 live GitHub/Actions gates remain explicitly open until authorized live execution).
