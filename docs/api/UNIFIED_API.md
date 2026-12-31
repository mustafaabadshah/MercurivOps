# One API for other UIs

Another app can use MercurivOps with a key. The addresses below and the shape of their answers stay as they are:
[open_api.json](open_api.json) shows every one of them, and a test fails when an answer changes without that file.
Every other address of MercurivOps is made for its own page, refuses keys, and can change at any time.

## Make a key

**Settings → Keys for other apps → Make a key.** Only the owner of the workspace can. The key is shown once and ends after at most 90 days.

| Right | The other app can |
| --- | --- |
| `projects` | See the projects, what runs, the version, the databases, the last backup and the changes |
| `chat` | Ask questions about a project, and go on with the chats it started itself. Answers can quote the project's code. It reads the whole chat, also what the owner writes in it |
| `change` | Ask for a change. The plan waits in MercurivOps until the owner approves it there. The page shows the name of the key above it |

**A key can never** approve, merge, run, stop, restore or delete anything, read a saved key, or make another key.
It stops after 200 questions in 24 hours, when it is removed, and at MercurivOps' emergency stop.

## Rules for the other app

- Keep the key on the app's own **server**. A key inside a web page can be read by every visitor.
- Everyone who uses the other app acts with the rights of its key. Signing people in is the other app's job.
- Send the key with every call: `Authorization: Bearer <key>`.
- MercurivOps answers only on the computer it runs on (`http://127.0.0.1:8100`). Opening it to a network first needs HTTPS, closed
  registration and the security review.

## Addresses

All start with `/api/v1/open`. Texts are at most 3000 characters.

| Call | Right | Answer |
| --- | --- | --- |
| `GET /projects` | `projects` | `[{id, name}]` |
| `GET /projects/{project}` | `projects` | `{id, name, link, app: {state, problem, address, version}, beside: [{name, running}], last_backup}` |
| `GET /projects/{project}/changes` | `projects` | `[{title, state, pull_request, link}]`, newest first, at most 50 |
| `POST /projects/{project}/changes` `{text}` | `change` | `{chat_id, answer, link, waiting}` |
| `POST /projects/{project}/chats` `{text}` | `chat` | `{chat_id, answer, link}` |
| `POST /chats/{chat}` `{text}` | `chat` | `{chat_id, answer, link}` |
| `GET /chats/{chat}` | `chat` | `{id, project_id, title, link, messages: [{role, text}]}`, the last 24 |

- `app.state`: `running`, `starting`, `stopped`, `problem` (then `problem` says what is wrong), or `unknown` when Docker does not answer.
- A change's `state`: `waiting` (for the owner), `opening`, `open` (its pull request is on GitHub), `merged`, `closed`.
- `waiting` is `true` when a plan now waits behind `link`. When it is `false`, the answer asks something back: send the wish again with more detail.
- `last_backup` is in seconds since 1970, or `null`.
- **An answer comes when it is complete:** a question takes up to a minute or two, a change several minutes. Set the timeout of the call to 10 minutes.

An error is `{"detail": "..."}`:

| Code | Meaning |
| --- | --- |
| 401 | No key, or it was removed or has ended |
| 403 | The key does not have this right |
| 404 | No such project or chat for this key |
| 409 | MercurivOps cannot answer now, for example because no AI model is set up. `detail` says why |
| 422 | The text is empty, too long, or looks like it holds a password |
| 423 | The emergency stop is on |
| 429 | 200 questions in 24 hours, or 4 answers are being written already |
| 502 | The AI model failed. Try again |

## Example

```bash
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8100/api/v1/open/projects
curl -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"text": "What does this app do?"}' http://127.0.0.1:8100/api/v1/open/projects/PROJECT/chats
```

The same with the command line of this repository, which reads the key from `MERCURIVOPS_API_TOKEN`:

```bash
python -m cli.mercurivops open projects
python -m cli.mercurivops open ask PROJECT "What does this app do?"
python -m cli.mercurivops open change PROJECT "Show the version on the start page"
```

**The security review of this API is pending.** Three older addresses for the command line (`overview`, `chat`, `evaluations/run`) also accept
keys, with the rights `read`, `chat` and `evals`. They are not part of this promise.
