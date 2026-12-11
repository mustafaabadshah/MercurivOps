# Architecture Candidate Contract (M43)

- Primary implementation: [architecture_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/architecture_engine.py)
- Persistence model: `ArchitectureGenerationRecord` (`architecture_generations` table) in [store.py](file:///e:/MM%20Office/MercurivOps/foundation/store.py)
- Schema version: `m43.architecture.v1`

## Core Models

| Model | Purpose | Key Fields |
| :--- | :--- | :--- |
| `ArchitectureGenerationRequest` | Bounded generation request | `workspace_id`, `project_id`, `requirements_revision`, `max_candidates`, `include_rejected` |
| `ArchitectureCandidate` | Structured candidate topology & evaluation | `candidate_id`, `workspace_id`, `project_id`, `schema_version`, `requirements_profile_id`, `requirements_revision`, `source_revision`, `fingerprint`, `pattern_id`, `family`, `title`, `components`, `relationships`, `deployment_topology`, `preserved_resources`, `required_changes`, `prerequisites`, `constraint_evaluations`, `evidence`, `unknowns`, `assumptions`, `eligibility`, `rejection_reasons`, `eligible_for_m44`, `stale` |
| `ArchitectureComponent` | Typed engineering role | `component_id`, `logical_role`, `technology`, `version_constraint`, `deployment_environment`, `status` (`existing` \| `proposed` \| `preserved`), `source_evidence`, `dependencies`, `prerequisites`, `security_constraints`, `verification_state` |
| `ArchitectureRelationship` | Explicit dependency/data-flow edge | `rel_id`, `source_id`, `target_id`, `relationship_type`, `description` |
| `ArchitectureConstraintResult` | Per-constraint evaluation outcome | `requirement_id`, `candidate_id`, `target_component_id`, `status` (`SATISFIED` \| `VIOLATED` \| `UNKNOWN` \| `NOT_APPLICABLE`), `evidence`, `explanation`, `blocking` |
| `ArchitectureGenerationResult` | Full bounded generation result | `generation_id`, `status`, `eligible_candidates`, `conditional_candidates`, `rejected_candidates`, `coverage`, `stale`, `stale_reasons` |
| `M44PipelineHandoff` | Versioned M44 pipeline handoff (`m44.handoff.v1`) | `generation_id`, `candidate_id`, `fingerprint`, `application_roles`, `runtime_requirements`, `existing_ci_configs`, `existing_deployment_configs`, `preserved_resources`, `prohibited_technologies`, `required_technologies`, `financial_constraints`, `operational_prerequisites`, `eligibility` |
