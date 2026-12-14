# P3-L Qualification & Production Prerequisites

Do not enter real credentials, authorize genuine provider consent, or make live model/provider calls without explicit owner authorization. Previously exposed **Composio** and **DeepSeek** keys must be rotated before relevant live usage. Never paste secrets into chat, Git, or artifacts.

---

## Path A — Composio-Managed Staging Qualification (Local P3-L)

Use Path A for initial owner-assisted live qualification without provisioning cloud KMS or registering a redundant direct GitHub App.

### 1. Permission Boundary & Isolated Staging Exception
- **Limitation**: Composio's standard GitHub toolkit uses **OAuth2** (`repo` / `public_repo`), which grants write capabilities at the GitHub token level and is **not** strictly read-only at the provider level. (Strictly read-only provider permissions require a fine-grained GitHub App.)
- **Staging-Only Exception**: Initial live P3-L qualification may proceed **only** if the owner explicitly approves an isolated staging exception using a **dedicated disposable GitHub account** (or isolated installation) containing **only** an approved synthetic staging repository (`owner/repo`) with **no access** to private, customer, or production repositories. MercurivOps enforces read-only operations (`ALLOWED_GITHUB_READ_TOOLS`) and repository grants (`ResourceGrantRecord`) server-side.
- Commercial production customer accounts remain **blocked** until provider-level least-privilege permissions are satisfied.

### 2. Minimum Owner Configuration (Local Staging)
- `COMPOSIO_API_KEY`: Scoped project `x-api-key` from a dedicated Composio staging project (after rotating any previously exposed key).
- `COMPOSIO_GITHUB_AUTH_CONFIG_ID`: Non-secret Auth Config ID (`ac_...`) from the Composio Dashboard. *(Optional custom OAuth callback only if bringing your own GitHub OAuth App: `https://backend.composio.dev/api/v1/auth-apps/add`.)*
- Local runtime environment:
  - `MERCURIVOPS_PERSISTENCE_MODE=test` (or local staging PostgreSQL)
  - `MERCURIVOPS_PUBLIC_API=http://127.0.0.1:8100`
  - `MERCURIVOPS_WEB_ORIGIN=http://127.0.0.1:3000`
- Controlled model (default for P3-L without paid LLM spending): select `local` (`LocalEvidenceChatModel`) in Workspace Settings, while keeping `app.state.composio_transport = None` so Composio uses real HTTPS transport. *(Do not set `MERCURIVOPS_ACCOUNT_BROWSER_FIXTURE=1` during live qualification; that flag attaches controlled mock transports.)*

### 3. Composio Platform Plan Limits
- **Hobby (`$0/mo`, Free, hard-capped — recommended for P3-L)**: 100,000 total tool calls/month (up to 20,000 on Composio-managed apps), 50,000 trigger events/month, 2,000 req/min, up to 3 team members. Pauses at cap without overage bills.
- **Pro (`$29/mo`)**: 100,000 tool calls/month included (`$0.0003`/call overage), 10,000 req/min, unlimited team members.

### 4. Startup & Owner-Assisted Qualification Procedure
1. Start backend & frontend on loopback:
   - Backend: `.\.venv-agent\Scripts\python.exe -m uvicorn foundation.app:create_app --factory --host 127.0.0.1 --port 8100`
   - Frontend: `npm --prefix apps/web run start -- -p 3000` (using existing production build in `apps/web/.next`)
2. Open `http://127.0.0.1:3000`, sign in, and open ordinary **Chat** (no project needed).
3. Ask: `"Investigate why my latest GitHub CI run failed"`.
4. Observe model-driven discovery → `AUTH_REQUIRED` card → click **Authorize github** → complete Composio-hosted GitHub consent on the disposable staging account → grant the approved synthetic repository.
5. Observe automatic checkpoint continuation on the same LangGraph thread and compare the returned diagnosis against independently known CI failure evidence.
6. Ask a follow-up question using the connected account.
7. Open **Connectors**, click **Disconnect** (`POST .../connections/v31/{id}/revoke`), and verify immediate local denial (`REVOKED`, `403` on execute, `can_auto_resume: false`) and `upstream_revocation: "revoked"` (Composio `POST /connected_accounts/{id}/revoke` + `DELETE /connected_accounts/{id}?revoke_on_delete=true`). Confirm removal in the Composio Dashboard.

---

## Path B — Commercial Production Qualification & MercurivOps-Owned Infrastructure

Commercial production remains gated (`MERCURIVOPS_PERSISTENCE_MODE=production` fails closed without these) and requires:
1. **Provider-Level Least Privilege**: Fine-grained read-only GitHub App permissions (or verified least-privilege provider equivalent) for customer repositories — OAuth `repo`/`public_repo` is insufficient for commercial customer accounts.
2. **Production Persistence & Identity**: PostgreSQL (`MERCURIVOPS_DATABASE`), HTTPS `MERCURIVOPS_PUBLIC_API` and `MERCURIVOPS_WEB_ORIGIN`, and explicit `MERCURIVOPS_AUTH_METHODS` (OIDC/GitHub/production auth).
3. **MercurivOps-Owned Secret Protection (`foundation/v3/production_credentials.py`)**: `MERCURIVOPS_CREDENTIAL_BACKEND=managed_envelope_v1`, `MERCURIVOPS_KMS_KEY_ID`, `MERCURIVOPS_WORKLOAD_IDENTITY`, `MERCURIVOPS_RECOVERY_AUTHORITY_URL`, and `MERCURIVOPS_CREDENTIAL_STORE_MODE`. *(A local Fernet `MERCURIVOPS_ENCRYPTION_KEY` is for local staging only and does not satisfy production custody.)*
4. **Release & Observability Gates**: Independent security review, execution isolation, private artifacts, signed reproducible builds, and OpenTelemetry / Prometheus / Grafana telemetry.
