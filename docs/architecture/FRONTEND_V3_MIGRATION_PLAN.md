# Frontend v3 migration · M40 partial

The active frontend is the Next.js App Router workspace. The standalone prototype stays intact. The current production route is `/`, with workspace views selected within the shell.

| Group | Current functional views |
| --- | --- |
| Workspace | Chat, Overview, Projects & Repositories, Plans & Approvals |
| Operations | Infrastructure, Operations & Usage, Evaluations & Audit |
| Administration | Connections, Ecosystem & API, Settings |

Connections uses the typed connector catalog, saved GitHub connector instances and inventory operation alongside existing model settings. Workspace owners can enable, revoke and reconnect inventory. The view displays the most recent verification timestamp and clears displayed inventory on revocation. Settings offers System, Light and Dark themes. The navigation has a skip link, current-view labeling and responsive grouping. Chat initiation and the current SSE contract are preserved.

The Playwright suite uses an installed Chromium-family browser and endpoint fixtures. Coverage includes streaming chat, enabling and revoking a connector, checking revoked state after reload, requesting a connector inventory, keyboard activation of Settings at a phone viewport, theme persistence and viewport overflow. Run `npm run build` and `npm run test:e2e` from `apps/web`. On Windows the default browser is the installed Edge. Override it with `PLAYWRIGHT_BROWSER_CHANNEL` if appropriate.

Remaining work includes separate application routes and contextual panels, full legacy interaction parity, deterministic approval and execution tests, comprehensive accessibility and visual validation, and eventual cleanup after parity is demonstrated.

M40.2 added view URLs, explicit project context, and a Knowledge surface. The backend-integrated Playwright command is `npm run test:integration` after a production build. It uses temporary SQLite and scripted GitHub and model responses. Its covered execution is an approved two-step read-only review.
## M40.4 verification additions

The Knowledge controls in Connections use the common instance action route. Saved conversation links request authorized conversation metadata if the conversation falls outside Recent chats.

## M40.7 verification

The active workspace exposes catalog-driven project connector provisioning, approved directory selection, project source switching, exact owner approval and stored patch evidence in a saved conversation. Backend-integrated Edge exercised the real approval endpoint and a separate Local Agent worker with scripted orchestration and trusted fixture files. Separate command output in saved conversations and full parity coverage remain open. [Current parity matrix](../../artifacts/m40_7/frontend_parity.json) · [Execution report](../milestones/M40_7_FINAL_EXECUTION_REPORT.md)

## M40.7.1

The existing owner-only Local Agent command route accepts a saved project conversation and a matching disposable workspace preparation receipt. Chat and Executions display the recorded command receipt while the device and directory grant remain eligible. Knowledge displays the latest persisted source freshness and the refresh job outcome. Executions can cancel eligible local repository plans through their existing plan records. [M40.7.1 parity matrix](../../artifacts/m40_7_1/frontend_parity.json)

