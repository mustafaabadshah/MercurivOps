# M63.1 Final Report — Account-First Connectors, Chat Tools and Shared Product UX

> **Historical reconciliation (2026-12-15):** Retained as the historical 2026-12-11 M63.1 report; M63.1 remains `M63_1_PARTIAL_IMPLEMENTATION` / **not accepted** as a historical gate, and product recovery moved on to P1–P3 (locally verified; see [CURRENT](../CURRENT.md) and [ROADMAP](ROADMAP.md)). Correction to historical statements below: commits now exist on `main` (`a7a3ef7`, 2026-12-11 sanitized recovery baseline) and `codex/product-recovery` (HEAD `b66fb1f5f1cb1152894b1e12375286ce18e3da52`, 41 commits, clean tree), but there is still **no configured remote** and the exact pre-M63.1 tree remains unrecoverable. Shared/`USER`/`PROJECT`/`ORGANIZATION` sharing was subsequently implemented, and the packaged native app was rebuilt in P1–P3 evidence. Original text, evidence, hashes and verdict below are preserved as historical.

Date: 2026-12-11
Workspace: `E:\MM Office\MercurivOps`
Verdict: `M63_1_PARTIAL_IMPLEMENTATION`
M64: `M64_ENTRY_BLOCKED_BY_M63_1_LOCAL_DEFECT`

This report records actual execution only. `PASS` means a command or journey ran on the stated source. Unrun or incomplete work is marked `PARTIAL` or `NOT RUN`.

## 1. Corrections applied

### A. Advanced connector setup no longer dominates the page

- `Connections` is directory-first: `Connected accounts`, then `Discover connectors`.
- Legacy/advanced surfaces (repository inventory, project connectors, stored knowledge, local agents, model routing, self-service v3.1, custom MCP onboarding, research catalogue, project provisioning) are inside a collapsed `Advanced settings` panel rendered on demand.
- Cloud/Azure/GCP/Kubernetes/Mage configuration panels moved behind a collapsed `Advanced provider setup` panel on the Connections view.
- All existing capabilities are preserved; none were deleted to simplify the main page.

### B. Account-first setup replaces mandatory project-first setup for personal accounts

- Direct providers (GitHub, GitLab, Jenkins, Azure DevOps, container registry, SSH, local agent, custom MCP) use the v3.1 connection contract with:
  - `Personal` scope by default and **no project required**;
  - `Project` / `Organization` scope only when explicitly selected, with a project then required.
- Provider/project-bound connectors still require a project because the provider genuinely requires project configuration.
- The main directory has no repeated provider project selectors.
- Credentials are transient in the form and stored through `UniversalCredentialBroker`; no raw credentials are placed in model context.

### C. M63 and M63.1 evidence are reconciled, not merged

- M63 A–L remain historical passes.
- M63 Gate M was **not** retroactively claimed. M63.1 changed shared frontend source, and this repository has no commits/remotes, so the exact M63 tree cannot be recovered.
- Current-source web screenshots were captured; the native executable was **not** rebuilt, so native parity remains open (see §5).

## 2. Functional Chat Tools

Added `apps/web/components/workspace/chat-tools.tsx` and wired it into the shared `ChatView`:

- Compact `Tools` control in the composer toolbar with connected-tool count.
- Shows connected/authorized accounts; explicit account selection where multiple accounts exist; per-conversation enable/exclude.
- Persists per-conversation selections and exclusions in local storage.
- Sends authoritative request fields: existing `aws/azure/gcp/kube_connection_id` plus new `exclude_connection_ids`.
- Links to connection management; empty/ambiguous states are explicit.

Backend contract:

- `ChatInput` and `AgentRunInput` accept `exclude_connection_ids`.
- `agent_connector_reads` filters AWS/Azure/GCP/Kubernetes/Mage candidates by the exclusion set.
- A client selection or exclusion never grants authority: the backend still verifies session, membership, control state, connection ownership and resource grants before discovery/invocation.

Tests: `tests/test_m63_1_chat_tools.py` — 2 passed. Mocked browser test `selects and excludes a connected tool for a conversation` — passed (included in the 5 mocked passes).

## 3. Account ownership and isolation

- Personal connections are visible only to their owner; project-scope connections are visible to workspace members.
- Non-owner revoke/rotate requests are denied (403/404).
- Revocation marks the connection and its grants revoked.
- Tests: `tests/test_m63_1_account_first.py` — 1 passed.

Not implemented: explicit cross-project sharing of one personal account with runtime execution by another authorized member. Project/cloud connectors remain owner-only and fail closed. This is recorded as an open local defect, not claimed as passing.

## 4. Verification results (actual)

| Check | Command | Result |
| --- | --- | --- |
| Backend acceptance | `.\scripts\verify.ps1 -Mode acceptance -LogDir artifacts/m63-1` | **363 passed, 1 skipped**, 763.82s |
| Preflight | `.\scripts\verify.ps1 -Mode preflight -LogDir artifacts/m63-1` | Ruff PASS, `py_compile` PASS, `node --check web/app.js` PASS, `tsc` PASS |
| Web build | `npm --prefix apps/web run build` | PASS |
| Shared client | `node --test apps/web/lib/client.test.ts` | 6 passed |
| Mocked Playwright | `npm --prefix apps/web run test:e2e` | 5 passed, 31 skipped |
| Integrated Playwright | `npm --prefix apps/web run test:integration` | 30 passed (backend-workspace) + 1 passed (Mage) |
| Chat exclusion contract | `pytest tests/test_m63_1_chat_tools.py` | 2 passed |
| Account isolation | `pytest tests/test_m63_1_account_first.py` | 1 passed |

Evidence files:

- `artifacts/m63-1/acceptance_pytest.log`
- `artifacts/m63-1/preflight_ruff.log`, `preflight_tsc.log`
- `artifacts/m63-1/integrated-final.log`
- `artifacts/m63-1/final_source_manifest.json` (12 hashed files)
- `artifacts/m63/parity-current/` (current-source web screenshots)

Note: the integrated runner shards a single spec file; Playwright runs the file in shard 1 and Mage separately. The observed total is 31 integrated scenarios, matching the configured suite.

## 5. Gate status

| Gate | Status | Notes |
| --- | --- | --- |
| A Architecture audit | PASS | Endpoint/ownership/runtime audit performed |
| B Account ownership/scope | PARTIAL | Personal/project scope + isolation done; cross-member sharing execution open |
| C Provider authorization | PARTIAL | Broker lifecycle + rotate/revoke/reconnect; live OAuth registration external |
| D Directory + guided setup | PASS | Directory-first with contextual advanced settings |
| E Connected-account management | PASS | Manage/Disconnect/Reconnect/Rotate/Refresh on real records |
| F Chat Tools | PASS | Explicit selection + exclusion affect runtime discovery |
| G Governed execution | PASS | Mage/MCP/cloud/M61 journeys green |
| H Premium shared UX | PARTIAL | Connections + Chat refined; full shell/Projects/Executions/Settings pass open |
| I Web/native parity | PARTIAL | Current web captured; native not rebuilt/re-run |
| J Isolation/revocation | PARTIAL | Privacy/denial/revocation tested; cross-member sharing open |
| K Final regression | PASS | Counts in §4 |

M63 Gate M remains `PARTIAL`; M63 is **not accepted**.
M63.1 is **not accepted** because gates B, C, H, I and J are not fully closed.

## 6. Source and executable

- Changed web/backend source and tests are listed with SHA-256 in `artifacts/m63-1/final_source_manifest.json`.
- The native executable predates the M63.1 frontend changes; no executable hash is offered as evidence for the redesigned UI.
- No Git mutations, destructive rollbacks, external deployments, new hosting, or credential exposure occurred.

## 7. Remaining work to close M63.1 / unblock M64

1. Implement and test explicit cross-project account sharing with authorized cross-member runtime execution; keep fail-closed defaults.
2. Complete the premium UX pass across shell, Projects, Executions and Settings.
3. Rebuild the Tauri executable from current source; run the redesigned native Connections/Chat journey; capture matched web/native screenshots and update the parity matrix.
4. Reconcile M63 Gate M against the rebuilt native app (or continue to document supersession explicitly).
5. Re-run the complete regression after those changes.

Until then M63.1 remains `M63_1_PARTIAL_IMPLEMENTATION` and M64 remains blocked.
