# Proposed correction sequence

No migration is started. Changes require owner acceptance of this review and a separate implementation brief. Use one customer outcome per slice, explicit compatibility checks and an additive rollback path. Preserve user data, IDs, credentials, approval/receipt history and qualified R1.1/R1.2 guarantees.

| Component | Disposition | Target / preserved behavior | Migration, risk and acceptance |
|---|---|---|---|
| PostgreSQL/Alembic/checkpoint authority | RETAIN | Same application ownership and durable run protections | No new database; regression only for affected storage changes |
| Identity/current grants | RETAIN + CONSOLIDATE | One principal/current decision with explicit domain restrictions | Typed contexts replace repeated lookups only after denied/allowed parity; high security risk |
| Model resolution | REFACTOR | One protocol-aware factory, same requested/effective identity for direct and agent paths | Characterize each protocol; no fallback substitution; moderate/high scope; missing-key, native Anthropic and tool-capability contracts required |
| First-use readiness and projects | SIMPLIFY | Useful general chat, optional durable context, honest unsupported states | UI/API slice with no destructive schema change; medium scope; fresh-user setup/retry/history/security acceptance |
| Connector directory/accounts | SIMPLIFY + CONSOLIDATE | Reusable account/resources, current grants, supported catalog | One GitHub flow first, compatibility reads for legacy instances; high consent/mapping risk; reconnect/revoke/resource restrictions tested |
| Generic harness behavior | ADOPT framework capabilities | Native skills/context/delegation; deterministic policy outside model | Isolated experiment first, then feature-gated strategy; benchmark quality and scope; no unrestricted shell |
| Broad schemas/engine orchestration | SIMPLIFY | Relevant tools; validators, pricing and optional workflows retained | Bounded discovery with invocation revalidation; medium scope; unfamiliar task recovery plus no authority expansion |
| Provider operation lifecycles | CONSOLIDATE gradually | Durable exact-approved action and independent receipts | First read projection/attempt envelope, then one adapter. Existing IDs/table data retained; high migration risk; crash-state and stale-worker tests |
| Main app services | REFACTOR | Same API/runtime contracts | Extract coherent authority/service ports when touching a slice; no mass file move; import/caller analysis and affected API parity |
| Duplicate approval/artifact UI | CONSOLIDATE | One customer review/result contract with expandable provider diagnostics | Render existing envelopes through adapters; medium scope; digest/resource/expiry and accessible focus checks |
| Obsolete routes/handoff wrappers | INVESTIGATE then REMOVE only if proven | Existing consumers supported | Inventory actual clients first; deprecate/version before removal; no dead-code claim from naming alone |
| Planned connector cards | HIDE customer default | Internal roadmap and supported integrations retained | Reversible presentation change after approval; search/status/availability check |
| Hosted arbitrary code | DEFER / ADOPT qualified solution | No API-host shell; keep trusted local controls | Vendor/isolation review before execution; no new infrastructure in UI slice |
| Native distribution | RETAIN compatibility, DEFER broad launch | Shared UI/bridge/authentication restrictions preserved | Web-first qualification; native OIDC/signing/updater remain separate gates |
| Keys/identity/payments | ADOPT established components where qualified | Product-specific resource authority retained | Vendor/data/region/cost decision; no registration without approval |

```mermaid
flowchart LR
 Review[Owner decides scope] --> Characterize[Freeze contracts and small affected checks]
 Characterize --> Readiness[Model readiness and consistent conversation]
 Readiness --> Consent[One real account/resource journey]
 Consent --> Evaluate[Grounded investigation and draft benchmark]
 Evaluate --> Events[Truthful events / cancellation / budget]
 Events --> Operations[One recovered governed operation]
 Operations --> Release[Reproducible release candidate and pilot gates]
```

Sequence is dependency-driven, not a requirement to finish UI before critical security. Model entitlement, key protection and budgets must precede managed paid access. Dispatch must remain disabled for unqualified recovery/isolation. Keep current endpoint adapters during convergence; never dual-write approvals or add competing operation authority. For any data convergence, use expand/backfill/validate/consumer switch/retain rollback before eventual retirement.

Recommended next bounded implementation brief: expose current model readiness before the first message, provide a simple valid configuration route, preserve the original question across setup, and unify protocol-aware direct/agent resolution behind the existing API. Acceptance: fresh unconfigured user understands the blocker, explicitly chooses evidence mode or configures an authorized model, requests/effective identity match, no silent substitution or new credential exposure, history/reload and native compatibility retained. Live calls require a separately agreed budget. Do not include all provider/cloud/backend refactors in that brief.
