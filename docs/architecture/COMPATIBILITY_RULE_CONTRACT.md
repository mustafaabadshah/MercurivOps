# Compatibility Rule Contract (`m45.rules.v1`)

Defined in `CompatibilityRuleRegistry` and `build_default_compatibility_rule_registry()` in [compatibility_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/compatibility_engine.py). New reviewed rules register via `CompatibilityRuleRegistry.register(rule, evaluator)` without modifying the core engine.

| Rule ID | Dimension | Behavior |
| :--- | :--- | :--- |
| `rule_arch_pipe_pairing` | `structural_feasibility` | Verifies pipeline `architecture_candidate_id` and `architecture_fingerprint` match. |
| `rule_dag_governance` | `security_governance` | Runs `validate_pipeline_dag` (acyclic execution graph, valid artifacts, mandatory approval gates). |
| `rule_runtime_os` | `operating_system` | Flags OS/runner mismatches (e.g. Windows-only dependency on non-Windows runners). |
