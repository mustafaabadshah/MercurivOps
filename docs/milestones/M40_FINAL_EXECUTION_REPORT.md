# M40 execution report

**Verdict** — `M40_PARTIAL_CONNECTOR_AND_FRONTEND_IMPLEMENTATION`.

## Delivered

- Recorded the current [baseline](M40_BASELINE_AUDIT.md) and updated contributor instructions.
- Replaced the regression suite's live GitHub dependency for M37 onboarding with an HTTP fixture. Added a disposable SQLite test that applies the existing column upgrade twice and preserves existing values.
- Moved retries to individual model calls, disabled SDK retry stacking, and shared call, tool, delegation, backoff and deadline-start limits across the supervisor and named specialists. The private HTTPX transport binding now fails closed when it cannot be installed.
- Added versioned connector and operation contracts with strict schemas. Migrated one GitHub snapshot inventory read through current workspace and repository authorization, policy, freshness validation and audit.
- Added persistent GitHub inventory instances. Owners can enable, revoke and reconnect them. A fresh GitHub App grant is required for enable and reconnect, and credential values stay in the existing authentication store.
- Added a functional Connections panel, grouped workspace navigation and appearance settings to the current Next.js app. Preserved existing routes and the standalone prototype.
- Aligned API image and CI dependency installation with the existing agent packages. Updated the PostgreSQL CI environment variable and the dev script's database profile reporting.

## Verification

| Check | Observed result |
| --- | --- |
| Agent-environment pytest on local fixture databases | 103 passed, 1 skipped in 98.50 seconds. The expanded connection lifecycle test was rerun after adding installation-change and duplicate-connection assertions. |
| Configured Ruff on `foundation tests` | Passed |
| Frontend TypeScript and Next.js production build | Passed |
| Playwright on installed Edge | Two passed. Covered chat streaming, enabling, reading and revoking a connector, revocation after reload, keyboard activation, dark theme persistence and overflow at a phone viewport. API responses were fixtures. |
| PostgreSQL and Docker image | Not run. Docker daemon was unavailable. |
| Live model, GitHub writes and cloud operations | Not run. No live mutation or provider fees were incurred. |

See [machine-readable evidence](../../artifacts/m40/regression_results.json). Git had no HEAD commit, so a commit comparison could not establish file preservation. No commits, pushes or deployments were performed.

## Remaining acceptance gates

- **Connector framework:** Extend the lifecycle beyond GitHub inventory. Add an independently implemented SDK adapter, shared mutation gateway, agent discovery, external health evidence and live validation.
- **Frontend:** Complete replacement and verified parity across onboarding, Local Agent, project intelligence, knowledge, approvals, execution evidence and settings. Expand Playwright coverage and verify visual accessibility.
- **Reliability:** Persist remaining budget across resume and enforce token, cost and research limits. The current deadline gates new work and does not interrupt work already in progress. The historical 436.52-second provider run was not reproduced. Unattended worker scheduling and PostgreSQL migration need dedicated evidence.
- **Commercial and internship:** This local work does not advance external release gates or verified live internship coverage.
