# Engineering Requirements Contract (M42)

## Overview

The M42 Engineering Requirements Contract defines the canonical, evidence-backed representation of project requirements, constraints, normalized budgets, conflicts, clarification questions, readiness states, and the M43 architecture handoff.

- Primary implementation: [requirements_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/requirements_engine.py)
- Persistence model: `RequirementsProfileRecord` (`requirements_profiles` table with `UniqueConstraint("workspace_id", "project_id", "revision")`) in [store.py](file:///e:/MM%20Office/MercurivOps/foundation/store.py)
- Pipeline constraint bridge: `allow_kubernetes: bool = True` in [project_context.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/project_context.py) and [pipeline_synthesis.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/pipeline_synthesis.py)

## Canonical Models

| Model | Purpose | Key Fields |
| :--- | :--- | :--- |
| `EngineeringRequirementsProfile` | Versioned canonical requirements profile for a workspace/project | `profile_id`, `workspace_id`, `project_id`, `revision`, `source_revision`, `requirements`, `budget`, `required_technologies`, `preferred_technologies`, `prohibited_technologies`, `conflicts`, `clarifications`, `readiness` |
| `RequirementRecord` | Single atomic requirement or constraint with provenance | `req_id`, `category`, `key`, `description`, `strength`, `origin`, `confirmed_by_user`, `stale`, `evidence` |
| `NormalizedBudget` | Decimal-normalized monthly budget cap | `monthly_cap_usd`, `currency`, `strict`, `raw_text` |
| `RequirementConflict` | Detected contradiction between requirements or constraints | `conflict_id`, `kind`, `explanation`, `blocking`, `involved_req_ids` |
| `ClarificationQuestion` | Targeted prompt for missing or ambiguous decision | `question_id`, `category`, `prompt`, `blocking`, `resolved` |
| `ReadinessAssessment` | Computed readiness verdict and reasons | `status` (`READY_FOR_ARCHITECTURE_GENERATION` \| `NEEDS_CLARIFICATION` \| `BLOCKED_BY_CONFLICT`), `reasons` |
| `M43ArchitectureHandoff` | Frozen handoff payload for downstream M43 architecture synthesis | `workspace_id`, `project_id`, `profile_id`, `revision`, `source_revision`, `readiness`, `required_technologies`, `preferred_technologies`, `prohibited_technologies`, `budget`, `pipeline_constraints`, `open_clarifications`, `blocking_conflicts` |

## Invariants

1. **Revisioned Optimistic Concurrency**: `POST /extract` and `POST /confirm` support `expected_revision` and reject stale updates with HTTP `409`.
2. **Source-Change Invalidation**: `GET /requirements` checks `prof.source_revision != snap.revision` and invokes `invalidate_on_source_change`, marking stale project-inferred requirements while preserving user-confirmed constraints.
3. **Prohibition Enforcement**: `apply_to_pipeline_constraints` maps `prohibited_technologies` (including `kubernetes`) onto `ProjectConstraints.allow_kubernetes = False` so `PipelineSynthesizer` excludes Kubernetes runtimes.
4. **Decimal-Safe Budget Parsing**: Budget parsing uses `decimal.Decimal` (e.g., `$0/month`, `zero additional monthly cost`, `$50/mo`) without floating-point drift.
