# Tool Management Contract (M54)

- **Canonical Catalogue (`foundation/v3/tool_catalogue.py`):** Defines versioned `ToolCatalogueEntry` & `ToolRecipe` contracts across `git`, `python`, `node`, `docker`, `opentofu`, `kubectl`, and `helm`, separating `T4`/`T5` executable recipes from `T1` researchable/admin-restricted tools (`docker`).
- **Project Requirement Intelligence:** `detect_project_tool_requirements()` infers `required` vs `recommended` tools from actual project files (`pyproject.toml`, `package.json`, `Dockerfile`, `*.tf`, Kubernetes manifests).
- **Environment Readiness & Strategy Selection:** `evaluate_environment_readiness()` consumes `services/local_agent/env_inventory.py` and prefers `REUSE_EXISTING` -> `PROJECT_VENV` -> `PORTABLE_BINARY` -> `WINGET`, while isolating `ADMIN_RESTRICTED` tools.
- **Endpoints:** `GET /workspaces/{wid}/projects/{pid}/tools/readiness`, `POST .../tools/proposals`, `POST .../tools/proposals/{id}/approve`, `POST .../tools/proposals/{id}/execute`, and `POST .../operations/{op_id}/reconcile` (`provider="tool_install"`).
