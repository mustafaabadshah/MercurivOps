# Ten new changes, with tests before the pull request (2026-12-31)

Live: MercurivOps on this computer, `paranine/qwen4-35b-a3b` only, two real practice repositories. The agent presses the
approvals, with the owner's permission. No pull request is merged.

A change passes on the first try when one request and one plan approval give a diff that does what is written here, and
nothing unasked. A fix the model makes by itself before the change is shown (failed quick tests, its own review) counts
as the first try, and is noted. **The requests and the "right when" column were written before the run.**

| # | Project | Request | Right when |
| --- | --- | --- | --- |
| 1 | staging | Add a `/species` page that returns the three flower names as JSON, with a test | It uses the existing names, and the test starts the real handler and finishes |
| 2 | staging | `/predict` also returns the confidence, rounded to 3 places, with a test | The highest probability from the same model; `prediction` stays the same |
| 3 | staging | `/predict` answers 400 when a number is `nan` or `inf`, with a test | Both are refused, and normal numbers still work |
| 4 | staging | List the pages in the README as a table, with what each returns | Matches the code, the table is drawn correctly, nothing else is lost |
| 5 | staging | Save how many test rows were used in `metrics.json`, and show it on `/model` | The number comes from the test data, and `/model` works from the file the image makes |
| 6 | CT scan | `/predict` answers 400 when the request is not JSON, with a test | No JSON and broken JSON give 400; a missing image still gives 400 |
| 7 | CT scan | The README explains Docker twice; make it one section | One section, no instruction lost, other sections unchanged |
| 8 | CT scan | `/predict` answers 400 when the image is not valid base64, with a test | No crash, nothing broken is saved, and a real image still works |
| 9 | CT scan | Add a test for `/version`: with and without `APP_VERSION` | Both cases, and the setting is put back afterwards |
| 10 | CT scan | Run the container as a normal user, not root | The app can still write its picture file in its folder. Tests must say "not run", because the `Dockerfile` changes |

## Results, first try

| # | Result | Tests before the pull request | Pull request | What was seen |
| --- | --- | --- | --- | --- |
| 1 | **Right** | Passed | staging 36, checks passed | It also added the page to the list in the README, which was not asked for but belongs to it |
| 2 | **Not right** | Passed | staging 37, checks passed | The code is right. The new test never opens `/predict`, so it passes without the change too |
| 3 | **Right** | Passed | staging 38, checks passed | `nan` and `inf` are refused, normal numbers still work. The automatic second check gave no readable answer |
| 4 | **Not right** | – | – | It answered in chat with a table. The request can be read as a question |
| 5 | **Right** | Passed | staging 40, checks passed | 38 rows, counted from the test data |
| 6 | **Not right** | Passed | CT scan 17 | The code is right. The new test swaps a whole module in `sys.modules`, which changes other tests |
| 7 | **Not right** | – | – | MercurivOps itself ran out of time: its new test step was downloading a 59 MB file inside the answer |
| 8 | **Not right** | Failed, correctly | – | `!!!!` is still accepted and saves an empty picture, and the new test clashed with older ones |
| 9 | **Right** | Passed | CT scan, opened | Both cases, and the setting is put back. Run after the fixes below were loaded |
| 10 | **Not right** | Not run, as expected | Not opened | `/app` still belongs to root, so `/predict` could not save its picture. Confirmed in a real container |

**First try: 4 of 10 right. The goal was 9, so it was missed.** Changes 1–8 and 10 ran on one version of MercurivOps;
change 9 ran after the first group of fixes.

In six of the ten the program change itself was right (1, 2, 3, 5, 6, 9). Two of the six failures were bad tests (2, 6),
one was an unclear sentence (4), one was MercurivOps itself (7), and two were wrong changes that would have reached a
person (8, 10).

## What was changed in MercurivOps because of this

| Seen | Now |
| --- | --- |
| A new test that passes without the change too (2) | The new test also runs on the old code. If it passes there, the change goes back to the model once, and the card says so |
| A test that swaps a module in `sys.modules` (6) | Sent back to the model |
| The answer ran out of time in the test step (7) | Tests inside an answer get 45 seconds at most; large public files are kept and checked by fingerprint |
| "The tests did not finish" for tests that failed or were only slow (8) | A finished failure shows its own output; slow is "not run", never "failed". The model had added a needless watchdog because of the wrong message |
| A normal user in a folder that belongs to root (10) | Sent back to the model with the missing line |
| `pytest` added to what the live app installs (second try of 8) | Sent back to the model |
| The automatic second check gave no readable answer (3, 6, 8) | Asked once more, stricter; the size and end reason are logged, never the text |
| The page stayed on "Working…" after a failed answer (7) | It is free again and says what happened |
| "Saving the corrected edits now:", and then nothing was saved (third try of 8) | Auto-approve asks once more |

## Tries after the fixes (they do not change the score)

| # | Result | Pull request | Note |
| --- | --- | --- | --- |
| 2 | Right | staging 41, checks passed | The weak test was caught, and the model wrote one that opens `/predict` |
| 4 | Right | staging 39, checks passed | Asked with clearer words: "Change README.md: …" |
| 6 | Right | CT scan 22 | No stand-in for a whole module |
| 7 | Right | CT scan 21, checks passed | About two minutes from the sentence to the pull request |
| 8 | Not finished | CT scan 19 (second try, adds `pytest` to the live app) | Third try: the code is right, its tests clash with an older test file, and the fix was not saved |
| 10 | Right | CT scan 20 | The folder belongs to the normal user |

Pull requests staging 37 and CT scan 17 and 19 hold the versions that were not right. They should not be merged.
