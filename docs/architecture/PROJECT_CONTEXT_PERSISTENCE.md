# Project Context Persistence Contract (M34)

- **Database Entities (`foundation/store.py`):**
  - `Project` (`projects`): `id`, `workspace_id` (FK `workspaces.id`), `name`, `constraints_json`, `active_source_id`, `created_at`, `updated_at`.
  - `ProjectSourceRecord` (`project_sources`): `id`, `project_id` (FK `projects.id`), `workspace_id`, `source_type`, `label`, `provider`, `commit_sha`, `snapshot_json`, `maturity`, `stale`, `created_at`, `updated_at`.
  - `ChatMessage.project_id`: Links conversation messages to the active project; `ensure_schema_columns` safely migrates existing SQLite databases.
- **Follow-Up Reuse:** Subsequent `/chat` turns passing `project_id` load the cached `ProjectSourceRecord.snapshot_json` without re-fetching GitHub, and enforce workspace tenant isolation (`404` on cross-workspace access).
