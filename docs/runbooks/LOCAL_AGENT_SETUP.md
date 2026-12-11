# Runbook: Local Agent Setup & Operation (M35)

1. **Generate Single-Use Enrollment Token (Owner):**
   `POST /api/v1/workspaces/{workspace_id}/devices/enroll/start`
2. **Enroll Local Machine (via Env Var, Never CLI Flag):**
   ```powershell
   $env:MERCURIVOPS_ENROLLMENT_TOKEN = "<token>"
   .\.venv-agent\Scripts\python.exe -m cli.mercurivops --url http://127.0.0.1:8100 agent enroll <workspace_id> --name my-dev-pc
   ```
3. **Grant Read-Only Project Directory:**
   `POST /api/v1/workspaces/{workspace_id}/devices/{device_id}/grants` with `{"canonical_root": "E:\\Projects\\MyApp"}`.
4. **Start Outbound Local Agent Worker:**
   `.\.venv-agent\Scripts\python.exe -m cli.mercurivops --url http://127.0.0.1:8100 agent start`
   Append `--allow-root "E:\Projects\MyApp"` for each locally approved directory. For a trusted execution lab, also pass `--allow-execution`. The control-plane grant must still allow the requested capability.

5. **Revoke Grant or Device Anytime:**
   `POST /api/v1/workspaces/{workspace_id}/devices/{device_id}/grants/{grant_id}/revoke` or `.../devices/{device_id}/revoke`.
