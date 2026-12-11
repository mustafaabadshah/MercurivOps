# M34 Baseline Audit & M33 Gap Closure Plan

**Captured:** `2026-12-05T01:09:31+05:00`

## 1. Test Count & Lint Reconciliation
- **Pytest Reconciliation (`54 -> 66 passed`, `67 collected`, `1 skipped`):**
  - M32 baseline: `55` collected (`54 passed`, `1` PostgreSQL skipped)
  - `tests/test_m33_lifecycle.py`: `+5` tests
  - `tests/test_m33_v3_foundation.py`: `+7` tests
  - Total: `67` collected (`66 passed`, `1 skipped`)
- **Full Ruff Statistics (`170` findings across `foundation tests sdk cli lab`):**
  - `131` `B008` (FastAPI `Depends(...)` in route defaults), `19` `I001`, `4` `BLE001`, `4` `RUF012`, `3` `SIM102`, `2` `UP035`, `7` minor style checks (`F,E4,E7,E9` = `0` errors).

## 2. M33 Gaps Targeted for Closure in M34
1. **Deterministic Cost Engine:** `foundation/phase5_secure_opt.py` only had post-hoc `analyze_finops`; implement `foundation/v3/cost_engine.py` with `Decimal` arithmetic, currency mismatch rejection, unknown/excluded cost tracking, and allowance/overage calculation.
2. **Persistent Project Context:** Persist `Project` and `ProjectSourceRecord` in `foundation/store.py` (`projects`, `project_sources`) and link `ChatMessage.project_id` so follow-up chat messages reuse the connected project & cached snapshot across restarts.
3. **Authoritative Backend on Port 8100:** Start `127.0.0.1:8100` via `scripts/dev.ps1` using `.venv-agent\Scripts\python.exe` and verify `/health/runtime` + `/ready`.
4. **Deep Agents v3 Integration:** Expose `assess_project_architecture`, `discover_capabilities`, and `synthesize_pipeline_options` (with cost estimates) as governed Deep Agent tools in `tool_adapter.py`.
