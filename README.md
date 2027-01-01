# MercurivOps

MercurivOps is an agent-native software engineering and DevOps automation platform built around a modular Python/FastAPI control plane (`foundation/`), a Deep Agents + LangGraph runtime (`foundation/agent_runtime/`), and a chat-first Next.js workspace (`apps/web/`).

**Core invariant:** the agent proposes and reasons; MercurivOps governance decides what is permitted; scoped workers execute approved actions; independent verification establishes whether the outcome actually succeeded.

## What works today (2027-01-01)

You ask in chat. MercurivOps reads the repository, proposes a plan and the exact file changes, and opens a pull request only after you approve. You merge it from MercurivOps with one click. Then **Run this version** builds and runs that exact commit with Docker on your computer, watches it, and offers **Go back** or **Plan a fix** when it fails.

| Step | State | What was actually checked |
| --- | --- | --- |
| Connect GitHub through Open Connector, read a repository | **Works live** | Real repositories |
| Plan, approve, exact changes, approve, pull request | **Works live** | Latest three small changes each needed one request and one plan approval. This is not proof for large changes |
| Run the merged version, health check, go back | **Works live** | Local Docker, real test repository |
| Alert on a crash and propose a fix | **Works live** | A deliberate crash was noticed, fixed by a new pull request and run again |
| Merge the pull request from MercurivOps | **Works live** | Only for the exact commit you were shown |
| Run the app with Terraform | **Works live** | This computer only; plan first, apply after approval |
| Run the app on a small Kubernetes | **Works live** | This computer only, with Helm. It needs about 1 GB of free memory and three minutes. Apps with keys are refused |
| Make and run a chatbot from one sentence | **Works live** | One practice chatbot: pull request, keys, run, a real answer, an update and going back. It keeps its chats |
| Give an app its own Postgres, Redis and background worker | **Works live** | One practice chatbot: made with one click, backup, restore, going back, and an alert when the database stopped. Not with Terraform, Kubernetes or a server. Backups are not encrypted and stay on this computer. [Guide](docs/runbooks/APP_DATABASES.md) |
| Let another UI on this computer look, ask, and ask for a change | **Works live** | Tried with the command line program. Its key can never approve, merge or run anything. Security review pending. [Guide](docs/api/UNIFIED_API.md) |
| Look once a day for new security holes in the version that runs | **Works live** | Trivy on two practice apps. New serious holes with a fix go to Slack. It checks known holes only, and only while MercurivOps is open |
| Read the logs of an app, its worker and its database; see down time and versions of the last 7 days | **Works live** | Stops are seen only while MercurivOps is open |
| Try an open pull request beside the live app before the merge | **Works live** | Two practice apps, the chatbot with a copy of its data: one at a time, this computer only, gone after the merge or 4 hours. Security review pending |
| Auto-approve: one request to a tested pull request, with the page closed | **Works live** | Two small changes on two practice apps, 2027-01-01: about 5 minutes each, a Slack message when ready, and one went on after a restart in the middle. It never merges. Only while this computer is on |
| Start your apps again after Docker or the computer was off | **Works live** | Two practice apps and a database came back by themselves |
| Test a prepared change before the pull request | **Works live** | Python tests, in a container without network. In the last ten practice changes 4 were right the first time |
| Track data with DVC, train, record the score | **Works live** | A small practice model, three changes of data |
| Start, stop, back up and restore your installation | **Works live** | [Local use guide](docs/runbooks/LOCAL_USE.md) |

## Connected tools

| Tool | What it does here | State |
| --- | --- | --- |
| Gitleaks, Trivy | Check a version for secrets and known holes before you run it. It informs; it does not block | **Works live** |
| MLflow | Records training runs and model versions | **Works live** with a small example model, run through the same code as the buttons |
| Prometheus, Grafana | Record whether your app answers, how fast, and its memory use | **Works live** on this computer; charts seen in Grafana |
| AI models | OmniRoute by default, or your own provider key | **Works live** with OmniRoute |
| Slack alerts | Sends a message when your app stops and when it answers again | **Works live** |
| DVC | Keeps versions of your data on this computer | **Works live**, only for apps that have a `train()` function |
| Terraform | Runs your app on this computer from a fixed template | **Works live** |
| AWS server (one app over SSH) | Same run, watch and go back on a server | Built and simulated. **Not run** on a real AWS account |
| GitLab, Jenkins, Azure Pipelines, Ansible, your own Kubernetes cluster, Azure, Google Cloud, Mage | Code from earlier phases | Local tests only. **Not proven live** |
| PagerDuty, Evidently, KServe, SageMaker | | **Not built** |

MLflow, Prometheus and Grafana are started from **Connectors → Connected**, each after your approval. They use memory only while running and are published on this computer only. MLflow and Grafana have no sign-in of their own.

## What comes next

1. Ten real changes on a bigger project, with every failure recorded.
2. MercurivOps carries a whole goal by itself and stops only for your approval.
3. Show only what is proven, and split the largest files.
4. One real server, which needs a cloud account.
5. Safe use by other people: real sign-in, managed keys and database, security review.

Details and history: [Plan to finish](docs/milestones/PLAN_TO_FINISH.md).

## Not ready yet

This is a single-owner installation for your own computer. It is **not** ready for other people's code or data: production sign-in, managed keys, hosted database, penetration test and billing are all open. See [production readiness](docs/runbooks/PRODUCTION_READINESS.md). Running an app executes that repository's code on your computer.

## Documentation

- [Start guide for a teammate](docs/runbooks/START_GUIDE.md)
- [Local use guide](docs/runbooks/LOCAL_USE.md)
- [Master Product Architecture](docs/architecture/MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md)
- [Current Engineering Index](docs/CURRENT.md)
- [Roadmap](docs/milestones/ROADMAP.md)
- [ADR-030 v4.1](docs/architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md)
- [PRD](docs/product/PRD.md) · [Feature Matrix](docs/product/FEATURE_MATRIX.md)
- [Security](SECURITY.md) · [Threat Model](docs/security/THREAT_MODEL.md)
- [Phase 1 Setup](docs/milestones/PHASE_1.md)

Earlier engineering areas (architecture generation, pipeline and artifact compilation, pricing, recommendations) are verified locally only; see [Current Engineering Index](docs/CURRENT.md).

## Run Locally

Needs Docker Desktop, Node 20+ and a Python 3.12 environment in `.venv-agent`, with `apps/web` dependencies installed (`npm ci`). On Windows, double-click `Start MercurivOps.cmd`, or run:

```powershell
& ".\Start MercurivOps.cmd"
```

It serves <http://127.0.0.1:3000>. The tool images are not downloaded automatically:

```powershell
docker pull aquasec/trivy:latest; docker pull zricethezav/gitleaks:latest; docker pull ghcr.io/mlflow/mlflow:latest; docker pull prom/prometheus:latest; docker pull grafana/grafana:latest
```

For development, start the two parts yourself:

```powershell
# Backend API (port 8100)
.\.venv-agent\Scripts\python.exe -m uvicorn foundation.app:app --host 127.0.0.1 --port 8100

# Frontend workspace (port 3000)
Set-Location apps/web
npm run dev
```

Copy `.env.example` to `.env` outside source control. For Open Connector Cloud, set:

| Variable | Purpose |
| --- | --- |
| `INTEGRATION_PROVIDER` | `openconnector` |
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
