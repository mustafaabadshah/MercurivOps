# SSH Connection & Remote Engineering Contract (M55)

- **Self-Service SSH Connections (`POST /workspaces/{wid}/ssh/connections`):** User-owned `SshConnectionRecord` + `SelfServiceConnectionRecord` + `ResourceGrantRecord` binding `host`, `port`, `username`, `auth_method`, `route` (`DIRECT_BACKEND` | `LOCAL_AGENT`), `device_id`, `authorized_root`, and pinned `SshHostIdentity` (`algorithm`, `fingerprint_sha256`).
- **Credentials:** Stored encrypted in `UniversalCredentialBroker` (`credential_ref`), never exposed to the model or serialized in receipts.
- **Typed Operations (`foundation/v3/ssh_connector.py`):** `ssh.connection.verify`, `ssh.environment.discover`, `ssh.project.inspect`, `ssh.file.read`, `ssh.service.inspect`, and governed `ssh.file.write` (no general `execute_any_ssh_command`).
- **Approval & Execution:** `/projects/{pid}/ssh/proposals` -> `/approve` -> `/execute` -> read-back SHA-256 verification -> `/operations/{op_id}/reconcile` (`provider="ssh"`).
