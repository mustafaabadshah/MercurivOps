# Ten real changes with the Paranine model (2026-12-30)

Live: MercurivOps on this computer, `paranine/qwen4-35b-a3b` only, the real practice repository
`mustafaabadshah/mercurivops-p3l-staging`. The agent pressed the approvals, with the owner's permission.
No pull request was merged and nothing was deployed.

A change passes on the first try when one request and one plan approval give a diff that is correct on review.

| # | Change | First try | After a fix | Plan | Changes | Pull request |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `/info` page with a test | **Fail**: the new test never finished on Linux | Pass | 18 s | 72 s, fix 33 s | 26 |
| 2 | Test for the `/predict` error answers | Pass | | 22 s | 36 s | 27 |
| 3 | "Run with Docker" in the README | Pass | | 10 s | 40 s | 28 |
| 4 | Port from `PORT` | Pass | | 10 s | 21 s | 29 |
| 5 | `/health` test | Pass, with a weakness (below) | | 29 s | 54 s | 30 |
| 6 | `requirements-dev.txt` | Pass | | 7 s | 20 s | 31 |
| 7 | "Endpoints" in the README | **Fail**: the next sentence became a table row | Pass | 8 s | 48 s, fix 20 s | 32 |
| 8 | `/ready` page with a test | Pass | | 12 s | 35 s | 33 |
| 9 | `/version` from `APP_VERSION` | Pass | | 11 s | 22 s | 34 |
| 10 | `.dockerignore` | Pass | | 11 s | 22 s | 35 |

**8 of 10 passed on the first try. 10 of 10 after one correction each.** The target was 9 of 10, so it is not met.
The checks on GitHub passed for all ten pull requests.

- Change 5 does what was asked, but also replaces the model with a stand-in that nobody asked for, and later tests in
  the same run would get that stand-in. A stricter review would fail it, giving 7 of 10.
- Both failures were found by reading the diff. MercurivOps's second automatic check reported no problems for both.
- The GitHub checks would not have caught change 7. Change 1 was not opened before the fix, so its checks never ran
  on the first version. It was reproduced in a Linux container.
- No change was written to GitHub without approval, and no chat claimed to be done when it was not.

The times are the model runs recorded by MercurivOps. They do not include waiting for approval or opening the pull
request (about a minute or two). The whole set took about 28 minutes, two chats at a time.

Compared with the [free model on the CT scan project](CT_SCAN_TEN_CHANGES.md) (7 of 10, about 4 minutes for a plan
and 4 for the changes), this is much faster. The two are not a fair test of quality against each other: the practice
repository is far smaller.

## Found during the run

- MercurivOps does not run tests before it proposes a change, so a test that hangs reaches the approval screen.
- No token counts are recorded for this model server, so MercurivOps cannot say what the run cost.
- While it works, the screen says "A free model can take a minute or more", also for Paranine.
- The old "your app stopped" notice takes over the next step in chats about something else.
- The "other chats also changed this file" warning lists up to 16 older changes.
- In changes 5 and 7 the first attempt to save the files failed, and the model retried by itself.
- Changes 1, 4, 8 and 9 all edit `app.py`, and 1, 3 and 7 edit the README. Merging one can make another clash.

## Fixed after the run

The results above are from before these fixes and are not rescored.

- A plain line straight under a Markdown table, and a clean-up order that leaves a test waiting forever, are now sent
  back to the model before the changes reach the approval screen.
- Token counts are now recorded for your own model server.
- The working notice no longer says "A free model".
- In a chat about something else, the "your app stopped" notice stays but is no longer the next step.
- Recovering a finished run that has no chat reply no longer fails.

Checked: 72 related server tests and all 94 screen tests passed (fixtures, not live). The two new checks raise
nothing on the README and test files of pull requests 26, 27, 28 and 32.

Live, after the fixes: change 7 was asked again and stopped at the review screen, so nothing was written to GitHub.
The table was followed by an empty line, but one cell had a missing quote mark that the second check did not report.
The model wrote it correctly spaced without the new table check having to step in, so **neither new check has been
seen working live**. Token counts arrived: 57,058 in and 2,602 out for the plan and the changes together, about
Rs 1.7 at the server's listed price (Rs 24 in and Rs 120 out per million). That is an estimate from one change, not
a bill.
