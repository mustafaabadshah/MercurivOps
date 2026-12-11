# Comparison Evidence Policy

1. Every `ComparisonAlternative` attaches `ComparisonEvidence` entries with explicit provenance (`LIVE`, `FIXTURE`, `USER_CONFIRMED`, `COMPUTED`, `UNKNOWN`).
2. Fixture-derived pricing observations (`FIXTURE`) and unverified free allowances (`UNKNOWN`) are never presented as live market quotes or `$0` complete totals.
3. Unknown costs prevent misleading cheaper-alternative claims; `cost_summary.unknowns_count` is preserved alongside known subtotals.
4. Cross-workspace and cross-project comparison/bundle/estimate mixing is rejected at both the engine (`ValueError`) and FastAPI (`403`/`404`) boundaries.
