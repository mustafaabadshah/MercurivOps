# MercurivOps M40.4 execution report

**Verdict** — `M40_4_PARTIAL_CONNECTOR_COMPLETION`  
**M41 readiness** — Gated by the shared mutation gateway, provisioning and discovery acceptance.

## Starting point

M40.3 had a rebuilt workspace, three connector families, a bounded shared read gateway and scripted Deep Agents discovery for GitHub and Knowledge. The previous run reported 116 passing backend tests, one PostgreSQL skip, and five passing browser tests. The local checkout was on master with no Git HEAD. Verification used disposable SQLite data.

## Implemented and checked

- The common connector API retrieves a workspace-visible connection by connector and target. Owner-only actions use the existing GitHub and Knowledge connect and revoke flows and the existing Local Agent revoke flow. Local Agent reconnection requires enrollment. The API reuses existing persisted records and does not expose credential material.
- Knowledge revocation now governs the direct evidence API and legacy Deep Agents search and graph tools as well as the registered connector. Public-document research uses public sources and shared cache. Administrative refresh and ingestion keep separate authorization. Restart and workspace-isolation checks cover persisted revocation.
- Local Agent dispatch uses a conditional claim, holds queued mutations during safe mode, and skips operations with a revoked or expired grant. Identical terminal results are accepted as retries, and conflicting results are rejected. The existing M36 regression still exercises a real patch and independent verification on a trusted disposable project using its existing worker channel.
- Connections uses the common lifecycle route for Knowledge. Saved chat links load owner-scoped metadata even when the conversation is outside Recent chats.

## Acceptance gates

| Gate | Status | Remaining work |
| --- | --- | --- |
| A · Provisioning | PARTIAL | Generic configuration validation, creation for new adapter types and active health verification |
| B · Shared gateway | PARTIAL | Exact approval binding, approved mutation dispatch, durable effect accounting and reconciliation |
| C · SDK and dynamic discovery | PARTIAL | First-party SDK lifecycle and independently registered adapter acceptance, including Local Agent discovery |
| D · Frontend parity | PARTIAL | Generic provisioning, full approval and reconciliation screens, and remaining legacy interactions |
| E · Security and regression | PARTIAL | Complete mutation security matrix and external validation |

## Verification

The full backend regression passed 116 tests and skipped one PostgreSQL case. Ten focused backend tests passed after the final conversation and agent changes. Ruff, TypeScript, the Next.js production build, dependency checks, and prototype syntax checks passed. All three fixture and two FastAPI Edge tests passed. The FastAPI rerun waited for both plan results to persist before asserting on them. The model and GitHub responses used local scripted fixtures.

The M36 patch regression provides local engine evidence. Shared gateway mutation evidence is pending. Live GitHub writes, live model-driven connector actions, cloud deployment, cross-machine Local Agent, production isolation, PostgreSQL and Docker remain unverified in M40.4. The PostgreSQL test URL was unavailable. No M41 or MCP implementation was started. The original 75 internship cases and D1–D8 deliverables and commercial roadmap retain their existing accounting.

Core edits are in `foundation/app.py`, `foundation/agent_runtime/tool_adapter.py`, the workspace view and conversation hook, and the updated API and browser tests. See the [baseline](../../artifacts/m40_4/baseline.json), [verification evidence](../../artifacts/m40_4/evidence.json), and [continuation ledger](../../artifacts/m40_4/progress.json).
