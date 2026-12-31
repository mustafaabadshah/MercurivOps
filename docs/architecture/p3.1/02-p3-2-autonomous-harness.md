# P3.2 Autonomous Managed Tool Harness — Evidence & Checklist

> **Removed on 2026-12-31.** The Composio code described here is no longer in MercurivOps. GitHub goes through Open Connector only. This page stays as a record ([why](../CORRECTION_PLAN.md)).

**Verdict:** `P3_2_AUTONOMOUS_MANAGED_HARNESS_LOCAL_VERIFIED_LIVE_GATE_OPEN`
**Status reconciliation (2026-12-15):** P4 evaluation harness is ready, live model authorization is required, free-tier Groq attempts were not qualified (baseline 1/8 scenarios, adaptive 0/8; rate/quota limits and malformed tool JSON) and there is no P4 acceptance verdict. P5 has local focused evidence (34 passed 2026-12-15T08:36:08Z before HEAD `b66fb1f`; `tests/test_p5_postgres_concurrency.py` 7 postgres-marked tests **NOT EVIDENCED**; no formal verdict). P3-L has functional live staging evidence (`5ab1ded`, run `49274835764`); production remains external. Latest focused P3.2 backend run: **52 passed**; live gate open. [P4](../p4/00-agent-intelligence-and-economics.md) · [P5](../p5/00-governed-execution-recovery.md) · [CURRENT](../../CURRENT.md)

## Confirmed P3.1 Gaps Corrected in P3.2
1. **Removed keyword routing in [app.py](file:///e:/MM%20Office/MercurivOps/foundation/app.py):** Eliminated `wants_github_ci` phrase matching; all managed requests now enter `MercurivOpsAgentRuntime` (`Deep Agents` + `LangGraph` + `ProgressiveTools`).
2. **Real LangGraph `interrupt(...)` & `Command(resume=...)` ([tool_adapter.py](file:///e:/MM%20Office/MercurivOps/foundation/agent_runtime/tool_adapter.py), [runtime.py](file:///e:/MM%20Office/MercurivOps/foundation/agent_runtime/runtime.py)):** Added `discover_capabilities` managed-tool discovery (`connected` / `auth_required` / `grant_required`) and `invoke_managed_tool`, which suspends at `langgraph.types.interrupt(...)` when authorization or a repository grant is missing and resumes inside the same checkpoint via `deep_runtime.resume_turn(...)`.
3. **Eliminated hardcoded `/resume-managed` workflow ([composio_routes.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/composio_routes.py)):** `/resume-managed` now invokes `deep_runtime.resume_turn(...)` with fresh `ToolRuntimeContext` and current canonical authority checks (`authorize_grant`), allowing the model itself to select follow-up tools (`GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY`, `GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN`) or handle `cancel=True` cleanly.

## Verification Summary (Controlled Harness)
- **Autonomous Outcomes A–E (`tests/test_p3_1_composio_managed.py`):** **3 passed in 12.19s** (unconnected LangGraph `interrupt` -> Connect Link + grant -> checkpoint resume -> model tool selection; already-connected autonomous execution; `cancel=True` zero provider calls; revoked grant blocked; cross-tenant isolation).
- **Web E2E (`account-workspace.spec.ts`):** **4 passed in 24.5s** against production Next.js + real FastAPI/LangGraph runtime.

## P3-L Owner Prerequisites (Composio Live Qualification)
1. Provision `COMPOSIO_API_KEY` through the environment/secret manager (never in Chat/Git).
2. Configure a **custom read-only GitHub OAuth Auth Config** in Composio if Composio's default GitHub scopes exceed read-only.
3. Enforce MercurivOps `ResourceGrantRecord` per-repository selection alongside Composio's `connected_account_id` (Composio's OAuth app alone does not replace MercurivOps repository-level grants).
4. Allow callback `<MERCURIVOPS_PUBLIC_API>/api/v1/account-authorization/github/callback` (HTTPS outside loopback dev).
5. Confirm DeepSeek key rotation and obtain explicit owner authorization for **P3-L** on a synthetic staging repository before starting **P4**. **Dated note (2026-12-15):** P3-L functional live staging evidence was later recorded at `5ab1ded` (using the personal staging account, which did not independently prove upstream token invalidation), and P4/P5 work has since started; explicit authorization for live models and production external gates remains required.
