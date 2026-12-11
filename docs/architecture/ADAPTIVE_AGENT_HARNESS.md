# Adaptive Agent Harness (v3.1)

`foundation/agent_runtime/adaptive_harness.py` & `foundation/agent_runtime/runtime.py`:
- **Profiles:** `ADAPTIVE` (model-driven tool selection, `enable_specialists=False`), `STRUCTURED` (conservative default for unknown/compact models), `WORKFLOW` (deterministic stages), `BASELINE_LEGACY` (v3.0 comparison baseline).
- **Authority Equivalence:** All profiles share identical deterministic `policy.evaluate`, `TurnBudget`, approval boundaries, and credential exclusions.
- **Resource Meter:** `capture_resource_meter` exposes remaining model calls, tool calls, delegations, turn seconds, working memory entries, and observed vs unknown token/cost classification.
