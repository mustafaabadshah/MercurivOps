# Connections and capabilities

Account-first direction is correct, but several real concepts coexist: ConnectorDefinition/RegisteredOperation; ConnectorInstance/ConnectorOperation; SelfServiceConnectionRecord/ResourceGrantRecord; provider-specific account identities; legacy SSH/cloud connection models; CustomMcpServerRecord. The UI queries both connections/v31 and connector instances. This is multiple compatibility representations, not proof that every user must create all of them.

| Concept | Existing responsibility to retain | Target clarification |
|---|---|---|
| Connector | Versioned provider definition/adapter | Supported integration, not a customer account |
| Enabled installation | Runtime catalog/instance support | Optional provider deployment/configuration; not automatically a new table |
| Connected account | Owner, external identity, status, credential reference | Reusable within authorized scope |
| Resource | Repository/subscription/pipeline/cluster identity | Independent selection and evidence-backed inventory |
| Grant | Current actor/resource/operation/revision/expiry | Authority, independent from visibility or project association |
| Capability/tool | Manifest and strict callable operation | Small discoverable description, schema disclosed when relevant |
| Skill | Guidance | Versioned provenance, no credential or permission authority |
| Project association | Context selection | Reuses account/resource authority; cannot expand access |

```mermaid
stateDiagram-v2
 [*] --> Available
 Available --> Authorization: supported provider-specific flow
 Authorization --> ResourceSelection: verified external identity
 ResourceSelection --> Connected: current grants and health evidence
 Connected --> Restricted: scope or membership changes
 Connected --> Reauthentication: credential expired
 Connected --> Revoked: disconnect
 Reauthentication --> Authorization: explicit reconnect
 Revoked --> [*]
```

```mermaid
flowchart LR
 Catalog[Installed provider definitions] --> Authorized[Current principal / tenant / grants]
 Authorized --> Compact[Relevant compact capability summaries]
 Compact --> Schema[Detailed schema on demand]
 Schema --> Invocation[Revalidate exact invocation]
 Invocation --> Evidence[Result with source / revision]
```

Minimum proposed adapter contract: optional `authorize_account`, `discover_resources`, `describe_capabilities`, `read`, `prepare`, `dispatch`, `observe`, `reconcile`, `health`, `revoke`. Unsupported phases are explicit, not fabricated universal OAuth. Shared platform owns current authority, approval envelope, attempt identity and evidence retention; adapter owns resource semantics and provider idempotency limitations.

GitHub/GitLab have implemented controlled authorization paths; live registration/consent remain open. GitHub App installation/user authorization should be qualified first because GitHub documents repository selection and short-lived installation credentials as advantages over traditional OAuth apps. [GitHub comparison](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/differences-between-github-apps-and-oauth-apps). AWS temporary roles, Entra/GCP federation, Jenkins instance credentials and restricted cluster identities require their own mechanisms, not forced OAuth.

Connected view should show provider/account identity, authorized resource count, scope, permissions, last verified health, reconnect/disconnect. Keep credential references and operation schemas in authorized diagnostics. Hide planned integrations from the default commercial directory; do not falsely label them connected. Replace initials with licensed provider assets only when obtained/reviewed.

Custom MCP remains quarantined until reviewed transport, schemas, resource scope, SSRF/egress, authorization and revocation checks qualify it. [Current MCP authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) distinguishes HTTP authorization from stdio environment credentials. Public protocol publication is not evidence that MercurivOps implements that revision. Tool discovery and remote descriptions remain untrusted; reconnect never automatically resumes a consequential action.
