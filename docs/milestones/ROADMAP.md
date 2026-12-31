# MercurivOps roadmap (v2.0)

## Active Master Blueprint (reconciled 2026-12-23)

> **Authoritative blueprint & Phase 0–11 gate-driven roadmap:** [MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md](../architecture/MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md) (HEAD `adc26d88a3093e461f104150f975392ab50ddf25`, branch `codex/product-recovery`, no remote). **Open Connector Cloud** (`github.oauth2`) is now the active managed integration provider (live popup OAuth, 30 repos, commit-pinned snapshot proxy verified); Composio is sidelined. **Immediate execution order:** (1) auto-wire Open Connector snapshot into chat preflight + snapshot API, (2) hard-gate planning turns on real evidence + `draft_governed_plan`, (3) extract provider-neutral `IntegrationBroker` protocol, (4) wire `Approve & start` → real Docker validation & signed receipts, (5) Phase 8 UX reconstruction, (6) Phase 9–10 security, staging, active observability (OTel/metrics/tested alerts), and rollback. Historical status below is retained verbatim.

## Active status (reconciled 2026-12-15)

> **2026-12-31:** Composio was removed. The P3.1 and P3.2 lines below are history ([correction plan](../architecture/CORRECTION_PLAN.md), part 2, step 1).

> **Reconciliation (2026-12-15):** Repository state is branch `codex/product-recovery`, HEAD `b66fb1f5f1cb1152894b1e12375286ce18e3da52` (2026-12-15 08:41:03Z), `main` at `a7a3ef7` (2026-12-11 sanitized recovery baseline), 41 commits, working tree clean, and **no configured remote**. Hosted GitHub Actions is **NOT RUN** because no remote exists. Current architecture authority is [ADR-030 v4.1](../architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md) and [CURRENT.md](../CURRENT.md). **Final full acceptance on HEAD is NOT RUN**; no complete uninterrupted `verify.ps1 -Mode acceptance` exists after the latest commits. Latest preflight (2026-12-15T08:40:33Z) recorded Ruff PASS and `tsc` clean.

- **P5 — Governed execution recovery (local focused evidence; no formal verdict):** Mage leases, monotonic fencing, renewal, late finalize rejection, no duplicate trigger, ambiguous dispatch manual reconciliation, revocation-preserving receipts and concurrent restart claim were committed through `a071675`, `cc2d408`, and `b66fb1f` (HEAD). Latest focused run: **34 passed** at 2026-12-15T08:36:08Z (before HEAD commit), covering stale recovery plus Mage worker/restart/execution. `tests/test_p5_postgres_concurrency.py` (7 `postgres`-marked tests) was added at HEAD but is **NOT EVIDENCED** (no artifact/log proves execution). No formal P5 verdict exists. [P5 scope and evidence](../architecture/p5/00-governed-execution-recovery.md)
- **Stabilization (`f9cb897`, `39e1ce4`):** UX fixes; latest focused run **6 passed** (2026-12-15T07:45Z). No phase document or formal verdict.
- **P4 — Evaluation harness ready, live model authorization required:** Focused harness checks **5 passed**. Free-tier Groq evaluation attempts were **NOT QUALIFIED** (baseline 1/8 scenarios, adaptive 0/8; rate/quota limits and malformed tool JSON). **No P4 acceptance verdict.** Adaptive harness profiles are not wired to primary routes; `LocalEvidence`/classify_intent remain deterministic. [P4 scope and economics](../architecture/p4/00-agent-intelligence-and-economics.md)
- **P3.2 locally verified — Autonomous managed harness:** Keyword routing removed; real LangGraph interrupt/resume; autonomous managed discovery/invocation. Latest focused run **52 passed**; live gate open. [P3.2 evidence](../architecture/p3.1/02-p3-2-autonomous-harness.md)
- **P3.1 controlled verified — Managed integration adoption:** Composio Sessions in-chat auth interrupt/resume and grants; latest focused run **46 passed** (2026-12-14T08:54:52Z); live vendor gates open. Historical docs claim browser 4 passed, but only PNGs are present as evidence. [P3.1 evidence](../architecture/p3.1/01-p3-1-gate-and-evidence.md) · [Composio decision](../architecture/p3.1/00-composio-evaluation-and-decision.md)
- **P3 locally verified / live gate open — Account-first connected engineering:** Verdict `P3_ACCOUNT_FIRST_CONNECTED_ENGINEERING_LOCAL_VERIFIED_LIVE_GATE_OPEN`. Reconciled **631 passed, 9 skipped, 0 failed** across 120 test files, summed from 7 batches at base `3ae3ac1` — explicitly **not** an uninterrupted single run. Local OAuth authorization-code/PKCE/state/callback for GitHub and GitLab.com is implemented (`foundation/v3/account_oauth.py`, `foundation/account_routes.py`) with controlled tests; `USER`/`PROJECT`/`ORGANIZATION` sharing is implemented; Alembic `p3_001` migration added. [P3 implementation and closure](../architecture/p3/00-implementation-and-gates.md)
- **P3-L — Live managed integration evidence (production external):** Functional live staging evidence at commit `5ab1ded`: GitHub OAuth, CI read, continuation and disconnect on `mustafaabadshah/mercurivops-p3l-staging`, run `49274835764`. Production Path B remains **BLOCKED-EXTERNAL** (least privilege, managed KMS/recovery, PostgreSQL/HTTPS/OIDC, independent review, signing, telemetry). Staging used a personal account and did not independently prove upstream token invalidation. [Live prerequisites](../architecture/p3/06-live-read-only-prerequisites.md)
- **P2 locally verified — Agent harness effectiveness:** Progressive capability disclosure, runtime events/cancellation and durable whole-run controls passed local qualification: 586 fresh backend cases, 32 reconciled browser cases, packaged native evidence, and PostgreSQL run allowances. Live model quality, independent review and commercial gates remain open. [P2 results](../architecture/p2/00-implementation-and-gates.md)
- **P1 locally verified — Architecture v4.1:** First-use readiness, shared model gateway and truthful activity containment passed local qualification. Live providers and commercial gates remain open. [ADR-030 v4.1](../architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md) · [P1 results](../architecture/p1/00-implementation-and-gates.md)
- **Acceptance evidence status:** Latest preflight `2026-12-15T08:40:33Z` (Ruff PASS, `tsc` clean). Earlier full backend runs: product-recovery 394 passed/1 skipped; M63.1 363 passed/1 skipped; P3 reconciled 631 passed/9 skipped. No final HEAD acceptance exists. [Live index](../CURRENT.md)
- **Remaining local defects (source audit):** (a) `ensure_schema_columns` misses `project_sources.connection_id`/`resource_id` added by `p3_001` (legacy dev/worker SQLite risk); (b) `create_v31_connection`/rotate never set `credential_version`; (c) Composio repo grant trusts client `installation_id`/`repository_id` (UI hardcodes 1/1) and uses `resource_label`; (d) connector forms hardcode `auth_strategy` `github_app` for non-Jenkins providers; (e) legacy UI panels still rendered, duplicate Connectors view ids, dead planned-card branch, root prototype `web/` still checked; (f) adaptive harness profiles not wired to primary routes; (g) `LocalEvidence` model/classify_intent remain deterministic; (h) P4 live eval unqualified; (i) P5 PostgreSQL concurrency not evidenced; (j) no final HEAD acceptance. [Current index](../CURRENT.md)

## Historical milestone status (retained; not current)

- **M61:** Repository-to-deployment operational validation passed local acceptance (253 backend tests, production build, and 30 integrated + 4 mocked browser tests, including the M61 journey; real reference-app execution, operation-specific health, engineering-content binding, and the full chat-first operational lifecycle). M61.1 is ready. Live providers and production deployment gates remain open. [Final sign-off](M61_FINAL_SIGNOFF_REPORT.md) · [Handoff](M61_1_HANDOFF.md)

- **M60:** Governed Kubernetes, Helm and GitOps passed local acceptance (240 backend tests, production build, and 29 integrated + 4 mocked browser tests, including the Kubernetes restart, Helm and GitOps journeys and the governed GitOps PR pathway through M50). M61 is ready. Live providers and production deployment gates remain open. [Final acceptance](M60_FINAL_ACCEPTANCE_REPORT.md) · [Continuation VI](M60_CONTINUATION_VI_REPORT.md)

- **M59:** Governed Google Cloud engineering passed local acceptance (233 backend tests, production build, and 26 integrated + 4 mocked browser tests, including the GCP stop journey). M60 is ready for local implementation. Live providers and production deployment gates remain open. [Final acceptance](M59_FINAL_ACCEPTANCE_REPORT.md) · [Continuation IV](M59_CONTINUATION_IV_REPORT.md) · [Continuation III](M59_CONTINUATION_III_REPORT.md)

- **M61.1 proposed:** Governed Mage DataOps/MLOps integration after the original M61 vertical slice. [Mage provider ADR](../architecture/adr/ADR-026-optional-governed-mage-provider.md)

- **M58:** Governed Azure VM deallocation passed local backend, production build and browser acceptance alongside existing Azure exact-grant reads. M59 is ready for local implementation. Live providers and production deployment gates remain open. [Continuation report](M58_CONTINUATION_I_REPORT.md) · [Initial Azure read report](M58_EXECUTION_REPORT.md)

- **M57:** Governed AWS engineering passed local backend, production build and browser acceptance. Live provider validation and credential remediation remain open. [Final acceptance](../../artifacts/m57-final-acceptance/final-regression/acceptance.json)

- **M41:** Governed stdio MCP reads and saved receipts are verified locally. MCP mutation acceptance and production remote transport remain open. M42 remains gated. [Execution report](M41_FINAL_EXECUTION_REPORT.md)

- **M40.7.1:** Local M40 acceptance passed. M41 is ready for governed local MCP implementation with reviewed, controlled servers. [Execution report](M40_7_1_FINAL_EXECUTION_REPORT.md) · [Consolidated acceptance](M40_CONSOLIDATED_ACCEPTANCE.md)

- **M40.7:** Edge exercised exact project-chat approval and a real verified Local Agent patch in a disposable copy. Frontend parity remains partial and M41 remains gated. [Execution report](M40_7_FINAL_EXECUTION_REPORT.md) · [Consolidated acceptance](M40_CONSOLIDATED_ACCEPTANCE.md)

- **M40.6.1:** The [execution report](M40_6_1_FINAL_EXECUTION_REPORT.md) records local SDK verification for credential-backed reads, active health, and the governed patch. M40.7 is ready. M41 remains gated.
- **M40.6:** The [execution report](M40_6_FINAL_EXECUTION_REPORT.md) covers reviewed project connector provisioning and dynamic Deep Agents invocation. The remaining M40.6 gates are tracked there.
- **M40.5:** See the [Local Agent mutation execution report](M40_5_FINAL_EXECUTION_REPORT.md) for exact approvals, durable dispatch, and reconciliation. M41 remains gated.
- **M40.4:** Common connector lifecycle routes, Knowledge revocation fixes, and Local Agent dispatch guards are covered in the [execution report](M40_4_FINAL_EXECUTION_REPORT.md). M41 remains gated.
- **M40.3:** The active Next.js workspace was rebuilt and three connector families share governed read operations. The [execution report](M40_3_FINAL_EXECUTION_REPORT.md) records the remaining connector and acceptance gates. M41 is gated.
- **M40.2 corrective work:** See the [M00–M40 evidence review](M00_M40_CONSOLIDATED_AUDIT.md) and [execution report](M40_2_FINAL_EXECUTION_REPORT.md) for current results and remaining gates. The milestones below retain their historical descriptions.

- **Historical foundation baseline (retained; not current):** Local Git repository initialized (`.git` present; `.gitignore` excludes secrets, `.pem`, `.key`, local vaults, and SQLite files). All 6 software phases (`M00–M29`) are implemented across `foundation/`, `apps/web/`, `sdk/`, `cli/`, and `lab/` (`42 passed, 1 skipped` in `tests/`, `ruff` clean, `tsc` & `next build` passing, 10/10 browser QA walkthrough verified). The `42 passed, 1 skipped` accounting is historical and is **not** current verification; see [CURRENT.md](../CURRENT.md) for reconciled current evidence.
- **Remaining External / Operational Runs (reconciled 2026-12-15):**
  - **Current external gates (not closed by local qualification):** live OIDC/identity; managed KMS/recovery authority; live provider consent/least privilege; hosted Linux isolation; private artifacts; signed distribution/updater; OpenTelemetry/Prometheus/Grafana; hosted CI (GitHub Actions `NOT RUN` — no remote configured); billing/entitlements; independent architecture/security review; P4 live model authorization/evaluation; P5 PostgreSQL concurrency evidence; final full acceptance on HEAD `b66fb1f`; authorized remote.
  - **Local qualification status (distinct from external gates):** P1/P2/P3/P3.1/P3.2 local verification recorded in the active status above and [CURRENT.md](../CURRENT.md); local PostgreSQL qualification was executed in R1.1/R1.2/P3 batches (including the 49-case security batch and P3 reconciled 631 passed/9 skipped across 120 files, summed from 7 batches, not one uninterrupted run). The historical statements below about local PostgreSQL `NOT RUN` are retained only as dated historical record.
  - **Historical internship-track external records (retained):**
    - **PostgreSQL CI** (`NOT RUN` locally — Docker daemon is not running; `test_postgresql_schema_and_workspace` runs in GitHub Actions CI when `MERCURIVOPS_TEST_POSTGRES` is set).
    - **Live `kind`/`k3d` + Argo CD + Prometheus Cluster** (`NOT RUN` — `kind` and `k3d` are not installed; use [lab.ps1](file:///e:/MM%20Office/MercurivOps/lab/scripts/lab.ps1) and [compose.lab.yml](file:///e:/MM%20Office/MercurivOps/lab/compose.lab.yml) once Docker Desktop is started).
    - **20-Minute Recorded Demo (`D6`) & `v1.0-final` Tag** (operator recording & release sign-off pending).
- See [PHASE_1.md](PHASE_1.md), [PHASE_2.md](PHASE_2.md), [OPERATIONS_RUNBOOK.md](../runbooks/OPERATIONS_RUNBOOK.md), and [EVALUATION_REPORT.md](../evaluations/EVALUATION_REPORT.md).

---

## Part A — 12-Week Internship Delivery Roadmap (MercurivOps Lab)

MercurivOps satisfies the **Mercurial Minds AADE-INT-01** assignment as its first validated release (**6 phases, 12 weeks**), targeting **Distinction (`44/75` use cases)** with **Pass (`18/75`)** as the first protected gate.

### Completion Gates

| Gate | Requirement |
| --- | --- |
| **Pass (`18/75`)** | All 6 Core `AGT` cases (`AGT-01`–`AGT-06`) + 12 additional Core cases from ≥ 7 other domains, covering all 9 use case types (`Platform`, `Generate`, `Detect`, `Diagnose`, `Remediate`, `Operate`, `Optimise`, `Govern`, `Assist`). Recommended first 18: `AGT-01`–`06`, `CI-01`–`03`, `IAC-01`–`03`, `K8S-01`–`02`, `REL-01`, `FIN-02`, `DX-01`, `DOC-01`. |
| **Merit (`34/75`)** | All 34 Core use cases completed and evaluated. |
| **Distinction (`44/75`)** | All 34 Core + ≥ 10 Stretch use cases (`AGT-07`, `AGT-08`, `CI-05`, `IAC-04`, `IAC-05`, `OBS-05`, `INC-05`, `SEC-05`, `DX-04`, `DOC-03`) completed and measured. |

### Phase 1 — Foundation (Weeks 1–2)
| Milestone | Deliverable |
| --- | --- |
| M00 | Reconciled PRD, v2.0 technical architecture, threat model, and 75-use-case registry |
| M01 | Monorepo and development baseline |
| M02 | Reproducible multi-service lab (`lab/sample-app/`) |
| M03 | GitHub Actions, Kubernetes (`kind`/`k3d`), and monitoring baseline |
| M04 | Threat model, `L0–L4` autonomy rules, and use case registry |
**Exit gate:** One-command lab startup and mentor-approved design document.

### Phase 2 — Agent Core (Weeks 3–4)
| Milestone | Deliverable |
| --- | --- |
| M05 | Deep Agents orchestration and persistent state |
| M06 | Typed tool gateway and multi-provider adapters |
| M07 | Policy, `L0–L4` autonomy, and approval engine |
| M08 | Global kill switch (`Emergency Halt`) and `Safe Mode` (`AGT-06`) |
| M09 | Evaluation harness (`AGT-04`) and tamper-evident audit telemetry |
**Exit gate:** All 6 mandatory Agent Platform Core use cases (`AGT-01`–`AGT-06`) independently verified.

### Phase 3 — Build and Provision (Weeks 5–6)
| Milestone | Deliverable |
| --- | --- |
| M10 | GitHub App integration and repository intelligence |
| M11 | CI/CD generation, triage, and auto-fix PRs (`CI-01`–`CI-03`) |
| M12 | OpenTofu and infrastructure plan analysis & drift PRs (`IAC-01`–`IAC-03`) |
| M13 | Kubernetes, Helm, and GitOps (Argo CD) operations (`K8S-01`–`K8S-03`) |
**Exit gate:** Selected `CI`, `IAC`, and `K8S` scenarios complete end to end via GitOps PRs.

### Phase 4 — Operate (Weeks 7–8)
| Milestone | Deliverable |
| --- | --- |
| M14 | Monitoring and instrumentation (`OBS-01`, `OBS-02`) |
| M15 | Incident detection and root cause analysis (`INC-01`, `INC-02`) |
| M16 | Approved runbook execution and rollback (`INC-03`, `INC-04`) |
| M17 | Progressive deployment and release management (`REL-01`, `REL-02`) |
| M18 | Quality checks and post-deployment smoke verification (`QA-01`, `QA-02`) |
**Exit gate:** An injected operational fault is detected, diagnosed, safely remediated, and independently verified under lab autonomy policy.

### Phase 5 — Secure and Optimize (Weeks 9–10) (internship track; distinct from recovery P5 in the active status above)
| Milestone | Deliverable |
| --- | --- |
| M19 | DevSecOps and secret leak response (`SEC-01`–`SEC-03`) |
| M20 | Database backup restore verification (`DB-01`) |
| M21 | FinOps anomaly detection and idle resource cleanup (`FIN-01`, `FIN-02`) |
| M22 | ChatOps and developer experience (`DX-01`) |
| M23 | Governance audit and living runbooks (`GOV-01`, `DOC-01`) |
| M24 | Core coverage completion (34/34) and selected 10 Stretch cases |
**Exit gate:** Complete Core coverage target with verified remediation scenarios.

### Phase 6 — Harden and Present (Weeks 11–12)
| Milestone | Deliverable |
| --- | --- |
| M25 | Full evaluation and regression suite |
| M26 | Security and failure recovery testing |
| M27 | Reproducibility and performance testing |
| M28 | Documentation, runbooks, and final reports |
| M29 | Recorded 20-minute demonstration and `v1.0-final` release sign-off |
**Exit gate:** Evaluation report complete, all claimed use cases evidenced, demonstration delivered, and final repository tagged `v1.0-final`.

### Mandatory Internship Deliverables (`D1–D8`)

| ID | Deliverable | Due |
| --- | --- | --- |
| D1 | Design document, agent roles, permissions, autonomy, and risks | Week 2 |
| D2 | Source repository with tests and README (`v1.0-final`) | Week 12 |
| D3 | One-command reproducible lab setup and teardown | Week 2; final Week 12 |
| D4 | Evaluation report with success, failures, cost, and latency | Week 12 |
| D5 | Runbooks and user guide | Week 12 |
| D6 | Recorded 20-minute demonstration covering ≥ 5 use cases (including ≥ 1 safe failure) | Week 12 |
| D7 | Weekly one-page progress reports | Every week |
| D8 | Final report and recommendations | Week 12 |

### Use Case Definition of Done (0/8 Checklist)

- [ ] Triggered through chat, webhook, alert, or schedule
- [ ] Executed through the authorized typed tool layer
- [ ] Correct autonomy level (`L0–L4`) and approval policy enforced
- [ ] Independent verification confirms expected outcome
- [ ] Failure has bounded retry, rollback, or escalation behavior
- [ ] Complete decision and execution audit record exists
- [ ] Replayable evaluation scenario passes
- [ ] Runbook describes behavior, limits, and disable mechanism

---

## Part B — Long-Term Commercial Roadmap (Commercial V1 & Platform)

After validating **MercurivOps Lab**, the platform expands into the full commercial SaaS and self-hosted product across 41 long-term milestones:

- **Foundation (`M00–M05`)**: Product contracts, monorepo, auth & multi-tenancy, GitHub App, repository intelligence, LLM gateway & BYOK.
- **Agentic Engineering MVP (`M06–M13`)**: Deep Agents orchestration, durable execution, OPA policy, isolated sandboxes, multi-file SWE agent, GitHub PR ops, CI/CD, DevSecOps.
- **Multi-Cloud Commercial V1 (`M14–M24`)**: Cloud identity federation, OpenTofu/Terraform, AWS ECS/Fargate, Azure Container Apps, GCP Cloud Run, release/rollback, GitHub administration, monitoring, bounded self-healing, scheduled automations, metered billing.
- **Production Commercialization (`M25–M31`)**: Advanced UX, continuous evaluation platform, load/recovery hardening, security review, Helm/Compose self-hosted distribution, private beta, Commercial V1 release.
- **Ecosystem Expansion (`M32–M40`)**: Public API/SDKs/CLI, Provider Extension SDK, MCP ecosystem, GitLab & Bitbucket, Jenkins, advanced Kubernetes, enterprise SSO/SCIM, hybrid private workers, multi-repo platform autonomy.

> **Reconciliation (2026-12-15):** This `0/23` checklist is historical planning state, not a current scorecard. Current local qualification (including local PostgreSQL and P1–P5 local evidence) is recorded in the active status above and [CURRENT.md](../CURRENT.md); commercial release still requires the remaining external gates above, independent review and final acceptance on HEAD. The checkboxes are left unchanged as historical planning state.

### Commercial V1 Release Gate (0/23)

#### Core application
- [ ] Authentication and tenant isolation verified
- [ ] Repository intelligence grounded in actual code
- [ ] Streaming chat and persistent sessions verified
- [ ] Deep Agent orchestration passes evaluation suite

#### Execution and governance
- [ ] Approved plans execute and resume reliably
- [ ] Sandbox isolation verified
- [ ] High-risk approval gates enforced
- [ ] All external mutations auditable
- [ ] Independent verification implemented

#### GitHub and cloud
- [ ] GitHub integration tested with live repositories
- [ ] CI/CD creation and failure repair verified
- [ ] Security scanning and remediation verified
- [ ] AWS deployment path verified
- [ ] Azure deployment path verified
- [ ] Google Cloud deployment path verified
- [ ] Rollback and health checks verified

#### Commercial readiness
- [ ] Scheduled and event-driven automation verified
- [ ] Billing and usage accounting verified
- [ ] Performance targets tested
- [ ] Backup and recovery tested
- [ ] Production self-hosting verified
- [ ] Security review completed
- [ ] Documentation and runbooks completed
