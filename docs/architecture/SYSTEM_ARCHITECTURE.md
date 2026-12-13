# System architecture

Current commercial decision: [Architecture v4.1 / ADR-030](adr/ADR-030-v4-1-agent-native-product-consolidation.md). Use the [current documentation index](../CURRENT.md) for active implementation and qualification. The M00 diagram and infrastructure targets below are preserved historical proposals, not claims about the running deployment.

Status: proposed M00 contract, pending review.

```mermaid
flowchart LR
    UI[Next.js chat] --> API[FastAPI control plane]
    API --> DB[(PostgreSQL)]
    API --> AG[Deep Agents and LangGraph]
    AG --> MG[Model gateway]
    API --> OPA[Policy]
    API --> T[Temporal]
    T --> W[Execution worker]
    W --> OPA
    W --> S[Isolated sandbox]
    W --> P[Provider adapter]
    P --> GH[GitHub App and cloud APIs]
    S --> A[(Artifact storage)]
    GH --> API
    T --> V[Independent verifier]
    V --> GH
```

The control plane owns identity, membership, conversations, retrieval, plan revisions, authorization and audit. The execution plane owns sandbox lifecycle, scoped tool invocations and operational outcomes. The verifier uses a separate read identity and records external observations. Agents cannot acquire provider write credentials, approve revisions, or invoke mutations directly.

The API exposes versioned OpenAPI endpoints with tenant membership resolved from authenticated context. Chat and step progress use resumable server-sent events with stable event IDs. Mutations accept an idempotency key scoped to actor and operation. Durable jobs are scheduled from a transactional outbox. Webhooks enter the same tenant boundary through an authenticated inbox, with duplication handled before dispatch.

Local development starts with the existing loopback prototype and a later Compose-based dependency profile. Production targets independently scalable API and workers on Kubernetes, with restricted sandbox runtime, managed data services where appropriate, and OpenTelemetry correlation across requests, plans and steps. Distribution-specific configuration is injected rather than forked. AWS reference hosting and the sandbox runtime choice are proposals.

| Reliability test | Proposed M00 acceptance target |
| --- | --- |
| Duplicate provider events | Repeated event ID creates one logical work item |
| Worker interruption | Recover approved plan state without repeating an unreconciled write |
| Cross-tenant access | No records returned in the negative test suite |
| Stream reconnect | Resume from last event ID without losing a terminal outcome |
| Restore | Verify a backup restore against tenant and artifact integrity checks |

These are design targets. Capacity, latency, availability and recovery objectives require load tests and baseline measurements.

## Production technology stack & non-functional targets

| Layer | Target technology |
| --- | --- |
| Experience & API | Next.js, React, TypeScript (Tailwind CSS, shadcn/ui) · FastAPI, Python, Pydantic, SQLAlchemy 2.x, Alembic, OpenAPI |
| Intelligence & orchestration | LangChain Deep Agents, LangGraph · Temporal |
| Data & search | PostgreSQL, pgvector, PostgreSQL FTS, Tree-sitter, Redis, S3-compatible object storage |
| Governance & execution | Open Policy Agent (OPA), Cloud KMS / Vault, Kubernetes isolated workers (gVisor / microVM), OpenTofu/Terraform |
| Observability & distribution | OpenTelemetry, Prometheus, Grafana, Tempo, Loki · Managed SaaS (AWS reference), Helm, Docker Compose |

Non-functional engineering targets (pending load & baseline validation): 99.9% monthly control-plane availability, metadata API p95 < 500 ms, chat first-token p95 < 3s (provider permitting), execution event delivery p95 < 2s, sandbox provisioning p95 < 60s, RPO 15 minutes, RTO 4 hours, WCAG 2.2 AA accessibility, and zero confirmed cross-tenant access or plaintext secrets.

## v2.0 Operational & Lab Corrections (AADE-INT-01)

1. **Global Kill Switch & Safe Mode (P0)**:
   - Three operational states: **Normal** (authorized operations), **Safe Mode** (read-only capabilities only), and **Emergency Halt** (immediately blocks new agent tool calls, cancels queued tasks, revokes broker-controlled credentials, suspends automations, and preserves audit evidence).
2. **GitOps-First Execution**:
   - Infrastructure (OpenTofu/Terraform) and Kubernetes (Helm/manifests) configuration changes flow through Git branches, validation/dry-run checks, pull requests, approvals, and GitHub Actions / Argo CD reconciliation — rather than direct ad-hoc cluster edits.
3. **Two Deployment Profiles**:
   - **Internship / Lab Profile (`MercurivOps Engineering Lab`)**: Next.js, FastAPI, Deep Agents + LangGraph, PostgreSQL (`pgvector`/FTS), `kind`/`k3d`, Argo CD + Argo Rollouts, Prometheus/Alertmanager/Grafana/Loki, OpenTofu + LocalStack/approved lab cloud, Gitleaks/Trivy/Semgrep/Checkov, OPA/Conftest, and Pytest scenario harness.
   - **Commercial Production Profile**: Independently scalable API + Temporal + Kubernetes isolated workers (`gVisor`/microVM) + managed multi-cloud infrastructure.
4. **Reproducible Fault Injection Scenarios**:
   - Invalid GitHub Actions YAML, failing unit test, missing dependency, `CrashLoopBackOff`, `ImagePullBackOff`, `OOMKilled`, infrastructure drift, increased HTTP error rate, synthetic exposed credential, vulnerable dependency, failed database backup, idle infrastructure, prompt injection in logs, and interrupted execution worker.

See [execution](EXECUTION_ARCHITECTURE.md), [data](DATA_ARCHITECTURE.md), [providers](PROVIDER_ARCHITECTURE.md), and [trust boundaries](../security/TRUST_BOUNDARIES.md).
