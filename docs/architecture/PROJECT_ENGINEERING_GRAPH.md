# Project Engineering Graph (M37)

**Status:** Implemented (`foundation/v3/engineering_graph.py`)  
**Scope:** Cross-file engineering knowledge graph, consistency diagnostics, change-impact analysis, and hybrid retrieval.

## 1. Purpose
Rather than treating repositories as flat text chunks, MercurivOps M37 constructs a deterministic, provenance-backed **Engineering Graph** over indexed repository artifacts (`ProjectIntelligenceSnapshot`). Every node and edge records its `source_path`, `revision`, and `detection_method` (`parsed` or `inferred`).

## 2. Node and Edge Model
- **Nodes (`graph_nodes`)**: `service`, `database`, `cache`, `container`, `compose`, `pipeline`, `iac_resource`, `kubernetes`, `port`.
- **Edges (`graph_edges`)**:
  - `SERVICE_DEFINED_IN`: Links detected services (e.g., FastAPI backend, Next.js frontend) to their manifests or entrypoints.
  - `USES_DATABASE`: Links services to PostgreSQL or Redis inferred from dependencies/imports or Compose services.
  - `PACKAGED_BY`: Links services to `Dockerfile` definitions.
  - `DEPLOYED_BY`: Links services to `docker-compose.yml` or Kubernetes manifests.
  - `BUILDS_WITH`: Links services to CI pipelines (`.github/workflows/*`, `.gitlab-ci.yml`, `Jenkinsfile`).
  - `PROVISIONS_RESOURCE`: Links `.tf` / `.tofu` files to parsed Terraform/OpenTofu resources.
  - `EXPOSES_PORT`: Links files to exposed/mapped ports (`port:<N>`).
  - `TESTED_BY`: Links backend services to `tests/*.py`.

## 3. Cross-Configuration Consistency Checks
`run_consistency_checks(snapshot, *, file_paths=None)` detects static cross-file mismatches:
- `compose_missing_dockerfile`: `docker-compose.yml` references a Dockerfile path not present in the indexed snapshot.
- `port_mismatch`: `Dockerfile` `EXPOSE` port and `docker-compose.yml` port mappings diverge.
- `python_version_mismatch`: `Dockerfile` base image Python version diverges from CI `python-version`.
- `missing_npm_script`: CI invokes `npm run <script>` or `npm test` not defined in `package.json`.
- `ci_missing_dockerfile`: CI `docker build -f <path>` references a missing Dockerfile.

## 4. Change-Impact Analysis & Hybrid Search
- `analyze_change_impact(snapshot, *, target_paths=None, target_port=None)`: Traces affected files, services, and pipelines for a proposed file edit or port change, returning recommended validations.
- `hybrid_search(snapshot, query, *, limit=5)`: Combines path, parsed AST symbol, dependency, import, metadata, port, and file-kind signals with SHA-256 and revision provenance.

## 5. Runtime & API Integration
- **Deep Agents Tools (`foundation/agent_runtime/tool_adapter.py`)**: `query_project_graph`, `analyze_project_change_impact`, `search_project_intelligence`.
- **Pipeline Synthesis (`foundation/v3/pipeline_synthesis.py`)**: Preserves detected existing CI engines (`existing_ci_engines`) and respects `is_static_frontend_only`.
- **Control Plane API (`foundation/app.py`)**: `GET /workspaces/{workspace_id}/projects/{project_id}/intelligence`.
