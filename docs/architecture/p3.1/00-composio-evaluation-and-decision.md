# P3.1 Managed Integration Platform Evaluation & Decision

## 1. Vendor Evaluation: Composio (Primary) vs Nango (Fallback)

Consulted official Composio documentation (`docs.composio.dev/docs/sessions`, `sessions/connections`, `sessions/executing-tools`, `authentication`, `controlling-scopes`, `security/vendor-security-review`, `composio.dev/pricing/platform`). No live vendor requests or paid operations were executed.

| Requirement | Composio Capability | MercurivOps Governance Boundary |
|---|---|---|
| User-scoped sessions | `user_id` isolates sessions & connected accounts | Server-derived immutable `composio_user_id(workspace_id, user_id)` (`mvo_<sha256>`); client-supplied vendor user IDs rejected |
| Managed auth & Connect Links | Hosted OAuth2 + Connect Links + custom Auth Configs | Purpose-bound, expiring `AccountOAuthAttempt` with session/workspace binding and atomic replay protection |
| Scope control | Custom Auth Configs + `recommend_scopes` | Custom read-only GitHub Auth Config required before live P3-L where default scopes exceed read-only |
| Tool discovery & meta-tools | `toolkits`, `tools` allowlists; `manage_connections` toggle | `ALLOWED_MANAGED_TOOLKITS={"github"}`, `ALLOWED_GITHUB_READ_TOOLS`, `EXCLUDED_META_TOOLS` (`COMPOSIO_MANAGE_CONNECTIONS`, `COMPOSIO_REMOTE_WORKBENCH`, `COMPOSIO_RAW_HTTP`, `COMPOSIO_MULTI_EXECUTE_TOOL`) |
| Credential custody | AES-256 encrypted at rest + server-side refresh | MercurivOps stores only opaque `connected_account_id` in `credential_ref` (`auth_strategy="composio_managed"`); no OAuth token mirroring |
| Pricing (public docs) | Hobby `$0/mo` (hard-capped, ~100k calls / 20k managed), Pro `$29/mo`, Enterprise custom | Hobby suitable for initial controlled/staging P3-L; Pro+ required for commercial traffic |

**Decision:** Adopt **Composio Sessions API** as the primary managed integration platform for generic SaaS/developer toolkits (starting with GitHub read-only CI investigation). Nango is not integrated.

**Boundary & Open Gates:** Controlled verification uses `StatefulComposioHarness` (`httpx.MockTransport`); `COMPOSIO_API_KEY`, custom read-only Auth Config, live vendor security review, and actual OAuth consent remain external (`BLOCKED — EXTERNAL`).

## 2. Existing Integration Migration Inventory

| Category | Integrations | Disposition |
|---|---|---|
| **A. Replace with managed toolkits when qualified** | GitHub (OAuth/CI reads), GitLab, future SaaS (Jira, Slack, Drive, Linear, Notion, Gmail) | GitHub vertical slice implemented in P3.1 (`composio_adapter.py`, `composio_routes.py`); existing direct GitHub/GitLab adapters retained until live parity |
| **B. Retain specialized engineering adapters** | Local Agent, Terraform/OpenTofu/Ansible, Docker/Podman, SSH, Kubernetes, Mage, AWS/Azure/GCP | Retained permanently as MercurivOps-owned governed infrastructure/execution adapters |
| **C. Retain temporarily until parity** | Jenkins, Azure DevOps, existing direct GitHub/GitLab routes | Kept active and regression-tested during transition |
| **D. Retire after parity** | Legacy bespoke OAuth boilerplate for SaaS providers replaced by Composio | Deferred until P3-L live parity is established |
