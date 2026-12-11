# M32 Security Validation Report

## 1. Specialist & Tool Gateway Boundaries (`foundation/agent_runtime/`)
- **Central Policy Enforcement:** All 5 governed `@tool` wrappers (`retrieve_repository_evidence`, `inspect_repository_stack`, `diagnose_ci_iac_k8s`, `draft_governed_plan`, `execute_governed_plan_step`) invoke `foundation.tools.invoke_tool(...)` and `foundation.policy.evaluate(...)`.
- **Host Filesystem & Shell Denial:** `create_deep_agent` is configured with `FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny")` and non-sandbox `StateBackend` (shell `execute` disabled).
- **Read-Only Mode Enforcement:** `ToolRuntimeContext.allow_mutation` is derived strictly server-side (`member.role == "owner" and effective_mode in {"execute", "autopilot"} and kill_switch_state == "normal"`). Client-supplied `mode` or `use_agent_runtime` flags cannot authorize mutations.
- **Approval Replay & Context Binding:** `execute_governed_plan_step` verifies `plan_digest in approved_plan_digests` and rejects duplicate replays (`consumed_plan_digests`). `POST /workspaces/{workspace_id}/agent/resume` validates `Plan` ownership, `status == "approved"`, and `expires_at > now()`.
- **Cross-Tenant Thread Isolation:** `SqliteCheckpointSaver` records `workspace_id` ownership per `thread_id` and raises `TenantCheckpointError` (HTTP `404` at API boundary) on cross-workspace access.

## 2. SSRF & Network Trust Boundary (`foundation/phase4_operate.py`)
- Rejects non-HTTP(S) schemes, missing hostnames, and embedded URL credentials (`user:pass@host`).
- Plain HTTP restricted strictly to `MERCURIVOPS_SMOKE_ALLOWLIST`.
- Validates all resolved IPv4, IPv6, and IPv4-mapped IPv6 (`addr.ipv4_mapped`) addresses against `is_global`, private, loopback, link-local, multicast, reserved, and unspecified ranges.
- Pins the validated IP directly into the `httpx.stream` request URL with `Host` header and `sni_hostname` extension (preventing DNS rebinding between validation and connection).
- Enforces `follow_redirects=False`, `timeout=5.0`, and `65,536`-byte response sampling cap.
