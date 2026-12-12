# Development backup and production recovery

services/development_backup.py uses SQLite's online backup interface from a read-only source and creates the destination exclusively. It checks integrity and foreign keys, refuses an existing target and removes its own incomplete destination on failure. It never replaces the source.

```mermaid
sequenceDiagram
 participant Operator
 participant Source
 participant Backup
 participant Restore
 Operator->>Source: Quiesce relevant writers and record revision
 Source->>Backup: Consistent backup
 Operator->>Backup: Verify integrity and ownership
 Backup->>Restore: Copy to new disposable destination
 Operator->>Restore: Verify schema, history and checkpoint associations
 Operator->>Restore: Reconcile incomplete runs and external operations
```

The unit fixture checks exact two-workspace synthetic evidence values and immutable source bytes after backup/restore. This is development SQLite copy verification. It does not qualify application graph resume, PostgreSQL backup, encrypted broker recovery or full-system disaster recovery.

For PostgreSQL continuation use an authorized private disposable server and compatible pg_dump/pg_restore. Record schema and saver revisions, create a restricted archive, restore to a new database and verify multi-user history, interrupted approval, checkpoint access, unauthorized resume denial and operation receipts. Reconcile unresolved effects. Never restore over an active deployment. Vault/KMS/object recovery and approved retention/deletion replay remain later gates.
