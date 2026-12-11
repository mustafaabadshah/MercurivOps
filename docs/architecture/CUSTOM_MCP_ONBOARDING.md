# Custom MCP Onboarding & Quarantine (v3.1)

`CustomMcpServerView` (`foundation/v3/connection_broker.py`) & `CustomMcpServerRecord` (`foundation/store.py`):
- Newly onboarded MCP servers (`POST /workspaces/{workspace_id}/connections/v31/mcp`) enter `REVIEW_REQUIRED` quarantine with `granted_tools=[]`.
- Lifecycle states: `DISCOVERED -> REVIEW_REQUIRED -> REVIEWED -> AUTHORIZED -> EXECUTABLE -> REVOKED`.
- Discovered external tool schemas remain untrusted and non-executable until reviewed and authorized; arbitrary third-party subprocesses are never auto-launched.
