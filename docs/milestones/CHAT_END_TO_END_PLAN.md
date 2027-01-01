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
- Each approval it gives is recorded with "(auto-approve)". The server marks its own; the browser can mark a click too, so this labels honest use and is not a control.
- Since 2027-01-01 the server does the work (`foundation/routes/auto_jobs.py`, table `auto_jobs`), so the page can be closed and a restart is survived. It acts only with the sign-in of the person who turned it on, and stops when that ends, when they are no longer owner, or when the emergency stop is on.
- On this computer an answer in any chat is now finished and saved also when its page is closed. Before, it was lost.
- To read a failed check it runs the project's Python tests in a container with no network, because Open Connector cannot download GitHub job logs. That is code nobody has read yet, on this computer.

## Status page (added 2026-12-31; architecture and security review pending)

One page per project, in the sidebar and from the chat: what is running, which tools work, and what happened.

- Each tool is checked when the page opens or on "Check again", and shows the time of that check. The AI model says "Ready", because its check reads settings and does not call the model.
- "What happened" is read from the audit records (`GET .../projects/{id}/timeline`, owners only). It stores nothing.
- Records do not name their project, so they are matched by project, chat, change, plan or repository name. Go-back and Kubernetes approvals recorded before this date do not carry one, and are left out.

## Tests before the pull request (added 2026-12-31; architecture and security review pending)

- The project's own Python tests run on a prepared change before its pull request opens. The change card shows passed, failed or not run, with the reason.
- They run in a container with no network, on top of the image of the code you already merged. A change to the `Dockerfile` or to requirements is "not run", so nothing unread is ever installed.
- This runs code nobody has read yet, on this computer, without a separate click. It gets no keys.
- Tests that hang are stopped after 4 minutes, count as failed, and say where they wait. Tests that are only slow are "not run".
- The same tests also run on the code without the change, in the same image. A test that passes there too is marked as proving nothing; one that fails there too is not blamed on the change.
- While the chat still prepares the change, a quick run (30 seconds) gives the model one chance to fix a failure itself.

## Settings and keys (added 2026-12-31; architecture and security review pending)

- Values are typed on their own screen, stored encrypted in `project_settings`, and never sent back. The model and the records see names only.
- Docker takes each value from the environment of its own command, so no value is part of a command line, file, image or error.
- The app's log is cleaned of the values that container started with, also after a key was replaced.
- Terraform, Kubernetes and an online server refuse an app with keys, because they would store the values.
- "Use my saved key" gives an app the key of the owner's own model server, always together with that server's address. The page never sees the key.
- **Known limit for the review:** anyone who controls Docker on this computer can read a running app's keys. The app itself can also send them anywhere, because it has internet access.

## Chatbot from one sentence (added 2026-12-31; architecture and security review pending)

- The files are fixed (`deploy/langgraph-app`). MercurivOps fills in the name and the purpose; the model writes none of them.
- It is prepared only in a repository that has none of these files, so nothing of yours is overwritten.
- "Done" needs a real answer from the version that runs. Only that it answered is recorded, not what was said.
- Chats are saved in a Docker volume that stays after Stop. Nothing in MercurivOps deletes it yet.
- It has no sign-in, so it must not go online as it is.

## Live run of everything (2026-12-31)

All of it was done in the MercurivOps chat and pages on this computer, with the owner pressing Merge.

| Tested | What was seen |
| --- | --- |
| Chatbot from one sentence | 10 files in 40 seconds, pull request 1 with passed checks, keys typed, merged, running, a real answer from the model |
| One update by chat with Auto-approve | One sentence added, second check clean, pull request 2 in 2½ minutes, started by itself after the merge |
| What it remembers | The old chat was there after the update and after Go back. It did not repeat an order number told in the same chat; the instructions for new chatbots now allow it, not tried live yet |
| A made-up key | In the running app; not in 47 data and log files, the image, its history, the app's log and memory, or the repository. What was sent to the model was not captured |
| Alerts | The stopped app was noticed in 6 seconds; one Slack message then, one when it was closed |
| Terraform (iris-practice) | No changes, remove, create again, then "no changes" and the app answers |
| Prometheus, Grafana, MLflow | Measurements of two apps, charts, and the earlier training records |
| Kubernetes (iris-practice) | Healthy after 3 min 18 s from nothing; after a stopped cluster the same app came back, was upgraded, and Go back took 4 seconds. The cluster was then removed |

Not run: a real AWS account, a cluster of your own, and sign-in with a new account.

## Decisions and unknowns

- **Merging from chat** works through Open Connector, for the exact commit shown. The goal harness design now says so. Its architecture and security review is still pending.
- **Memory:** this computer is short of it. The app, Grafana, Prometheus and MLflow together can be slow.
- **Model:** the free model is sometimes slow or misses things. Step 5's test will show whether a better one is needed.
