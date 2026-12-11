# Recommendation Evidence Contract (M49)

## Deterministic Claim Verification
`verify_recommendation_claims` in `foundation/v3/recommendation_workflow.py` validates `RecommendationClaim` items against grounded workspace evidence before a recommendation is marked `READY`:
- `technology_allowed`: rejects prohibited technologies from confirmed requirements (e.g., `kubernetes` when excluded).
- `monthly_cost_zero`: rejects `$0` monthly cost claims when pricing unknowns remain or incremental monthly cost is `> $0`.
- `deployment_status`: rejects live deployment claims in M49 (`No live deployment has been executed in M49.`).
- `artifact_validation`: rejects native validation pass claims when native tools were `NOT RUN`.
- `connector_status`: rejects active connector claims when the grant is disconnected or revoked.
- `preserved_resource`: checks preserved resource claims against snapshot/comparison evidence.

## Verification Output
`ClaimVerificationResult` records `verified`, `checked_count`, and `rejected_claims`. When any claim fails verification, `orchestrate_engineering_workflow` records a `CLAIM_VERIFICATION_FAILED` blocker (`EngineeringWorkflowBlocker`) and sets `verified=False`.

## Evidence Grounding
Verified locally in `tests/test_m49_recommendation_benchmark.py` and recorded in `artifacts/m49/recommendation_claim_verification.json` (`checked_count: 5`, all 5 invalid/adversarial claims rejected).
