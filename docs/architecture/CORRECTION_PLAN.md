# What to correct in MercurivOps (2026-12-31)

Measured on this computer: the code after `c6ae0ab` with the three chat fixes, the real database, Docker, and 90 live chat answers
([QWEN_ROUND.md](../evaluations/QWEN_ROUND.md)). **Part 1 is done, results in [PART1_ROUND.md](../evaluations/PART1_ROUND.md). In part 2, step 1 is done. Part 3 is not started.** The table shows the state before part 1.

## What works

The daily path works and is tested: question, plan, approval, pull request, merge, run, watch, go back. The model is not the main problem: when
the chat got the missing facts, 8 of 8 wrong answers became right.

## What was found

| # | Finding | Evidence |
| --- | --- | --- |
| 1 | The chat still misses facts | 17 more weak answers. About 8 come from a missing fact, the rest are slips of the model |
| 2 | Three places guess by words what a question means | The page (`app-request.ts`), the server's task type, and `repository_intent.py` (884 lines) |
| 3 | Drive C: is 98% full | 6.4 GB free. A full drive stops the database |
| 4 | The backups are on the same drive as the database | `~/.mercurivops/backups`, 8 copies, 346 MB |
| 5 | Old test images stay in Docker | 20 images named `mercurivops-app-…` with a made-up version |
| 6 | MLflow, Prometheus and Grafana share MercurivOps' address | They are on 127.0.0.1, so the browser also sends them the sign-in cookie. The apps were moved to 127.0.0.2 |
| 7 | Errors are hidden | 269 places catch every error, 79 of them go on without a word (counted by a text search) |
| 8 | One function holds almost the whole server | `create_app` in `foundation/app.py`: 18,218 lines, about 350 of the 392 addresses |
| 9 | Much code has no use here | About 111 addresses have no caller in the page, the desktop app or the scripts (text search). 69 of 100 tables are empty |
| 10 | Composio is still inside | About 4,500 lines, although GitHub goes through Open Connector only |
| 11 | The main documents are out of date | `docs/CURRENT.md` says GitHub writes are off and there is no remote. `AGENTS.md` calls it the authority |
| 12 | Teammates cannot join | It answers only on this computer, a personal workspace refuses members, and the page has no invite button |
| 13 | Anyone who reaches the page can make an account | Fine while it is only on this computer. It must be closed before anyone else can reach it |

## The plan

**Part 1. Chat and safety on this computer (first)**

1. Give the chat the missing facts: the app's real pages, results files such as `scores.json`, merges counted by day, and the names of
   files that were too large to read. (P6, F10, F3, S3, T14)
2. Correct the guide text: which Settings page holds what, what "Documents and tests" changes, that the user sends the link, and who
   can read a stored key. (T4, S8, R11, B7, B8)
3. Backups go to drive E:, and MercurivOps removes its own old test images. What else fills C: is looked at and shown first; nothing of
   the user's is deleted without a yes.
4. MLflow, Prometheus and Grafana move to 127.0.0.2.
5. The hidden errors in the daily path are written to the log.
6. The 64 questions and the long chats once more. Goal: 56 of 64 and 24 of 28.

**Part 2. Structure (no change in what the user sees)**

1. Remove Composio. **Done on 2026-12-31**, together with the CI investigation mode (P7.3) that only worked through it.
2. **On hold (user's decision, 2026-12-31).** Addresses without a caller and the desktop app stay. In production, other user
   interfaces will use the whole system through one unified API, so an address that no page calls today may be needed then.
3. Move the chat and the GitHub code out of `create_app` into files of their own, one move per commit.
4. One place decides what a question means, with the questions file as its test.
5. `docs/CURRENT.md` becomes one page that is true.

**Part 3. Teammates (needs a decision and a security review)**

1. Close open registration. Only invited email addresses can make an account.
2. A team workspace, an invite button, and roles: who may only look, who may approve.
3. A way to reach MercurivOps from outside, like the web link of the apps. This opens the control of this computer's Docker to the
   internet, so the review comes before it.

## Not planned

- The code for Azure, Google, AWS, Jenkins, GitLab, Mage, Ansible and SSH (about 7,900 lines) has never been used live here. It stays as it is
  until the user decides, and gets no new work.
- No new features before Part 1 reaches its goal.

**Not checked:** speed with several users at once, the desktop app, PostgreSQL, and what exactly fills drive C:.
