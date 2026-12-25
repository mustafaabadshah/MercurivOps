"""PostgreSQL execution coordination around the maintained LangGraph saver."""
import hashlib
import json
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from sqlalchemy import select, update

from foundation.agent_runtime.allowance import DurableAllowance, initialize_allowance
from foundation.agent_runtime.chat_contract import serialize_turn_result
from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.authorization import current_membership
from foundation.store import AgentRun, Conversation, GraphRunEvent, GraphThread, ModelReservation, RunAllowance


class ThreadBusy(RuntimeError):
    pass


class RecoveryRequired(RuntimeError):
    pass


def coordinated_turn(method):
    @wraps(method)
    def execute(self, **kwargs):
        if self.execution_store is None:
            return method(self, **kwargs)
        with self.execution_store.execution(
            kwargs["thread_id"], kwargs["ctx"], resume=method.__name__ == "resume_turn",
        ) as execution:
            result = method(self, **kwargs)
            execution.finish(result)
            if kwargs["ctx"].run_control:
                payload = result.interrupt_payload if isinstance(result.interrupt_payload, dict) else {}
                reason = payload.get("reason")
                kind = "run_cancelled" if result.cancelled else "run_interrupted" if result.interrupted and reason else "approval_required" if result.interrupted else "run_completed"
                event_payload = {"reason": reason} if reason else {}
                for key in ("kind", "resumable", "completed_stages", "incomplete_stages"):
                    if key in payload:
                        event_payload[key] = payload[key]
                kwargs["ctx"].run_control.emit(kind, event_payload)
            return result
    return execute


def _can_start_new_turn(thread, saver):
    """A new message may follow a cancelled run, or a pause that awaits no decision.

    Budget, deadline and provider pauses leave no ``__interrupt__`` write, so there
    is nothing to resume in the graph; the saved stage state carries the progress.
    A pending approval or an UNKNOWN outcome still has to be resolved first.
    """
    if thread.status == "CANCELLED":
        return True
    if thread.status != "INTERRUPTED":
        return False
    checkpoint = saver.get_tuple({"configurable": {"thread_id": thread.id}})
    return not (checkpoint and any(write[1] == "__interrupt__" for write in (checkpoint.pending_writes or [])))


class ScopedPostgresSaver(PostgresSaver):
    def __init__(self, connection, thread_id, workspace_id):
        super().__init__(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
        self.lock = threading.RLock()
        self.thread_id = thread_id
        self.workspace_id = workspace_id

    def bind_thread_owner(self, thread_id, workspace_id):
        if (thread_id, workspace_id) != (self.thread_id, self.workspace_id):
            raise TenantCheckpointError("Thread is outside the authorized execution.")

    assert_thread_owner = bind_thread_owner

    def _check(self, config):
        if config is None or config.get("configurable", {}).get("thread_id") != self.thread_id:
            raise TenantCheckpointError("Checkpoint is outside the authorized execution.")
        # This is the same non-reconnecting session holding the execution lock.
        # Losing it prevents every subsequent saver write.
        self.conn.execute("SELECT 1")

    def get_tuple(self, config):
        with self.lock:
            self._check(config)
            return super().get_tuple(config)

    def list(self, config, **kwargs):
        with self.lock:
            self._check(config)
            if kwargs.get("before"):
                self._check(kwargs["before"])
            yield from super().list(config, **kwargs)

    def put(self, config, checkpoint, metadata, new_versions):
        with self.lock:
            self._check(config)
            return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        with self.lock:
            self._check(config)
            return super().put_writes(config, writes, task_id, task_path)

    def get_delta_channel_history(self, *, config, channels):
        with self.lock:
            self._check(config)
            return super().get_delta_channel_history(config=config, channels=channels)

    def delete_thread(self, thread_id):
        raise TenantCheckpointError("Checkpoint deletion requires lifecycle maintenance.")

    def copy_thread(self, source_thread_id, target_thread_id):
        raise TenantCheckpointError("Checkpoint copying requires lifecycle maintenance.")

    def delete_for_runs(self, *args, **kwargs):
        raise TenantCheckpointError("Checkpoint deletion requires lifecycle maintenance.")

    def prune(self, *args, **kwargs):
        raise TenantCheckpointError("Checkpoint retention requires lifecycle maintenance.")

    def try_consume_plan_digest(self, workspace_id, plan_digest, thread_id):
        self.bind_thread_owner(thread_id, workspace_id)
        if not plan_digest:
            return False
        with self.lock:
            return self.conn.execute(
                "INSERT INTO graph_plan_consumptions(workspace_id,plan_digest,thread_id) "
                "VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (workspace_id, plan_digest, thread_id),
            ).rowcount == 1

    def _assert_stage_thread_owner(self, thread_id, workspace_id):
        self.bind_thread_owner(thread_id, workspace_id)
        row = self.conn.execute(
            "SELECT workspace_id FROM graph_threads WHERE id=%s FOR SHARE",
            (thread_id,),
        ).fetchone()
        owner = row["workspace_id"] if isinstance(row, dict) else row[0] if row else None
        if not owner:
            raise TenantCheckpointError("Thread has no established workspace owner.")
        if owner != workspace_id:
            raise TenantCheckpointError("Thread belongs to another workspace.")

    def save_stage_state(self, thread_id, workspace_id, payload):
        """Atomically persist tenant-owned stage/evidence state for restart recovery."""
        self.bind_thread_owner(thread_id, workspace_id)
        serialized = json.dumps(payload, default=str)
        with self.lock:
            with self.conn.transaction():
                self._assert_stage_thread_owner(thread_id, workspace_id)
                changed = self.conn.execute(
                    "INSERT INTO agent_stage_state(thread_id,workspace_id,payload_json) "
                    "VALUES (%s,%s,%s) "
                    "ON CONFLICT (thread_id) DO UPDATE SET "
                    "workspace_id=EXCLUDED.workspace_id, payload_json=EXCLUDED.payload_json "
                    "WHERE agent_stage_state.workspace_id=EXCLUDED.workspace_id",
                    (thread_id, workspace_id, serialized),
                ).rowcount
                if changed != 1:
                    raise TenantCheckpointError("Stage state is owned by another workspace.")

    def load_stage_state(self, thread_id, workspace_id):
        """Load tenant-owned stage/evidence state; empty or absent state returns None."""
        self.bind_thread_owner(thread_id, workspace_id)
        with self.lock:
            with self.conn.transaction():
                self._assert_stage_thread_owner(thread_id, workspace_id)
                row = self.conn.execute(
                    "SELECT workspace_id, payload_json FROM agent_stage_state WHERE thread_id=%s",
                    (thread_id,),
                ).fetchone()
                if row is None:
                    return None
                row_workspace = row["workspace_id"] if isinstance(row, dict) else row[0]
                payload_json = row["payload_json"] if isinstance(row, dict) else row[1]
                if row_workspace != workspace_id:
                    raise TenantCheckpointError("Stage state belongs to another workspace.")
                try:
                    data = json.loads(payload_json or "{}")
                except (TypeError, ValueError):
                    data = {}
                if isinstance(data, dict) and data:
                    return dict(data)
                return None


class PostgresExecutionStore:
    def __init__(self, engine, factory):
        self.factory = factory
        self.dsn = engine.url.render_as_string(hide_password=False).replace(
            "postgresql+psycopg://", "postgresql://", 1,
        )
        self._current = ContextVar("authorized_checkpoint", default=None)

    @property
    def checkpointer(self):
        current = self._current.get()
        if current is None:
            raise TenantCheckpointError("An authorized execution is required.")
        return current

    def reconcile(self, thread_id, workspace_id, user_id, conversation_id):
        key = int.from_bytes(hashlib.sha256(thread_id.encode()).digest()[:8], "big", signed=True)
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row, connect_timeout=5) as connection:
            claimed = connection.execute("SELECT pg_try_advisory_lock(%s) AS claimed", (key,)).fetchone()["claimed"]
            with self.factory.begin() as db:
                row = db.get(GraphThread, thread_id)
                if row is None or (row.workspace_id, row.user_id, row.conversation_id) != (
                    workspace_id, user_id, conversation_id,
                ):
                    raise TenantCheckpointError("Thread not found.")
                if claimed and row.status == "ACTIVE":
                    row.status = "UNKNOWN"
                    run = db.get(AgentRun, row.active_run_id)
                    run.status, run.summary = "UNKNOWN", "deepagents unknown"
                    db.execute(update(ModelReservation).where(ModelReservation.attempt_id == run.id,
                        ModelReservation.state == "RESERVED").values(state="UNCERTAIN"))

    def reconcile_direct(self, run_id, workspace_id, user_id, conversation_id):
        key = int.from_bytes(hashlib.sha256(("direct:" + run_id).encode()).digest()[:8], "big", signed=True)
        with psycopg.connect(self.dsn, autocommit=True, connect_timeout=5) as connection:
            claimed = connection.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]
            with self.factory.begin() as db:
                row = db.get(AgentRun, run_id)
                if row is None or row.thread_id or (row.workspace_id, row.user_id, row.conversation_id) != (workspace_id, user_id, conversation_id):
                    raise TenantCheckpointError("Run not found.")
                if claimed and row.status == "ACTIVE":
                    row.status, row.summary = "UNKNOWN", "direct model unknown"
                    db.execute(update(ModelReservation).where(ModelReservation.attempt_id == row.id,
                        ModelReservation.state == "RESERVED").values(state="UNCERTAIN"))

    @contextmanager
    def execution(self, thread_id, ctx, *, resume=False):
        principal = ctx.actor_id
        if not principal:
            raise TenantCheckpointError("An authenticated principal is required.")
        with self.factory() as db:
            existing = db.get(GraphThread, thread_id)
            if existing is not None and (
                existing.workspace_id, existing.user_id, existing.conversation_id,
                existing.project_id, existing.repository_id,
            ) != (ctx.workspace_id, principal, ctx.conversation_id, ctx.project_id, ctx.repository_id):
                raise TenantCheckpointError("Thread not found.")
        key = int.from_bytes(hashlib.sha256(thread_id.encode()).digest()[:8], "big", signed=True)
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row, connect_timeout=5) as connection:
            if not connection.execute("SELECT pg_try_advisory_lock(%s) AS claimed", (key,)).fetchone()["claimed"]:
                raise ThreadBusy("This conversation is already running.")
            saver = ScopedPostgresSaver(connection, thread_id, ctx.workspace_id)
            with self.factory.begin() as db:
                member = current_membership(db, principal, ctx.workspace_id)
                if (not member or member.role != ctx.actor_role
                        or (ctx.authority_fn is not None and not ctx.authority_fn())):
                    raise TenantCheckpointError("Thread not found.")
                if ctx.conversation_id:
                    conversation = db.get(Conversation, ctx.conversation_id)
                    if conversation is None or (conversation.workspace_id, conversation.user_id) != (ctx.workspace_id, principal):
                        raise TenantCheckpointError("Conversation not found.")
                    if (conversation.project_id, conversation.repository_id) != (ctx.project_id, ctx.repository_id):
                        raise TenantCheckpointError("Conversation context is immutable.")
                thread = db.get(GraphThread, thread_id)
                if thread is not None and (
                    thread.workspace_id, thread.user_id, thread.conversation_id, thread.project_id, thread.repository_id,
                ) != (ctx.workspace_id, principal, ctx.conversation_id, ctx.project_id, ctx.repository_id):
                    raise TenantCheckpointError("Thread not found.")
                if thread is None:
                    if resume:
                        raise TenantCheckpointError("Thread not found.")
                    if connection.execute(
                        "SELECT 1 FROM checkpoints WHERE thread_id=%s LIMIT 1", (thread_id,),
                    ).fetchone():
                        raise RecoveryRequired("Existing checkpoints need verified ownership before recovery.")
                    thread = GraphThread(
                        id=thread_id, workspace_id=ctx.workspace_id, user_id=principal,
                        conversation_id=ctx.conversation_id, generation=0, status="CREATED",
                        project_id=ctx.project_id, repository_id=ctx.repository_id,
                    )
                    db.add(thread)
                elif resume:
                    if not thread.allowance_run_id:
                        raise RecoveryRequired("This historical run predates durable allowances; review is required before further model work.")
                    allowance = db.get(RunAllowance, thread.allowance_run_id)
                    if allowance is None or allowance.state != "ACTIVE" or allowance.deadline_at <= int(time.time()):
                        raise RecoveryRequired("The whole-run allowance needs review before resuming.")
                    checkpoint = saver.get_tuple({"configurable": {"thread_id": thread_id}})
                    if thread.status not in {"ACTIVE", "UNKNOWN", "INTERRUPTED"}:
                        raise RecoveryRequired("The run is not available for resume.")
                    if not checkpoint or not any(
                        value[1] == "__interrupt__" for value in (checkpoint.pending_writes or [])
                    ):
                        raise RecoveryRequired("Recovery needs review before another attempt.")
                    db.execute(update(ModelReservation).where(ModelReservation.root_run_id == thread.allowance_run_id,
                        ModelReservation.state == "RESERVED").values(state="UNCERTAIN"))
                elif thread.status not in {"CREATED", "COMPLETED"} and not _can_start_new_turn(thread, saver):
                    raise RecoveryRequired("Resume or review the unfinished run first.")
                run_id = ctx.run_control.run_id if ctx.run_control else secrets.token_hex(16)
                generation = thread.generation + 1
                if thread.active_run_id and thread.status == "ACTIVE":
                    db.get(AgentRun, thread.active_run_id).status = "UNKNOWN"
                db.add(AgentRun(
                    id=run_id, workspace_id=ctx.workspace_id, user_id=principal,
                    conversation_id=ctx.conversation_id, thread_id=thread_id,
                    use_case_id="DX-01", agent_role="supervisor", autonomy_level=ctx.max_autonomy,
                    status="ACTIVE", summary="deepagents active", created_at=int(time.time()),
                    allowance_root_id=thread.allowance_run_id if resume else run_id,
                ))
                db.flush()
                if not resume:
                    thread.allowance_run_id = run_id
                    initialize_allowance(db, run_id)
                root_id = thread.allowance_run_id
                thread.active_run_id = run_id
                thread.generation = generation
                thread.status = "ACTIVE"
            token = self._current.set(saver)
            execution = Execution(self.factory, thread_id, run_id, generation)
            ctx.allowance = DurableAllowance(self.factory, root_id, run_id, thread_id=thread_id,
                                             generation=generation, expected_role=ctx.actor_role)
            if ctx.run_control:
                ctx.run_control.persist = execution.append_event
                ctx.run_control.cancel_check = execution.cancellation_requested
            try:
                yield execution
            except BaseException:
                execution.mark_unknown()
                raise
            finally:
                self._current.reset(token)


class Execution:
    def __init__(self, factory, thread_id, run_id, generation):
        self.factory, self.thread_id, self.run_id, self.generation = factory, thread_id, run_id, generation

    def finish(self, result):
        state = "CANCELLED" if result.cancelled else "INTERRUPTED" if result.interrupted else "COMPLETED"
        result.run_id = self.run_id
        payload = serialize_turn_result(result, extra={
            "run_id": self.run_id,
            "interrupted": result.interrupted,
            "thread_id": result.thread_id,
            "runtime_engine": result.runtime_engine,
        })
        self._settle(state, json.dumps(payload))

    def cancellation_requested(self):
        with self.factory() as db:
            thread = db.get(GraphThread, self.thread_id)
            row = db.get(AgentRun, self.run_id)
            if not row or not thread or (thread.active_run_id, thread.generation) != (self.run_id, self.generation):
                return True
            return row.cancel_requested

    def append_event(self, event):
        with self.factory.begin() as db:
            thread = db.scalar(select(GraphThread).where(GraphThread.id == self.thread_id).with_for_update())
            if not thread or (thread.active_run_id, thread.generation) != (self.run_id, self.generation):
                raise RecoveryRequired("The event's execution generation is no longer current.")
            db.add(GraphRunEvent(run_id=self.run_id, sequence=event["sequence"], kind=event["type"],
                                 timestamp_ms=event["timestamp_ms"], payload_json=json.dumps(event["payload"])))

    def mark_unknown(self):
        self._settle("UNKNOWN", None)

    def _settle(self, state, result):
        with self.factory.begin() as db:
            changed = db.execute(update(GraphThread).where(
                GraphThread.id == self.thread_id, GraphThread.active_run_id == self.run_id,
                GraphThread.generation == self.generation, GraphThread.status == "ACTIVE",
            ).values(status=state))
            if not changed.rowcount:
                raise RecoveryRequired("The execution attempt is no longer current.")
            row = db.get(AgentRun, self.run_id)
            row.status, row.result_json = state, result
            row.summary = "deepagents " + state.lower()
