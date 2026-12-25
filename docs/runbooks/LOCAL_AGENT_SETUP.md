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

## Running approved commands

An approved command runs arbitrary code, whatever the allowlist says. The agent refuses `run_command` until you choose one:

- **Sandboxed (recommended):** `--sandbox-image python:3.12-slim` (or `MERCURIVOPS_SANDBOX_IMAGE`). The command runs in Docker with no network, no capabilities and only the execution workspace mounted. The image must already be present and must contain the tools you need.
- **Unsandboxed:** `--unsandboxed-commands` runs it on your machine with your own rights. Use it only on a disposable machine.
