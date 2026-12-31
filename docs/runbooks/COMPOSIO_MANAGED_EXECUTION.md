# Composio Managed Execution — Configuration, Operations & Break-Glass Runbook

> **Removed on 2026-12-31.** The Composio code described here is no longer in MercurivOps. GitHub goes through Open Connector only. This page stays as a record ([why](../architecture/CORRECTION_PLAN.md)).

Status: P6.7L production guardrails, observability, and audit closure.

This runbook covers the managed GitHub read-only execution path (Composio Tool Router Sessions API) used by MercurivOps. It documents configuration, production guardrails, diagnostics, alerting, secret rotation, approved break-glass procedure, rollback, and incident response.

No live Composio credentials or production changes are made by this document.

## 1. Scope and product decision (P6.7L F3)

Managed execution (sessions + governance) applies only to the managed integration routes and the `managed_*` callbacks used by the managed chat / managed resume flow:

- `POST /workspaces/{workspace_id}/managed-integrations/{connection_id}/execute`
- `POST /workspaces/{workspace_id}/managed-integrations/{connection_id}/repositories/grant` (verification read)
- Managed chat callbacks (`managed_discovery_fn`, `managed_auth_fn`, `managed_execute_fn`)
- Managed resume (`_resume_managed_graph`)

Explicit product decision for P6.7L: the JSON agent routes (`POST /workspaces/{workspace_id}/agent/run`, `POST /workspaces/{workspace_id}/agent/resume`), specialist agents, and scheduled execution are **not** wired to managed Composio execution. They continue to fail closed with no managed tool callbacks attached. Revisit only through a new approved milestone with its own security review and tests.

## 2. Configuration reference

| Variable | Required | Description |
| --- | --- | --- |
| `COMPOSIO_API_KEY` | Optional | Composio API key. Required for live managed calls unless a controlled transport is injected in tests. Never log or commit. |
| `COMPOSIO_GITHUB_AUTH_CONFIG_ID` | Optional | Auth Config ID pinned when creating Tool Router sessions and connect links. |
| `COMPOSIO_EXECUTION_MODE` | Optional | `session` (governed Tool Router session execution) or `direct` (legacy direct tool execution). Any other non-empty value is invalid. Non-production default is `direct`. Production must use `session`. |
| `COMPOSIO_BREAK_GLASS_DIRECT_ACK` | Break-glass only | Audited incident/change ticket reference permitting direct mode in production. Sanitized and never logged as a secret. |

Related runtime variables: `MERCURIVOPS_PERSISTENCE_MODE` (`production` enables the production guard), `MERCURIVOPS_DATABASE`, `MERCURIVOPS_PUBLIC_API`, `MERCURIVOPS_ENCRYPTION_KEY`, `MERCURIVOPS_LOCAL_VAULT_DIR`.

### Production startup guard semantics (F1)

When `MERCURIVOPS_PERSISTENCE_MODE=production`, `create_app` validates managed execution configuration **before** opening the database:

- Invalid `COMPOSIO_EXECUTION_MODE` value → startup fails with `PersistenceUnavailable`; a structured `managed_execution_startup_blocked` critical log is emitted with `reason=invalid_execution_mode`.
- `direct` mode with an explicit `COMPOSIO_EXECUTION_MODE=direct` or with `COMPOSIO_API_KEY` present → startup fails with `PersistenceUnavailable` and `reason=direct_execution_blocked`, unless `COMPOSIO_BREAK_GLASS_DIRECT_ACK` is set to a non-empty audited ticket reference.
- Production with neither `COMPOSIO_EXECUTION_MODE` nor `COMPOSIO_API_KEY` set → allowed (managed execution disabled), logged as a warning (`managed_execution_disabled_in_production`).
- Production with `session` mode → allowed.
- Break-glass direct mode in production → allowed only with `COMPOSIO_BREAK_GLASS_DIRECT_ACK`; startup emits a critical `managed_break_glass_direct_active` alert carrying the sanitized ack reference.

Defense-in-depth: constructing `ComposioSessionAdapter` in production with direct mode, an API key, and no break-glass ack raises `ComposioDenied` and emits `managed_direct_mode_blocked`.

Startup always emits one structured line:

```
managed_execution_startup {"break_glass_direct":false,"configured":true,"explicitly_configured":true,"invalid_mode":false,"mode":"session","persistence":"production","production_guard_active":true}
```

No API keys, tokens, or credentials are logged. Use `production_guard_active` to confirm the guard is active.

## 3. Runtime diagnostics and metrics (F4)

- `GET /health/runtime` (and `/api/v1/health/runtime`) now includes `managed_execution`:
  `mode`, `configured`, `explicitly_configured`, `production_guarded`, `break_glass_direct`, `invalid_mode`, `session_cache_entries`, `policy_fingerprint`, and a bounded `metrics` snapshot.
- `GET /metrics` (and `/api/v1/metrics`) renders Prometheus text format with bounded labels only (no tenant IDs, user IDs, session IDs, or secrets):
  - Counters: `mercurivops_managed_tool_executions_total`, `mercurivops_managed_tool_denials_total`, `mercurivops_managed_tool_unavailable_total`, `mercurivops_managed_vendor_tool_requests_total`, `mercurivops_managed_session_creations_total`, `mercurivops_managed_session_reuse_total`, `mercurivops_managed_session_evictions_total`, `mercurivops_managed_auth_events_total`, `mercurivops_managed_repository_grant_events_total`, `mercurivops_managed_db_fail_closed_total`, `mercurivops_managed_alerts_total`.
  - Gauges: `mercurivops_managed_execution_mode`, `mercurivops_managed_execution_configured`, `mercurivops_managed_session_cache_entries`.
- Alerts are emitted as a single structured log line `managed_execution_alert {...}` on logger `mercurivops.managed_execution` (warning or error severity) and increment `mercurivops_managed_alerts_total`. Alert codes include: `managed_direct_mode_blocked`, `managed_break_glass_direct_active`, `managed_vendor_access_denied`, `managed_vendor_unavailable`, `managed_vendor_tool_allowlist_rejection`, `managed_authorization_state_unavailable`, `managed_session_creation_failed`, `managed_upstream_revoke_denied`.

Suggested alert rules:
- Critical: `managed_direct_mode_blocked`, `managed_break_glass_direct_active`, `managed_authorization_state_unavailable`.
- Error/warning: repeated `managed_vendor_tool_allowlist_rejection`, `managed_vendor_unavailable`, elevated `mercurivops_managed_tool_denials_total`, `mercurivops_managed_db_fail_closed_total`.
- Session hygiene: `mercurivops_managed_session_cache_entries` against expected worker count; `mercurivops_managed_session_reuse_total{outcome="hit"}` should increase for repeated agent calls.

## 4. Audit coverage (F6)

Managed execution events are recorded in the workspace audit chain (`record_audit`), including:

- Auth: `managed.auth.requested`, `managed.auth.completed`, `managed.auth.denied`, `managed.auth.unavailable`, `managed.auth.cancelled`. Failure paths persist a detached audit record after transaction rollback.
- Repository verification: `managed.tool.executed` with `GITHUB_GET_A_REPOSITORY|mode=<mode>|...|purpose=repository_verification`, plus `managed.repository.granted`, `managed.repository.grant_denied`, `managed.repository.grant_unavailable`, `managed.repository.grant_conflict`.
- Execution: `managed.tool.executed` / `managed.tool.denied` / `managed.tool.unavailable` with detail `tool_slug|mode=<mode>|session=<sid>|reason=<reason>` where a session exists.

Audit detail never contains API keys or access tokens. Revocation hooks record session-eviction metrics with reasons `emergency_halt`, `connection_revoke`, and `share_revoke`.

## 5. Secret management and rotation

- Store `COMPOSIO_API_KEY` and `COMPOSIO_GITHUB_AUTH_CONFIG_ID` in the deployment secret manager / environment injection, never in source control, build logs, screenshots, or tickets.
- `.env.example` contains only empty placeholders and commented templates.
- Rotate `COMPOSIO_API_KEY` on suspected exposure: create the replacement key in Composio, update the secret, roll all workers, verify `/health/runtime` `managed_execution.configured=true` and a controlled read-only call, then revoke the old key.
- Never enable `COMPOSIO_BREAK_GLASS_DIRECT_ACK` as part of rotation.

## 6. Break-glass procedure (direct mode in production)

Use only for an approved incident where session execution cannot serve traffic and direct mode is explicitly authorized.

1. Open an incident/change ticket and record the ticket reference.
2. Set `COMPOSIO_EXECUTION_MODE=direct` and `COMPOSIO_BREAK_GLASS_DIRECT_ACK=<ticket-reference>` via the secret manager.
3. Roll all workers (startup log will show `production_guard_active=true`, `break_glass_direct=true`; critical alert `managed_break_glass_direct_active` fires).
4. Confirm the incident is approved and time-box the window. Capture `/health/runtime`, `/metrics`, and audit events during the window.
5. Restore `COMPOSIO_EXECUTION_MODE=session`, remove `COMPOSIO_BREAK_GLASS_DIRECT_ACK`, roll all workers, and verify the startup log shows `mode=session`, `break_glass_direct=false`.
6. Close the incident and attach the break-glass evidence to the change record.

If production starts with direct mode and without the ack, startup blocks by design. Do not bypass by unsetting the key while managed execution is expected.

## 7. Rollout, rollback, and incident response

Rollout (operator-authorized, not part of P6.7L):
1. Confirm database migrations/schema and worker configuration.
2. Set `COMPOSIO_EXECUTION_MODE=session` (and `COMPOSIO_API_KEY` if live calls are intended).
3. Deploy/roll workers; check startup log and `/health/runtime` (`mode=session`, `production_guarded=true`).
4. Verify session reuse and denial behavior in staging/canary before broad enablement.

Rollback:
- Set `COMPOSIO_EXECUTION_MODE=session` remains required for production; to disable managed execution, remove `COMPOSIO_API_KEY`/managed routes usage while keeping the guard satisfied.
- Do not roll back to direct mode in production except through the break-glass procedure.
- Local revocations (emergency halt, connection revoke, grant revoke) are immediate and fail closed even if upstream vendor revocation is unavailable.

Incident signals and actions:
- Authorization state unavailable / DB errors: execution fails closed with 503 and cached sessions are evicted. Restore database availability; do not enable direct fallback.
- Vendor allowlist rejection (`ToolNotInEnabledList` / code 4310): verify `COMPOSIO_GITHUB_AUTH_CONFIG_ID`, session allowlist policy, and vendor restrictions; no automatic fallback to direct.
- Session creation failures: inspect `mercurivops_managed_session_creations_total{outcome="denied|unavailable"}` and alerts; check connected account status and Auth Config.
- Unexpected session growth: inspect cache gauge and eviction reasons; verify revocation hooks and TTL.
