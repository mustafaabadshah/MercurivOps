# M50 Residual Acceptance Review

## Closed M50 Residuals
1. **Real GitHub Production Adapter (`LiveGitHubClient`)**: Implemented in `foundation/v3/github_engineering.py` using `foundation.github` + `httpx`, tested against `httpx.MockTransport` in `tests/test_m51_jenkins_engineering.py`. `_github_engine_for` in `foundation/app.py` fails closed (`409`) when unconfigured and uses `LiveGitHubClient` when a `Repository` grant exists (never silently falling back to `StatefulGitHubHarness`).
2. **Durable Concurrency**: `execute_github_proposal_endpoint` now performs atomic SQLite `UPDATE ... WHERE status = 'APPROVED'` claims and replays persisted `GitHubOperationRecord` receipts.
3. **MCP Outer-Deadline & Halt Propagation**: `ConnectorGateway.read` propagates `expires` and `kill_switch_state` into `ProjectReadContext`, `foundation/v3/mcp_manifest_connector.py` enforces them in `_call_exchange`, and `foundation/app.py` passes `outer_deadline` and `kill_switch_state` to `mutate_exchange`.
4. **16-Operation GitHub Evidence Matrix**: Recorded in `artifacts/m51/github_operation_evidence_matrix.json`.

## Remaining M50 Live Gates (`NOT RUN`)
Live GitHub App reads, branch/commit/PR mutations, and Actions runs remain `NOT RUN` pending explicit live repository authorization.
