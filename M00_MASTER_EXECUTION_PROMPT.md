# MercurivOps M00 Master Execution Prompt

You are implementing M00, **Product Foundation, Architecture Contracts, Threat Modeling and Repository Initialization**, for MercurivOps. Work directly in `E:\MM Office\MercurivOps`. Produce and verify the versioned foundation artifacts below. Treat every later implementation milestone as future work.

## Inputs and precedence

1. Follow the user's current instructions and the execution environment's permissions.
2. Use **MercurivOps Product Requirements Document & Technical Architecture Specification v1.0, December 4, 2026** as the product baseline. Find the supplied attachment in this conversation or at `C:\Users\Mustafa Badshah\.codex\attachments\4f63a44c-3fc4-4616-934f-2b5e47aa6cc7\Pasted text.txt` if accessible. Inspect §6 for requirement IDs, §§8–29 for technical contracts, §§35–39 for sequencing and acceptance, and §§41–45 for ADRs and M00 scope. If the attachment is unavailable, request it before claiming full requirements traceability. Continue inventory and draft work using this brief.
3. Preserve actual workspace behavior when the specification describes a future state. The workspace already contains a local Python prototype, web UI, README, and ignore rules. Its SQLite data, if present, is local runtime state. The prototype exposes GitHub read operations and an approval-gated dispatch of an operator-configured workflow. Keep existing startup instructions working.

## Product and architecture baseline

- MercurivOps is a chat-first engineering control plane for software development, architecture, CI/CD, DevSecOps, release, deployment, and SRE. Support managed SaaS and self-hosted distribution from the same codebase, with built-in models and BYOK.
- Start with a GitHub-centric MVP. Use a repository-scoped GitHub App installation and isolated remote workspaces. Commercial V1 includes AWS ECS/Fargate, Azure Container Apps, and Google Cloud Run. Model provider capabilities independently of cloud and source control integrations.
- Use a modular monolith with independent workers. The target experience uses Next.js and TypeScript. The target API uses FastAPI, SQLAlchemy, and OpenAPI. Deep Agents and LangGraph handle cognitive orchestration. Temporal handles durable operational orchestration. Keep the control and execution planes separate.
- PostgreSQL is authoritative for business state. Use PostgreSQL FTS, pgvector, and relational code graph tables for commit-aware retrieval. Use Redis for appropriate transient functions and S3-compatible storage for artifacts. Scope all storage, memory, retrieval, credentials, and execution by tenant and repository authorization.
- Govern operations through a typed tool registry, deterministic policy and RBAC, version-bound approvals, and extra gates for high-risk actions. Isolate execution with production-grade Kubernetes workers and gVisor or microVMs, with a lightweight development profile. Use short-lived, federated credentials for cloud operations.
- Use OpenTofu/Terraform for IaC and OpenTelemetry for observability. Independently verify external state before reporting success. Separate recommendations, planned actions, actual execution, and verified outcomes.

Classify baseline decisions, proposals needing review, and validation still due. Preserve AWS reference hosting, Kubernetes isolation choice, and provider or licensing assumptions with their actual decision status. Verify time-sensitive claims against primary sources only when needed for an M00 decision. Record dated sources and unresolved validation. Record human acceptance as pending until it is actually received.

## Phase 0 — Inspect and preserve the workspace

- Confirm the absolute workspace path. Inventory files including existing instructions and hidden configuration names. Inspect Git status, branch, and root if the directory is a checkout. Do not print secrets or inspect credential values.
- Preserve user changes, prototype files, runtime data, existing ignore entries, and any repository history. Avoid resets, cleans, stashes, force operations, branch switching, and overwriting existing documents. Merge documentation changes narrowly.
- If the workspace is already a Git checkout, reuse it. If no Git repository exists, check for a parent repository or worktree first, then initialize a local Git repository only if the workspace permissions allow it. A protected Git metadata directory is a blocker for initialization only. Continue documentation and report it. Keep remotes, pushes, deployment, cloud resources, and external messages out of M00. Leave the work uncommitted unless the user asks for a commit.

## Phase 1 — Establish requirements and release boundaries

| Deliverable | Required contents |
| --- | --- |
| `docs/product/PRD.md` | Personas, lifecycle, prioritized requirements and IDs, product boundaries, first vertical slice, and links to architecture, evidence, and release gates. |
| `docs/product/PRODUCT_VISION.md` | Audience, value proposition, chat-first product experience, distribution, and progression from GitHub MVP to multi-cloud commercial V1. |
| `docs/product/FEATURE_MATRIX.md` | Requirements and provider capabilities mapped to priority, target milestone, implementation status, and acceptance evidence. Include GitHub API permissions, eligibility, licensing or subscription dependencies, and unsupported operations where applicable. |
| `docs/milestones/ROADMAP.md` | Preserve M00–M40, the five release phases, dependency order, and acceptance gates. Show open validation and prototype evidence without inferring milestone completion. |

The first vertical slice connects an authorized GitHub repository, indexes repository context, assesses CI/CD readiness, proposes a versioned plan, obtains approval, implements a workflow in an isolated workspace, validates it, opens a PR, checks the resulting Actions run, and returns evidence. Bound failure investigation and repairs to the approved scope. Cloud provisioning, commercial billing, and advanced automations follow later milestones.

## Phase 2 — Write architecture contracts

| Deliverable | Required contents |
| --- | --- |
| `docs/architecture/SYSTEM_ARCHITECTURE.md` | Context and component diagrams, control/execution plane boundaries, sync and async communication, module ownership, local versus production topology, API/event conventions, and measurable reliability targets with evidence status. |
| `docs/architecture/AGENT_ARCHITECTURE.md` | Deep Agents/LangGraph responsibilities, specialist roles, intent modes, model gateway and BYOK, clarification, retrieval, delegation, bounded budgets, typed plan output, and evaluation cases. Document which components may propose actions and which may authorize and execute them. |
| `docs/architecture/EXECUTION_ARCHITECTURE.md` | Plan and step state machines, immutable approval binding, idempotency, concurrency, retry classes, cancellation, timeouts, reconciliation after ambiguous remote outcomes, sandbox restrictions, audit, rollback, and independent verification. |
| `docs/architecture/DATA_ARCHITECTURE.md` | Data entities and ownership, tenant constraints and repository access, PostgreSQL/Redis/object storage responsibilities, commit-specific indexing, retention, encryption, backup and restoration, and secret references. |
| `docs/architecture/PROVIDER_ARCHITECTURE.md` | Adapter contracts, capability discovery, connection and credential lifecycle, GitHub App scope, webhook verification and deduplication, provider errors, and AWS/Azure/GCP mappings. Include contract testing and provider versioning. |

Include readable field tables or representative payloads for `ExecutionPlan`, `ExecutionStep`, `Approval`, `ToolInvocation`, `ProviderResult`, `VerificationEvidence`, and `AuditEvent`. Define tenant/workspace/repository identifiers, immutable revision and digest, exact target and arguments, risk, dependencies, scopes, expected result, and correlation/idempotency identifiers where applicable. Explain which component owns each state transition and record. Define how the worker rechecks membership, plan integrity, target and policy immediately before a mutation. Explain how a change invalidates prior approval, how an ambiguous provider response is reconciled, and how a claimed outcome is independently checked. Use workflow dispatch and PR creation as concrete examples and distinguish GitHub acceptance from a successful Actions run.

## Phase 3 — Threat-model the first vertical slice

| Deliverable | Required contents |
| --- | --- |
| `docs/security/THREAT_MODEL.md` | Assets, actors, entry points, trust assumptions, threats, impact and likelihood, mitigations, proposed owners, residual risk, and validation cases. |
| `docs/security/TRUST_BOUNDARIES.md` | Data-flow diagram covering user, API, agent/model, policy, Temporal, worker, sandbox, repository/provider, secrets, storage, telemetry, and webhook ingress. Record inputs, trust assumptions, allowed data, controls, and sensitive-data handling per crossing. |
| `docs/security/PERMISSION_MATRIX.md` | Human roles and service identities by action, tenant and repo scope, approval risk, provider permission, credential lifetime, and audit event. Distinguish planned GitHub App capabilities from the current prototype's local token configuration. |
| `SECURITY.md` | Current security posture, supported scope, reporting process and credential handling. Mark the reporting contact as pending if none is confirmed. |

Cover prompt injection from repository content and logs, cross-tenant access and retrieval, approval replay and plan changes, webhook spoofing and replay, malicious workflow modifications, sandbox escape and egress, credential leakage through chat or logs, supply-chain compromise, unexpected spend, and unverified completion. For each significant threat tie the proposed control to a concrete test or review, with results marked pending until run. Limit security work to defensive analysis, validation, and remediation design.

## Phase 4 — Record decisions and contributor instructions

Create `docs/architecture/adr/README.md` and one Markdown file per decision. Each ADR must have status, context, decision, considered options, consequences, dependencies, and an evidence or validation gate. Preserve the source decision IDs and names:

| ID | Topic | ID | Topic |
| --- | --- | --- | --- |
| 001 | Chat-first engineering control plane | 013 | Strong sandbox isolation |
| 002 | Shared SaaS and self-hosted codebase | 014 | Short-lived federated cloud credentials |
| 003 | Control and execution plane separation | 015 | Built-in models and BYOK gateway |
| 004 | Modular monolith and independent workers | 016 | OpenTofu/Terraform |
| 005 | Deep Agents and LangGraph | 017 | OpenTelemetry |
| 006 | Temporal orchestration | 018 | Independent evidence-based verification |
| 007 | PostgreSQL authoritative storage | 019 | Kubernetes with lightweight development |
| 008 | PostgreSQL FTS, pgvector, and relational code graph | 020 | Policy-bounded self-healing |
| 009 | GitHub App authentication | 021 | Metered resource accounting |
| 010 | Provider-independent registry | 022 | AWS, Azure, and Google Cloud deployment targets |
| 011 | OPA-backed deterministic policy | 023 | Reversible engineering defaults |
| 012 | Version-bound approvals | 024 | Tenant-scoped memory and retrieval |

Add or update root `AGENTS.md` with milestone boundaries, architecture source locations, local checks, separation of authority, and rules for preserving existing work. Update root `README.md` to link the product, architecture, security, ADR, and roadmap indexes while preserving prototype setup and usage. Keep source code, dependencies, infrastructure manifests, and unrelated formatting out of this milestone.

## Phase 5 — Verify and report

- Verify all requested paths exist, relative links resolve, and all 24 ADRs and 41 milestones are accounted for. Compare feature IDs and gate descriptions to the attachment. Confirm the documents agree on plan states, approval rules, trust boundaries, tenant isolation, and provider scope.
- Walk the first vertical slice through authorization, indexing, planning, approval, isolated implementation, PR creation, Actions inspection, and verification. For each step identify the responsible component, its inputs and outputs, and the evidence it records. Identify failure and recovery handling, including crash after a remote write and cancellation during execution.
- Inspect the final file list and Git diff/status where available. Compare the prototype and user files to their starting state. Run appropriate local checks, including Python compilation and JavaScript syntax if those tools are available. Record the commands and observed outcomes. Documentation checks establish documentation completeness. M00 technical contracts, threat model and ADR approval require actual review.
- Report artifacts with paths, results with evidence, decisions and assumptions, blockers, and outstanding validation. State separately whether M00 artifacts are prepared, M00 checks pass, and human approval is pending. Stop at the M00 boundary.
