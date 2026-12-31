# P3.1 Managed Integration Platform Adoption — Evidence & Roadmap

> **Removed on 2026-12-31.** The Composio code described here is no longer in MercurivOps. GitHub goes through Open Connector only. This page stays as a record ([why](../CORRECTION_PLAN.md)).

**Verdict:** `P3_1_MANAGED_INTEGRATION_CONTROLLED_VERIFIED_LIVE_GATE_OPEN`
**Status reconciliation (2026-12-15):** P4 and P5 have since started: P4 evaluation harness is ready, live model authorization is required, free-tier Groq attempts were not qualified (baseline 1/8, adaptive 0/8) and there is no P4 acceptance verdict; P5 has local focused evidence (34 passed 2026-12-15T08:36:08Z before HEAD `b66fb1f`; `tests/test_p5_postgres_concurrency.py` 7 postgres-marked tests **NOT EVIDENCED**; no formal verdict). P3-L has functional live staging evidence (`5ab1ded`, staging repo `mustafaabadshah/mercurivops-p3l-staging`, run `49274835764`); production Path B remains `BLOCKED — EXTERNAL`. P3.1 latest focused backend run: **46 passed** (2026-12-14T08:54:52Z); live vendor gates remain open. The historical browser claim of 4 passed is backed only by PNG screenshots (no log artifact present). [P4](../p4/00-agent-intelligence-and-economics.md) · [P5](../p5/00-governed-execution-recovery.md) · [CURRENT](../../CURRENT.md)

## Implementation & Controlled Verification
- **Adapter & Governance (`foundation/v3/composio_adapter.py`):** Server-derived `composio_user_id`, strict toolkit/tool allowlist (`ALLOWED_GITHUB_READ_TOOLS`), `EXCLUDED_META_TOOLS` blocking, immutable repository argument enforcement, output redaction/bounding, and untrusted-content tagging.
- **In-Chat Auth Interrupt & Resume (`foundation/v3/composio_routes.py`, `foundation/app.py`, `apps/web/lib/client.ts`, `use-conversation.ts`, `chat-view.tsx`):** Unconnected GitHub CI questions emit `AUTH_REQUIRED` interrupt without executing provider tools, preserve `AgentRun`/`thread_id` allowance, verify Connect Link completion atomically (anti-replay + cross-tenant denial), enforce `ResourceGrantRecord` repository grants, and resume the same run to produce an attributable CI diagnosis.
- **Backend Verification:** `tests/test_p3_1_composio_managed.py` (`2 passed in 3.25s`).
- **Web E2E (historical claim, evidence gap):** `apps/web/tests/account-workspace.spec.ts` (`4 passed in 22.4s`, including full in-chat `AUTH_REQUIRED` → Connect Link → grant → `Continue investigation` resume). Only PNGs are present; no execution log artifact was found.

## Updated Commercial Roadmap (reconciled 2026-12-15)
- `P3` — Account-first connected engineering (locally verified; live gate open)
- `P3.1` — Managed integration platform adoption & in-chat auth/resume (controlled verified; latest focused 46 passed 2026-12-14T08:54:52Z; live vendor gates open)
- `P3-L` — Live managed connector qualification (functional live staging evidence at `5ab1ded`; production external)
- `P4` — Real-model engineering quality, latency & cost (evaluation harness ready; live model authorization required; Groq baseline 1/8, adaptive 0/8 unqualified; no acceptance verdict)
- `P5` — Governed execution recovery (local focused evidence 34 passed before HEAD; PostgreSQL concurrency NOT EVIDENCED; no formal verdict)
- `P6` — Production security, KMS & observability (OpenTelemetry, Prometheus, Grafana) (planned)
- `P7` — External private beta | `P8` — Commercial expansion (planned)
