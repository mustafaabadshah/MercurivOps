# R0 final report

**R0_AUDIT_PARTIAL_EVIDENCE_REQUIRED.** Preserve the shared customer workspace. Select targeted consolidation for owner review. Private-beta entry depends on production identity, live provider proof, PostgreSQL durability, isolation qualification, tenant data handling and operational ownership.

## Customer journey traces

API paths are relative to /api/v1. W means /workspaces/{workspace_id}; P means W/projects/{project_id}. Source ranges for the individual routes appear in [the source ledger](source-evidence.md). Controlled evidence is identified in [the verification record](12-verification-and-open-gates.md).

| Journey and entry point | API → authority, state, external actor | Outcome, failure and evidence |
|---|---|---|
| 1. Register from Login | /auth/register or native-session/register → scrypt local identity, User, Session, membership | Session and workspace; invalid credentials denied. Controlled packaged login |
| 2. Import from Projects | W/projects/onboard-url or W/repositories + /index → project/source or Repository/Document and current GitHub grant | Pinned index; missing/stale grant blocks repository chat. Source |
| 3. Connect account | W/account-authorization flow → session-bound AccountOAuthAttempt → provider callback, broker and owned link | Controlled GitLab identity; replay/expiry denied, live grant pending |
| 4. Discover capabilities in Chat | W/chat → agent_connector_reads → owner/grants, exclusion list and ToolRuntimeContext | Current scoped tools only; controlled disconnect removes GitLab tool |
| 5. Ask about repo/provider | W/chat → current_grant, commit-pinned documents or gitlab.account.projects.list and provider read | Commit evidence or project list; stale index denied. Controlled GitLab |
| 6. Propose change in Chat | W/chat → governed proposal callback, MageProposalRecord or LocalOperation | Draft pending exact review. Controlled native Mage |
| 7. Approve and enqueue | P/mage/executions/{proposal_id}/approve then /enqueue → authorized reviewer, exact envelope and MageOperationRecord | Popup opens review only. Explicit action changes state. Controlled |
| 8. Worker executes | Separate worker polls queued operation → conditional claim, renewed grant and broker lookup, external adapter | Revoked/invalid owner blocks dispatch; controlled independent process |
| 9. Verify outcome | Mage worker observation and reconciliation → receipt_json and operation state | Observed run identity or uncertain outcome; controlled native receipt |
| 10. Reload history | W/conversations/{id}/messages and /connector-receipts → owned conversation, messages and audit | Native restart restores scoped history; wrong owner denied. Controlled |
| 11. Disconnect | W/connections/v31/{id}/revoke or provider project revoke → scope, grants and broker | Future access denied, historical receipt retained; controlled web and native |
| 12. Windows session and work | Native transport → /auth/native-session → shared Chat, exact approval, worker and /auth/native-session DELETE | Reauthentication after restart; controlled packaged executable |
| 13. Paired machine executes | W/devices/enroll/start, /complete, device heartbeat/result → device, directory grants, LocalOperation and on-device state | Governed bounded execution/reconciliation; source and controlled patch. Fleet security open |
| 14. Tenant leaves service | No complete erasure/export journey identified across SQL, checkpoint files, vault and backups | NOT_VERIFIED. Design retention, authenticated deletion and restore-time handling before beta |

## Decisions for the product owner

Approve or revise the pilot audience and GitHub CI investigation as its first job. Choose whether read-only private beta has independent customer value before allowing writes. Set allowed model fallback, budget ownership, geography and data retention. Decide whether desktop is required for the first external pilot, who owns IdP/KMS and on-call, and which external accounts may be used for staging. Confirm credential rotation through the appropriate owner. Approve v4 after the checkpoint, model conformance and worker crash studies. No R1 development or commit is part of this review.

[Executive summary](00-executive-summary.md) · [Inventory](01-repository-and-capability-inventory.md) · [System](02-current-system-architecture.md) · [Agent](03-agent-runtime-and-model-architecture.md) · [Identity](04-identity-tenancy-and-connections.md) · [Data](05-data-and-memory-architecture.md) · [Execution](06-execution-and-governance.md) · [Clients](07-frontend-desktop-and-product-ux.md) · [Threats](08-security-threat-model.md) · [Infrastructure](09-production-infrastructure-and-reliability.md) · [Decisions](10-architecture-v4-decision-matrix.md) · [Roadmap](11-commercial-product-and-roadmap.md) · [Gates](12-verification-and-open-gates.md) · [Findings](findings.json)
