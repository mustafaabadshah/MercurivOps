# Overall plan (2026-12-28)

Owner's decisions: GitHub goes through Open Connector. AWS is skipped for now. Stay on this computer.

What comes after today's product (AI agents, going online, the harness, own language models): [later plan](LATER_PLAN.md).

## What exists

| Part | State |
|---|---|
| Chat to pull request, with plan and change approvals | Works live, small changes |
| Run a merged version, check health, go back | Works live, local Docker |
| Secret and security-hole check before running | Works live (Gitleaks, Trivy) |
| Watch the app, alert, plan a fix | Works live |
| Measurements and charts | Works live (Prometheus, Grafana) |
| Model records | Works live with a built-in example (MLflow) |
| Start, stop, backup, restore | Works live |
| AWS server | Built, simulated, skipped for now |
| GitLab, Jenkins, Terraform, Ansible, Kubernetes, Azure, Google Cloud, Mage | Local tests only |

## Next stages, without AWS

| Stage | Result | Done when | Needs from the owner |
|---|---|---|---|
| A. Real small model | A model served from Docker, recorded in MLflow, watched like any app | The model answers a request, crashes are noticed, a version can go back | Approvals in chat |
| B. Dependable changes | Larger changes work as well as small ones | 9 of 10 recorded real changes need one request and one plan approval | A stronger model if the free one cannot |
| C. Alerts outside the app | A message when the app fails | An injected failure arrives in Slack or email | A Slack or email account |
| D. CT scan model | The TensorFlow app runs or is shown not to fit | A measured result on this computer | More Docker memory may be needed |
| E. Safe for other people | Real sign-in, managed keys and database, security review | Every production gate has evidence | Accounts, cost, a reviewer |
| F. Launch | Limits, billing, invited users | Invited users finish the journey without help | Pricing and users |

A connector is added only when a stage needs it. Terraform and Kubernetes wait until there is something to deploy with them.

Stage A is done on this computer: the iris model app (pull request 13 on the test repository) was built, answered predictions, was stopped on purpose, went back a version and returned, and its name, accuracy (0.9737) and commit are recorded in MLflow. The model file stays inside the app and is not stored in MLflow.

## Test record

| Check | Result |
|---|---|
| All test files with PostgreSQL, on GitHub | Passed for runs #14 to #23 (commit `6f2c74b`). The run for `ba4694b` was still going when read |
| Browser tests with a stand-in backend | 35 passed, 38 skipped |
| Contract checks | 4 passed |
| Live on this computer, from the buttons | Security check, MLflow start, record and stop, monitoring start, crash alert, go back, run again |
| Browser tests against a real backend | Fixed in `089a65f`: the 30 journeys and the first-use, live progress, account, Mage and document review groups passed on this computer. One MCP journey failed once and passed alone. `m41` is skipped by its own setting. The two PostgreSQL browser groups were **not run** |
| All test files on GitHub | Runs #27 (`b887a35`) and #28 (`089a65f`) passed |
| Test repository's own check | Replaced through MercurivOps chat (pull request 12, merged); passes on `main` |
