# Feature matrix

Milestones in this matrix are reconciled to **MercurivOps Architecture v2.0**. For the 12-week 6-phase internship roadmap and long-term commercial gates, see [ROADMAP.md](../milestones/ROADMAP.md). Prototype/foundation capabilities are partial unless explicitly stated.

## 0.1 14 DevOps Domains & 75 Use Cases Registry (AADE-INT-01)

| Domain | Core | Stretch | Total |
| --- | :---: | :---: | :---: |
| AGT — Agent Platform and LLMOps | 6 | 2 | 8 |
| CI — CI/CD Pipeline Automation | 3 | 3 | 6 |
| IAC — Infrastructure as Code | 3 | 3 | 6 |
| K8S — Containers and Kubernetes | 3 | 3 | 6 |
| OBS — Observability and Monitoring | 2 | 3 | 5 |
| INC — Incident Response | 4 | 3 | 7 |
| SEC — DevSecOps and Supply Chain | 3 | 4 | 7 |
| REL — Release Management | 2 | 3 | 5 |
| QA — Testing and Quality | 2 | 2 | 4 |
| DB — Database Operations | 1 | 3 | 4 |
| FIN — FinOps | 2 | 3 | 5 |
| DX — Developer Experience | 1 | 4 | 5 |
| GOV — Governance and Compliance | 1 | 3 | 4 |
| DOC — Documentation and Knowledge | 1 | 2 | 3 |
| **Total** | **34** | **41** | **75** |

- **Pass Gate (`18/75`)**: All 6 Core `AGT` cases + 12 additional Core cases from ≥ 7 other domains, covering all 9 use case types (`Platform`, `Generate`, `Detect`, `Diagnose`, `Remediate`, `Operate`, `Optimise`, `Govern`, `Assist`).
- **Merit Gate (`34/75`)**: All 34 Core use cases completed and evaluated.
- **Distinction Gate (`44/75`)**: All 34 Core + ≥ 10 Stretch use cases (`AGT-07`, `AGT-08`, `CI-05`, `IAC-04`, `IAC-05`, `OBS-05`, `INC-05`, `SEC-05`, `DX-04`, `DOC-03`) completed and measured.

## 0.2 Core 34 Use Case & Autonomy Registry

| ID | Core capability | Proposed autonomy | Current foundation status |
| --- | --- | --- | --- |
| AGT-01 | Orchestration | L0–L4 enforced | Partial (`foundation/agents.py`, `plans.py`) |
| AGT-02 | Tool layer (typed, least privilege, dry-run) | L0–L4 enforced | Partial (`foundation/policy.py`, `sandbox.py`) |
| AGT-03 | Guardrails (policy, approvals, injection defence) | Mandatory P0 | Partial (`foundation/policy.py`, `app.py`) |
| AGT-04 | Evaluation (replayable scenario suite) | Mandatory P0 | Partial (`foundation/evals.py`) |
| AGT-05 | Observability (traces, tool events, cost, latency) | Mandatory P0 | Partial (`UsageEvent`, `X-Request-ID`) |
| AGT-06 | Kill switch (emergency halt & safe mode) | Mandatory P0 | Pending implementation |
| CI-01 | Pipeline generation | L2 | Partial (`ci_generate` + sandbox validation) |
| CI-02 | Failed build triage | L3 (PR comments) | Pending live log triage |
| CI-03 | Auto-fix pull requests | L3 | Partial (`publish-pr` + `verify` endpoints) |
| IAC-01 | Infrastructure from natural language | L1/L2 | Partial (`foundation/cloud.py` OpenTofu HCL) |
| IAC-02 | Plan review and risk scoring | L1 | Pending |
| IAC-03 | Drift detection and reconciliation PR | L3 | Pending |
| K8S-01 | Manifest and Helm generation | L2 | Pending (Lab M13) |
| K8S-02 | Workload troubleshooting and recovery | L2/L3 | Pending (Lab M13) |
| K8S-03 | GitOps synchronization management | L2/L3 | Pending (Lab M13) |
| OBS-01 | Instrumentation bootstrap | L2 | Pending (Lab M14) |
| OBS-02 | Log anomaly summarization | L0 | Pending (Lab M14) |
| INC-01 | Alert triage and enrichment | L3 (notifications) | Partial (`IncidentRecord` triage) |
| INC-02 | Root cause analysis | L1 | Pending (Lab M15) |
| INC-03 | Approved runbook execution | L2 | Pending (Lab M16) |
| INC-04 | Automated rollback | L3 lab / L2 prod | Partial (`DeploymentRecord` rollback) |
| SEC-01 | Vulnerability triage | L1 | Partial (`foundation/security_scan.py`) |
| SEC-02 | Security remediation PRs | L3 | Pending (Lab M19) |
| SEC-03 | Secret leak response | L2 | Partial (detection & redaction; rotation pending) |
| REL-01 | Progressive delivery | L2 | Pending (Lab M17) |
| REL-02 | Release notes | L1 / L3 | Pending (Lab M17) |
| QA-01 | Pull request review | L3 (comments) | Pending (Lab M18) |
| QA-02 | Post-deployment smoke checks | L0/L4 | Pending (Lab M18) |
| DB-01 | Backup restore verification | L2/L3 (lab) | Pending (Lab M20) |
| FIN-01 | Cost anomaly detection | L0 | Pending (Lab M21) |
| FIN-02 | Idle resource cleanup | L2 | Pending (Lab M21) |
| DX-01 | ChatOps interface | Inherits action | Partial (`apps/web/`, `cli/`, `sdk/`) |
| GOV-01 | Tamper-evident audit trail | Mandatory P0 | Partial (`AuditEvent` table & `/audit`) |
| DOC-01 | Living runbooks | L3 (docs scope) | Pending (Lab M23) |

## 6.1 Identity, organizations and workspaces

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| IAM-001 | Email and GitHub authentication | P0 | M02 | Phase 1: local email/password + GitHub OAuth implemented; email verification, recovery & live staging pending |
| IAM-002 | Multi-tenant organizations and workspaces | P0 | M02 | Phase 1: organization/workspace isolation tested locally (`test_phase1.py`) |
| IAM-003 | Role-based access control | P0 | M02 | Phase 1: workspace owner/member checks implemented; full role matrix pending |
| IAM-004 | Repository-level access restrictions | P0 | M02 | Phase 1: GitHub App installation/user grant checks implemented (mocked in tests) |
| IAM-005 | Team invitations and membership management | P1 | M28 | Pending. Demonstrate the requirement against its milestone gate. |
| IAM-006 | Organization-wide security policies | P1 | M28 | Pending. Demonstrate the requirement against its milestone gate. |
| IAM-007 | MFA, session management and revocation | P1 | M28 | Pending. Demonstrate the requirement against its milestone gate. |
| IAM-008 | SAML/OIDC enterprise SSO | P2 | M38 | Pending. Demonstrate the requirement against its milestone gate. |
| IAM-009 | SCIM provisioning | P2 | M38 | Pending. Demonstrate the requirement against its milestone gate. |
| IAM-010 | Service accounts and scoped API credentials | P1 | M28 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.2 Conversational engineering workspace

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| CHAT-001 | Streaming conversational interface | P0 | M06 | Phase 1: SSE streaming implemented in FastAPI + Next.js (`local` + BYOK adapters) |
| CHAT-002 | Repository-aware conversations | P0 | M06 | Phase 1: snapshot-grounded repository chat implemented |
| CHAT-003 | Persistent conversation history | P0 | M06 | Phase 1: persisted per workspace/repository in SQLite/PostgreSQL |
| CHAT-004 | Automatic engineering intent classification | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-005 | Clarifying questions when requirements are incomplete | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-006 | Multiple repositories within a conversation | P1 | M25 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-007 | File, log, screenshot and document attachments | P1 | M25 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-008 | Interactive execution plans and approvals | P0 | M06 | Phase 2 slice: deterministic CI review draft + owner approval (`ci-review.tsx`) |
| CHAT-009 | Live tool execution events and progress | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-010 | Code diffs and artifact previews | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| CHAT-011 | Evidence-backed answers with repository references | P0 | M06 | Phase 1: commit-pinned evidence links returned in chat |
| CHAT-012 | Conversation branching and reusable engineering sessions | P2 | M40 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.3 Repository Intelligence Engine

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| REP-001 | Connect public and private GitHub repositories | P0 | M04 | Phase 1: GitHub App repository connection implemented (mocked in tests) |
| REP-002 | Analyze repository files and structure | P0 | M04 | Phase 1: bounded default-branch text scanner implemented |
| REP-003 | Automatically detect technologies and frameworks | P0 | M04 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-004 | AST-based symbol and code relationship indexing | P0 | M04 | Phase 1: Python AST definition names improve ranking; full multi-language AST/graph pending |
| REP-005 | Dependency and configuration analysis | P0 | M04 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-006 | Semantic and keyword code retrieval | P0 | M04 | Phase 1: keyword + path + Python symbol ranking; pgvector semantic retrieval pending |
| REP-007 | Commit-aware incremental indexing | P0 | M04 | Phase 1: blob-cached commit indexing + push webhook invalidation implemented |
| REP-008 | Repository architecture knowledge graph | P1 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-009 | Cross-repository dependency analysis | P1 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-010 | Architectural drift detection | P1 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-011 | Automatic engineering knowledge updates | P1 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| REP-012 | Historical Git and incident intelligence | P1 | M13 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.4 Solution architecture

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| ARC-001 | Requirements analysis | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-002 | Technology stack recommendations | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-003 | Existing architecture assessment | P0 | M06 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-004 | Architecture diagrams and ADR generation | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-005 | Database and API architecture design | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-006 | Infrastructure and deployment topology planning | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-007 | Scalability and reliability recommendations | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-008 | Security threat modeling | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-009 | Estimated infrastructure cost comparison | P1 | M15 | Pending. Demonstrate the requirement against its milestone gate. |
| ARC-010 | Architecture migration and modernization planning | P2 | M40 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.5 Software engineering

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| SWE-001 | Generate new application structures | P1 | M11 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-002 | Implement features across multiple files | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-003 | Investigate and fix application bugs | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-004 | Refactor existing code | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-005 | Execute shell commands in isolated workspaces | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-006 | Install and manage dependencies | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-007 | Generate and run automated tests | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-008 | Implement database migrations | P1 | M11 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-009 | Perform frontend and backend integration | P1 | M11 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-010 | Review code and detect regressions | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-011 | Preserve existing repository conventions | P0 | M10 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-012 | Implement multi-repository feature changes | P2 | M40 | Pending. Demonstrate the requirement against its milestone gate. |
| SWE-013 | Generate and maintain technical documentation | P1 | M11 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.6 Complete GitHub integration

| Domain | Required operations | Target | Current evidence or acceptance |
| --- | --- | --- | --- |
| Repositories & Git | Create, inspect, configure, branches, commits, tags, diffs | M03, M11 | Phase 1: read-only tree/blob inspection; write operations pending M11 |
| Pull requests & Actions | PR create/review/merge, workflows, jobs, logs, dispatches | M03, M11, M12 | Prototype dispatches configured workflow; Phase 2 slice inventories workflows |
| Security & Environments | Security/secret/dependency alerts, dev/staging/prod environments, secrets | M13, M19 | Prototype reads open secret alerts (metadata only); remaining APIs pending |
| Packages, Releases, Issues, Projects, Governance, Pages, Admin | GHCR, releases, issues, projects, rulesets, pages, collaborators | M20, M32 | Planned. Capability matrix tracks endpoint eligibility and permissions |

## 6.7 CI/CD engineering

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| CICD-001 | Detect missing or incomplete CI/CD pipelines | P0 | M12 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-002 | Generate technology-specific GitHub Actions workflows | P0 | M12 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-003 | Validate workflow syntax and security | P0 | M12 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-004 | Execute and monitor workflows | P0 | M12 | Prototype dispatches a configured workflow and lists recent runs |
| CICD-005 | Retrieve and investigate failure logs | P0 | M12 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-006 | Implement approved workflow fixes | P0 | M12 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-007 | Configure build and dependency caching | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-008 | Support multi-stage deployment pipelines | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-009 | Configure environment protection rules | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-010 | Configure matrix builds and reusable workflows | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-011 | Optimize build duration and runner utilization | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-012 | Support self-hosted runner management | P2 | M37 | Pending. Demonstrate the requirement against its milestone gate. |
| CICD-013 | Generate pipeline performance reports | P1 | M19 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.8 DevSecOps

| Capability | Proposed implementation | Target | Current evidence or acceptance |
| --- | --- | --- | --- |
| Secret & Git history scanning | Gitleaks and GitHub secret scanning APIs | M13 | Prototype reads open secret alert metadata; active scanning pending |
| SAST & dependency scanning | Semgrep, CodeQL, OSV-Scanner, GitHub dependency alerts | M13 | Pending |
| Container & IaC security | Trivy, Checkov or equivalent | M13, M15 | Pending |
| SBOM, signing & workflow security | Syft/CycloneDX, Sigstore/Cosign, actionlint, zizmor | M12, M13 | Pending |
| Credential remediation & reporting | Secure revocation/rotation and verified remediation status | M13 | Pending |

## 6.9 Cloud engineering and infrastructure

| Cloud / Capability | Initial target path | Target | Current evidence or acceptance |
| --- | --- | --- | --- |
| AWS | ECS/Fargate (plus EKS, Lambda, RDS, S3, ECR, Secrets Manager, CloudWatch, IAM, VPC) | M14–M16 | Pending |
| Azure | Container Apps (plus AKS, Functions, PostgreSQL, Blob, ACR, Key Vault, Monitor, Entra ID, VNet) | M14, M17 | Pending |
| Google Cloud | Cloud Run (plus GKE, Cloud Run functions, Cloud SQL, GCS, Artifact Registry, Secret Manager, Monitoring, IAM, VPC) | M14, M18 | Pending |
| Infrastructure as Code | OpenTofu/Terraform discovery, planning, provisioning, drift detection, cost estimation, teardown | M15 | Pending |

## 6.10 Deployment and release engineering

| ID | Requirement | Priority | Target | Current evidence or acceptance |
| --- | --- | --- | --- | --- |
| DEP-001 | Discover existing deployment configurations | P0 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-002 | Generate production-ready container configurations | P0 | M13 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-003 | Configure deployment environments | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-004 | Build and publish immutable artifacts | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-005 | Deploy to approved staging environments | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-006 | Production deployment approval gates | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-007 | Post-deployment health validation | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-008 | Rollback to previous known-good artifacts | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-009 | Database migration safety checks | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-010 | Blue-green and canary deployment | P2 | M40 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-011 | Deployment history and release evidence | P1 | M24 | Pending. Demonstrate the requirement against its milestone gate. |
| DEP-012 | Multi-service deployment coordination | P2 | M40 | Pending. Demonstrate the requirement against its milestone gate. |

## 6.11 Monitoring, SRE and incident management

| Capability | Trigger / mode | Target | Current evidence or acceptance |
| --- | --- | --- | --- |
| Workflow failure & health inspection | Conversational, scheduled, event-driven | M21–M23 | Pending |
| Alert correlation, RCA & incident reports | Event-driven & conversational | M21–M22 | Pending |
| Policy-bounded self-healing | Bounded retries, cooldowns, escalation | M22–M23 | Pending |

## Provider capability coverage

| Capability | Permission or prerequisite | Status |
| --- | --- | --- |
| Actions inspection and dispatch | Actions read or write, configured workflow and ref | Prototype; mocked checks only |
| Secret alert metadata | Secret scanning alerts read and repository eligibility | Prototype; mocked checks only |
| GitHub App, PRs, workflow edits | Installation scope; Contents, Pull requests and Workflows permissions as appropriate | Planned M03–M12. Validate endpoint-specific permissions |
| AWS, Azure and Google Cloud | Federated cloud role and service-specific policies | Planned M14–M18. Validate provider coverage and commercial eligibility |
| Remaining GitHub administration, Packages, Pages, Projects and security APIs | Endpoint availability, plan eligibility and permissions vary | Planned. No API coverage implied |
