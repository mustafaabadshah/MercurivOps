# Migration, backup and restore

The PostgreSQL fixture creates a unique mvo_r11_ database for each case. Historical migration fixtures retain users, organization/workspace membership, conversations, messages and original operation readback evidence. Repeated upgrades validate the current schema. Unknown schema fails transactionally. Concurrent migration processes serialize through the database.

```mermaid
sequenceDiagram
 participant Operator
 participant Source
 participant Archive
 participant Restore
 Operator->>Source: Explicit migration and revision validation
 Source->>Archive: pg_dump custom-format consistent snapshot
 Operator->>Restore: Create separate disposable database
 Archive->>Restore: pg_restore with exit-on-error
 Operator->>Restore: Check schema, tenant data and receipts
 Operator->>Restore: Deny foreign resume
 Operator->>Restore: Explicitly resume preserved approval interruption
```

The controlled PostgreSQL restore test uses the container's matching pg_dump/pg_restore 17.7. It seeds two users/workspaces, conversation history, run/checkpoint approval interruption, synthetic connection handle metadata and an independently specified fixture operation receipt. It checks restored counts/values, denial to the other tenant, checkpoint availability and authorized resume. The archive is removed after verification and only dedicated test databases are dropped.

Development SQLite copy uses a read-only source and online backup. Destination must be new. It validates integrity and FK references and removes only its own incomplete destination on failure. Source bytes and expected fixture data are checked.

This establishes database recovery for controlled fixtures. It does not qualify KMS, credential vault, object store, production RPO/RTO, deletion replay or full-system disaster recovery. Saver/application transactions can be at different logical stages within a consistent snapshot; reconcile unfinished attempts after restore. Automatic destructive retention and checkpoint conversion remain disabled.
