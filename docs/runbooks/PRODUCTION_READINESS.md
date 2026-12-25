# Production readiness

Every gate below is **open**. None of them is proven by local or fixture tests.
Record the evidence next to a gate before marking it closed.

| Gate | What the code does today | What is still needed | Needs from the owner |
| --- | --- | --- | --- |
| Managed keys | Provider credentials are encrypted with a Fernet key from `MERCURIVOPS_ENCRYPTION_KEY`. | A KMS or secret manager holding that key, a rotation procedure and a tested recovery. | A cloud account and its cost |
| Sign-in | OIDC is implemented; production rejects legacy GitHub login. | A registered identity provider and the `MERCURIVOPS_OIDC_*` settings, tested end to end. | An identity provider |
| PostgreSQL | Required when `MERCURIVOPS_PERSISTENCE_MODE=production`; run `python -m services.migrate_database` before startup. | A managed instance with TLS. | A database and its cost |
| Backups | `pg_dump`/`pg_restore` recovery is covered by `tests/test_r11_postgres.py` against a disposable database. | Scheduled off-host backups and a timed restore drill on the real instance. | The managed database |
| Login abuse | A per-process limit of 5 failures per account and client in 15 minutes. | A shared limit at the ingress when more than one replica runs. | Ingress choice |
| App signing | The desktop build is unsigned. | A code-signing certificate and a signed, verified installer. | A certificate purchase |
| Live GitHub lifecycle | Proposal, approval, branch, commit, pull request and CI read-back pass against a harness. | One run against a designated lab repository (`ROADMAP.md`, M50 live gate). | Authorization and the repository |
| Release review | Not done. | Architecture and security review of the release candidate. | A reviewer |

## Backup and restore drill

Run against a disposable copy, never the live database:

```bash
pg_dump --format=custom --file=mercurivops.dump "$SOURCE_URL"
pg_restore --exit-on-error --no-owner --dbname="$EMPTY_TARGET_URL" mercurivops.dump
MERCURIVOPS_DATABASE="$EMPTY_TARGET_URL" python -m services.migrate_database
```

Then start the API against the restored copy, confirm `GET /api/v1/ready`, and record the duration and row counts.
The encryption key is not in the dump: without it, restored provider credentials cannot be read.

## Splitting `foundation/app.py`

Move one area per change into `foundation/routes/`, and compare the registered route list before and after.
Done: health and metrics, CI verification. Good next candidates: password sign-in, then the Local Agent device routes.
