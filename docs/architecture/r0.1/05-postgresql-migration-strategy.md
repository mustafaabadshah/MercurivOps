# PostgreSQL migration prerequisites

R0-DB-002. Runtime database defaults to SQLite; ensure_schema_columns applies historical compatible additions. Account auth has explicit revision 20261212_account_authorization_v1. No repository-wide versioned migration graph was established. Some ownership constraints use composite ForeignKeyConstraint while project/operation relationships also use application checks. The R0 source ledger identifies these separately. PostgreSQL environment variables were absent at qualification. Installed Postgres saver extension is absent. These are external qualification blockers.

1. Freeze a reviewed schema baseline and inventory all deployed revisions without changing customer data. Export row counts, tenant ownership invariants and invalid references using a dedicated maintenance role.
2. Add versioned migration tooling after dependency approval. Fresh DB and populated old schema must reach the same constraints/indexes. Fail preflight on ambiguous tenant links. Preserve original evidence.
3. Create PostgreSQL staging database, backup/restore capability and restricted runtime roles. Run existing PostgreSQL tests with an explicit disposable URL. Verify transaction isolation, connection pool bounds and simultaneous operation claims.
4. Add durable run/thread/attempt/budget and canonical grants/operations alongside provider tables. Record source-table IDs on compatibility adapters. Backfill deterministically, validate counts/hashes/tenant ownership, and make repeated batches idempotent.
5. Introduce the maintained checkpoint saver behind scoped run ownership. Migrate only compatible state with recorded serializer versions. Quarantine incompatible state and require a fresh user-confirmed run. Preserve read-only historical evidence.
6. Shadow reads and compare decisions. Cut over one provider/operation family, observe reconciliation and rollback. Avoid concurrent writers to old and new authorities.
7. Rehearse crash mid-migration, rollback application code against additive schema and restore backup into an isolated environment. Validate retained grants, encrypted handles, history and independent receipts before release.
8. Remove compatibility state only under a later approved retention change.

Downgrade of stateful new records can lose semantics. Prefer additive schema and roll-forward recovery, with application rollback compatibility verified explicitly. Do not execute destructive downgrade on customer state. Database and checkpoint restore must use a consistent recovery point or reconcile every unfinished run/operation. Run tenant deletion and secret rotation replay after restore.
