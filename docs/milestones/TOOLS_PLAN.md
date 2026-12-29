# Slack alerts, Terraform and DVC: full plan

**Status on 2026-12-29:** Stages 1 to 4 are built; Stage 4 passed three runs with the agent pressing the approvals. Architecture and security review are
pending. All server tests at commit d5cb29b: 1367 passed, 102 skipped (not run), 0 failed. A real Slack stop and recovery
arrived. DVC was added after that run and has its own tests.
It replaces steps 7 and 8 of [the chat plan](CHAT_END_TO_END_PLAN.md) and adds Slack alerts.

## The goal

All three work from the MercurivOps chat, in simple English, with an approval before anything changes and a separate
check of the real result afterwards.

| You type | You get |
|---|---|
| "tell me on Slack if my app stops" | A Slack message when it fails and another when it recovers |
| "run it with Terraform" | The exact plan to approve, then the running app |
| "track my data with DVC" | A pull request, and a score linked to the exact data version |

## What exists today

Read from the code on 2026-12-29.

| Tool | Exists | Missing |
|---|---|---|
| Alerts | `routes/app_runs.py` notices a stopped or failing app and records an incident; the chat shows it | Slack: there is no code that sends to it. Alerts for slow answers or high memory |
| Terraform | `/iac/...` routes with proposal, approval and records, working only with a test harness. A working example in `deploy/terraform-iris`, run by hand | Anything that runs the real Terraform program |
| DVC | Nothing in MercurivOps. The program is installed on this computer | Everything |
| AWS | `execution/app_server.py` creates one server with CloudFormation, deploys to it and removes it. The screens exist | It has never run on a real AWS account |

## Stage 0: a safe base

1. Commit the finished progress card work.
2. Free memory, then run the full server tests. The last run stopped early, so there is no result.
3. Record the commit that passed the rehearsal as the demo version.

**Done when** the full tests have a recorded result and the demo version is known.
**Rule:** the demo uses that version. A later stage joins the demo only after it passes its own test twice.

## Stage 1: Slack alerts

**Built.** The "done when" test passed with a pretend Slack. The real Slack is connected and accepted a test message; a
real "app stopped" message has not been tried yet.

First because the detection already works, it is small, and it does not depend on the AI model.

1. A Slack card on the Connectors page. You create an "incoming webhook" in your own Slack and paste its address there
   yourself. Only `https://hooks.slack.com/services/` addresses are accepted. It is stored encrypted, and never shown
   again, logged or given to the model.
2. A "Send a test message" button. The card says Connected only after Slack accepts that message.
3. One message when an incident opens and one when it is resolved, not one every 15 seconds. The text is fixed: project,
   version, what happened, time. App logs are not sent, because they can hold private data.
4. If Slack does not answer, try again a few times and show "not sent" in MercurivOps. A lost alert is never hidden.
5. Two more rules: answers slower than a limit, and memory near the container's limit.
6. Chat: "tell me on Slack if my app stops", "stop the alerts", "what went wrong?"

No Alertmanager or Grafana alerts: MercurivOps already measures the apps, and more containers would need memory.

**Limit:** alerts are sent by MercurivOps on this computer. If the computer or MercurivOps is off, nothing is sent.

**Done when** the practice app is stopped from outside MercurivOps, one Slack message arrives, the app is started again
and one recovery message arrives.

## Stage 2: Terraform from chat

**Built.** On `iris-practice` the owner approved a plan in chat, Terraform replaced the running app, its second plan
found no changes, and Prometheus still saw the app. Real Terraform refused a used plan on a throwaway app. The plan is shown
in a card in the chat, not a popup. Removing the real app from chat has not been tried.

1. A runner for the real Terraform program: `init`, `validate`, `plan`, `apply`, `destroy`. It gets no MercurivOps
   secrets in its environment.
2. MercurivOps fills in its own fixed template. The model does not write the Terraform that is applied.
3. The plan is saved to a file. The popup shows what will be added, changed or destroyed. Approval is tied to that exact
   file, and only that file is applied.
4. Use the existing `/iac` proposal, approval and record tables. Keep the test harness for tests.
5. **One owner per app.** The normal Run button and Terraform would both control the same container. An app is run by one
   or the other, and switching asks first.
6. State is kept in the MercurivOps data folder, per project, and never committed.
7. Chat: "run it with Terraform", "show the Terraform plan", "remove it".

**Done when**, from chat, the app runs through Terraform, a second plan says "No changes", Grafana still sees the app,
and a plan changed after approval is refused.

## Stage 3: DVC

1. MercurivOps proposes, as a normal pull request: a data file tracked by DVC, `dvc.yaml` with train and test steps, and
   a metrics file.
2. The data itself is kept in a folder on drive E:, not on GitHub.
3. Training runs the project's own code, so it runs inside a limited Docker container, never directly on this computer.
4. The score is written to MLflow with the code version and the data version.
5. Chat: "track my data", "train again", "which data made this model?", "go back to the old data".

**The hard part:** GitHub's checks cannot reach a folder on this computer. So the small trained model and the metrics
file go into the pull request, and GitHub tests those. Training on GitHub would need online storage, which is not planned now.

**Done when** changing the data gives a new data version and a new score in MLflow, and going back restores the old
data and the old score exactly.

**Built.** With real DVC and Docker, new data gave a new version and score (150 rows 0.9737, then 75 rows 1.0), and going
back restored the first model exactly. From the chat, "track my data" prepared the change on the practice app; the pull
request was then opened, merged and run with Terraform, each approved by the owner. Limits: only an app whose `model.py` has `train()` with a tabular classifier; the chat must
already exist; data lives in the `mercurivops-data` folder next to MercurivOps (or `MERCURIVOPS_DATA_DIR`).

## Stage 4: one prompt for all of it

"Track my data, train, run it with Terraform, watch it and tell me on Slack if it stops." The progress card shows only the steps
that were asked for.

**Done when** it works three times in a row on `iris-practice`, with every approval pressed by a person.

**Built. Three live runs passed on 2026-12-29, with one difference from the rule above:** at the owner's request the agent
pressed the approvals in all three, so three runs with a person pressing them have not happened. Each run opened and merged a
pull request after its checks passed, applied a Terraform plan, and was then checked: the app answered, Prometheus showed
it up and the record said succeeded. No Slack alert was due, so none was sent.

| Run | Data | Accuracy | Pull request | Version running |
|---|---|---|---|---|
| 1 | 135 rows | 0.9412 | 8 | `d9a8216` |
| 2 | 120 rows | 1.0 | 9 | `a053bd8` |
| 3 | first 150 rows restored (same data version) | 0.9737, as before | 10 | `12936a4` |

Seen during the runs: opening and merging a pull request each took a minute or more; the four steps do not tick off; the
same Terraform buttons appear in three places in one chat.
After the runs, the steps were made to tick off and the run buttons to appear once; checked in the real chat with one
training that had nothing to change.

## Risks

| Risk | What we do |
|---|---|
| Memory: 0.4 GB of 7.6 GB was free while planning, and Grafana was not answering | One heavy thing at a time; close other programs before the demo |
| The free model makes mistakes | It never writes what Terraform applies, or the Slack messages; both use fixed templates |
| Two tools controlling one app | One owner per app (Stage 2) |
| Breaking the demo | The demo stays on the version from Stage 0 |

## Needed from you

A Slack workspace where you may add an app, and one channel for the alerts. Only for Stage 1.

## Set aside

| Tools | When |
|---|---|
| AWS, Azure, Google Cloud | Skipped for now. The AWS server code stays as it is, never run on a real account |
| GitLab, Azure DevOps, Jenkins | Only if you or a customer really use them |
| Kubernetes, Helm | Later, on a computer with more memory |
| PagerDuty, Evidently, KServe, SageMaker | Not needed yet |
