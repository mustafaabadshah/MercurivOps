# Next stages: make the chat journey clear and dependable

Written 2026-12-26. Scope: the existing governed journey only (ask, plan, approve, exact changes, approve, pull request, checks). No new connectors, no new write types. It does not change the M42 gates recorded in [CURRENT.md](../CURRENT.md).

| Stage | What the user gets | Done when |
|---|---|---|
| 1. No frozen chat | Any reply text can be displayed | Browser test with deep headings and `#` lines passes |
| 2. Plain plans and replies | Plan IDs, digests and risk codes are out of sight, available under "Details" | Browser test shows the plan without codes |
| 3. Failed checks explained | The card says which check failed and whether the base branch already failed it | API test for failing before and passing before |
| 4. Faster repository list | The list appears sooner on return visits | Browser test: the list shows at once on a return visit while it is read again (the first read is no faster) |
| 5. Full journey tried | Ask to pull request in the running app | Recorded as live or not run |

Rules for every stage: approvals that write to GitHub stay with the workspace owner; local commits only; nothing is pushed or deployed.

Not in scope here and still open: production gates, M42-C/D, the earlier full-suite failures recorded in CURRENT.md.

## Result (2026-12-26)

Stages 1-4 done with local fixture tests. Stage 5 run live on the Chest CT scan repository with the configured model: plan, plan approval and saved file changes succeeded after two fixes; opening the pull request was **NOT RUN** (the owner decides it).

Fixed: the model sometimes drafted a second plan after approval. While an approved plan's changes are unsaved, drafting is now withheld and refused unless the user asks for a new plan. Local fixture tests only.

Fixed: a restart during "Approve & open pull request" left the card on "Opening" forever. The card now asks the server to read GitHub, and marks the pull request opened only if its files match the approved ones byte for byte. Nothing is written to GitHub.
