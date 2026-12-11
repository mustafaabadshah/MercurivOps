# Cost Uncertainty & Budget Compatibility Policy

1. **No Zero-Priced Unknowns**: Unresolved quantities (e.g., `network_egress_gb_and_rate`, `existing_vps_spare_capacity`, unverified `ci_free_allowance_eligibility`) are recorded in `unknowns` and `cost_range.upper_bound_known = False`.
2. **Budget Statuses**:
   - `EXCEEDS_BUDGET`: Known incremental monthly cost exceeds confirmed numeric budget cap. Hard budget violations block compatibility (`BUDGET_EXCEEDED`, `REJECTED_EXCLUDED` in M45).
   - `CONDITIONAL`: Known incremental cost is within cap, but material blocking unknowns remain.
   - `WITHIN_BUDGET`: Known incremental cost is within cap with zero blocking unknowns.
   - `NOT_APPLICABLE`: No numeric budget cap specified.
3. **Requirement & Source Invalidation**: `invalidate_cost_estimate` marks estimates `STALE` on requirements revision or source snapshot changes; `GET /costs/{id}/handoff` returns HTTP `409` on stale estimates.
