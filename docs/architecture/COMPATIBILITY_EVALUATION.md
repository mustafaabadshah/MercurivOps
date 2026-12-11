# Compatibility Evaluation (M45)

- Primary implementation: [compatibility_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/compatibility_engine.py)
- Persistence model: `CompatibilityEvaluationRecord` (`compatibility_evaluations` table) in [store.py](file:///e:/MM%20Office/MercurivOps/foundation/store.py)
- Schema version: `m45.evaluation.v1` (`m46.handoff.v1` for M46 handoff)

## Evaluation Flow

1. **Architecture-Pipeline Pairing:** Pairs M44 pipeline DAG candidates with their exact M43 `architecture_candidate_id` and `architecture_fingerprint`.
2. **End-to-End Deferred Constraint Trace (`_build_constraint_trace`):** Traces every canonical M42 `RequirementRecord` (`strength == "HARD_CONSTRAINT"`) across M43 → M44 → M45 (`SATISFIED`, `VIOLATED`, `UNKNOWN`, `NOT_APPLICABLE`), ensuring deferred CI/CD requirements receive a recorded final decision.
3. **Version & OS Compatibility:** Uses `packaging.specifiers.SpecifierSet` for Python PEP 440, semver range checks for Node.js, and runner OS checks (`rule_runtime_os`).
4. **Technical Compatibility vs. Operational Availability:** Separates technical eligibility (`COMPATIBLE`, `CONDITIONALLY_COMPATIBLE`, `INCOMPATIBLE`, `INSUFFICIENT_EVIDENCE`, `STALE`) from connector/tool availability (`AVAILABLE_FOR_AUTHORIZED_OPERATION`, `REQUIRES_CONNECTION`, `BLOCKED_BY_POLICY`).
5. **Stale Invalidation:** `invalidate_compatibility_evaluation` marks stored evaluations `STALE` when upstream requirements, source snapshots, architectures, or pipelines change.
