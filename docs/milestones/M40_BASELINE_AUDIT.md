# M40 baseline audit

## Repository and runtime

- The Windows workspace is `E:\MM Office\MercurivOps`. Git reports branch `master` with no HEAD commit and an untracked worktree. There is no commit against which to compare file changes.
- The supported existing agent interpreter is `.venv-agent\Scripts\python.exe`. Its `pip check` passes. Default Python cannot import the current API because it lacks `langchain_openai`.
- The pre-M40 suite using that environment returned 97 passed, one failed and one skipped. The failed M37 test used a real GitHub URL during a regression test and onboarding returned HTTP 502. In a separate run, the five M39 tests passed. Ruff in the agent environment and frontend TypeScript passed.
- The web app and API were offline during the preceding review. The root README still describes the standalone prototype. The API image installs only the phase-one dependencies, while the current API imports the agent runtime.

## Integration and UI inventory

| Existing surface | Evidence and M40 implication |
| --- | --- |
| GitHub and plans | Scoped GitHub App reads, protected approval and PR routes, independent verification endpoint. Historical write round trip remains unverified. Preserve the enforcement path during migration. |
| Local Agent | Enrollment and directory grants, governed terminal and workspace validation. Keep authority on the server and the enrolled device. |
| Cloud and MCP | Cloud connection and deployment records, read/draft operations and MCP registrations. A registration or local status update does not prove a live connection or operation. |
| Capability and policy | `foundation/v3/capability_registry.py` contains descriptive maturity records. `foundation/tools.py` and `foundation/policy.py` make separate invocation decisions. Neither is a universal connector execution gateway. |
| Projects and knowledge | URL onboarding, persistent project and technology records, retrieval and refresh jobs. M39 worker fixtures do not establish unattended scheduling. |
| Client surfaces | Next.js root workspace and dedicated CI review, model, cloud, readiness and ecosystem components. `web/` is a separate standalone prototype. Preserve its files and current workflows until parity is demonstrated. |

## M39 follow-through

The checked-in M39 evidence includes a baseline and automated tests. The reported 436.52-second live duration comes from the supplied brief and has not been reproduced. Before M40 changes, retries wrapped the whole graph and the provider SDK also retried individual calls. The 15-second guard tracked only outer backoff sleep. It did not cap model duration, nested requests, or the run itself. The resume path bypassed the outer guard.

The production safe-fetch path pins validated addresses through private HTTPX/httpcore transport attributes. Dependency upgrades therefore need a socket-binding regression check. Database schema creation and the existing column repair helper need upgrade validation on disposable prior-schema databases. External PostgreSQL, autonomous scheduling, live TLS checks and live provider timing remain open.
