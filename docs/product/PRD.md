# MercurivOps product requirements

Current commercial execution follows [Architecture v4.1 and the active product slice](../CURRENT.md). The historical lab alignment below remains traceable; its coverage and target architecture are separate from commercial release acceptance.

> [!IMPORTANT]
> **Architecture Alignment v2.0 (December 4, 2026):** Reconciled with the **Mercurial Minds Autonomous Agentic DevOps Engineer Task Brief (AADE-INT-01, v1.0)**. MercurivOps adopts a **DevOps-first, GitOps-first** validated Lab release (**12 weeks, 6 phases, 75 use cases across 14 domains, formal `L0–L4` autonomy levels, global Kill Switch & Safe Mode, reproducible DevOps Lab, and early evaluation harness**) as its first release while retaining the long-term commercial SaaS and self-hosted software engineering vision.

Baseline v2.0, December 4, 2026. Requirements below describe target capabilities. See the [feature matrix](FEATURE_MATRIX.md), [roadmap](../milestones/ROADMAP.md), [agent architecture](../architecture/AGENT_ARCHITECTURE.md), and [system architecture](../architecture/SYSTEM_ARCHITECTURE.md).

The [product recovery decision](PRODUCT_RECOVERY.md) sets the current implementation priority for the chat-first workspace and defines how current evidence relates to M63 and M63.1.

## **0. Reconciled v2.0 Scope & Boundaries**

- **14 DevOps Domains / 75 Use Cases**: 34 Core + 41 Stretch use cases (`AGT`, `CI`, `IAC`, `K8S`, `OBS`, `INC`, `SEC`, `REL`, `QA`, `DB`, `FIN`, `DX`, `GOV`, `DOC`), tracked in [FEATURE_MATRIX.md](FEATURE_MATRIX.md).
- **18 Logical Agent Roles**: Expands the original 13 roles with dedicated **Kubernetes & GitOps**, **Observability**, **Incident Response**, **Database Operations**, **FinOps**, and **Governance** agents ([AGENT_ARCHITECTURE.md](../architecture/AGENT_ARCHITECTURE.md)).
- **Formal Autonomy (`L0–L4`) + UI Modes**: `Ask` (`L0–L1`), `Plan` (`L0–L1`), `Execute` (`L2`), `Autopilot` (`L3–L4` within policy; production/destructive actions never exceed `L2`).
- **Mandatory P0 Guardrails**: Global **Kill Switch & Safe Mode**, **GitOps-first** infrastructure/cluster changes via Git & PRs, dry-run previews, blast-radius limits, prompt-injection protection, execution budgets, and tamper-evident audit trail.
- **Internship Lab Boundaries**: No internship agent may connect to real production systems, provision external resources outside approved budget, or use production credentials. Final submission uses the `v1.0-final` Git tag.

## **1. Executive summary**

MercurivOps is an AI-native engineering platform that enables developers, engineering teams, startups and enterprises to design, build, test, secure, deploy, monitor and maintain software systems through natural-language conversations.

It combines the capabilities of a software engineer, solution architect, DevOps engineer, cloud architect, security engineer, release manager and site reliability engineer into a unified, repository-aware, agentic platform.

Unlike conventional AI coding assistants that primarily generate code, MercurivOps manages the **complete software engineering lifecycle**, from architectural planning to production deployment and ongoing operational maintenance.

The developer describes what they want to accomplish. MercurivOps investigates the existing system, recommends solutions, establishes requirements, prepares an execution plan, obtains authorization, performs engineering operations, validates the results and maintains persistent knowledge about the project.

The platform will initially integrate with GitHub and major cloud providers while maintaining a provider-independent architecture for future expansion.

### **Product mission**

Make professional software engineering, infrastructure management and DevOps capabilities accessible through a single intelligent conversational interface, without compromising security, engineering quality or operational control.

### **Product vision**

Become the unified AI engineering control plane through which organizations can manage the entire lifecycle of their software systems.

### **Product positioning**

**MercurivOps — From idea to production, through conversation.**

## **2. Finalized product decisions**

The following decisions are established as the foundation of the platform.

| Area                    | Finalized decision                                                     |
| ----------------------- | ---------------------------------------------------------------------- |
| Distribution            | SaaS and self-hosted                                                   |
| Engineering scope       | Complete software engineering and DevOps                               |
| AI providers            | Built-in models and BYOK                                               |
| Cloud integration       | GitHub, AWS, Azure and Google Cloud as target initial ecosystems       |
| Repository execution    | Remote repositories and isolated cloud workspaces                      |
| Autonomy                | Approved plans with high-risk action approval gates                    |
| Automation              | Conversational, scheduled and event-driven                             |
| Business objective      | Commercial startup and production SaaS                                 |
| Architecture standard   | Production-grade                                                       |
| Cost policy             | No strict development cost limitation; controlled operational spending |
| Extensibility           | Multi-provider integration architecture                                |
| Primary user experience | Chat-first                                                             |

Production-grade does not mean introducing unnecessary infrastructure from day one. The architecture must accommodate commercial scale while remaining maintainable throughout development.

## **3. Product identity and boundaries**

MercurivOps brings together capabilities traditionally distributed across multiple product categories.

MercurivOps should be capable of operating as:

- An AI software engineer that implements features, fixes bugs and refactors applications.
- A solution architect that understands business requirements and designs technical systems.
- A DevOps engineer that creates and maintains software delivery pipelines.
- A cloud architect that provisions and optimizes infrastructure.
- A DevSecOps engineer that investigates vulnerabilities and implements security controls.
- An SRE that monitors applications, investigates incidents and performs governed recovery.
- A release engineer that manages versions, environments, releases and rollbacks.
- An engineering coordinator that plans work, manages issues and maintains documentation.

The platform is not intended to replace GitHub, AWS, Azure or Google Cloud. It becomes the intelligent orchestration layer that operates across them.

## **4. Target users**

| Persona                   | Primary requirements                                                     |
| ------------------------- | ------------------------------------------------------------------------ |
| Individual developer      | Build, secure and deploy applications without dedicated DevOps expertise |
| Startup founder           | Accelerate product delivery with a small engineering team                |
| Software engineer         | Implement features, debug code, manage PRs and automate repetitive work  |
| DevOps engineer           | Automate infrastructure, pipelines and operational tasks                 |
| Solution architect        | Analyze systems, design architectures and assess technical trade-offs    |
| Engineering manager       | Track execution, risks, delivery progress and engineering quality        |
| Security engineer         | Discover vulnerabilities, audit changes and enforce security policies    |
| Platform engineering team | Standardize engineering workflows across multiple repositories           |
| Enterprise administrator  | Govern AI access, infrastructure permissions and operational compliance  |

The initial commercial audience should be individual developers, startups and small-to-medium engineering teams. Enterprise capabilities should be designed into the architecture, with advanced enterprise features introduced incrementally.

## **5. Complete product lifecycle**

| Lifecycle stage | MercurivOps responsibility                                   |
| --------------- | ------------------------------------------------------------ |
| Discover        | Understand requirements, constraints and existing systems    |
| Plan            | Establish tasks, dependencies, risks and acceptance criteria |
| Design          | Recommend architecture, technology and infrastructure        |
| Develop         | Implement features, fixes and integrations                   |
| Test            | Generate and execute relevant automated tests                |
| Secure          | Scan code, dependencies, credentials and infrastructure      |
| Integrate       | Manage branches, commits, pull requests and CI               |
| Release         | Version software, prepare artifacts and release notes        |
| Deploy          | Provision infrastructure and release applications            |
| Operate         | Monitor health, performance, reliability and cost            |
| Improve         | Recommend optimizations and implement approved remediation   |

This lifecycle is continuous rather than a one-time execution pipeline.

## **6. Functional requirements**

Priority definitions:

- **P0 — Core:** Required for the first usable engineering platform.
- **P1 — Commercial V1:** Required for the initial commercial release.
- **P2 — Expansion:** Advanced capabilities introduced after V1.

The following requirements define the target product, not functionality that has already been implemented.

### **6.1 Identity, organizations and workspaces**

| ID      | Requirement                                 | Priority |
| ------- | ------------------------------------------- | -------- |
| IAM-001 | Email and GitHub authentication             | P0       |
| IAM-002 | Multi-tenant organizations and workspaces   | P0       |
| IAM-003 | Role-based access control                   | P0       |
| IAM-004 | Repository-level access restrictions        | P0       |
| IAM-005 | Team invitations and membership management  | P1       |
| IAM-006 | Organization-wide security policies         | P1       |
| IAM-007 | MFA, session management and revocation      | P1       |
| IAM-008 | SAML/OIDC enterprise SSO                    | P2       |
| IAM-009 | SCIM provisioning                           | P2       |
| IAM-010 | Service accounts and scoped API credentials | P1       |

An organization can contain multiple engineering workspaces, each containing repositories, environments, conversations, plans, knowledge and automation policies.

### **6.2 Conversational engineering workspace**

| ID       | Requirement                                              | Priority |
| -------- | -------------------------------------------------------- | -------- |
| CHAT-001 | Streaming conversational interface                       | P0       |
| CHAT-002 | Repository-aware conversations                           | P0       |
| CHAT-003 | Persistent conversation history                          | P0       |
| CHAT-004 | Automatic engineering intent classification              | P0       |
| CHAT-005 | Clarifying questions when requirements are incomplete    | P0       |
| CHAT-006 | Multiple repositories within a conversation              | P1       |
| CHAT-007 | File, log, screenshot and document attachments           | P1       |
| CHAT-008 | Interactive execution plans and approvals                | P0       |
| CHAT-009 | Live tool execution events and progress                  | P0       |
| CHAT-010 | Code diffs and artifact previews                         | P0       |
| CHAT-011 | Evidence-backed answers with repository references       | P0       |
| CHAT-012 | Conversation branching and reusable engineering sessions | P2       |

The chat interface must distinguish between recommendations, proposed actions, actual execution results and verified outcomes.

### **6.3 Repository Intelligence Engine**

| ID      | Requirement                                      | Priority |
| ------- | ------------------------------------------------ | -------- |
| REP-001 | Connect public and private GitHub repositories   | P0       |
| REP-002 | Analyze repository files and structure           | P0       |
| REP-003 | Automatically detect technologies and frameworks | P0       |
| REP-004 | AST-based symbol and code relationship indexing  | P0       |
| REP-005 | Dependency and configuration analysis            | P0       |
| REP-006 | Semantic and keyword code retrieval              | P0       |
| REP-007 | Commit-aware incremental indexing                | P0       |
| REP-008 | Repository architecture knowledge graph          | P1       |
| REP-009 | Cross-repository dependency analysis             | P1       |
| REP-010 | Architectural drift detection                    | P1       |
| REP-011 | Automatic engineering knowledge updates          | P1       |
| REP-012 | Historical Git and incident intelligence         | P1       |

### **6.4 Solution architecture**

MercurivOps must support both greenfield projects and existing applications.

| ID      | Requirement                                       | Priority |
| ------- | ------------------------------------------------- | -------- |
| ARC-001 | Requirements analysis                             | P0       |
| ARC-002 | Technology stack recommendations                  | P0       |
| ARC-003 | Existing architecture assessment                  | P0       |
| ARC-004 | Architecture diagrams and ADR generation          | P1       |
| ARC-005 | Database and API architecture design              | P1       |
| ARC-006 | Infrastructure and deployment topology planning   | P1       |
| ARC-007 | Scalability and reliability recommendations       | P1       |
| ARC-008 | Security threat modeling                          | P1       |
| ARC-009 | Estimated infrastructure cost comparison          | P1       |
| ARC-010 | Architecture migration and modernization planning | P2       |

Architectural recommendations must identify assumptions, trade-offs, dependencies, constraints and expected operational costs.

### **6.5 Software engineering**

Since you have selected the complete software engineering scope, MercurivOps must be able to implement application functionality, not only infrastructure configurations.

| ID      | Requirement                                   | Priority |
| ------- | --------------------------------------------- | -------- |
| SWE-001 | Generate new application structures           | P1       |
| SWE-002 | Implement features across multiple files      | P0       |
| SWE-003 | Investigate and fix application bugs          | P0       |
| SWE-004 | Refactor existing code                        | P0       |
| SWE-005 | Execute shell commands in isolated workspaces | P0       |
| SWE-006 | Install and manage dependencies               | P0       |
| SWE-007 | Generate and run automated tests              | P0       |
| SWE-008 | Implement database migrations                 | P1       |
| SWE-009 | Perform frontend and backend integration      | P1       |
| SWE-010 | Review code and detect regressions            | P0       |
| SWE-011 | Preserve existing repository conventions      | P0       |
| SWE-012 | Implement multi-repository feature changes    | P2       |
| SWE-013 | Generate and maintain technical documentation | P1       |

The engineering agent must inspect the existing implementation before proposing changes. It should not rewrite working components unnecessarily or overwrite developer changes.

### **6.6 Complete GitHub integration**

### GitHub capability domains

Primary source control and engineering integration

Repositories & Git

GitHub Actions

Pull requests

Issues

GitHub Projects

Security

Packages & GHCR

Deployments

Releases

Secrets & variables

Repository settings

Organization management

| Domain         | Required operations                                                    |
| -------------- | ---------------------------------------------------------------------- |
| Repositories   | Create, inspect, configure, archive and manage access                  |
| Git            | Branches, commits, tags, diffs and conflict resolution                 |
| Pull requests  | Create, review, update, resolve feedback and approved merges           |
| Actions        | Workflows, jobs, logs, artifacts, dispatches, reruns and cancellations |
| Security       | Security alerts, code scanning, secret scanning and dependency alerts  |
| Environments   | Development, testing, staging and production environments              |
| Secrets        | Repository, organization and environment secret configuration          |
| Packages       | Container registries, package metadata and publishing                  |
| Releases       | Version tags, release notes, artifacts and changelogs                  |
| Issues         | Creation, assignment, classification, labels and resolution            |
| Projects       | Backlog organization, status updates and task planning                 |
| Governance     | Rulesets, branch protection and required checks                        |
| Pages          | Static website configuration and deployments                           |
| Administration | Collaborators, teams, permissions and webhooks                         |

GitHub App permissions determine which APIs and events MercurivOps can access. Workflow-file editing, for example, requires appropriate permissions beyond general repository access.





The platform must maintain a capability matrix that identifies supported operations, required permissions, repository eligibility, subscription restrictions and unavailable features.

It must never pretend that every GitHub UI operation is exposed through an API.

### **6.7 CI/CD engineering**

| ID       | Requirement                                           | Priority |
| -------- | ----------------------------------------------------- | -------- |
| CICD-001 | Detect missing or incomplete CI/CD pipelines          | P0       |
| CICD-002 | Generate technology-specific GitHub Actions workflows | P0       |
| CICD-003 | Validate workflow syntax and security                 | P0       |
| CICD-004 | Execute and monitor workflows                         | P0       |
| CICD-005 | Retrieve and investigate failure logs                 | P0       |
| CICD-006 | Implement approved workflow fixes                     | P0       |
| CICD-007 | Configure build and dependency caching                | P1       |
| CICD-008 | Support multi-stage deployment pipelines              | P1       |
| CICD-009 | Configure environment protection rules                | P1       |
| CICD-010 | Configure matrix builds and reusable workflows        | P1       |
| CICD-011 | Optimize build duration and runner utilization        | P1       |
| CICD-012 | Support self-hosted runner management                 | P2       |
| CICD-013 | Generate pipeline performance reports                 | P1       |

### **6.8 DevSecOps**

Security must be integrated into development and deployment rather than treated as a separate optional feature.

| Security capability         | Proposed implementation                             |
| --------------------------- | --------------------------------------------------- |
| Secret detection            | Gitleaks and supported GitHub scanning APIs         |
| Git history scanning        | Credential scanning across accessible history       |
| Static application security | Semgrep, CodeQL where available                     |
| Dependency vulnerabilities  | OSV-Scanner and GitHub dependency alerts            |
| Container vulnerabilities   | Trivy                                               |
| Infrastructure security     | Checkov or equivalent                               |
| SBOM generation             | Syft and CycloneDX-compatible formats               |
| Artifact signing            | Sigstore/Cosign                                     |
| Workflow security           | actionlint, zizmor and policy checks                |
| Credential remediation      | Secure revocation and rotation workflows            |
| Security reporting          | Findings, severity, evidence and remediation status |

The platform should distinguish between a detected vulnerability, a confirmed exploitable issue, a proposed remediation and a verified resolved issue.

### **6.9 Cloud engineering and infrastructure**

All three major cloud providers are included in the initial commercial V1 target: **AWS**, **Azure**, and **Google Cloud**.

| Service category   | AWS             | Azure                   | Google Cloud        |
| ------------------ | --------------- | ----------------------- | ------------------- |
| Managed containers | ECS/Fargate     | Container Apps          | Cloud Run           |
| Kubernetes         | EKS             | AKS                     | GKE                 |
| Virtual machines   | EC2             | Virtual Machines        | Compute Engine      |
| Serverless         | Lambda          | Azure Functions         | Cloud Run functions |
| PostgreSQL         | RDS             | Database for PostgreSQL | Cloud SQL           |
| Object storage     | S3              | Blob Storage            | Cloud Storage       |
| Container registry | ECR             | ACR                     | Artifact Registry   |
| Secrets            | Secrets Manager | Key Vault               | Secret Manager      |
| Monitoring         | CloudWatch      | Azure Monitor           | Cloud Monitoring    |
| Identity           | IAM             | Microsoft Entra ID      | Cloud IAM           |
| Networking         | VPC             | Virtual Network         | VPC                 |

This table defines the target integration catalog. Full support for every listed operation is not required in the first technical milestone.

The initial cloud implementation should prioritize one production-grade managed-container deployment path per cloud:

- AWS ECS/Fargate.
- Azure Container Apps.
- Google Cloud Run.

Infrastructure capabilities must include resource discovery, infrastructure recommendations, Terraform/OpenTofu planning, provisioning, deployment, monitoring, drift detection, cost estimation and controlled teardown.

### **6.10 Deployment and release engineering**

The deployment subsystem must support:

| ID      | Requirement                                        | Priority |
| ------- | -------------------------------------------------- | -------- |
| DEP-001 | Discover existing deployment configurations        | P0       |
| DEP-002 | Generate production-ready container configurations | P0       |
| DEP-003 | Configure deployment environments                  | P1       |
| DEP-004 | Build and publish immutable artifacts              | P1       |
| DEP-005 | Deploy to approved staging environments            | P1       |
| DEP-006 | Production deployment approval gates               | P1       |
| DEP-007 | Post-deployment health validation                  | P1       |
| DEP-008 | Rollback to previous known-good artifacts          | P1       |
| DEP-009 | Database migration safety checks                   | P1       |
| DEP-010 | Blue-green and canary deployment                   | P2       |
| DEP-011 | Deployment history and release evidence            | P1       |
| DEP-012 | Multi-service deployment coordination              | P2       |

Deployment must be considered successful only after appropriate verification, not merely when a cloud API accepts the request.

### **6.11 Monitoring, SRE and incident management**

MercurivOps must support three automation entry points.

**Conversational**

Developer requests an investigation or operational task.

**Scheduled**

Recurring repository audits, health checks and security reviews.

**Event-driven**

Workflow failures, deployment incidents and infrastructure events.

Monitoring requirements include workflow failure detection, application health monitoring, infrastructure status inspection, alert correlation, incident classification, root cause analysis, remediation proposals and incident reports.

Self-healing must be bounded by explicit policies. An agent detecting a failed production database cannot independently delete and recreate it simply because the model believes that would resolve the incident.

## **7. Primary engineering use cases**

### **Use case A — Build and deploy an application from scratch**

Developer:

> Build a multi-tenant inventory management system with Next.js, FastAPI and PostgreSQL. Create the GitHub repository, implement the application, configure tests and deploy it to AWS.

MercurivOps should clarify essential requirements, design the system, generate an implementation plan, obtain approval, create the repository, build the application inside an isolated workspace, run tests, create CI/CD workflows, prepare infrastructure, deploy to staging and request production approval.

### **Use case B — Modernize an existing repository**

Developer:

> Analyze my repository and identify what prevents it from being production-ready.

MercurivOps should inspect the architecture, dependencies, tests, security posture, deployment configuration and operational risks. It must return an evidence-backed readiness assessment and offer an executable remediation plan.

### **Use case C — Investigate a failed deployment**

Developer:

> My production deployment failed after the latest commit. Find the reason and fix it.

The platform should inspect the deployment status, workflow logs, recent changes and relevant infrastructure events. It should identify the most likely cause, collect supporting evidence, generate a fix, validate it in isolation and request any required production authorization.

### **Use case D — Continuous security engineer**

Developer:

> Monitor all my repositories for exposed credentials and critical vulnerabilities every day.

MercurivOps should establish an authorized schedule, execute scans, deduplicate findings, notify appropriate users and prepare remediation plans without exposing raw secret values.

### **Use case E — Architecture migration**

Developer:

> We want to move our application from a single VM to managed containers without downtime.

This migration plan should establish verification checkpoints and a rollback strategy.
