# Engineering Decision Contract

## Canonical Types (`foundation/v3/comparative_explorer.py`)

- `EngineeringComparisonRequest`, `EngineeringComparisonSnapshot`, `ComparisonAlternative`, `AlternativeIdentity`, `ComparisonCoverage`, `ComparisonDifference`, `ComparisonDimension`, `ComparisonEvidence`
- `EngineeringDecisionRecord` (`SELECTED_FOR_REVIEW` | `SELECTED_CONDITIONAL` | `SELECTED_FOR_COMPILATION` | `STALE` | `BLOCKED` | `SUPERSEDED`)
- `M49RecommendationVerificationHandoff` (`handoff_version="m49.handoff.v1"`)

## Selection & Governance Policy

1. `REJECTED_EXCLUDED` and `STALE` alternatives cannot be selected (`ValueError` / HTTP `409`).
2. `CONDITIONAL_OPPORTUNITIES` selections are recorded as `SELECTED_CONDITIONAL` with explicit `unresolved_prerequisites`.
3. Selection does **not** grant repository write, local execution, purchase, or deployment authorization (`authorization_boundaries: ["selection_is_not_approval", "export_is_not_deployment"]`).
4. `export_engineering_package_zip` builds a deterministic ZIP with `package-manifest.json` SHA-256 hashes for all included files and rejects foreign or mismatched bundles.
