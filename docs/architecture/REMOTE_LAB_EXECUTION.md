# Resource-Safe Remote Lab Execution Strategy

## 1. Host Resource Reality (`artifacts/m32/baseline.json`)

| Resource | Measured Value | Impact |
| --- | --- | --- |
| Total Host RAM | `7.64 GB` (`8,008,680 KB`) | Insufficient for simultaneous Docker + Kubernetes + Argo CD + Prometheus + PostgreSQL |
| Available Free RAM | `0.40 GB` (`414,860 KB`) | High risk of swap thrashing or OOM if heavy local daemons are started |
| Local Disk Free (`E:`) | `82.83 GB` | Sufficient for `.venv-agent`, SQLite checkpoints, and build artifacts |

**Invariant:** Do **not** launch Docker Desktop, `kind`/`k3d`, Argo CD, Prometheus, and PostgreSQL simultaneously on this development laptop.

---

## 2. Profile K1 — Ephemeral Integration CI (`.github/workflows/m32-integration.yml`)

- **Trigger & Permissions:** `push` / `pull_request` on `master`/`main` with `permissions: contents: read` (never `pull_request_target`).
- **Services:** `postgres:16-alpine` service container (`MERCURIVOPS_DATABASE_URL`).
- **Jobs:**
  1. `backend-deepagents-postgres`: Python 3.12, pinned `deepagents==0.7.44`, `langchain-openai==1.8.6`, `pytest==9.2.0`, `ruff==0.17.6`, `pip check`, and full `pytest -q` against PostgreSQL 16.
  2. `frontend-check-and-build`: `apps/web` `npm ci`, `npm run check` (`tsc --noEmit`), and `npm run build`.

---

## 3. Profile K2 — Persistent Operational Lab (External 16 GB+ Linux VM)

| Component | Recommended Sizing | Purpose |
| --- | --- | --- |
| Linux VM Host | `4 vCPU`, `16 GB RAM`, `40 GB SSD` | Runs cluster + DB without affecting local laptop |
| PostgreSQL 16 | `1 vCPU`, `1 GB RAM` | Control-plane persistence + concurrency tests |
| `k3d` / `kind` Cluster | `2 vCPU`, `6 GB RAM` | Target deployment workloads |
| Argo CD + Prometheus + Alertmanager | `1 vCPU`, `4 GB RAM` | GitOps reconciliation + synthetic fault alerts |

- **Setup & Readiness:** Install `k3d`, `kubectl`, `helm`, `tofu`, and `postgresql-16`; verify `kubectl get nodes`, `argocd app list`, and `curl -sf http://127.0.0.1:9090/-/ready`.
- **Teardown:** `k3d cluster delete mercurivops-lab` and stop PostgreSQL service.
- **Control-Plane Separation:** Keep MercurivOps control plane credentials isolated from target lab cluster tokens; never connect internship agents to production clusters.
