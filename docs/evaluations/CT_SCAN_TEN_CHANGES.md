# Ten real changes on the CT scan project (2026-12-29)

Live: MercurivOps on this computer, the free model (omniroute), the real repository
`mustafaabadshah/Chest-CT-Scan-Classification-MLOps`. The agent pressed the approvals, with the owner's permission.
No pull request was merged.

| # | Change | First try | After a fix |
| --- | --- | --- | --- |
| 1 | `/predict` answers 400 without an image, with a test | Pass, pull request 7 | |
| 2 | `/info` page with a test | **Fail**: the model timed out | Not retried |
| 3 | "Run with Docker" in the README | **Fail**: only scraps of the long README reached the model | Pass, pull request 8 |
| 4 | Port from `PORT` | Pass, pull request 9 | |
| 5 | `/health` test | Pass, pull request 10 | |
| 6 | `requirements-dev.txt` | **Fail**: "do not write to GitHub" made the model refuse to save | Pass, pull request 12 |
| 7 | "Endpoints" in the README | Pass, pull request 11 | |
| 8 | `/ready` page with a test | Pass, pull request 14 | |
| 9 | `/version` from `APP_VERSION` | Pass, pull request 13 | |
| 10 | `.dockerignore` | Pass, pull request 15 | |

**7 of 10 passed on the first try. 9 of 10 after fixes.** The target was 9 of 10 without repeating, so it is not met.
The fixes have one passing retry each, which does not show they always work.

## Fixed during the run

- Long files now give the model their exact start and end.
- The approval message no longer tells the model not to write to GitHub when it only saves the changes.
- One request can show only one plan.
- "Another chat changed this file" is one warning instead of one per chat.

## Still open

- GitHub checks were added afterwards (pull request 16, merged). With `main` added, the checks of pull requests
  7 to 15 passed on 2026-12-30. Then 7 to 15 were merged one at a time, each tested with the
  ones before it, and `main` passed. Pull requests 9 and 14 clashed in `app.py` and were fixed by hand with git,
  outside MercurivOps.
- **MercurivOps cannot yet fix a clash or update a pull request.** It only warned that one was possible.
- The model is slow: about 4 minutes for a plan and 4 for the changes. Two chats at once worked.
- The overlap warning still counts pull requests that were merged outside that chat (seen with pull request 4).
- An old "your app broke" hint outranks "read the plan".
- A README change showed unrelated price and `/predict` warnings.
- The app itself was not run: this computer lacks the memory, and an earlier run was killed (exit 137).
