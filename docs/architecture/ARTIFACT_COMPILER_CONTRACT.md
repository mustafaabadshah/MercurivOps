# Artifact Compiler Contract

## Canonical Types (`foundation/v3/artifact_compiler.py`)

- `ArtifactCompilationRequest`: `workspace_id`, `project_id`, `candidate_id` (optional; defaults to top eligible candidate).
- `ArtifactCompilationPlan`: Per-file planned action (`CREATE`, `MODIFY`, `PRESERVE`, `DELETE`) and rationale.
- `ArtifactRecord`: `artifact_id`, `target_path`, `artifact_format`, `technology`, `compiler_id`, `compiler_version`, `action`, `proposed_sha256`, `expected_base_sha256`, `content`, `diff`, `validations`, `maturity`, `placeholders`.
- `ArtifactBundle`: `bundle_id`, `bundle_fingerprint`, `workspace_id`, `project_id`, `requirements_revision`, `architecture_candidate_id`, `pipeline_candidate_id`, `status` (`COMPILED` | `BLOCKED` | `STALE`), `stale`, `overall_maturity`, `plan`, `artifacts`, `cross_artifact_validations`, `placeholders`, `compiler_coverage`.
- `M47CostIntelligenceHandoff`: `handoff_version="m47.handoff.v1"`, `bundle_id`, `bundle_fingerprint`, `ci_engine`, `runner_environment`, `deployment_targets`, `existing_resources`, `new_resources`, `database_requirements`, `budget`, `unknown_usage_quantities`, `evidence_refs`.

## API & Persistence

- Persistence: `ArtifactBundleRecord` in `foundation/store.py`
- HTTP endpoints in `foundation/app.py`:
  - `GET /artifacts`
  - `POST /artifacts/compile`
  - `GET /artifacts/{bundle_id}/export`
  - `GET /artifacts/{bundle_id}/handoff`
- Deep Agents tools in `foundation/agent_runtime/tool_adapter.py`:
  - `inspect_artifact_compiler_capabilities`
  - `compile_engineering_artifacts`
  - `inspect_generated_artifact`
  - `export_m47_cost_handoff`
- Workspace UI: `<ArtifactPanel>` (`apps/web/components/workspace/artifact-panel.tsx`) mounted in `apps/web/components/workspace/workspace-app.tsx`.
