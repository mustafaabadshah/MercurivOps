# MercurivOps Operations Runbook

## 1. Local Startup & Readiness
- **Backend**: `python -m uvicorn foundation.app:app --host 127.0.0.1 --port 8100 --no-access-log`
- **Frontend**: `Set-Location apps/web; npm run dev` (serves `http://127.0.0.1:3000`)
- **Metrics**: `GET http://127.0.0.1:8100/api/v1/metrics` serves HTTP, agent-run, broker and managed-execution series.
- **Sign-in limit**: 5 failed passwords per account and client in 15 minutes returns `429`; restarting the API clears it.
- **CI verdict**: `GET /api/v1/workspaces/{id}/projects/{project}/github/proposals/{proposal}/verification` reads CI for the approved commit (`VERIFIED`, `FAILED`, `PENDING`, `NOT_RUN`, `INCOMPLETE`, `DRIFTED`).
- **Readiness Probe**: `GET http://127.0.0.1:8100/api/v1/ready` verifies database connectivity and encryption vault access.

## 2. Emergency Kill Switch & Safe Mode (`AGT-06`)
- **Normal**: Standard policy-governed execution (`L0–L4` within workspace caps).
- **Safe Mode (Read-Only)**: Set `PUT /api/v1/workspaces/{id}/control` with `{"kill_switch_state": "safe_mode", "max_autonomy": "L0"}` or click **Safe Mode (Read-Only)** in **Evaluations & Audit**. Blocks all PRs, deployments, and mutating runbooks.
- **Emergency Halt**: Click **Emergency Halt** (or `kill_switch_state: "emergency_halt"`). Immediately blocks all agent chat and tool calls (`423 Locked`).

## 3. Incident Triage, Runbooks & Rollback (`INC-02`–`INC-04`)
- Paste error logs in **Operations & Usage → Log Anomaly Analyzer** to summarize errors and identify root cause.
- Execute bounded runbooks (`collect_diagnostics`, `restart_staging_rollout`, `rollback_to_previous`) — capped at **3 attempts** before mandatory human escalation.

## 4. Database Backup Verification & Audit Integrity (`DB-01`, `GOV-01`)
- Run **Verify Backup** (`POST /api/v1/workspaces/{id}/database/verify-backup`) to snapshot and check SQLite integrity non-destructively.
- Check **Hash chain: verified** (`GET /api/v1/workspaces/{id}/audit/verify`) in **Evaluations & Audit** to confirm `AuditEvent` integrity.
