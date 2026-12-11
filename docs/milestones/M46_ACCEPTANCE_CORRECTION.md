# M46 Acceptance Correction Addendum

## Confirmed Defect
In the original `tests/test_m46_artifact_compiler.py` (`test_m46_40_case_compilation_evaluation`), `ok = True` was initialized before a partial `if/elif` chain, allowing 21 of 40 named cases to pass without dedicated checks. In addition, `test_m46_compiler_extensibility` checked `reg.get("comp_caddy_ext")[0] is not None` without invoking compilation.

## Corrections Applied
1. Replaced the `ok = True` loop with an explicit 40-key `validators` dictionary (`assert set(validators.keys()) == set(case_names)`), executing real assertions for all 40 cases (`artifacts/m47/corrected_m46_evaluation.json`).
2. Fixed `foundation/v3/artifact_compiler.py` to:
   - Enforce workspace and project identity matching across all `compile_engineering_artifacts` inputs.
   - Discover and invoke custom registered compilers (`reg.list_compilers()`) and enforce `validate_safe_artifact_path` on their outputs.
   - Aggregate `validated.placeholders` into `bundle.placeholders`.
   - Gate `pytest -q` and `npm run build` detection on actual test/build script presence (`_detect_commands`).
3. Strengthened `test_m46_compiler_extensibility` to invoke `comp_caddy_ext`, verify SHA-256 independently, and reject prohibited tech and unsafe paths.
4. Added `test_m46_workspace_binding_and_source_authorization`, restart persistence + ZIP byte hash checks, and full 4-tool scripted Deep Agents execution (`7 passed in 10.54s`).
5. Audited M42–M45 evaluation tests (`artifacts/m47/historical_evaluation_audit.json`).
6. Preserved original `artifacts/m46/artifact_evaluation.json` untouched for audit traceability.
