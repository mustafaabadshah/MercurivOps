# Repository Intelligence Contract (M34)

- **Normalized Assessment (`foundation/v3/repo_inventory.py`):** `build_engineering_assessment(docs, project_id=..., revision=...)` inspects languages (`Python`, `JavaScript/TypeScript`, `Go`, `Rust`, `Java`), service roles (`FastAPI`, `Next.js`), evidenced test commands (`pytest -q`, `npm test`), env var names (never values), and artifact classifications (`PRESENT_VALID`..`NOT_APPLICABLE`).
- **Preserve-First Policy:** Existing valid Dockerfiles and CI workflows are classified `PRESENT_VALID` and preserved; missing Kubernetes manifests are classified `NOT_APPLICABLE` / `MISSING_OPTIONAL` rather than mandatory blockers.
- **Agent Tooling (`foundation/agent_runtime/tool_adapter.py`):** Exposed to Deep Agents via `assess_project_architecture`, `discover_capabilities`, and `synthesize_pipeline_options`.
