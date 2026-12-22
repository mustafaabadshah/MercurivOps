# MercurivOps product recovery

> **Reconciliation (2026-12-15):** This document is retained as the M63/M63.1 recovery audit. Later work supersedes its open items: architecture **v4.1** ([ADR-030](../architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md)) is current; `USER`/`PROJECT`/`ORGANIZATION` connection sharing is implemented; local PostgreSQL qualification executed extensively (R1.1/R1.2/P3 batches; P3 reconciled **631 passed, 9 skipped, 0 failed** across 120 files from 7 batches, not one uninterrupted run); P3-L recorded functional live staging evidence at `5ab1ded` (staging run `49274835764`, production still external); P1/P2/P3/P3.1/P3.2 are locally verified, and P4/P5/stabilization work has since occurred with their own open gates ([CURRENT](../CURRENT.md), [ROADMAP](../milestones/ROADMAP.md)). Repository now has commits on `main` (`a7a3ef7`, sanitized recovery baseline) and `codex/product-recovery` (HEAD `b66fb1f5f1cb1152894b1e12375286ce18e3da52`, 41 commits, clean tree), still **no remote**; hosted CI has not run. Original verification tables, dates, evidence and pending-gate wording below remain historical records of their original source and time.

## Product direction

MercurivOps is a chat-first engineering workspace. Users bring an objective, a project, or an authorized account. The agent chooses whether to answer directly, inspect source, research, plan, or request an action. The platform validates identity, scope, approval and execution independently. A receipt and independent observation support verified outcomes.

Chat, Projects, Connections, Knowledge and Settings organize the shared web and desktop application. Chat history keeps earlier work accessible across sessions. Operational details belong with the conversation or project that produced them.

## M63 and M63.1 audit

| Area | Decision | Current source and gap |
| --- | --- | --- |
| Web and Tauri | Keep shared WorkspaceApp | Native email sessions use the scoped transport. Native evidence must identify the exact rebuilt executable and shared source. |
| Agent and operators | Keep Deep Agents, LangGraph, the connector gateway and independent workers | Current deterministic fixtures exercise scoped capabilities. Hosted-model decisions and deployment on live systems remain separate validation. |
| Engineering services | Keep and expose on demand | Requirements, architecture, cost and artifact services can support complex work. Simple chat should stay on its lightweight path. |
| Conversation storage | Make accepted prompts durable and add history paging | The sidebar still provides a short recent list. The history and transcript APIs provide the remaining records without expanding model context. |
| Account authority | Enforce the owner grant at use time | Derived grants now depend on current owner authority. A unified OAuth exchange, guided cross-project share management and full provider authorization coverage remain local implementation work. |
| Connection status | Distinguish setup from verification | A configured account stays visible while verification is pending. The directory uses recorded evidence for the verified count. |
| Upgrade orchestration | Reuse compatible schema preparation across process entry points | HTTP startup and the independent worker run the same preparation. A versioned commercial migration strategy and PostgreSQL validation remain open. |
| Milestone progression | Pause M64 | Product recovery is the active priority. Historical M63 and M63.1 evidence remains available under the test source that produced it. |

The local recovery baseline is commit `a7a3ef7` on `main`. Recovery work is on `codex/product-recovery`. The repository has no configured remote. Ownership of the appropriate GitHub destination remains unresolved because the project references an internship assignment.

Seven of the twelve recorded M63.1 source hashes differed from the initial recovery checkout. The [historical M63.1 report](../milestones/M63_1_FINAL_ACCEPTANCE_REPORT.md) remains a record of its original run. The checks below establish the recovery checkout's status.

Architecture and security review remain pending for provider OAuth and identity lifecycle, database rollout, production worker isolation, and provider sharing. Existing [architecture v3.1](../architecture/ARCHITECTURE_V3_1.md), [trust boundaries](../security/THREAT_MODEL.md), and [roadmap](../milestones/ROADMAP.md) remain the reference for those reviews.

## Recovery verification

| Check | Result and scope |
| --- | --- |
| Full backend regression | 390 passed and 1 skipped in 715.14 seconds from a disposable copy of the recovery source. The PostgreSQL integration URL was unavailable. |
| Focused backend checks | 76 passed across chat history, grants, connectors, cloud governance, and native authentication. A subsequent worker-focused run passed 27 tests and included an upgrade of a legacy SQLite database. These runs overlap. |
| Frontend checks | Next.js type check and production build passed. The client unit suite passed 8 tests. The final mocked browser suite passed 6 tests. |
| Controlled web workflows | 30 workspace journeys and 1 Mage journey passed using Next.js, FastAPI and Edge with controlled provider operations. The persisted chat and history journey passed again on the final chat implementation. |
| Controlled native workflow | Built and launched the Windows Tauri executable. The native bridge, registration, restart, role and connection scope, approval, independent worker, receipt, revocation, keyboard navigation and both viewport checks passed. Executable SHA-256 `7f64aaf60d51e79763c9f979642a17a5b1241a3000e81b9e997ea34c321385b8`. |
| Static and prototype checks | Ruff, dependency consistency, `python -m py_compile server.py`, and `node --check web/app.js` passed. |

Local execution logs and native screenshots are stored in `artifacts/product-recovery/m63-audit/`. The current evidence covers the corrections and the controlled native lifecycle. Full web/native visual parity and the broader M63.1 authorization and product gates remain open. Hosted providers, live external mutations, production database rollout, a signed desktop release, commercial acceptance and M64 entry remain pending.

## Shared product rebuild

The shared shell follows the supplied MercurivOps mockups, with a compact sidebar, searchable history, account menu and centered composer. A single **Connectors** destination houses the two-column **Discover** directory, **Connected** accounts, and the custom app setup. Web and Windows render the same workspace components and styles.

Chat shows the outgoing prompt and the current stage during streaming. Suggestions can open evidence or draft a follow-up for the user to send. When the API reports a pending operation, Chat shows a review prompt that opens the exact change, scope or pipeline card. The explicit approval control on that card continues to use the existing approval endpoint.

GitHub and GitLab.com authorization routes use server-side PKCE and require an approved platform registration. The exact scopes, setup and migration are in [Connected account authorization](../architecture/ACCOUNT_AUTHORIZATION.md). Local screenshots and execution logs are stored in `artifacts/product-recovery/svg-ui/`.

| Rebuild check | Result and scope |
| --- | --- |
| Web and phone layouts | Next.js type check and production build passed. Seven mocked browser journeys covered navigation, saved conversations, themes, and composer behavior. |
| Controlled web integration | Passed 30 workspace journeys across the main run and the six-case cloud rerun, plus the Mage and account authorization journeys. The latter verified the actual FastAPI callback, connected status, GitLab membership-project reads from Chat, and local disconnect. |
| Focused API regression | 14 tests passed, including the verified token exchange, callback replay prevention, tenant isolation, refresh, GitLab tool exclusion, and the versioned SQLite migration. |
| Native and comparison | Built the Windows Tauri app and exercised native authentication, the shared sidebar, keyboard use, approvals, worker execution, restart, and revocation. Captured matched shared surfaces in `native-final/` and `web-parity/`. The native opener allowlist passed its Rust test. |

Live provider consent and operation tests, PostgreSQL migration execution, broader provider OAuth coverage, and M63/M63.1 acceptance are pending. M64 has not started.
