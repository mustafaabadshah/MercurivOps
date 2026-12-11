# Checkpoint & Execution State Contract (M32)

## 1. Persistence Architecture (`foundation/agent_runtime/checkpointer.py`)

`SqliteCheckpointSaver` extends LangGraph's `InMemorySaver` with SQLite WAL-mode persistence (`agent_checkpoints` table) and thread-level tenant isolation:

- **Schema**: `agent_checkpoints(thread_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, payload_json TEXT NOT NULL)`
- **Durability**: `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=5000`, and `BEGIN IMMEDIATE` atomic upserts.
- **Preserved State**: Checkpoints (`storage`), pending writes (`writes`), binary/typed blobs (`blobs`), parent checkpoint links, and `workspace_id` ownership.
- **Process-Restart Recovery**: Tested across separate OS subprocesses (`subprocess.run`) loading the same SQLite database file rather than only object re-instantiation.
- **Production PostgreSQL Mapping**: When `MERCURIVOPS_DATABASE_URL` points to PostgreSQL, `foundation/store.py` handles workspace/plan/audit/agent-run persistence, and `langgraph-checkpoint-postgres` (`PostgresSaver`) is the target production checkpointer once PostgreSQL CI is enabled.

## 2. Authorization & Approval Binding

LangGraph `interrupt_on={"execute_governed_plan_step": True}` is a **workflow pause mechanism**, not a security boundary. Execution only proceeds when **all** of the following hold:

1. `SqliteCheckpointSaver.assert_thread_owner(thread_id, workspace_id)` confirms the thread belongs to the authenticated workspace.
2. `POST /workspaces/{workspace_id}/agent/resume` verifies `membership(db, session, workspace_id, owner=True)` and `enforce_control(db, workspace_id, mutating=True)`.
3. `Plan` record exists in `workspace_id`, `status == "approved"`, and `expires_at > now()`.
4. `ToolRuntimeContext.allow_mutation` is `True` (prohibited in `ask` and `plan` modes) and `plan_digest` is not in `consumed_plan_digests` (replay prevention).
5. `tools.invoke_tool("mercurivops.github.branch_pr", ...)` passes `policy.evaluate` with `kill_switch_state == "normal"`.
