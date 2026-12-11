# M33 v3.0 Architecture Reconciliation & Foundation Report

## 1. Zero-to-Latest Structural Audit
- **Preserved Authoritative Core (`foundation/`):** `app.py`, `store.py`, `models.py`, `policy.py`, `tools.py`, `plans.py`, `github.py`, `intelligence.py`, `security_scan.py`, `phase3_ops.py`, `phase4_operate.py`, `phase5_secure_opt.py`.
- **Cognitive Runtime (`foundation/agent_runtime/`):** `runtime.py` (`create_deep_agent` + `LangGraph`), `specialists.py` (5 scoped `SubAgent`s), `tool_adapter.py`, `model_adapter.py`, `checkpointer.py` (`SqliteCheckpointSaver` + `plan_consumptions`), `reliability.py` (`ProviderReliabilityController` + `select_model_for_task`).
- **v3.0 Universal Engineering Foundation (`foundation/v3/`):**
  - `project_context.py`: Canonical multi-source `ProjectContext` + backward-compatible `project_context_from_repository`.
  - `url_onboarding.py`: Conversational GitHub URL extraction, SSRF guard, and bounded public GitHub repo onboarding (`POST /workspaces/{id}/projects/onboard-url` + `/chat` URL detection).
  - `local_agent.py`: `LocalDirectorySandbox` with `DeviceIdentity`, `DirectoryGrant`, `os.path.realpath` containment, traversal/symlink/junction/sensitive-file blocks, and `emergency_halt` enforcement.
  - `repo_inventory.py`: Preserve-first artifact classification (`PRESENT_VALID`..`NOT_APPLICABLE`).
  - `capability_registry.py`: `UniversalCapabilityRegistry` with `T0–T6` operation maturity across `native_api`, `mcp`, `cli`, `ssh`, `browser`, and `agent_sdk`.
  - `tech_knowledge.py`: `TechnologyKnowledgeStore` with source URLs, hashes, freshness TTLs, and conflict detection.
  - `pipeline_synthesis.py`: Deterministic constraint-aware pipeline graph enumerator (`81` raw combinations -> filtered, deduplicated, ranked candidates).
- **Frontend (`apps/web/`):** Next.js 16 + TypeScript (`npm run check` & `npm run build` PASS).
- **Legacy Prototype (`server.py` + `web/app.js`):** Preserved for `AGENTS.md` compatibility (`py_compile` & `node --check` PASS).
