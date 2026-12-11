# Knowledge Worker Setup & Operations Runbook (M39)

## 1. Local Development Profile
- **Database:** SQLite (`phase1.sqlite3` or `MERCURIVOPS_DATABASE`), initialized automatically by `create_app()` and `Base.metadata.create_all(engine)`.
- **API Triggers:**
  - `GET /api/v1/workspaces/{workspace_id}/knowledge/catalogue?q=<term>`: Inspect persisted technologies, search matches, and scheduler `queue_status`.
  - `POST /api/v1/workspaces/{workspace_id}/knowledge/refresh`: Enqueues up to 3 due sources and runs 1 bounded `KnowledgeIngestionWorker.run_once(...)` cycle (0 LLM calls).
- **Resource Limits:** Default `max_queued_jobs=50`, `max_bytes=512_000` (HTML) / `2_097_152` (JSON metadata), single-worker sequential execution suitable for `8 GB` RAM hosts.
