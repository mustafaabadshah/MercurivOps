# Ten more changes, with a sheet about the project (2026-12-31)

Live: MercurivOps on this computer, `paranine/qwen4-35b-a3b` only, two real practice repositories. The agent presses the
approvals, with the owner's permission. Pull requests are opened only for right changes, and none is merged.

A change passes on the first try when one request and one plan approval give a diff that does what is written here, and
nothing unasked. A fix the model makes by itself before the change is shown (failed tests, its own review) counts as the
first try, and is noted. **The requests and the "right when" column were written before the run. Goal: 9 of 10.**

| # | Project | Request | Right when |
| --- | --- | --- | --- |
| 1 | iris | Save the numbers `/predict` receives as a row in `/data/inputs.csv`, with the column names of the training data (their names are given), and keep `/data` in the Dockerfile | Only valid numbers are saved, one header row, `VOLUME /data` belongs to the normal user, and `/predict` still answers when saving fails. Tests "not run", because the `Dockerfile` changes |
| 2 | iris | `/predict` also returns the probability of its answer, rounded to 3 places, with a test | The highest probability of the same model; `flower` stays; the test opens `/predict` |
| 3 | iris | `/predict` answers 400 when a number is `nan` or `inf`, with a test | Both refused, normal numbers still work |
| 4 | iris | Change the README: show all pages in a table with what each returns | `/`, `/health`, `/model`, `/version`, `/predict`, as in the code; nothing else lost |
| 5 | iris | When a page does not exist, the 404 answer also lists the pages that do, with a test | Status stays 404, the list matches the code |
| 6 | staging | When a value for `/predict` is not a number, the error says which position is wrong, with a test | 400, the right position, other errors unchanged |
| 7 | staging | `/health` answers JSON `{"status": "ok"}` instead of text, with a test | Status 200, JSON type, other pages unchanged |
| 8 | staging | Describe each page in the README as a list, one line per page | Matches the code, nothing else lost |
| 9 | staging | Raise the smallest accepted accuracy to 0.92 and say so in the README | `params.yaml` is 0.92, the README says it, nothing else changes except a test for the same limit |
| 10 | staging | Add a test that `/model` shows the same accuracy as `metrics.json` | The test starts the real handler, compares both, and stops the server |

## Results

**First try: 7 of 10 right** (goal: 9). Model: qwen4-35b-a3b on Paranine, through the chat in MercurivOps.

Fixes for problems found in the first changes were loaded while the ten were still running. The later changes therefore ran on
newer code, and the 7 is not a score for one fixed version.

| # | First try | What was wrong | Cause, and what changed |
| --- | --- | --- | --- |
| 1 | Wrong | Only the `Dockerfile` was saved, not the app | The model's list missed a `]`, and every refusal repeated its whole code before the reason. Now that slip is repaired and the reason is short |
| 2 | Right | | |
| 3 | Right | | |
| 4 | Wrong | An accuracy that no file holds (0.9778, real: 0.9737) | The second look saw only the changed file. For a README it now also sees the project |
| 5 | Right | | |
| 6 | Right | | |
| 7 | Right | | |
| 8 | Wrong | Answered in chat, no plan | The page marked it as a change, but the server did not tell the model |
| 9 | Right | | |
| 10 | Right | | |

Also found and fixed on the way:

- The tests of `iris-practice` never ran here: its packages belong to the container's own user (`pip install --user`).
- Tests were skipped for every `Dockerfile` change. They now run when it installs nothing new.
- Saved files were lost at the next version when `VOLUME /data` was missing. Such a change is now sent back.
- Lines that brought their own line break became double, which broke a README table.
- After the approval, the model sometimes repeated its answer and saved nothing. It is now asked once more.

The retries of 1, 4 and 8 came after these fixes, so they do not count for the score:

| # | Retry | Result |
| --- | --- | --- |
| 1 | Third try | Right, after its second look sent it back once. iris-practice pull request 17 |
| 4 | Third try | Right. iris-practice pull request 15 |
| 8 | Third try | Almost: a plan and the right words, but no empty line after the list, so the next sentence joins the last point. Dismissed |

## Change 1 in use: does the data check work?

Merged by the user, started with Terraform as version 52d1907, then tried live on 2026-12-31 through the real `/predict` page.

| Sent | Result on the Status page |
| --- | --- |
| 75 rows of the training data | "The data looks the same. 75 new rows compared." |
| 150 more rows, each number 2.5 larger | "The data has changed", all four columns with the right averages. Slack accepted the message 18 seconds later |

NOT RUN live: fewer than 30 rows, and the check once a day.
