# Next stages: make the chat journey clear and dependable

Written 2026-12-26. Scope: the existing governed journey only (ask, plan, approve, exact changes, approve, pull request, checks). No new connectors, no new write types. It does not change the M42 gates recorded in [CURRENT.md](../CURRENT.md).

| Stage | What the user gets | Done when |
|---|---|---|
| 1. No frozen chat | Any reply text can be displayed | Browser test with deep headings and `#` lines passes |
| 2. Plain plans and replies | Plan IDs, digests and risk codes are out of sight, available under "Details" | Browser test shows the plan without codes |
| 3. Failed checks explained | The card says which check failed and whether the base branch already failed it | Provider test for both cases |
| 4. Faster repository list | The list appears sooner on return visits | Fewer Open Connector calls, measured in a test |
| 5. Full journey tried | Ask to pull request in the running app | Recorded as live or not run |

Rules for every stage: approvals that write to GitHub stay with the workspace owner; local commits only; nothing is pushed or deployed.

Not in scope here and still open: production gates, M42-C/D, the earlier full-suite failures recorded in CURRENT.md.
