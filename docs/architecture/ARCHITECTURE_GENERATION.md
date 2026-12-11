# Evidence-Grounded Architecture Generation (M43)

## Generation Flow

1. **Requirements & Snapshot Inputs:** Consumes `EngineeringRequirementsProfile` (via `export_m43_handoff`) and `ProjectIntelligenceSnapshot` (parsed files, languages, symbols, CI/deployment configs).
2. **Blocking Conflict Guard:** If `profile.readiness.status` is `CONFLICTED` or `BLOCKED_BY_CONFLICT`, generation returns `REQUIREMENTS_BLOCKED` without fabricating candidates.
3. **Bounded Pattern Composition:** Iterates registered `ArchitecturePattern` entries in `ArchitecturePatternRegistry`, reusing `TechnologyKnowledgeStore`, `UniversalCapabilityRegistry`, and `PipelineSynthesizer` constraints.
4. **Canonical Deduplication:** `compute_candidate_fingerprint` hashes sorted `(logical_role, technology, deployment_environment, status)`, relationship signatures, `family`, `deployment_topology`, and `preserved_resources`.
5. **Generalized Hard Constraint Evaluator (`evaluate_candidate_constraints`):**
   - Evaluates prohibited technologies (including `TRANSITIVE_TECH_DEPENDENCIES`, e.g., `argocd`/`helm`/`eks` -> `kubernetes`).
   - Evaluates required technologies, preserved existing database/infrastructure constraints, zero-incremental-budget rules without fabricated pricing, and environment/region/numeric constraints (`UNKNOWN` rather than silently `SATISFIED`).
6. **Stale Invalidation (`invalidate_architecture_generation`):** Marks stored generations `STALE` when `requirements_revision`, `source_revision`, or `catalogue_version` changes while preserving historical records.
7. **API & Deep Agents Surface:** Exposed via `/workspaces/{workspace_id}/projects/{project_id}/architectures*` in [app.py](file:///e:/MM%20Office/MercurivOps/foundation/app.py), `generate_architecture_candidates` / `inspect_architecture_candidate` / `export_m44_pipeline_handoff` in [tool_adapter.py](file:///e:/MM%20Office/MercurivOps/foundation/agent_runtime/tool_adapter.py), and `<ArchitecturePanel>` in [architecture-panel.tsx](file:///e:/MM%20Office/MercurivOps/apps/web/components/workspace/architecture-panel.tsx).
