# P3-L owner checklist — blocked

Do not enter real credentials, register an App for this execution, authorize genuine consent or make live model/provider calls under the current local authorization. A separate explicit P3-L instruction and qualified credential infrastructure are required.

1. Close P3 implementation gaps and its local PostgreSQL, web and packaged native gates. Review current architecture/security evidence independently.
2. Qualify a private managed credential backend, managed encryption keys, workload identity, least-privilege broker access, durable refresh/rotation, audit retention, revocation and restore-generation quarantine. The current local backend deliberately reports production unavailable; configuring a local vault directory cannot satisfy this prerequisite.
3. After separate owner authorization, register a staging GitHub App with repository metadata, contents, pull requests, Actions and Checks read permissions only. No write permission or installation signer is needed for this chosen user-token reference read path. Install it on only the synthetic/staging repositories needed for the test. Do not use private customer repositories.
4. Register the exact callback `<MERCURIVOPS_PUBLIC_API>/api/v1/account-authorization/github/callback`. Use an owner-approved HTTPS public API origin and matching web origin; HTTPS is required outside permitted loopback development. Review OAuth PKCE and expiring user access token settings, and distinguish App ID from client ID. No broad wildcard callback.
5. Provision `GITHUB_APP_ID`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `MERCURIVOPS_PUBLIC_API` and `MERCURIVOPS_WEB_ORIGIN` only through the qualified secret/configuration mechanism. Configure approved application encryption and production persistence settings through that mechanism; do not paste values into Chat, Git, model context or artifacts. The provider-independent production credential contract is now implemented in `foundation/v3/production_credentials.py` (`ProductionCredentialConfig`, `ManagedEnvelopeBrokerBackend`), requiring:
   - `MERCURIVOPS_CREDENTIAL_BACKEND=managed_envelope_v1`
   - `MERCURIVOPS_KMS_KEY_ID` (managed KMS key ARN/URI/ID)
   - `MERCURIVOPS_WORKLOAD_IDENTITY` (workload OIDC/IAM/SPIFFE principal; never static infrastructure keys)
   - `MERCURIVOPS_RECOVERY_AUTHORITY_URL` (`https://...` external recovery-generation authority independent of the SQL database)
   - `MERCURIVOPS_CREDENTIAL_STORE_MODE` (`private_db_envelope` or `managed_secret_service`)
   - Concrete cloud KMS/secret-service adapters and deployed recovery authority still require owner cloud selection and provisioning before P3-L is executable.
6. Use a synthetic staging repository with a known benign commit, a controlled failing CI run and independently known expected evidence. Test identity binding, installation/App intersection, explicit immutable resource selection, read access, bounded log handling, refresh, provider removal, local/source/share revocation and restore restrictions. The continuation implements controlled logs/investigation; actual download hosts, Checks read permission and live token behavior still require separate qualification. Unknown log hosts and compressed downloads are denied.
7. Confirm that a delegated user can read only the selected repository, cannot browse the owner's account or resolve credentials, and loses access when the owner source grant or membership is revoked. Verify current authority again on resume.
8. Record genuine live results separately from controlled fixture evidence. Revoke staging authorization and temporary grants, verify denial, and preserve sanitized evidence. Real-model spending, writes, deployments and P4 require separate authorization.

This checklist establishes prerequisites, not live acceptance or a claim that managed infrastructure has been delivered. Previously exposed DeepSeek key rotation is still unconfirmed; no key values are requested here.

---

## Composio Managed Integration — P3-L Owner Setup Guide (9 Steps)

> **Security notice:** A Composio API key was previously pasted into chat; **rotate/revoke that key in the Composio dashboard** before enabling live P3-L traffic. Never paste secrets into chat, Git, or artifacts.

### Pricing & Plan Tiers (Composio, verified from `docs.composio.dev`)
- **Hobby (`$0/mo`, Free)**: 20K tool calls/month, up to 1,000 connected users — suitable for initial P3-L owner-authorized read-only qualification.
- **Pro (`$29/mo`)** / **Enterprise**: Higher tool-call quotas, custom SLAs, and organization governance.

### 9-Step Configuration Checklist

1. **Create / Rotate Composio Project API Key (Required)**
   - In the Composio dashboard, create a dedicated staging project and generate a new `x-api-key` (rotating any previously exposed key).
   - Store it only in your secret manager / environment as `COMPOSIO_API_KEY`.
2. **Create a Read-Only GitHub Auth Config in Composio (Required)**
   - Under Auth Configs in Composio, create a GitHub Auth Config (`ac_...`) for P3-L read-only qualification.
   - Store its ID (non-secret identifier) in `COMPOSIO_GITHUB_AUTH_CONFIG_ID`.
   - *Optional custom GitHub OAuth App*: If you want custom branding or narrower OAuth scopes (`public_repo` / `read:org` instead of default), register a GitHub OAuth App with Authorization callback URL `https://backend.composio.dev/api/v1/auth-apps/add` and bind it to the Auth Config in Composio.
3. **Configure MercurivOps Base URL & Origins (Required)**
   - Set `MERCURIVOPS_PUBLIC_API` (HTTPS public backend origin in production, or `http://127.0.0.1:8100` for local qualification) and `MERCURIVOPS_WEB_ORIGIN` (matching frontend origin).
   - Set `MERCURIVOPS_PERSISTENCE_MODE=production` with PostgreSQL (`MERCURIVOPS_DATABASE`) and `MERCURIVOPS_AUTH_METHODS` (e.g., `local` or `github`).
4. **Configure Encryption & Credential Authority (Required)**
   - Set `MERCURIVOPS_ENCRYPTION_KEY` (Fernet key) or `MERCURIVOPS_CREDENTIAL_BACKEND=managed_envelope_v1` with `MERCURIVOPS_KMS_KEY_ID`, `MERCURIVOPS_WORKLOAD_IDENTITY`, `MERCURIVOPS_RECOVERY_AUTHORITY_URL`, and `MERCURIVOPS_CREDENTIAL_STORE_MODE`.
5. **Verify Toolkit & Read-Only Tool Allowlist (Required, Code-Enforced)**
   - `foundation/v3/composio_adapter.py` restricts managed toolkits via `ALLOWED_MANAGED_TOOLKITS` (currently `{"github"}`), excludes Composio meta-tools (`EXCLUDED_META_TOOLS`), and enforces read-only GitHub CI tools (`ALLOWED_GITHUB_READ_TOOLS`). Do not expand write/destructive tool slugs until P4/write governance is authorized.
6. **Configure Model Provider for Live Reasoning (Required for P4 / Optional for P3-L Harness)**
   - Configure `LLM_BASE_URL` (e.g., OmniRoute `http://localhost:20128/v1` with `model=auto`) or authorized provider env vars (`OMNIROUTE_API_KEY` / `OPENAI_API_KEY`) only when ready for live LLM calls.
7. **Prepare a Staging GitHub Repository & Failing CI Run (Required)**
   - Use a disposable/staging GitHub repository (`owner/repo`) with a benign commit and one known failing GitHub Actions run. Enforce organization third-party OAuth App repository restrictions if testing org repos.
8. **Execute Owner-Authorized P3-L Read-Only Smoke Test**
   - Sign in to MercurivOps, ask Chat to investigate the failing CI run, complete the Connect Link (`Authorize github`), grant the staging repository, and verify automatic checkpoint continuation produces an evidence-backed diagnosis.
9. **Revoke Staging Authorization & Verify Denial**
   - Disconnect/revoke the connection in Connectors (`POST .../connections/v31/{id}/revoke`), confirm subsequent `GET .../attempts/{id}/status` returns `can_auto_resume: false`, and confirm `POST .../managed-integrations/{id}/execute` returns `403`.
