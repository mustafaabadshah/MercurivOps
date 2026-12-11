# Engineering Recommendation Workflow (M49)

## Purpose
`foundation/v3/recommendation_workflow.py` provides the canonical M49 orchestration layer (`orchestrate_engineering_workflow`) that coordinates M42–M48 engines end to end with adaptive stage reuse, deterministic claim verification, failure/resume recovery, and M50 handoff export.

## Lifecycle & Stages
`WorkflowStageName` covers:
- `PROJECT_RESOLUTION`
- `SOURCE_INSPECTION`
- `REQUIREMENTS` (M42 `build_or_refine_requirements_profile`)
- `RESEARCH` (M38 evidence/research stage)
- `ARCHITECTURE` (M43 `generate_architecture_candidates`)
- `PIPELINE` (M44 `enumerate_pipeline_candidates`)
- `COMPATIBILITY` (M45 `evaluate_and_rank_candidates`)
- `ARTIFACTS` (M46 `compile_engineering_artifacts`)
- `COST` (M47 `estimate_candidate_cost`)
- `COMPARISON` (M48 `build_comparison_snapshot`, `recompare_with_preferences`, `recompare_with_scenario`)
- `RECOMMENDATION`
- `SELECTION`
- `PACKAGE`
- `HANDOFF` (`export_m50_handoff`)

Each stage emits an `EngineeringStageReceipt` with `stage`, `status`, `reused`, `artifact_ref`, `duration_ms`, and `note`.

## Adaptive Stage Reuse & Persistence
- On follow-up turns (`recalc_scenario`, `recompare_preferences`, `compile_selected`), unchanged upstream stages (`PROJECT_RESOLUTION`, `SOURCE_INSPECTION`, `REQUIREMENTS`, `ARCHITECTURE`, `PIPELINE`, `COMPATIBILITY`) are reused (`reused=True`) rather than recomputed.
- `foundation/store.py` persists `EngineeringWorkflowRecord` scoped by `workspace_id` and `project_id`.
- `foundation/app.py` exposes `GET /workflow`, `POST /workflow/recommend`, and `GET /workflow/{workflow_id}/handoff`, and saves newly generated M42–M45 records alongside workflow state.
- `foundation/agent_runtime/tool_adapter.py` exposes `orchestrate_engineering_recommendation`, `verify_recommendation_evidence`, and `export_m50_integration_handoff`.
- `apps/web/components/workspace/engineering-explorer.tsx` provides the `Run recommendation` action and displays workflow stage receipts.
