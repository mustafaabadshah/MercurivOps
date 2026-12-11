# Device Enrollment & Operation Protocol (M35)

1. **Start Enrollment:** Owner calls `POST /api/v1/workspaces/{workspace_id}/devices/enroll/start` -> receives short-lived single-use `enrollment_token` (`mvo_enr_*`); DB stores only SHA-256 `token_hash`.
2. **Complete Enrollment:** Local Agent reads `MERCURIVOPS_ENROLLMENT_TOKEN` from environment (never CLI args) and calls `POST /api/v1/workspaces/{workspace_id}/devices/enroll/complete` -> atomic `UPDATE ... WHERE consumed_at IS NULL` prevents replay; issues scoped `device_session_token` (`mvo_dev_*`) stored as SHA-256 `session_hash`.
3. **Outbound Heartbeat & Dispatch:** Local Agent polls `POST /api/v1/devices/{device_id}/heartbeat` with `Authorization: Bearer <device_session_token>` -> sends allowlisted `environment` inventory, receives `kill_switch_state`, active `grants`, and `QUEUED` operations (`DISPATCHED` with `lease_expires_at`).
4. **Result & Snapshot Persistence:** Local Agent enforces `LocalDirectorySandbox`, deduplicates `operation_id`, and posts `SUCCEEDED` / `BLOCKED` / `EXPIRED` to `POST /api/v1/devices/{device_id}/operations/{op_id}/result`.
