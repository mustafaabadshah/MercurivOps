# Customer outcomes and release sequence

**Pilot hypothesis:** an invited engineer connects GitHub, imports one repository, asks about CI, receives an answer with commit-pinned evidence and reviews a proposed change. A single approved change type can follow after its verification, cancellation and ambiguous-outcome gates pass. Scope and customer demand require owner confirmation.

| Phase | Customer outcome and dependencies | Security, operational and external acceptance | Exclusions / complexity |
|---|---|---|---|
| R0 discovery | Current-state evidence and architecture choices | Owner reviews risks, scope, retention and system boundaries | No implementation; medium |
| R1 internal alpha | Repeatable identity, workspace, durable runs and usage | Production identity evaluation, PostgreSQL upgrade/restore, cross-tenant denial, shared credential rotation, trace and cost reservation tests | Billing and extra providers deferred; high |
| R2 connected workspace | Invited team gets sourced GitHub CI answers and exact proposals | Genuine staged consent, expiry/revoke, source freshness, private repo read, stream recovery, one reviewed operation and independent receipt | Broad cloud writes deferred; high |
| R3 private beta | Customer completes journey unaided and can obtain support or removal | Isolated staging, signed desktop if distributed, threat review, load, backups, rollback, export/deletion, customer feedback and incident drill | No arbitrary hosted code or self-service paid signup; high |
| R4 expansion / paid beta | Validated teams obtain additional capabilities and accountable usage | Measured provider conformance, customer observability, audited billing reconciliation and spend caps, support and privacy terms | Marketplace and broad enterprise customizations deferred; high |
| R5 GA then enterprise | Predictable service, operational commitments and enterprise controls | SLO history, disaster recovery, onboarding/offboarding, security review, billing disputes and data lifecycle drills; enterprise adds SSO lifecycle and audit exports | Enterprise deployment options require demand; high |

Record tenant, effective provider/model, measured vs estimated tokens, retries, worker time, storage bytes, connector calls, operation outcome and reservation/release timestamps from alpha. Deduplicate settlement by run/operation ID and avoid content in billing records. Define fair-use limits, support escalation, acceptable-use terms, privacy notice and retention windows with the owner. No prices or demand estimates assumed.

Historical M64–M99 is a retained backlog. M63_HANDOFF identifies M70 telemetry, M71 RCA and M72 governed remediation: platform telemetry moves forward to R1/R3 under ADR-027; customer monitoring/RCA and governed remediation are R4 candidates. ADR-026 keeps Mage optional. Other historical items require individual customer and dependency justification before allocation. Do not treat the number of historical cases as launch acceptance.
