# MercurivOps M40.3 execution report

**Verdict** — `M40_3_FRONTEND_REBUILT_CONNECTOR_COMPLETION_REQUIRED`  
**M41 readiness** — Gated. Internship and commercial coverage remain accounted for in their existing records.

## Baseline and corrections

The starting checkout had no Git HEAD and included local work. The M40.2 report recorded 111 passing backend tests, one PostgreSQL skip, a single active workspace page, and separate GitHub inventory and stored knowledge connectors. This run preserved the checkout and used disposable databases for verification.

The regression suite covers the M40.2 SDK scope limits, portable path validation, isolated syntax subprocess, explicit Local Agent directory consent, project-specific history, private knowledge evidence, and SQLite checkpoint configuration. The cloud deployment history now maps historical rollback claims to an unverified status on the deployment endpoint. Device listings report the actual device state. The execution UI now reads existing plans using GET. Browser verification waits for a stored conversation before reloading, and the isolated test runner retries transient Windows database file locks during cleanup.

## Frontend

`apps/web/app/page.tsx` now mounts a chat-first workspace. A shared shell and scoped views own navigation, sign-in, project selection, chat, and settings. The previous page body and workspace stylesheet were replaced in place. Shared Markdown, plan, connector, model, and operations panels remain in use. The standalone prototype remains available.

| Address | View and capabilities |
| --- | --- |
| `/` | Email sign-in and registration, GitHub OAuth, workspace selection, new chat, streamed responses, evidence and run activity |
| `/?conversation=<id>` | Owner-scoped recent conversation with its original project context |
| `/?view=repositories` | Projects, URL onboarding, GitHub link and index status, source and graph details, project chat |
| `/?view=plans` | Repository plans, approval, step results and cancellation |
| `/?view=integrations` | Connector catalogue, GitHub and Knowledge activation and revocation, Local Agent inventory and recorded snapshots, model and research providers |
| `/?view=knowledge` | Stored technology search, excerpts and evidence freshness |
| `/?view=operations` | Existing operational controls and schedules |
| `/?view=settings` | Appearance, workspace and model management, infrastructure, audit and security controls |

New conversations use additive storage. Legacy history remains accessible through Earlier messages. The shortlist of remaining frontend interactions includes dedicated Local Agent grant management, complete execution and reconciliation views, knowledge refresh controls, and full keyboard and visual parity across every retained panel.

Ten captures came from browser tests using the production app and a disposable FastAPI database. Representative views are [desktop chat](../../artifacts/m40_3/ui/new-chat.png), [mobile navigation](../../artifacts/m40_3/ui/mobile-navigation.png), [connections](../../artifacts/m40_3/ui/connections.png), [dark settings](../../artifacts/m40_3/ui/settings-dark.png), and the [engineering scenario](../../artifacts/m40_3/ui/engineering-scenario.png).

## Connector framework and agent

The first-party contract and SDK primitives support versioned registration, typed input and output, declared permission, risk and response bounds. The shared gateway checks action policy, permissions, deadline, result shape and credential patterns before returning. Each read path binds the target and rechecks its scope. GitHub evidence records the indexed commit, and Local Agent snapshot evidence records the completed operation ID. The deadline prevents release of a late result. The instance API exposes a common connection shape for all three families, with an opt-in parameter for existing clients.

| Adapter | Verified local path | Instance state |
| --- | --- | --- |
| GitHub | Current grant and commit-pinned inventory, enable, revoke and reconnect availability | Existing persisted installation-backed instance |
| Knowledge | Workspace-scoped evidence search with source and freshness metadata | Owner-managed enable and revoke settings persist across restart |
| Local Agent | Enrolled device inventory and recorded, consent-scoped project file list; device and directory revocation | Existing enrollment and grants exposed through the common instance view |

The real Deep Agents runtime discovers server-offered read capabilities and invokes them with strictly validated arguments. The connector policy owns the resource binding. The browser engineering scenario used a commit-pinned CI workflow, invoked the GitHub and knowledge adapters, and displayed pipeline alternatives with unknown costs. The API test verified scoped knowledge in the response and audit log. GitHub discovery uses current local eligibility, and invocation verifies the installation grant. Browser tests verified that revoked GitHub and Knowledge capabilities disappeared from discovery and that explicit invocations were blocked.

Generic provisioning across connector types, complete configuration and health hooks, research adapter integration, a governed mutation dispatcher and broader runtime offers remain open. Existing authorized mutation workflows retain their approval paths.

## Verification

| Check | Evidence |
| --- | --- |
| Python dependencies | `pip check` passed |
| Backend lint | Ruff passed on foundation, tests, services, SDK, CLI, lab and prototype |
| Backend regression | 116 passed and one PostgreSQL test skipped on disposable SQLite |
| Prototype | Python compile and JavaScript syntax checks passed |
| Frontend | TypeScript and the Next.js production build passed |
| Edge fixtures | Three passed. Two backend cases were gated to the integration script |
| Browser layout | System preference, explicit dark persistence, keyboard and focus checks, and no document overflow at 1440 × 900, 1280 × 800, 768 × 1024, and 390 × 844 |
| Edge with FastAPI | Two passed on disposable SQLite using scripted external responses |

Provider retry, cooldown, key separation and call budgets are covered locally. Live provider performance, live GitHub reads and writes, PostgreSQL, Docker builds, remote-device operation, cloud and Kubernetes lab validation, and production execution isolation remain outstanding. The Docker engine named pipe, PostgreSQL integration URL and Kubernetes context were unavailable.

## Acceptance gates

| Gate | Status | Evidence still required |
| --- | --- | --- |
| A · Frontend replacement | Rebuilt and locally verified | Complete interaction parity on retained and requested workflows |
| B · Universal connectors | Partial | Generic provisioning and SDK hooks, governed mutations, and broader adapter coverage |
| C · Deep Agents discovery | Partial | Revocation during an agent turn and independent extension of the offered instance set |
| D · Security and regression | Local regressions passed | Complete milestone security matrix and external validation |

Core implementation files are the workspace view modules, workspace API client, active page and stylesheet, conversation storage and API in `foundation/store.py` and `foundation/app.py`, the connector gateway and Local Agent adapter, and the Deep Agents tool wrapper. Tests cover those changes under `tests/` and `apps/web/tests/`. See the [migration and verification evidence](../../artifacts/m40_3/evidence.json) and [continuation ledger](../../artifacts/m40_3/progress.json) for the observed results and outstanding checks.
