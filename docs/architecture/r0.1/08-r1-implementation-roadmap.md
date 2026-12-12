# R1 dependency sequence

| Phase | Deliverable and entry dependency | Acceptance before next phase |
|---|---|---|
| R1.1 data foundation | Reviewed PostgreSQL environment, versioned additive schema, durable runs and compatible maintained checkpoints | Historical upgrade, two-replica resume/claim, backup restore, tenant ownership and interrupted migration tests |
| R1.2 identity/tenancy | Stable user/tenant/workspace binding and OIDC decision | On/offboarding, recovery, two-tenant denial, scoped admin access and deletion policy |
| R1.3 connection authority | Canonical connection/grant decision, KMS protection interface | Personal/delegated/organization scopes, rotation, revoke and worker resolution negative matrix |
| R1.4 runtime | Shared model routing and persistent budgets | Every conformance row, resume/retry/delegation accounting, explicit effective identity and cancellation |
| R1.5 execution | Shared intent/approval/job/fence/receipt contract | Separate-process A–H crash suite and stale-worker tests per provider family |
| R1.6 operations | Metrics/traces, usage settlement, environment/runbook and deployment inputs | Restore, alert, incident, rollout and rollback drills |
| R2/R3 qualification | First live customer journey then private beta | Staging accounts, security review, qualified isolation and customer task success |

Recommended R1.1 scope is disposable PostgreSQL qualification first, then reviewed versioned migrations and run/thread ownership. Avoid coupling it to a simultaneous identity/vendor change. Broader useful capabilities remain restricted according to evidence. No R1.1 implementation is authorized by the R0.1 execution itself.
