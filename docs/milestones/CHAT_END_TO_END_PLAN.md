# One prompt to a live app: unified plan

**Status:** step 2 (merge popup) and part of step 3 (deploy from chat) are built and tried once on `iris-practice`. Step 1 is partly done. The rest is not built. Architecture and security review are pending, and the GitHub contract documents still say a person merges on GitHub.
It builds on [the goal harness design](../architecture/GOAL_HARNESS_DESIGN.md) and adds what was asked for afterwards.

## The goal

You type, in simple English:

> Get this project ready, put it online on this computer, and watch it.

MercurivOps does the rest. It asks when something is unclear, shows each step, asks you to approve, and ends with working links.

## Your clicks

| Click | Popup shows |
|---|---|
| Approve the plan | The steps, in plain words |
| Open the pull request | The exact file changes |
| **Merge** | Files, check results, target branch and commit |
| Deploy | The version, what will run, memory needed |

Then the chat shows: app link, a test query, Grafana, Prometheus and MLflow.

## Where it stands today

| You asked for | Today |
|---|---|
| Code, Dockerfile and CI from one prompt | Worked once in practice |
| Ask questions in the middle | Worked |
| Change the plan | Worked once; the plan sometimes has no approve button |
| Merge from MercurivOps | Missing |
| Deploy from a prompt | Missing: the chat only writes a long plan |
| Links in the chat | Missing: they are in the "Your app" box |
| Grafana, Prometheus, MLflow | Buttons only, not from a prompt |
| Terraform | Missing from MercurivOps |
| DVC | Missing |
| Progress card with a bar and ticks | Missing |
| Understands simple English and asks to confirm | Partly |
| "Why did CI fail?" in a project chat | Failed in a real test |

## Build order

Each step is finished only when the named test passes live in the chat.

| # | Build | Done when |
|---|---|---|
| 1 | **Fix what failed.** A plan always has its approve button. Every changed file is kept. Proposed tests are run or checked before you approve. CI logs can be read from a project chat. | The demo prompt works 5 times out of 5 on fresh projects |
| 2 | **Merge popup.** One click merges the pull request through Open Connector. | A merge happens only after your click, for the commit shown; a changed branch or failing check blocks it |
| 3 | **Deploy and watch from chat.** "Deploy this" shows the approval popup, runs the app, starts monitoring and replies with links. | The links open and a test query answers |
| 4 | **Progress card.** One card: steps, bar, what is happening now, what waits for you. It survives a restart. | After reloading the page the card is still correct |
| 5 | **Simple English.** Short answers. If the request can mean two things, it asks one question with buttons. | 20 roughly written requests: each is right or gets a question |
| 6 | **One prompt for the whole journey.** Steps 2 to 5 joined by the goal harness. | The goal sentence above ends with live links |
| 7 | **Terraform.** MercurivOps writes it from its own fixed template, shows the plan, applies after approval. | A second plan says "No changes" and Grafana still sees the app |
| 8 | **DVC and model records** for the user's own project. | The model's own score appears in MLflow |

Steps 1 to 3 give most of what a demo needs.

## Rules that stay

- MercurivOps never merges without your click. There is no auto-merge.
- It runs a merged version without a second click only while you have Auto-approve on (see below).
- A popup names the exact repository, commit and action. An old approval is not reused.
- A step counts as done only after a separate check of the real result.
- It runs on this computer only. No cloud.

## Auto-approve (added 2026-12-31; architecture and security review pending)

The owner asked for it, and chose that it stops at Merge. It is off until turned on for one chat.

- It approves plans, opens pull requests, asks for a fix after a failed check (at most 3 times), and after your merge runs the app and turns on alerts.
- It leaves workflow changes and files outside the plan to you.
- Each approval it gives is recorded with "(auto-approve)". The browser says so, so this labels honest use; it is not a control.
- It works only while the chat is open, with the signed-in person's own session.
- To read a failed check it runs the project's Python tests in a container with no network, because Open Connector cannot download GitHub job logs. That is code nobody has read yet, on this computer.

## Status page (added 2026-12-31; architecture and security review pending)

One page per project, in the sidebar and from the chat: what is running, which tools work, and what happened.

- Each tool is checked when the page opens or on "Check again", and shows the time of that check. The AI model says "Ready", because its check reads settings and does not call the model.
- "What happened" is read from the audit records (`GET .../projects/{id}/timeline`, owners only). It stores nothing.
- Records do not name their project, so they are matched by project, chat, change, plan or repository name. Go-back and Kubernetes approvals recorded before this date do not carry one, and are left out.

## Decisions and unknowns

- **Merging changes a written rule.** The current GitHub contract and the goal harness design say a person merges on GitHub. Your popup keeps a person in control, but those documents must be updated first.
- **Not checked yet:** whether Open Connector offers a merge action, and whether the GitHub App's permissions allow it.
- **Memory:** this computer is short of it. The app, Grafana, Prometheus and MLflow together can be slow.
- **Model:** the free model is sometimes slow or misses things. Step 5's test will show whether a better one is needed.
