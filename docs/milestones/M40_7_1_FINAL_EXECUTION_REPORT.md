# MercurivOps M40.7.1 execution report

**M40_7_1_M40_LOCAL_ACCEPTANCE_VERIFIED**

The starting M40.7 baseline was 125 backend tests passed, one PostgreSQL skip, and seven Edge tests passed. The remaining gate covered command evidence, Knowledge refresh, repository plan cancellation, Automations and Settings. [Starting evidence](../../artifacts/m40_7/evidence.json)

## Local Agent command evidence

The existing owner-only command queue accepts an optional conversation ID with the preparation receipt for a disposable workspace. The server checks the saved conversation against the directory grant and binds the exact worker request to its execution workspace. Commands continue through the existing Local Agent runner. The operation record retains the receipt, including start and completion timestamps, exit code, duration, stdout, stderr, timeout and truncation. The worker and backend redact credential-like output and cap retained output bytes.

Chat and Executions display command receipts independently of patch results. Both the conversation listing and the device operation API enforce current access before returning protected output. Disconnected devices can retain readable completed receipts while the operator and directory grant remain authorized. [Command evidence](../../artifacts/m40_7_1/command_evidence.json)

Edge exercised four actual commands using separate Local Agent worker processes. It observed exit codes 0 and 7, truncation, and a timeout. Stdout and stderr remained available after reload and an older-conversation deep link. The browser checked scope changes, revoked access and escaped output. The backend regression reopened the same SQLite records from a newly created application instance. [Captured command receipt](../../artifacts/m40_7_1/ui/persisted-command.png)

## Knowledge, repository plans and workspace administration

- Knowledge shows eligible sources, recorded freshness, job counts and the worker outcome. The browser scenario uses the existing scheduler and worker with a controlled source response. [Knowledge refresh](../../artifacts/m40_7_1/knowledge_refresh.json)
- Repository plans support author and owner cancellation of draft or approved plans using their existing records. Earlier step results stay visible. Completed plans return a conflict. [Plan cancellation](../../artifacts/m40_7_1/plan_cancellation.json)
- Automations exposes the existing rule creation, listing and saved status. The current API supports rule configuration. Operational automation execution and additional lifecycle actions remain outside the verified scope. [Automation parity](../../artifacts/m40_7_1/automations_parity.json)
- Settings and Connections cover workspace appearance, model credential configuration, Safe Mode and Emergency Halt. Emergency Halt displays the control-plane state, with worker acknowledgements unavailable in this view. [Settings parity](../../artifacts/m40_7_1/settings_parity.json)

## Acceptance

The backend collected 126 tests and passed 125. PostgreSQL skipped because its test URL was unavailable. Four follow-up terminal and restart checks passed. Edge passed four fixture tests and five FastAPI-integrated tests, including the existing patch scenario. Dependency checks, Ruff, legacy syntax, TypeScript and the Next.js production build passed. [Regression evidence](../../artifacts/m40_7_1/evidence.json) · [Patch regression](../../artifacts/m40_7_1/patch_regression.json)

**M41_READY_FOR_GOVERNED_LOCAL_MCP_IMPLEMENTATION** applies to reviewed, controlled servers and the existing local policy boundaries. Hosted models, live GitHub operations, production isolation and the remaining external prerequisites retain their recorded validation status.

See the [consolidated gate decision](M40_CONSOLIDATED_ACCEPTANCE.md), [final parity record](../../artifacts/m40_7_1/frontend_parity.json) and [external blocker matrix](../../artifacts/m40_7_1/external_blockers.json).
