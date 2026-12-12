# Authorization and credential contracts

R0-AUTH-001 and R0-KEY-001. Membership, account link, provider connection, resource grant, operation approval and broker handle each hold authority over different decisions. UI connected labels, registry descriptions, model arguments and discovery caches are derived state. A cached discovery result never grants execution.

Canonical decision request is server-constructed: authenticated principal and session, tenant, workspace, optional project, account subject and connection ID, versioned capability, canonical resource identity, requested action, approval digest where applicable, current grant IDs/revisions/expiry and control epoch. Return allow/deny, reason code, effective scope, credential handle reference, required approval and decision/evidence expiry. Resolve roles and resource ownership independently of model input.

| Boundary | Required authority |
|---|---|
| Chat discovery and direct reads | Current membership, owner or delegated connection, resource read grant and kill switch |
| Repository | Current GitHub user/install grant and commit freshness |
| Proposal | Current project scope, valid resource identity and supported exact capability |
| Approval | Authorized reviewer, immutable exact payload, expiry and separation policy |
| Queue/worker | Fresh membership, owner/delegation, grant, credential version and current control state |
| Reconciliation | Explicit read authority and operation provenance, never implicit permission to re-dispatch |
| Desktop | Same server decision using authenticated native session |
| MCP | Reviewed schema/transport plus same resource decision, content remains untrusted |
| Local Agent | Device identity, enrolled tenant, current directory grant and approved intent |

Personal account links belong to the connecting user. Project sharing requires an explicit bounded delegation. Organization sharing additionally requires current organization role and an enumerated purpose/resource set. Delegation cannot widen upstream scopes or outlive its parent. Revocation and disconnect immediately invalidate future handle resolution; an in-flight effect becomes subject to observation/reconciliation. Rotation increments credential version and requires dispatch revalidation. Keep historical receipt without credentials.

Production key protection interface: wrap/unwrap opaque credential ciphertext using authenticated tenant/owner/connection/provider context, versioned key ID and audit request ID. API and worker identities obtain only allowed unwrap operations. Migrate by dual-read old/new envelopes, rewrap in bounded batches, independently verify decryptability and authorization, then retire old key after rollback/backup policy. No plaintext backfill or token-bearing artifacts. Retain OAuth, installation, workload/service identity and token mechanisms per provider.
