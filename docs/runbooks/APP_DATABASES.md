# A database for an app

MercurivOps can give an app its own Postgres, its own Redis and a background worker, in Docker on this computer. It costs nothing.

## Get one

1. Ask in the project's chat, for example: "Save the chats in Postgres, keep the daily limit in Redis, and add a worker that writes a daily summary."
2. Approve the plan and the changes, and merge the pull request.
3. The Run box says "This version needs Postgres and Redis". Press **Create and run**. "Run without them" also works: the code falls back to its file.

The code reads two settings that MercurivOps makes: `DATABASE_URL` and `REDIS_URL`. The worker is the line `worker: <command>` in the file `Procfile`.
To use a database you already have, type its address as `DATABASE_URL` in **Settings and keys** before you press Run.

## What is made

| Part | Docker name | Limit | Reached by |
| --- | --- | --- | --- |
| Postgres 17.7 | `mercurivops-db-<id>` | 256 MB | this app and its worker |
| Redis 7 | `mercurivops-cache-<id>` | 96 MB (64 MB of data) | this app and its worker |
| Worker | `mercurivops-worker-<id>` | 768 MB | nobody |

- They share a Docker network without internet. No port is opened on this computer.
- The passwords are random. They are stored encrypted with the project's other settings, and are never shown, logged or sent to the AI model.
  Whoever controls Docker on this computer can read them, as with every key.
- The app's own database user is not an administrator.
- With less than 300 MB of free memory nothing is made.

## Backups

- Postgres is saved once a day while MercurivOps runs, before each new version, before each restore and before a delete. **Back up now** makes one more.
- A backup counts only after Postgres could read all of it back. The newest 7 are kept beside the project's folder, in
  `mercurivops-app-backups`, open only to your Windows account. When a daily backup fails, Slack gets one message.
- If the backup before a new version fails, the new version is not started.
- Redis keeps its data after a restart, but has no backups.
- The backups are on the same computer. They help against mistakes, not against a broken disk.

## Restore, stop, delete

- **Restore** saves today's data first and stops the app for about a minute. The backup is read into a second database, which takes the place of
  the old one only when that worked. A backup that cannot be read changes nothing.
- **Stop** also stops the database. The data stays, and the next run starts it again.
- **Delete** asks for the project's name, makes a last backup, and removes the data and both settings. The backups stay.
- When one part stops by itself, the chat and Slack say so. **Start it again** also restarts the app, because it lost its connection.

## Not yet

An app that runs with Terraform, on Kubernetes or on an online server; MySQL and MongoDB; moving old data into a new database.
**The security review of this part is pending.** One point for it: a temporary web link shares the app's network, so its container can reach the
database too, and only the password stops it.
