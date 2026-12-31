# MercurivOps — Master Product Architecture & Implementation Blueprint

> **Single source of truth for MercurivOps product direction, architecture, Open Connector transition, and zero-to-production roadmap.**
>
> **Audited against live repository:** `E:\MM Office\MercurivOps`
> **Branch:** `codex/product-recovery` · **HEAD:** `9e4972a` (M43 + R1–R10 checkpoint commit; 10 local commits ahead of `2fef8d9`, no remote configured) · **Updated:** `2026-12-24`
> **M43 modules added:** `foundation/agent_runtime/document_handoff.py`, `foundation/document_review.py`, `apps/web/components/workspace/{activity-summary,document-review,plan-content,planning-progress}.tsx`, `foundation/agent_runtime/repo_handoff.py` (`R4–R6` contract). See [M43_IMPLEMENTATION_REPORT.md](../milestones/M43_IMPLEMENTATION_REPORT.md).
> **Scope separation:** **MercurivOps** is the platform itself. **Multi-Agent AI Chess Arena** (`mustafaabadshah/Multi-Agent-AI-Chess-Arena`, commit `6a890039fa112be932d1984a64df3f1fa924fd08`) is an external target application used as a reference test case — **not** the platform.
> **Protected evidence check:** `artifacts/p7/p7_3_corrections/production_credential_path_corrected_evidence.json` SHA-256 = `4152B35264CF363AC5C20A60BA2CC54ACB58B45B911991F6ECF7FCA760EC9135` (unchanged).

---

## 1. North Star Product Definition

> **MercurivOps is a multi-tenant, agent-native software engineering and DevOps automation platform.** It combines repository intelligence, technical research, adaptive agent orchestration, managed and native integrations, governed execution, CI/CD, infrastructure automation, deployment, observability, and independent verification into one persistent engineering workspace.
>
> **Architecture in one sentence:** Deep Agents + LangGraph provide reasoning and orchestration; Open Connector, MCP, and native adapters provide capabilities; MercurivOps owns identity, tenancy, governance, approvals, credentials, durable execution, and audit; isolated workers perform the work; independent verification establishes whether it succeeded; PostgreSQL and the evidence layer preserve the truth; OpenTelemetry and operational tooling make the whole system observable.

### Core Invariant

**The agent proposes and reasons. The governance layer decides what is permitted. The execution layer performs the permitted action. The verifier determines whether it actually worked.**

### Six Questions Every Workflow Must Answer

1. **What is this software system?** (code, architecture, dependencies, config, infra, workflows)
2. **What needs to happen?** (evidence-based engineering plan with scope, risks, dependencies, acceptance criteria)
3. **Who or what should do the work?** (appropriate agent, specialist, tool, integration, execution environment)
4. **Is this action allowed?** (identity, tenant, project, resource grant, permission, approval, policy)
5. **Did the work actually succeed?** (independent evidence — never the agent's own claim)
6. **What happens afterwards?** (persist result, reconcile actual state, report deviations, recover safely)

### Four Kinds of Truth (Never Conflate)

| Truth Type | What It Represents | Authority |
| --- | --- | --- |
| Agent reasoning | What the model believes or proposes | Advisory |
| Tool receipt | What a tool actually returned | Execution evidence |
| Platform state | What PostgreSQL records about the workflow | Authoritative application state |
| Independent verification | Whether the result meets acceptance criteria | Verification evidence |

### Four Distinct Outcome States

- `PLAN_CREATED`: a proposed design exists.
- `PLAN_VERIFIED`: repository and provider evidence support the design.
- `IMPLEMENTATION_COMPLETED`: approved changes have been applied.
- `DEPLOYMENT_VERIFIED`: the deployed system passed operational acceptance.

---

## 2. Logical Architecture (Modular Monolith Core)

Keep identity, tenancy, governance, planning, audit, connections, and application APIs in a **modular monolith** initially (`foundation/`). Separate processes only for agent workloads, long-running workflows, untrusted code execution, resource-intensive builds, and infrastructure operations.

```mermaid
flowchart TD
    UX["1. UX: Next.js Workspace (apps/web)"]
    API["2. Application & API Plane (foundation/app.py, routes/)"]
    GOV["3. Governance & Control Plane (authorization, policy, approval_binding, trusted_principal)"]
    AGT["4. Agent Orchestration (Deep Agents, LangGraph, ProgressiveTools, specialists)"]
    INT["5A. Integration Plane (Open Connector, MCP, native adapters)"]
    EXE["5B. Execution Plane (isolated workspaces, Local Agent, Docker, SSH, Cloud)"]
    VER["6. Verification & Evidence Plane (independent verifier, receipts, reconciliation)"]
    DATA["7. Data & Observability Foundation (PostgreSQL, object storage, OTel)"]

    UX --> API --> GOV --> AGT
    AGT --> INT
    AGT --> EXE
    INT --> VER
    EXE --> VER
    GOV --> DATA
    VER --> DATA
    AGT --> DATA
```

### Canonical Execution Hierarchy

```text
Workspace
  └── Project
       └── Conversation
            └── Engineering Request
                 └── Plan (plan_id, digest, risk R0–R3, steps, acceptance criteria)
                      └── Execution
                           ├── Agent Runs
                           ├── Tasks
                           ├── Tool Invocations & Receipts
                           ├── Approvals
                           ├── Artifacts
                           ├── Evidence
                           ├── Verification (PASS | PARTIAL | INSUFFICIENT_EVIDENCE | FAILED)
                           └── Reconciliation
```

---

## 3. Connector Architecture: Open Connector Migration

**Decision (2026-12-23):** Active managed integration provider has moved from **Composio** to **Open Connector Cloud** (`https://api.openconnector.dev`, `INTEGRATION_PROVIDER=openconnector`), sitting behind MercurivOps' provider-neutral governance boundary.

### What Open Connector Owns vs. What MercurivOps Owns

| Owned by Open Connector | Owned by MercurivOps (Never Delegated) |
| --- | --- |
| External OAuth / App flows (`github.oauth2`, etc.) | User identity, org/workspace/project membership |
| Encrypted third-party token vault & refresh | Resource grants & repository access scope |
| Proxy execution (`POST /api/v1/connections/{id}/proxy`) | Approval policies, risk classification, halt/kill-switch |
| Toolkit catalog (`/api/v1/toolkits`) | Execution plans, audit trail, independent verification |

### Remaining Composio Coupling (Observed in Audit)

**Resolved on 2026-12-31:** all of the files below that belong to Composio were removed.

`foundation/v3/composio_adapter.py` is still imported in:
- `foundation/app.py` (lines `385`, `3806`, `15320`)
- `foundation/v3/ci_investigation.py` (lines `37`, `509`)
- `foundation/v3/composio_routes.py` (lines `29`, `406`, `1177`)
- `foundation/v3/workflow_integration.py` (line `51`)

These remain **side-lined / opt-in** (not removed until Phase 3 extracts a clean provider-neutral `IntegrationBroker` protocol backed by Open Connector, MCP, and native adapters).

### Open Connector Live Evidence (2026-12-23)

- Active broker: **Open Connector Cloud** (`https://api.openconnector.dev`, `self_hosted: false`).
- Active Auth Config: `ac_GW8Yr8_OnQa6lQk-3ctGU` (`github.oauth2`, `managedAvailable: true`; old private `github.app` deleted).
- Live user connection: `conn_bfrLEV5iBQ3gxq8ixE-GT` (`active`, scoped to `workspace_id:user_id`).
- Live proxy verified: `POST /api/v1/connections/{id}/proxy` with `endpoint: "/user/repos"` returned **30 real GitHub repositories**.
- Live commit-pinned snapshot verified: `fetch_github_repo_snapshot_via_openconnector()` inspected `mustafaabadshah/Multi-Agent-AI-Chess-Arena` at `6a890039fa112be932d1984a64df3f1fa924fd08` (`119` blobs, `14` priority files, zero secrets read).

---

## 4. File-Backed Implementation Traceability Matrix

| Capability | Primary Code | Status | Evidence / Gap |
| --- | --- | --- | --- |
| Identity, Tenancy & AuthZ (`ADR-029`) | `foundation/identity.py`, `authorization.py`, `trusted_principal.py`, `oidc.py` | `PARTIAL` | Local auth/isolation verified; live production OIDC/KMS external gate open. |
| Governance, Policy & Approvals | `foundation/policy.py`, `approval_binding.py`, `plans.py` | `IMPLEMENTED` | Risk-gated plan approval, halt/kill-switch, decision-only approval enforced. |
| Commercial Data Foundation (`ADR-028`) | `foundation/models.py`, `persistence.py`, `services/migrate_database.py` | `PARTIAL` | PostgreSQL 16/17.7 local migrations & 8-thread concurrency verified; managed prod Postgres/PITR open. |
| Agent Runtime (Deep Agents + LangGraph) | `foundation/agent_runtime/runtime.py`, `specialists.py`, `adaptive_harness.py`, `checkpointer.py` | `PARTIAL` | Active `SUPERVISOR_CORE_RULES` updated; real tool-receipt gating before planning still needs hard runtime enforcement. |
| Progressive Capability Discovery | `foundation/agent_runtime/discovery.py`, `capability_catalog.py`, `tool_adapter.py` | `IMPLEMENTED` | On-demand tool discovery + `build_governed_tools()` active. |
| Intent Classification & Repo Refs | `foundation/agent_runtime/repository_intent.py` | `IMPLEMENTED` | Platform/integration/repo/local-dir intents, bare `owner/repo`, fabricated-URL guard, progress-bar stripper (`24/24` pytest). |
| Open Connector Broker Adapter | `foundation/integrations/openconnector_adapter.py` | `PARTIAL` | Live health, auth-configs, connections, popup connect-link, repo list, and snapshot proxy working. **Gap:** auto-wire snapshot into chat preflight, add read-only snapshot API, handle revocation/expiry reconciliation & receipts uniformly. |
| Composio Legacy Adapter | `foundation/v3/composio_adapter.py`, `composio_routes.py` | `SIDELINED` | Retained for historical compatibility; opt-in only. Migrate remaining `app.py`/`ci_investigation.py` callers behind provider-neutral interface. |
| MCP & Native Adapters | `foundation/v3/*`, `foundation/routes/devices.py`, `local_grants.py` | `PARTIAL` | Local device grants & safe `validate-plan` verified; stdio MCP reads local-only. |
| Flagship 3 Local Docker Validation | `foundation/execution/docker_flagship.py`, `foundation/agent_runtime/plan_validator.py` | `IMPLEMENTED` | `docker compose config` live receipt verified (`Docker 25.0.3`); full `docker build` + test execution loop still to wire into `Approve & start`. |
| Durable Workflow Contract | `foundation/orchestration/workflow_contract.py`, `temporal_adapter.py` | `IMPLEMENTED` (core) | Pure-stdlib state machine verified; Temporal server intentionally not installed yet on 8 GB host. |
| Independent Verification | `foundation/agent_runtime/verification.py` | `IMPLEMENTED` | Correctly flags `INSUFFICIENT_EVIDENCE` when `allowed_tool_receipts == 0` (proven in `run d477bc06652f`). |
| Next.js Workspace UI (`apps/web`) | `chat-view.tsx`, `inline-github-connect.tsx`, `workspace-views.tsx`, `use-conversation.ts` (43 components) | `PARTIAL` | Inline ChatGPT-style GitHub popup + repo dropdown + `Plan deployment` wired (`tsc` clean); full UX reconstruction (Plans/Approvals/Observability/Audit views) pending Phase 8. |
| Active Observability (OTel / Metrics / Alerts) | `foundation/agent_runtime/events.py` (trace events only) | `NOT IMPLEMENTED` | No OTel Collector, Prometheus `/metrics`, Grafana dashboards, Loki/Tempo, or tested alert routing yet. |
| Production Security, KMS, OIDC, CI/CD | — | `NOT IMPLEMENTED` | No remote configured; GitHub Actions, KMS custody, OIDC workload identity, SBOM/signing, and rollback rehearsals open. |

---

## 5. Active Working-Tree Snapshot (`2026-12-23`)

Uncommitted changes on `codex/product-recovery` (HEAD `adc26d88a3093e461f104150f975392ab50ddf25`):
- `M apps/web/components/workspace/chat-view.tsx` — inline GitHub connect card trigger & `onSelectRepo`.
- `M apps/web/components/workspace/workspace-views.tsx` — Open Connector Cloud/Self-Hosted card with `Connect GitHub` & `Refresh status`.
- `M foundation/agent_runtime/repository_intent.py` — fabricated-URL guard, bare `owner/repo` parser, `strip_ascii_progress_bars()`.
- `M foundation/agent_runtime/runtime.py` — evidence-gated `SUPERVISOR_CORE_RULES`.
- `M foundation/app.py` — Open Connector status/connect-link/repos routes, live state merged into chat preflight, accurate `self_hosted` flag.
- `M foundation/integrations/openconnector_adapter.py` — Cloud health probe, auth configs, connections, connect-link, repo proxy, commit-pinned snapshot fetcher.
- `M tests/test_openconnector_adapter.py` — 6 unit tests covering Open Connector adapter.
- `?? apps/web/components/workspace/inline-github-connect.tsx` — inline ChatGPT-style GitHub popup + repo dropdown + `Plan deployment`.

---

## 6. Deployment & Observability Principles

1. **Simplest viable initial topology:** managed container runtime or secured single-host Docker Compose + managed PostgreSQL + object storage + HTTPS + external/managed observability. **Do not mandate Kubernetes, Argo Rollouts, Terraform modules, Redis, or a self-hosted Loki/Tempo stack** before real workload evidence justifies them.
2. **CI/CD hygiene:** use `GITHUB_TOKEN` (not `GHCR_TOKEN`), GitHub Actions OIDC / short-lived credentials (not long-lived `KUBECONFIG_*`), build once & promote immutable image digests, run a **single controlled migration job** (never per-replica initContainers), verify commands against the actual repo manifests (e.g., do not invoke `alembic upgrade head` when `has_alembic: false`).
3. **Active observability:** low-cardinality labels only (no user/repo/game IDs or raw prompts), Prometheus error-rate ratio `sum(rate(http_requests_total{status=~"5.."}[5m])) / clamp_min(sum(rate(http_requests_total[5m])), 1e-9)`, trace correlation across request → plan → agent run → tool receipt → verification, tested alert routing with owner + runbook, strict secret/PII redaction.

---

## 7. Zero-to-Production Roadmap (Gate-Driven)

| Phase | Goal | Exit Gate | Current Status |
| --- | --- | --- | --- |
| **Phase 0** | Real baseline audit & preservation | Exact commit, file-backed matrix, protected evidence hash verified | `DONE (2026-12-23)` |
| **Phase 1** | Stable platform contracts | 16 contracts (identity, connector, policy, approval, plan, receipt, verification, telemetry) documented & tested | `IN PROGRESS` |
| **Phase 2** | Governance & multi-tenant foundation | Tenant isolation, grants, approvals, revocation, audit proven | `PARTIAL` (local verified; prod KMS/OIDC open) |
| **Phase 3** | Open Connector provider migration | Provider-neutral interface, auto-wired snapshot preflight, read-only snapshot API, revocation/receipts, remove obsolete Composio assumptions | `IN PROGRESS` (live OAuth/repos/snapshot working) |
| **Phase 4** | Agent-native chat execution | Hard tool-receipt gate before planning, `draft_governed_plan` enforced, checkpoint/resume, durable execution timeline | `PARTIAL` |
| **Phase 5** | Repository intelligence & isolated execution | Commit-pinned snapshots (public+private), evidence-backed plans, `Approve & start` → real sandbox/Docker validation & signed receipts | `IN PROGRESS` |
| **Phase 6** | Durable execution & recovery | Leases, fencing, idempotency, restart recovery, ambiguous-state reconciliation | `PARTIAL` (local PG 8-thread verified) |
| **Phase 7** | CI/CD & infrastructure capabilities | GitHub Actions, Docker build/publish, 1 cloud target, migrations, IaC (Terraform/Ansible/K8s where justified) | `NOT STARTED` (after Phase 5) |
| **Phase 8** | Frontend workspace reconstruction | Full UI coverage: Plans, Approvals, Connections, Executions, Observability, Audit | `PARTIAL` |
| **Phase 9** | Production security qualification | Threat model, KMS, OIDC, SSRF/injection, image/SBOM scanning, backup/restore drill | `NOT RUN` |
| **Phase 10** | Deployment, active observability & ops | Staging + prod topology, OTel Collector, dashboards, tested alerts, rollback drill | `NOT RUN` |
| **Phase 11** | Commercial SaaS launch & scale | Self-serve billing, quotas, self-hosted packaging, IDE/desktop, scheduled workflows | `NOT RUN` |

### Next Execution Slice (Immediate Priority)

1. **Auto-wire `fetch_github_repo_snapshot_via_openconnector()` into chat preflight** (`foundation/app.py`) when a user names/selects a repo while connected via Open Connector (eliminates `INSUFFICIENT_EVIDENCE` for both public & private repos).
2. **Expose read-only snapshot API** (`GET /workspaces/{workspace_id}/integrations/openconnector/github/repos/{owner}/{repo}/snapshot`).
3. **Hard-gate planning turns**: require real tool/snapshot evidence + `draft_governed_plan` on execution requests; auto-strip ASCII progress bars via `strip_ascii_progress_bars()`.
4. **Extract provider-neutral `IntegrationBroker` protocol** so `app.py`, `ci_investigation.py`, and `workflow_integration.py` stop importing `composio_adapter` directly.
5. **Wire `Approve & start` → `persist_and_validate_flagship3`** so approved plans actually generate files, validate in Docker, and return signed SHA-256 receipts inside chat.
6. **Checkpoint commit** on `codex/product-recovery` once verified (requires operator authorization).
