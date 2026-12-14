# P3.1 Managed Integration Platform Adoption — Evidence & Roadmap

**Verdict:** `P3_1_MANAGED_INTEGRATION_CONTROLLED_VERIFIED_LIVE_GATE_OPEN`
**P3-L:** `BLOCKED — EXTERNAL` | **P4:** `NOT STARTED`

## Implementation & Controlled Verification
- **Adapter & Governance (`foundation/v3/composio_adapter.py`):** Server-derived `composio_user_id`, strict toolkit/tool allowlist (`ALLOWED_GITHUB_READ_TOOLS`), `EXCLUDED_META_TOOLS` blocking, immutable repository argument enforcement, output redaction/bounding, and untrusted-content tagging.
- **In-Chat Auth Interrupt & Resume (`foundation/v3/composio_routes.py`, `foundation/app.py`, `apps/web/lib/client.ts`, `use-conversation.ts`, `chat-view.tsx`):** Unconnected GitHub CI questions emit `AUTH_REQUIRED` interrupt without executing provider tools, preserve `AgentRun`/`thread_id` allowance, verify Connect Link completion atomically (anti-replay + cross-tenant denial), enforce `ResourceGrantRecord` repository grants, and resume the same run to produce an attributable CI diagnosis.
- **Backend Verification:** `tests/test_p3_1_composio_managed.py` (`2 passed in 3.25s`).
- **Web E2E:** `apps/web/tests/account-workspace.spec.ts` (`4 passed in 22.4s`, including full in-chat `AUTH_REQUIRED` → Connect Link → grant → `Continue investigation` resume).

## Updated Commercial Roadmap
- `P3` — Account-first connected engineering (locally accepted)
- `P3.1` — Managed integration platform adoption & in-chat auth/resume (current, locally verified)
- `P3-L` — Authorized live managed connector qualification (external prerequisites)
- `P4` — Real-model engineering quality, latency & cost (not started)
- `P5` — Governed consequential operations (planned)
- `P6` — Production security, KMS & observability (OpenTelemetry, Prometheus, Grafana) (planned)
- `P7` — External private beta | `P8` — Commercial expansion
