# Phase 2 · First CI review slice

The first Phase 2 slice adds a local, read-only CI review. Open an indexed GitHub repository, then draft a plan in **CI review plans**. You can copy the latest chat request into the objective. The fixed plan inventories scoped workflow paths and records CI coverage findings from the current index.

| Capability | Behavior |
| --- | --- |
| Plan identity | Immutable first revision, canonical SHA-256 digest, workspace, repository, commit and index epoch |
| Approval | Workspace owner approval with current repository authorization, exact digest, and 15-minute expiry |
| Execution | Run one step at a time. Each request rechecks access, approval, policy and expected step position. The review depends on the inventory result |
| Resume | A database transaction advances the cursor and stores evidence together. Reloading the workspace restores saved plans and results |
| Stale inputs | A push, index refresh, or revoked repository grant prevents an older approval from advancing |

Use a configured GitHub App and staging repository to try the browser flow. Create a draft, confirm the two steps, approve the plan, run inventory, reload the page, and run the final review. Refreshing the index should invalidate any unfinished plan for the old index epoch.

The draft is a deterministic template. This implements the first planning and approval contract for M07 and M08. M06 Deep Agents orchestration, hosted Temporal scheduling, OPA integration, high-risk step approvals, sandboxing, and GitHub write operations remain future work. The review result identifies indexed evidence and coverage limits. It does not establish that a workflow runs successfully.
