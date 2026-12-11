# M56 Entry Readiness — Governed Terraform, OpenTofu and Ansible Engineering

**Status:** `M56_LOCAL_IMPLEMENTATION_READY_EXTERNAL_GATES_OPEN`

## Ready Foundations
- **SSH & Remote Engineering (M55):** User-owned SSH connections, strict pinned host-key verification, `LiveOpenSSHAdapter`, `StatefulSshHarness`, Local Agent `ssh_private_op` routing, typed remote operations, read-back SHA-256 verification, and crash reconciliation.
- **Local Agent & Tool Intelligence (M53/M54):** Enrolled-device `container_op` & `tool_install` execution, server-side provenance computation, and OpenTofu/Terraform/Ansible tool catalogue definitions.
- **M56 Handoff Endpoint:** `GET /workspaces/{workspace_id}/projects/{project_id}/m56-handoff`.

## Preserved Boundaries & External Gates (`NOT RUN`)
- IaC operations (`terraform`, `tofu`, `ansible`) are NOT implemented in M55 (`iac_operations_implemented: false`).
- Live SSH servers, live host tool installations, live Docker/Podman builds, live CI providers, live PostgreSQL (`1` skipped test), and hosted LLMs remain `NOT RUN`.
