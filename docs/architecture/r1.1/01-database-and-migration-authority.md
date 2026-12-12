# Migration authority

services/migrate_database.py is the prepared maintenance entry point. It passes a connection to Alembic, takes a PostgreSQL advisory transaction lock or SQLite BEGIN IMMEDIATE and upgrades head. It prints no connection URL and sanitizes CLI failures. Its engine uses existing SQLAlchemy configuration.

migrations/versions/r11_001_baseline.py freezes the current 81 tables, column types, nullability, primary keys, foreign keys, unique constraints and indexes. It avoids importing mutable application metadata in the revision. An empty database creates this snapshot. A pre-existing database must validate against it before adoption. Unknown tables or columns, incompatible types, keys and constraints fail validation.

Recognized auxiliary tables are the previous account migration ledger and development graph checkpoint/consumption tables. Missing historical columns are currently rejected. A separately reviewed additive historical upgrade is required, with populated fixtures and rollback evidence, before those old schemas can be accepted.

Alembic execution has not been verified because its package is absent. Existing API bootstrap has not been switched to the prepared authority. Production startup/schema readiness integration remains open. No actual database was stamped.
