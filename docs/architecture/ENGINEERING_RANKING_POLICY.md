# Engineering Ranking Policy (`m45.scoring.v1`)

1. **Hard-Gate-Before-Ranking:** Candidates with any blocking hard-constraint violation or incompatible finding are placed in `REJECTED_EXCLUDED` (`score_interval=None`) and never enter `ELIGIBLE_RANKED` or `CONDITIONAL_OPPORTUNITIES`.
2. **Preference Weight Validation (`PreferenceWeightProfile`):** Rejects negative, non-finite (`NaN`/`inf`), or all-zero weights (`ValueError` / HTTP `422`).
3. **Conservative Pareto Analysis (`_compute_pareto_and_rank`):** Candidate A conservatively dominates B only when A is no worse on both `lower_bound` and `upper_bound` across comparable criteria and strictly better (`A.lower > B.upper`) on at least one criterion.
4. **Preference-Only Re-Ranking & Sensitivity (`rerank_evaluation`, `_compute_sensitivity`):** Re-scores stored criterion measurements under updated weights without regenerating M43 architectures or M44 pipelines, and evaluates robustness across `balanced`, `minimize_cost`, `security_first`, `preserve_infrastructure`, and `minimize_complexity`.
