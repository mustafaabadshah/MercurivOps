# Engineering Artifact Compilation Architecture (M46)

## Overview

M46 introduces the canonical engineering artifact compiler in `foundation/v3/artifact_compiler.py`, translating evaluated M45 `CompatibilityEvaluationRecord` candidates (paired with M42 `EngineeringRequirementsProfile`, M43 `ArchitectureCandidate`, and M44 `PipelineCandidate`) into preserve-first, statically validated, deterministic `ArtifactBundle` packages.

## Key Principles

1. **Preserve-First Change Planning**: Existing repository configurations (`Dockerfile`, `docker-compose.yml`, database services, CI workflows) are inspected prior to compilation. Unchanged assets are recorded with `action="PRESERVE"`, additive/hardening edits use `action="MODIFY"` with unified diffs and `expected_base_sha256`, and only missing required assets use `action="CREATE"`.
2. **Candidate Eligibility Gate**: `REJECTED_EXCLUDED` candidates are blocked from compilation (`ValueError`).
3. **Path Containment & Safe Export**: `validate_safe_artifact_path` rejects path traversal (`..`), absolute paths, Windows ADS (`:`), Windows reserved device names, and protected files (`.env`, `.git/*`). `export_safe_zip_bytes` produces deterministic ZIP archives containing `compilation-manifest.json` and compiled artifacts.
4. **Requirement Revision Invalidation**: `invalidate_artifact_bundle` marks persisted bundles `stale=True, status="STALE"` whenever `requirements_revision` advances.
5. **M47 Cost-Intelligence Handoff**: `export_m47_handoff` emits `M47CostIntelligenceHandoff` (`handoff_version="m47.handoff.v1"`) from non-stale, non-blocked bundles.
