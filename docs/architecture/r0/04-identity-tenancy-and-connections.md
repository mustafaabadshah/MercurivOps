# Identity and connections

```mermaid
flowchart LR
 Session --> Member[Organization and workspace membership]
 Member --> Attempt[Session-bound attempt and PKCE]
 Attempt --> Identity[Provider identity callback]
 Identity --> Link[Same session adopts account]
 Link --> Broker[Owner-bound credential handle]
 Link --> Grant[Project or resource grant]
 Grant --> Discovery[Visible capability]
 Discovery --> Policy[Revalidate on use]
 Policy --> Read[Scoped operation and evidence]
 Link --> Revoke[Local revoke invalidates access]
```

foundation/app.py:903–985 enforces browser origins on cookie writes, scoped SDK route permissions, native bearer expiry, conflicting identity checks and both memberships. Web cookies are HttpOnly, SameSite=Lax with configurable Secure. Passwords use scrypt. Windows retains its session token in adapter memory. Production identity needs account recovery, verified identities, MFA policy, anti-abuse controls, proxy configuration and deprovisioning. Compare managed OIDC on recovery/support effort, data residency and portability with operating an identity service. Bind stable external subject and issuer to existing internal users before migration. Vendor decision pending.

GitHub and GitLab.com implement genuine authorization code + PKCE contracts. Provider identity exchange, attempt expiry, one-time state, originating session adoption, brokered refresh, resource access and local disconnect are inspectable in foundation/account_routes.py:38–266 and foundation/v3/account_oauth.py:45–110. A controlled GitLab callback and subsequent Chat read passed. Live consent and provider-side revocation remain unverified. GitHub further requires an installation and current user grant. Revoking locally and revoking upstream authorization are separate lifecycle actions.

| Directory entries | Actual authority | Qualification |
|---|---|---|
| GitHub, GitLab | Account OAuth plus separate direct credential/project paths | Supported auth implemented, live unverified |
| AWS, Azure, Google Cloud, Kubernetes | Project connection, provider-specific identity and scoped resource controls | Guided configuration and controlled tests |
| Jenkins, Azure DevOps, registry, SSH | Direct scoped credential or key configuration | Static credential configuration |
| Mage | Project identity, verified endpoint, separate read/execution grants | Controlled integration only in cited journey |
| Local Agent | Enrolled device and directory grants | Controlled local integration |
| Custom MCP | Reviewed manifest/transport and scoped grants, custom registration quarantined | Controlled reviewed capabilities |
| Drive, Microsoft 365, Slack, Notion, Grafana | Discover directory entries | Placeholder, planned |

ConnectorInstance, WorkspaceConnectorSetting, SelfServiceConnectionRecord, ResourceGrantRecord and domain connection records coexist. Retain account identity separate from resource grants. Canonicalize each user's provider subject → credential reference → explicit resource grant → versioned operation. Include owner, tenant, project, revocation epoch and effective scope on every dispatch. Personal links should require explicit delegation before sharing. Recheck after reads and just before external writes. Test cross-project substitution, stale shares, worker revocation race, callback replay, token rotation and blocked discovery using independent principals.
