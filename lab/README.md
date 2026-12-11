# MercurivOps Engineering Lab

Reproducible, self-contained target environment for validating MercurivOps DevOps & Kubernetes workflows without touching production infrastructure.

## Contents
- `sample-app/app.py`: Lightweight FastAPI target service with `/health` and `/ready` endpoints.
- `sample-app/Dockerfile`: Container definition for lab builds.
- `sample-app/k8s.yaml`: Kubernetes Deployment & Service manifest for `kind` / `k3d` + Argo CD GitOps reconciliation.

## Fault-Injection Scenarios
1. **CI YAML / Lint Failure**: Introduce invalid YAML or Ruff lint error on a feature branch; verify `CI-02`/`CI-03` triage and fix PR.
2. **Container / K8s Crash**: Set invalid image tag (`ImagePullBackOff`) or memory limit (`OOMKilled`) in `k8s.yaml`; verify `K8S-02` GitOps PR remediation.
3. **Synthetic Secret Leak**: Commit a synthetic `ghp_...` test fixture on a lab branch; verify `SEC-01`/`SEC-03` detection and redaction.
4. **Kill Switch Verification**: Trigger `safe_mode` or `emergency_halt` via `/api/v1/workspaces/{id}/control`; verify all mutating tool calls and PRs are blocked (`423`/`409`).
