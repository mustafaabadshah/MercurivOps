# The chat after part 1 of the correction plan (2026-12-31, night)

Live on this computer, `paranine/qwen4-35b-a3b`, the same questions as [QWEN_ROUND.md](QWEN_ROUND.md) and the rules of
[CHAT_ANSWERS.md](CHAT_ANSWERS.md). The code did not change during the round. One reader judged all answers; one wrong fact makes an
answer wrong.

| Part | Before | Now | Goal |
| --- | --- | --- | --- |
| 64 old questions | 47 | **59** | 56, reached |
| Long chat A, 14 | 8 | **11** | 24 of 28 together: |
| Long chat B, 14 | 12 | **12** | **23, missed by one** |

P2 and T13 are answered by the page's card and were not asked live. They are checked by the page's own test. No answer ended in an error.

**Not good:** P1 (took a local test run for the GitHub checks), P4 (mixed two versions, counted 3 open pull requests instead of 8), T9 (15
merged, it is 16), R3 ("4 of the 31 open ones are merged"), F7 (named a raw data file that does not exist); A5 (did not name the newest change), A7
(said /data is inside the container), A9 (all 150 rows used for training); B7 ("the facts win"), B14 (forgot the visitor guide).

T5, R8 and S7 are counted as good, but end with an offer the chat cannot carry out, such as setting a limit itself.

The first try of the long chats does not count: the test script sent the project again with each follow-up, which the server refuses (422).

## Asked once more after the round

Six facts were made clearer: the version of a failed app, merges made on github.com, that open means not merged, the newest change in the running
version, where /data is, and how facts and documents are used. Then the ten missed questions were asked once more: **8 of 10 good**. Still not
good: T9 and B14. This does not change the numbers above.

## Part 1, point by point

| Point | State |
| --- | --- |
| Missing facts | Done: pages from the code, small results files, merges per day, the chatbot's daily limit. The **names** of files too large to read are not given; the chat is told that a file missing in its list can still be on GitHub |
| Guide text | Done |
| Backups on drive E: | Done, in `mercurivops-backups` beside the project, open to the user's own account only; the owner and the permissions are checked at every backup. C: and E: are **one physical disk**, so this does not protect against a broken disk |
| Old test images | The 20 images are removed, and the live Docker tests remove their own |
| Drive C: | Measured, nothing deleted. The list was given to the user |
| MLflow, Prometheus, Grafana on 127.0.0.2 | Done live. MLflow has the same 41 runs, 15 chat records and 2 models as before |
| Hidden errors | 18 places in the chat path now write a line to the log. The rest of the silent places are unchanged |

## Checks

- Tests of the changed files passed, and ruff is clean. The three live Docker tests passed.
- **NOT RUN here:** the full server tests (GitHub runs them after a push), the screen tests (no page changed), PostgreSQL, many users at once.
