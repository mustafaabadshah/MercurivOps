# M33 v3.0 Reconciliation Baseline Audit

**Captured:** `2026-12-05T01:00:20+05:00`

## 1. Preserved Prior M00–M33 Baseline
All prior M00–M33 reports and artifacts (`M30`–`M33`, `artifacts/m31`–`artifacts/m33`) are preserved untouched.
- **Git:** `master`, `git diff --check` exit `0`, no remote configured.
- **Host RAM:** `8,008,680 KB` total (`~7.64 GB`), `669,188 KB` free (`~0.64 GB`).
- **Python Environment:** `.venv-agent` (`Python 3.12.3`), `pip check` clean.
- **Existing Verified Capabilities:** FastAPI + SQLAlchemy (`foundation/app.py`, `store.py`), Deep Agents + LangGraph (`foundation/agent_runtime/`), GitHub App (`foundation/github.py`), deterministic policy/tools/plans (`policy.py`, `tools.py`, `plans.py`), Next.js `apps/web`, and `59` passing backend tests (`1` PostgreSQL test skipped).

## 2. Architecture v3.0 Gaps Identified
1. **Project Context & URL Onboarding:** Existing `Repository` model is GitHub-only; no canonical multi-source `ProjectContext` or conversational URL onboarding in `/chat`.
2. **Local Directory Access:** No `DeviceIdentity` / `DirectoryGrant` / canonical path + symlink/junction containment contract.
3. **Configuration Classification:** Existing `detect_stack` / `scan_documents` lack `PRESENT_VALID`..`NOT_APPLICABLE` artifact classification and preserve-first status.
4. **Universal Capability & Technology Knowledge:** `TOOL_REGISTRY` lacks `T0`–`T6` operation maturity levels and source-backed freshness records.
5. **Pipeline Synthesis:** Existing `plans.py` uses fixed templates (`CI_GENERATE_STEPS`) rather than constraint-aware candidate graph enumeration.
