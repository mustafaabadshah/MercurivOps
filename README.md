# MercurivOps

## Product foundation

- [Vision](docs/product/PRODUCT_VISION.md), [requirements](docs/product/PRD.md), and [feature matrix](docs/product/FEATURE_MATRIX.md)
- [System architecture](docs/architecture/SYSTEM_ARCHITECTURE.md) and [decision records](docs/architecture/adr/README.md)
- [Security](SECURITY.md) and [threat model](docs/security/THREAT_MODEL.md)
- [Roadmap and first vertical slice](docs/milestones/ROADMAP.md)
- [Phase 1 setup and acceptance checks](docs/milestones/PHASE_1.md)

MercurivOps is a local, single-operator DevOps workspace. Chat about a deployment, inspect GitHub Actions and open secret alerts, then review and dispatch a workflow configured by the operator.

## Run the workspace locally

Use the existing `.venv-agent` interpreter and the Next.js workspace. See the [local setup](docs/milestones/PHASE_1.md) for ports, GitHub App authorization and model credentials. For a fresh API environment, install `requirements-api.txt`. Current authority for executed state, architecture and recovery context: [CURRENT.md](docs/CURRENT.md), [ADR-030 v4.1](docs/architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md), and [product recovery](docs/product/PRODUCT_RECOVERY.md); the [M40 baseline](docs/milestones/M40_BASELINE_AUDIT.md) is historical.

## Run the standalone prototype

Use Python 3.12 and open http://127.0.0.1:8000 after running:

```powershell
python server.py
```

The default mode provides built-in guidance. To enable LangChain Deep Agents, install the integration for your model provider and choose a model available to your account. For example, use the OpenAI integration with `python -m pip install deepagents langchain-openai` and set `MERCURIVOPS_MODEL` to an `openai:<model-id>` value. Provide the model provider credential in the server environment. Chat history and filtered GitHub evidence are sent to the configured model provider when this mode is enabled.

## Connect GitHub

Set these variables in the process environment before starting the server:

| Variable | Purpose |
| --- | --- |
| `MERCURIVOPS_REPO` | Repository in `owner/name` form |
| `GITHUB_TOKEN` | Repository-scoped credential supplied via the environment |
| `MERCURIVOPS_WORKFLOW` | Existing workflow filename or numeric workflow ID |
| `MERCURIVOPS_REF` | Branch or tag used to dispatch that workflow |

Actions inspection requires Actions read access for private repositories. Dispatch requires Actions write access and a workflow that supports `workflow_dispatch` with no mandatory inputs lacking defaults. Open secret alert inspection requires access to the repository's secret scanning alerts. The UI shows alert metadata and excludes detected secret values. Use a dedicated repository or a staging workflow for the first live run.

In the UI, send a message to retrieve current evidence. Select **Stage workflow dispatch** to record the repository, workflow, and ref. Select **Approve and dispatch** on that record to submit it to GitHub. A dispatched status means GitHub accepted the request. Send another message to inspect recent runs and confirm their outcomes. If the result is unknown, inspect GitHub Actions before staging a new attempt.

The existing workflow owns infrastructure and deployment steps. It can contain an approved Terraform or SSH deployment path using its own runner and credentials. MercurivOps currently provides advice on deployment targets. Creating workflows or pull requests, provisioning infrastructure, and direct SSH execution require additional integrations. SQLite stores conversation history and dispatch records in the local workspace. Keep the server bound to loopback for this version.
