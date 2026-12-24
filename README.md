# MercurivOps

MercurivOps is an agent-native software engineering and DevOps automation platform built around a modular Python/FastAPI control plane (`foundation/`), a Deep Agents + LangGraph runtime (`foundation/agent_runtime/`), and a chat-first Next.js workspace (`apps/web/`).

**Core invariant:** the agent proposes and reasons; MercurivOps governance decides what is permitted; scoped workers execute approved actions; independent verification establishes whether the outcome actually succeeded.

## Documentation

- [Master Product Architecture](docs/architecture/MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md)
- [Current Engineering Index](docs/CURRENT.md)
- [Roadmap](docs/milestones/ROADMAP.md)
- [ADR-030 v4.1](docs/architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md)
- [PRD](docs/product/PRD.md) · [Feature Matrix](docs/product/FEATURE_MATRIX.md)
- [Security](SECURITY.md) · [Threat Model](docs/security/THREAT_MODEL.md)
- [Phase 1 Setup](docs/milestones/PHASE_1.md)

## Capability Maturity Status

Status labels distinguish real evidence from planned scope:

| Area | Status | Notes |
| --- | --- | --- |
| Multi-tenant identity, workspace isolation & approval binding | **Locally verified** | Local SQLite and disposable PostgreSQL 16/17.7 suites; production KMS/OIDC **Not verified** |
| Deep Agents + LangGraph orchestration, turn budgets & structured repo handoffs | **Locally verified** | Per-stage retrieval caps (`investigation`, `architecture`, `cicd`), `RepoEvidenceHandoff`, timeout cancellation |
| Open Connector Cloud (`github.oauth2`) inline popup OAuth, repo list & commit-pinned snapshot proxy | **Live-provider verified** | Verified with `INTEGRATION_PROVIDER=openconnector`, `OPEN_CONNECTOR_BASE_URL=https://api.openconnector.dev`, and `OPEN_CONNECTOR_PROJECT_KEY`; multi-connection `?connection_id=` selector implemented |
| Legacy Composio adapter | **Implemented** (sidelined) | Opt-in compatibility only; 4 direct callers still scheduled for migration behind `IntegrationBroker` |
| M43 — Architecture generation & document handoffs | **Locally verified** | Partial live runtime continuation/verification still open ([M43 report](docs/milestones/M43_IMPLEMENTATION_REPORT.md)) |
| M44 — Pipeline DAG enumeration | **Locally verified** | Fixture/local tests; live Actions execution **Planned** (M50) |
| M45 — Compatibility & explainable ranking | **Locally verified** | Local evaluation suites |
| M46 — Artifact compilation (Actions, Jenkins, Docker, Compose, systemd, Nginx, K8s) | **Locally verified** | Local Compose validation receipt verified with Docker `25.0.3` |
| M47 — Pricing & cost intelligence | **Locally verified** | Local evaluation suites |
| M48 — Comparative architecture explorer | **Locally verified** | Unified engineering explorer UI |
| M49 — Engineering recommendation workflow & M50 handoff | **Locally verified** | Stage receipts and handoff contracts |
| Bounded-label Prometheus `/metrics` & ratio alert rules | **Implemented** | `GET /metrics` live; hosted OTel Collector, dashboards & tested alert routing **Not verified** |
| AWS Free Tier Option A (`amplify.yml`, `Dockerfile.api`, EC2 + Caddy) | **Implemented** | Configs committed; live AWS account deployment **Not verified** |
| M50 — Governed live GitHub Actions read-to-write execution & independent verification | **Planned** | Next active milestone |
| Commercial SaaS (billing, quotas, KMS, OIDC, pen-test, HA Postgres) | **Not verified** | External release gates open |

## Run Locally

Use Python 3.12 (existing `.venv-agent`) and Node 20+/24 (`apps/web`):

```powershell
# Backend API (port 8100)
.\.venv-agent\Scripts\python.exe -m uvicorn foundation.app:app --host 127.0.0.1 --port 8100

# Frontend workspace (port 3000)
Set-Location apps/web
npm ci
npm run dev
```

Copy `.env.example` to `.env` outside source control. For Open Connector Cloud, set:

| Variable | Purpose |
| --- | --- |
| `INTEGRATION_PROVIDER` | `openconnector` (active default) or `composio` (legacy opt-in) |
| `OPEN_CONNECTOR_BASE_URL` | `https://api.openconnector.dev` (or self-hosted URL) |
| `OPEN_CONNECTOR_PROJECT_KEY` | Project API key (never committed or exposed to browser/model) |
| `MERCURIVOPS_ENCRYPTION_KEY` | Fernet key for local encrypted secret storage |
| `MERCURIVOPS_DATABASE` | PostgreSQL URL (`python -m services.migrate_database` before production startup) |

## Verification

```powershell
.\.venv-agent\Scripts\python.exe -m ruff check foundation tests services migrations
.\.venv-agent\Scripts\python.exe -m pytest tests\test_repo_handoff.py tests\test_openconnector_adapter.py tests\test_master_plan_slices.py -q
Set-Location apps/web; npm run check; npm run build
```

See [docs/CURRENT.md](docs/CURRENT.md) for current baseline, historical checkpoints, and open release gates.
