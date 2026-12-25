# R2.7 execution report: 2026-12-25

**Outcome: not qualified.** The journey now completes, but the answer is not reliable enough and no plan was stored.

## Inputs and environment

| Input | Value |
| --- | --- |
| MercurivOps revision | `3375328` on `codex/product-recovery`; the retry added the uncommitted `turn_budget.py` fix below |
| Target repository (live GitHub) | `mustafaabadshah/Chest-CT-Scan-Classification-MLOps` at `ab178f05e5bbe6586dd8742c5826d1794687d512` |
| Model (live) | `omniroute` / `auto` through a local FreeLLMAPI gateway; the underlying model was not recorded |
| GitHub connection (live) | Open Connector Cloud, connected by the owner |
| Database | Disposable SQLite. PostgreSQL recovery was **not** exercised here |
| Browser | Claude desktop built-in browser against the production Next.js build. Playwright was not used |
| Run ids | first `3dae76461256`, unfixed resume `a9a7666eb72a` |

## Gates

| Gate | Result | Observed |
| --- | --- | --- |
| 1. Connect GitHub and read a repository through the UI | **PASS with defects** | Connected and read at a resolved commit. The Projects screen offers no repository picker; the repository had to be named in chat. |
| 2. Coverage matches the claim | **FAIL** | 25 of 59 files were indexed. The stage handoff said `partial`; the final answer did not say so. |
| 3. Findings, options and costs are supported | **FAIL** | See "Answer checked against the repository". No price has a dated source. |
| 4. Persisted plan | **FAIL** | No plan was stored: `engineering_plans`, `engineering_execution_plans` and `engineering_workflows` all have 0 rows. Approval and rollback exist only as chat text. |
| 5a. Refresh and restart do no work | **PASS** | After a refresh and a backend restart the run had the same status and the same 15 events. |
| 5b. Resume advances without another exhaustion loop | **FAIL, then PASS on retry** | First resume exhausted the same stage again. After the fix the stage completed (4 of 6 model calls, 2 tool calls, 15.6 s). |
| 5c. Interrupt after one specialist finishes, then resume | **NOT RUN** | The interruption happened inside the first specialist. |
| 6. Reopen the finished plan; compare Chat and Executions | **BLOCKED** | There is no stored plan (gate 4). |

No deployment, branch, commit or pull request was made.

## Defect fixed during the run

The `repository_intelligence` stage allows 6 model calls. The model spent every call on tools, none was left to write the findings, and each resume started the same way. The last affordable call of a stage now offers no tools and asks for the findings (`foundation/agent_runtime/turn_budget.py`). `test_specialist_uses_its_last_call_to_report_instead_of_looping` failed before the change and passes after it; 20 stage-budget and isolation tests pass. PostgreSQL stage tests were not rerun after this change.

## Answer checked against the repository

Correct: Python 3.8 base image, TensorFlow 2.12.0, Flask, port 8080, `python3 app.py` entrypoint, the CPU and GPU cost totals as sums of their own rows.

Wrong or unsupported:

- **GPU price.** `g4dn.xlarge` at about USD 0.526 an hour for 730 hours is about USD 384 a month, not USD 526. The GPU total is overstated to match. The hourly rate is from general knowledge, not a fetched price page.
- **Monitoring metric.** It proposes a `flask_http_request_duration_seconds_count` query, but `requirements.txt` and `app.py` show no Prometheus exporter in the lines reviewed.
- **Status line.** It says no live repository read was recorded, although the run read the repository.

Missed, and important before any deployment:

- `app.py` runs with `debug=True` on `0.0.0.0`. The Flask debugger can allow remote code execution.
- `/train` accepts unauthenticated `GET` and `POST` and starts training.
- `.github/workflows/django.yml` runs `python manage.py test`, but the repository has no `manage.py`.
- `scripts/ec2_setup.sh` and `.jenkins/Jenkinsfile` were not examined.

## Other observations

- Connecting GitHub twice leaves two active connections, and the repository list then returns `409 MULTIPLE_CONNECTIONS`.
- The completed run is labelled `PARTIAL_COMPLETION` because it had both successful and failed or denied tool calls.
- The browser page stopped responding during the final run while the machine had under 500 MB free. The cause was not established.

## Next

1. Carry coverage limits into the final answer.
2. Store a plan from a deployment request, then rerun gates 4 and 6.
3. Require a dated source for prices, or label them unverified with the arithmetic shown.
4. Have the analysis check exposed debug mode and unauthenticated routes.

## Retries after further fixes (same day)

Run `16afa7eeab87`, same repository and commit, disposable SQLite.

| Gate | Result | Observed |
| --- | --- | --- |
| 2. Coverage matches the claim | **PASS** | The answer states partial coverage and the 25 indexed files. |
| 3. Findings and costs are supported | **FAIL** | `debug=True`, `/train` and `/predict` warnings now appear and prices are labelled as model estimates. The estimates themselves are unsupported; this answer quotes Fargate prices per vCPU-second that are not checked against any source. |
| 4. Persisted plan | **PASS with defects** | The model called `draft_governed_plan`; a 5-step R2 plan was recorded and shown with approval controls. Its steps are the assessment's section headings, not deployment actions, and it records no dependencies, acceptance criteria or sources. |
| 6. Reopen the finished plan | **NOT RUN** | Approval was not pressed and Chat was not compared with Executions. |

An earlier retry printed the plan call as a JSON block in the answer. The runtime now drafts such a block through the same governed tool; that path is covered by a unit test only, since the live retry called the tool directly. The `engineering_plans` tables named under gate 4 above are not where chat plans are recorded; chat plans are recorded as run events.

**Outcome is still not qualified:** gates 3 and 5c, and gate 6, remain open.
