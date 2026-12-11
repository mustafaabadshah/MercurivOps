# Pipeline DAG Contract (M44)

- Primary implementation: [pipeline_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/pipeline_engine.py)
- Persistence model: `PipelineGenerationRecord` (`pipeline_generations` table) in [store.py](file:///e:/MM%20Office/MercurivOps/foundation/store.py)
- Schema version: `m44.pipeline.v1` (`m45.handoff.v1` for M45 handoff)

## Core Models

| Model | Purpose | Key Fields |
| :--- | :--- | :--- |
| `SearchBudget` | Platform-enforced resource caps | `max_expanded_states` (`<=120`), `max_accepted_candidates` (`<=16`), `max_stages_per_candidate` (`<=16`), `max_duration_ms` (`<=3000`), `per_architecture_quota` |
| `PipelineStage` | Typed engineering stage | `stage_id`, `logical_role`, `strategy_id`, `technology`, `execution_environment`, `inputs`, `outputs`, `depends_on`, `optional`, `condition`, `mutates_state`, `requires_approval`, `failure_behavior` |
| `PipelineDependency` | Explicit DAG edge | `edge_id`, `source_stage_id`, `target_stage_id`, `edge_type` (`execution` \| `artifact` \| `governance` \| `failure_recovery`) |
| `PipelineArtifact` | Producer/consumer artifact contract | `artifact_id`, `artifact_type`, `producer_stage_id`, `consumer_stage_ids`, `platform_compatibility`, `integrity_required`, `persisted` |
| `PipelineRecoveryPlan` | Failure-triggered recovery branch (acyclic wrt normal DAG) | `recovery_id`, `trigger_stage_id`, `strategy`, `prerequisites`, `reversible` |
| `PipelineCandidate` | Validated candidate DAG | `candidate_id`, `architecture_candidate_id`, `architecture_fingerprint`, `fingerprint`, `ci_engine`, `runner_environment`, `stages`, `dependencies`, `artifacts`, `recovery_plans`, `parallel_stage_groups`, `eligibility`, `eligible_for_m45`, `stale` |
| `M45CompatibilityHandoff` | Versioned M45 handoff (`m45.handoff.v1`) | `generation_id`, `candidate_id`, `candidate_fingerprint`, `architecture_fingerprint`, `stages`, `dependencies`, `artifacts`, `constraint_evaluations`, `coverage`, `eligibility` |
