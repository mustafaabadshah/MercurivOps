# M55 Entry Readiness — Governed SSH and Remote Engineering

**Status:** `M55_LOCAL_IMPLEMENTATION_READY_EXTERNAL_GATES_OPEN`

## Ready Foundations
- **Local Agent Device Gate (M53/M54):** Active `EnrolledDevice` enforcement on container mutations and governed tool installations; backend host execution fails closed (`409`).
- **Tool Discovery & Supply-Chain Security (M54):** Canonical tool catalogue, project requirement inference, provenance-checked staging (`stage_and_verify_archive`), `PortableToolInstallerAdapter`, `WinGetAdapter`, `StatefulToolInstallHarness`, and crash reconciliation.
- **M55 Handoff Endpoint:** `GET /workspaces/{workspace_id}/projects/{project_id}/m55-handoff`.

## Preserved Boundaries & External Gates (`NOT RUN`)
- SSH operations are NOT implemented in M54 (`ssh_operations_implemented: false`).
- Live host tool installations, live WinGet installs, live Docker/Podman builds, live PostgreSQL (`1` skipped test), hosted LLMs, live CI providers, and live Kubernetes/cloud mutations remain `NOT RUN`.
