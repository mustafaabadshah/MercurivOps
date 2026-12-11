# Evaluation Uncertainty & Financial Preservation (M45)

- **Interval Scoring:** Each criterion outputs `[lower_bound, upper_bound]` (`0.0–1.0`) and `evidence_status` (`VERIFIED`, `PARTIAL`, `UNKNOWN`, `NOT_APPLICABLE`). Weighted scores are reported as `[lower_score, upper_score]` (`0–100`) rather than fabricated single-point certainty.
- **Unknown Costs Never Treated as Zero:** Unverified hosting/CI costs remain `PARTIAL` or `UNKNOWN` (`[0.0, 0.6]` or `[0.4, 0.95]` on existing VPS) until M47 pricing intelligence.
- **Conservative Dominance:** Overlapping score intervals are flagged as `NON_DOMINATED` with overlap disclosure rather than falsely claiming certain Pareto dominance.
