# Commercial trust boundaries

```mermaid
flowchart LR
 Client[Untrusted browser or desktop] --> API[Authenticated control plane]
 Repo[Untrusted repository, model or MCP output] --> Validate[Schema and content boundary]
 Validate --> API
 API --> Store[Tenant records]
 API --> Grant[Scoped authority and broker]
 Grant --> Worker[Isolated identity required]
 Worker --> External[Third-party resource]
 Device[Customer-controlled machine] --> API
```

Severity is impact if preconditions hold. Existing controls are SOURCE_VERIFIED for the indicated path. Gaps and validation are proposed release gates, and do not imply a demonstrated compromise.

| Threat, asset and precondition | Existing boundary and source | Severity, residual exposure and validation |
|---|---|---|
| External attacker uses a stolen browser/native session | Expiry, token digest, origin checks, owner membership in app.py:903–985 | High. Verify recovery, revocation and MFA on production identity, desktop sign-out and proxy settings |
| Malicious tenant references another tenant's project, artifact or history | Workspace and org membership, owned_conversation and project_in_workspace in app.py:1470–1564,1780–1820 | Critical. Exercise two principals on exports, receipts, device results, share revocation and stale async jobs |
| Compromised external account or insider accesses credentials | Account attempt ownership, broker AAD and version checks in account_routes.py:38–102 and connection_broker.py:252–380 | Critical. Least privilege, audited KMS unwrap, key rotation, operator role separation and upstream revocation drill |
| Repository, document or MCP response attempts to instruct model or disclose a secret | Bounded reads and post-read filtering in connector_gateway.py:56 onward, manifest schema review in mcp_manifest_connector.py:150–221 | High. Treat content as data, test inert synthetic canaries, poisoning and denied privileged intents; review egress independently |
| Malicious endpoint pivots into internal services | URL validation and pinned resolution for research in safe_fetch.py:91–190 | Critical. Verify each transport uses its own restricted egress policy; reviewed local stdio alone cannot qualify arbitrary remote MCP |
| Compromised worker or enrolled device reaches a different tenant or host | Grant binding, scoped work directory, sanitized subprocess environment; agent.py:132–180 and terminal_exec.py:75 onward | Critical. Authenticate worker identity, shorten secret lifetime, isolate jobs; exercise revocation while pending and compare filesystem boundaries |
| Unauthorized external mutation after approval, replay or lost reply | Digest/deadline checks in connector_gateway.py:30–55 and conditional claim/reconciliation in mage_worker.py:149–326 | Critical. Fence stale workers, test provider-side idempotency and crash windows before authorizing customer writes |
| Dependency compromise or malicious update | Python and npm pins, Cargo lock, native CSP | High. Verify signed Windows installer and update feed, provenance and reproducible worker images before external distribution |
| Noisy tenant exhausts model calls, workers or storage | Per-turn middleware in turn_budget.py:16–74 | High. Persistent reservations, fair dispatch, rate limits and cancellation; measure two tenants under load |
| Insider or retained backup restores erased data | Audit and usage rows in store.py:290–325 | High. Define retention and access policy, test export, deletion, backup expiry and restore-time replay |

DeepSeek credential rotation and genuine external identity validation remain outstanding. Evidence should demonstrate revocation through an authorized operator without recording secret values.
