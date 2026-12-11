# Working Memory Contract (v3.1)

`AgentWorkingMemory` (`foundation/agent_runtime/adaptive_harness.py`) & `WorkingMemoryRecord` (`foundation/store.py`):
- **Category 1 (Agent-Managed Scratchpad):** Stores bounded `objective`, `finding`, `hypothesis`, `next_action`, and `evidence_ref` entries (`MAX_ENTRIES=32`, `MAX_BYTES=16_384`).
- **Non-Authoritative (`authoritative=False`):** Cannot modify approvals, resource grants, policies, or verified receipts.
- **Credential & Tenant Isolation:** Rejects credential patterns via `github.safe_text` and scopes entries by `workspace_id`, `project_id`, and `thread_id`.
