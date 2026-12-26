# Plan to finish MercurivOps

Accepted by the owner 2026-12-26. It orders the open phases of the [master blueprint](../architecture/MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md); it does not close any gate.

## Goal

A user describes a change in chat. MercurivOps plans it, gets approval, changes the code, ships it, checks that it runs, and undoes it if it does not.

## Where each part stands

| Part of the journey | State | Evidence |
|---|---|---|
| Connect GitHub, read a repository | Works live | CT scan repository through Open Connector |
| Plan, approve, exact changes, approve, pull request | Works live, not dependable | Pull requests #1 and #3 on that repository; #3 needed repeated requests before the changes were saved |
| Read the checks of a pull request | Built, fixture tested | `foundation/routes/github_verification.py` |
| Build and run the merged version | Parts exist, not joined to the chat journey | `container_engineering.py`, `local_deployment.py`, `docker_flagship.py` |
| Deploy to a server, roll back | Not started (blueprint phase 7) | Only configuration files in `deploy/aws-free-tier` |
| Watch the running app, react to a failure | Not started (phase 10) | MercurivOps has its own `/metrics`; nothing watches a user's app |
| Production safety | Every gate open | [Production readiness](../runbooks/PRODUCTION_READINESS.md) |
| Billing and launch | Not started (phase 11) | None |

AWS, Azure, Google Cloud, Kubernetes, Helm and GitOps modules passed local tests only. None is proven live.

## Stages

| Stage | What the user gets | Done when | Needed from the owner |
|---|---|---|---|
| 1. Dependable journey | One request and two approvals reach a pull request | GitHub checks are green; 9 of 10 recorded live runs save the change without asking again | A stronger model, if the free one cannot reach 9 of 10 |
| 2. **Run what was merged** | "Run this version" in chat: build, start, health check, link, and "Go back" | A test app goes from a merged commit to a healthy container, and a broken version returns to the previous one, both live on local Docker | Approval of each run |
| 3. One real server | The same buttons, on the internet | One app deployed, checked and rolled back on one server | Cloud account, domain, spending limit |
| 4. Watch and repair | MercurivOps notices a failure and proposes a fix through stage 1 | An injected failure leads to an alert and a proposed pull request | None |
| 5. Safe for other people | Real sign-in, managed keys, managed database, tested backups, security review | Every production gate has evidence | Accounts, costs, a reviewer |
| 6. Launch | Usage limits, billing, a few invited users | Invited users finish the journey without help | Pricing and users |

## Stage 2 in detail

1. Bind a run to one exact merged commit. A new commit needs a new approval.
2. Audit the Dockerfile, then build in Docker with limits on memory, time and network. Building runs the repository's own code, so it gets no MercurivOps secrets.
3. Start it on loopback only, with resource limits, and probe its health independently of the agent.
4. Keep the previous healthy version. If the new one fails its health check, return to it and say so.
5. Show one card: building, running with a link, failed with the reason, or returned to the previous version.
6. Survive a restart at every step by reading Docker's real state, as pull requests now do with GitHub.

Start with a small test app. The CT scan app uses TensorFlow and may not fit in this computer's Docker memory (about 3.6 GB).

## Not now

New connectors, live Azure or Google Cloud, Kubernetes, the desktop app and more agents. They add breadth before one full journey works.

## Progress (2026-12-26)

**Stage 1.** Live model (`omniroute`, `auto`), simulated GitHub, one-file change: 10 of 10 runs reached the exact saved change with one request and one plan approval (`tests/live_eval_chat_journey.py`). Each turn took 5 to 120 seconds. Fixed on the way: "make a plan" was not recognised as a plan request, and the status line said no plan existed after approval. Not measured: larger changes, real repositories. GitHub `Phase 1 checks` run #8 passed on `71e562e` (2026-12-27), after fixing a real bug: a correct same-size fix could be judged still failing because Python reused old bytecode.

**Stage 2.** "Run this version" is built: `foundation/execution/local_app.py`, `foundation/routes/app_runs.py`, the card under an opened pull request. Real Docker with simulated GitHub: a good version ran, a failing one returned to the previous one, "Go back" worked. Fake Docker and browser tests cover approval and the card. NOT RUN: a real GitHub repository through Open Connector.

Limits: needs a `Dockerfile` with `EXPOSE`; at most 300 files and 20 MB; one build at a time; only on a self-run installation. Building and running execute the repository's code. It gets no MercurivOps settings, is published on loopback only and has resource limits, but it can reach the network and services on the host, and the build step has no memory limit. Old images are not removed. Stage 3 must isolate this before it runs other people's code.
