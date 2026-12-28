# Step 3: ten real changes through MercurivOps chat

Run on 2026-12-28 against `mustafaabadshah/mercurivops-p3l-staging`, using the local free model and a real GitHub connection (live, not simulated). Goal: at least 9 of 10 changes go from one request and one plan approval to a correct pull request.

Plan and pull request approvals were pressed in MercurivOps by the assistant running this trial, after reading each set of changed lines. No pull request was merged.

## Result: 9 of 10 on the first try

| # | Request | Pull request | First try | GitHub checks when last read |
|---|---|---|---|---|
| 1 | Add `/ready` to app.py | 14 | yes | passed |
| 2 | Add `.dockerignore` | 15 | yes | passed |
| 3 | Document the endpoints in README.md | 16 | yes | passed |
| 4 | `PYTHONUNBUFFERED=1` in the Dockerfile | 17 | yes | passed |
| 5 | Add `test_app.py` | 18 | yes | passed |
| 6 | Check `/predict` in the CI workflow | 19 | yes | passed |
| 7 | `/name` in app.py and README.md | 20 | **no**: the reply hung; worked when asked again | passed |
| 8 | Clearer `/predict` error message | 21 | yes | passed |
| 9 | Add `.editorconfig` | 22 | yes | passed |
| 10 | Print model accuracy at start-up | 23 | yes | passed |

## Extra checks (run locally, outside GitHub)

- The new `test_app.py` (pull request 18) ran in a container built from the app image: 2 tests passed. GitHub's workflow does not run it.
- Nine branches merged together locally; that combined app answered `/ready`, `/predict` (good and bad input) and `/version` as expected, and the tests passed.
- Pull request 20 conflicts with the others in `app.py` and `README.md` when merged after them. Each change starts from `main`, and nothing warns about this.

## What the automatic second check showed

It reported no problems on all ten, and reading the lines found none either. So this trial does not show whether it catches real mistakes.

## Faults found

1. A reply hung while waiting for the model. **Stop** did not end it, even after reloading the page; restarting MercurivOps did.
2. The plan's step list showed `.pyc` where the request and the file say `*.pyc`.
3. The four-step progress bar disappears while the file changes are being written.
4. On change 6 the model read the repository five times before writing, which made it slow.
5. Branches from separate requests can conflict (see above).
6. The record of the work (technical log) is crowded and hard to read for an ordinary user.
