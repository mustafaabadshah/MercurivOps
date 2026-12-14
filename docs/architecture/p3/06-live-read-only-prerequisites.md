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

## Composio Managed Integration — P3-L Owner Setup Guide

> **Security & Key Rotation Notice:** A Composio API key was previously pasted in chat and `DEEPSEEK_API_KEY` is currently present in the local environment (`COMPOSIO_API_KEY` is unset). **Rotate/revoke both the chat-exposed Composio key and DeepSeek key** before enabling live P3-L or P4 traffic. Never paste secrets into chat, Git, or artifacts.

### 1. Plan Limits & Pricing (Composio Platform)
- **Hobby (`$0/mo`, Free, hard-capped — recommended for initial P3-L)**: 100,000 total tool calls/month (up to 20,000 on Composio-managed apps), 50,000 trigger events/month, 2,000 req/min, up to 3 team members. Usage pauses at cap without overage billing.
- **Pro (`$29/mo`)**: 100,000 tool calls/month included (`$0.0003`/call overage), 10,000 req/min, unlimited team members.

### 2. GitHub Permission Boundary (Important)
- **OAuth `repo` and `public_repo` are NOT strictly read-only**: both scopes can grant write access at the GitHub token level (`public_repo` grants write access to public repositories).
- Strictly read-only provider-level access requires a **fine-grained GitHub App** (Metadata/Contents/Actions/Checks/Pull Requests: Read-only). Composio's standard `OAUTH2` custom auth config uses OAuth App scopes, and Composio-managed GitHub auth uses Composio's default OAuth scopes.
- **P3-L Rule**: Because token-level OAuth scopes are broader than read-only, live P3-L qualification is **strictly restricted to an owner-approved synthetic staging repository** (`owner/repo`) with MercurivOps's server-side `ALLOWED_GITHUB_READ_TOOLS` + `ResourceGrantRecord` enforcement. Do **not** authorize private customer or production repositories.

### 3. Configuration Layers (Separated)
- **Composio-Managed Provider Custody (Required for P3-L)**:
  - `COMPOSIO_API_KEY` — scoped project `x-api-key` from a dedicated Composio staging project.
  - `COMPOSIO_GITHUB_AUTH_CONFIG_ID` — non-secret Auth Config ID (`ac_...`) from the Composio Dashboard. *(Optional custom OAuth callback if using your own GitHub OAuth App: `https://backend.composio.dev/api/v1/auth-apps/add`.)*
  - Redundant direct GitHub OAuth (`GITHUB_APP_CLIENT_ID` / `GITHUB_APP_CLIENT_SECRET`) is **not required** when Composio handles GitHub account custody.
- **Local Staging Runtime (Required for Local P3-L Qualification Only)**:
  - `MERCURIVOPS_PERSISTENCE_MODE=test` (or PostgreSQL staging with `MERCURIVOPS_DATABASE`), `MERCURIVOPS_PUBLIC_API=http://127.0.0.1:8100`, `MERCURIVOPS_WEB_ORIGIN=http://127.0.0.1:3000`.
  - A local `MERCURIVOPS_ENCRYPTION_KEY` (Fernet) is **for local staging only** — it does **not** satisfy production managed credential custody.
- **Production Infrastructure (Required for Commercial Production, Not Local P3-L)**:
  - `MERCURIVOPS_PERSISTENCE_MODE=production`, PostgreSQL (`MERCURIVOPS_DATABASE`), HTTPS `MERCURIVOPS_PUBLIC_API` and `MERCURIVOPS_WEB_ORIGIN`, `MERCURIVOPS_AUTH_METHODS`, and `MERCURIVOPS_CREDENTIAL_BACKEND=managed_envelope_v1` (`MERCURIVOPS_KMS_KEY_ID`, `MERCURIVOPS_WORKLOAD_IDENTITY`, `MERCURIVOPS_RECOVERY_AUTHORITY_URL`, `MERCURIVOPS_CREDENTIAL_STORE_MODE`).
- **Model Provider (Optional for P3-L / Required for P4)**:
  - Use the controlled fixture model for P3-L if live model calls are not authorized; otherwise configure `LLM_BASE_URL` (e.g. OmniRoute) via environment variables.

### 4. Synthetic Staging Repository & Startup Procedure
1. Create or designate a disposable public/staging GitHub repository (`owner/repo`) with a benign commit and one known failing GitHub Actions workflow run.
2. Start backend and frontend in separate terminals (with `COMPOSIO_API_KEY` and `COMPOSIO_GITHUB_AUTH_CONFIG_ID` set in the backend environment only after explicit owner authorization):
   - Backend: `.\.venv-agent\Scripts\python.exe -m uvicorn foundation.app:create_app --factory --host 127.0.0.1 --port 8100`
   - Frontend: `npm --prefix apps/web run start -- -p 3000` (after `npm --prefix apps/web run build`)
3. **First Chat-Based Investigation**:
   - Sign in at `http://127.0.0.1:3000`, open Chat, and ask: `"Investigate why my latest GitHub CI run failed"`.
   - Agent discovers `github` -> suspends with `AUTH_REQUIRED` -> click **Authorize github** (Connect Link) -> complete consent -> grant the synthetic staging repository -> automatic continuation resumes the original LangGraph checkpoint and returns an evidence-backed CI diagnosis.
4. **Disconnect & Revocation Verification**:
   - Disconnect the account in **Connectors** (`POST /api/v1/workspaces/{ws}/connections/v31/{conn_id}/revoke`).
   - Verify immediate local denial (`status: "REVOKED"`, `GET .../attempts/{id}/status` returns `can_auto_resume: false`, `POST .../execute` returns `403`) AND `upstream_revocation: "revoked"` (calling Composio `POST /connected_accounts/{id}/revoke` + `DELETE /connected_accounts/{id}?revoke_on_delete=true`). Confirm in the Composio Dashboard that the staging connected account is revoked/removed.
