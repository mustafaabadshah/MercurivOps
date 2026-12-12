# Database and migration authority

Run python -m services.migrate_database under an authorized maintenance identity. services/migrate_database.py serializes application migrations using a PostgreSQL transaction advisory lock or SQLite BEGIN IMMEDIATE, applies Alembic revisions and validates the result. PostgreSQL checkpoint setup is a distinct maintained migration sequence protected by its own session lock. A failure there leaves application schema migrated while readiness still fails.

| Revision | Change |
|---|---|
| r11_001 | Frozen 81-table baseline; validates current or recognized pre-account historical schema before adoption |
| r11_002 | Nullable ownership/result fields on AgentRun, graph_threads and graph_plan_consumptions |
| r11_003 | Unique optional ChatMessage.run_id for exactly one recovered assistant reply per run |
| r11_004 | Composite membership constraint on graph thread workspace/user |
| r11_005 | Immutable project/repository binding; backfill only from the existing conversation |

Historical run ownership remains NULL. No user is inferred for an old run. New bindings are server-validated. The exact current-schema adoption path validates columns, type affinity, nullability, primary/foreign keys, uniqueness and the recognized table set before stamping. Unknown or incompatible schemas fail. Partial older schemas outside the recognized baseline require explicit repair review.

SQLite batch migration rebuilds tables inside the writer transaction. FK enforcement is disabled only on the maintenance connection outside that transaction, a foreign_key_check must pass before commit, and enforcement is restored in finally. Production uses PostgreSQL transactional DDL. Destructive downgrade is disabled in favor of restoration to a new destination.

Production API startup performs no create_all or compatibility ALTERs. Legacy account migration and ensure_schema_columns reject production use. Existing development bootstrap remains compatible with historical fixture schemas. UTC values use epoch seconds, consistent with existing API contracts.
