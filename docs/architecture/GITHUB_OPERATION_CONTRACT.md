# GitHub Operation Contract (M50)

## Deterministic Prerequisites & Sequencing
1. `prepare_github_change_proposal`: validates safe repo paths (`validate_safe_repo_path` rejects `..`, leading `/`, `.git`, `secrets`, `.env`, `.pem`, `.key`), checks `github.safe_text`, verifies commit-pinned base SHA-256 hashes, computes unified diffs, and generates canonical `proposal_digest`.
2. `github.branch.create`: requires valid approval, isolated target branch (`target_branch != base_branch`), and Emergency Halt off (`kill_switch_state == "normal"`).
3. `github.commit.create`: verifies prerequisite branch exists at expected `base_commit`; rejects stale/changed base commits without force-pushing.
4. `github.pull.create`: verifies prerequisite branch contains an approved commit ahead of `base_commit`; prevents duplicate open PRs for the same head/base pair.
5. Deep Agents runtime (`foundation/agent_runtime/tool_adapter.py`): serializes GitHub & comparison tools under `ctx.tool_lock` (`threading.RLock`) so parallel tool batches cannot violate prerequisite ordering.

## Official API Contract Reference
`GITHUB_API_CONTRACT_SOURCES` in `foundation/v3/github_connector.py` records `X-GitHub-Api-Version: 2026-03-10` and the reviewed REST endpoints in `foundation/github.py`. Live API contract retrieval is recorded as `NOT_RUN_LOCAL_ONLY`.
