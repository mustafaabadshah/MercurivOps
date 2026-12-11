# Engineering Revision & Invalidation Policy

1. **Requirements Change**: Advances `requirements_revision`, invalidating downstream architectures, pipelines, evaluations, artifact bundles, cost estimates, comparison snapshots (`stale=True`), and engineering decisions (`status="STALE"`). Stale exports and handoffs return HTTP `409`.
2. **Preference Change**: Calls `recompare_with_preferences` -> `rerank_evaluation` and persists updated evaluation & comparison without regenerating architectures or pipelines.
3. **Usage Scenario Change**: Calls `recompare_with_scenario` -> `estimate_candidate_cost` + `apply_financial_evidence_to_evaluation`, updating financial compatibility and comparison without regenerating architectures or pipelines.
4. **Hard Budget Violation**: `invalidate_engineering_decision(..., hard_budget_violated=True)` transitions the decision to `status="BLOCKED"`.
5. **Deterministic Ordering**: `ComparisonSnapshotRecord` uses microsecond `created_at`, and `EngineeringDecisionRecordDB` orders by `(revision.desc(), created_at.desc())` with explicit `previous_decision_id` linking.
