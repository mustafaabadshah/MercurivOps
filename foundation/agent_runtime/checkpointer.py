import base64
import json
import sqlite3
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver


class TenantCheckpointError(PermissionError):
    """Raised when a caller attempts to access or resume a thread owned by another workspace."""


class SqliteCheckpointSaver(InMemorySaver):
    """InMemorySaver backed by WAL-mode SQLite for crash-safe restart persistence and tenant isolation."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        super().__init__()
        self.db_path = str(db_path) if db_path else None
        self._lock = threading.RLock()
        self._thread_owners: dict[str, str] = {}
        if self.db_path and self.db_path != ":memory:":
            self._init_db()
            self._load_all()

    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_checkpoints (
                    thread_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS plan_consumptions (
                    workspace_id TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    PRIMARY KEY (workspace_id, plan_digest)
                )
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_checkpoints)").fetchall()}
            if "workspace_id" not in cols:
                conn.execute("ALTER TABLE agent_checkpoints ADD COLUMN workspace_id TEXT NOT NULL DEFAULT ''")
            conn.commit()

    def bind_thread_owner(self, thread_id: str, workspace_id: str) -> None:
        with self._lock:
            existing = self._thread_owners.get(thread_id)
            if existing and existing != workspace_id:
                raise TenantCheckpointError("Thread belongs to another workspace.")
            if self.db_path and self.db_path != ":memory:":
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    persisted = conn.execute(
                        "SELECT workspace_id FROM agent_checkpoints WHERE thread_id = ?", (thread_id,),
                    ).fetchone()
                    if persisted and persisted[0] and persisted[0] != workspace_id:
                        raise TenantCheckpointError("Thread belongs to another workspace.")
                    conn.execute(
                        """
                        INSERT INTO agent_checkpoints(thread_id, workspace_id, payload_json)
                        VALUES (?, ?, '{}')
                        ON CONFLICT(thread_id) DO UPDATE SET
                            workspace_id = CASE
                                WHEN agent_checkpoints.workspace_id = '' THEN excluded.workspace_id
                                ELSE agent_checkpoints.workspace_id
                            END
                        """,
                        (thread_id, workspace_id),
                    )
                    conn.commit()
            self._thread_owners[thread_id] = workspace_id

    def assert_thread_owner(self, thread_id: str, workspace_id: str) -> None:
        with self._lock:
            owner = self._thread_owners.get(thread_id)
            if self.db_path and self.db_path != ":memory:":
                with self._connect() as conn:
                    row = conn.execute(
                        "SELECT workspace_id FROM agent_checkpoints WHERE thread_id = ?", (thread_id,),
                    ).fetchone()
                if row is None or not row[0]:
                    raise TenantCheckpointError("Thread has no established workspace owner.")
                owner = row[0]
            if owner is not None and owner != workspace_id:
                raise TenantCheckpointError("Thread belongs to another workspace.")

    def try_consume_plan_digest(self, workspace_id: str, plan_digest: str, thread_id: str) -> bool:
        """Atomically claim a plan digest once across threads and process restarts."""
        if not plan_digest:
            return False
        with self._lock:
            if not self.db_path or self.db_path == ":memory:":
                seen = getattr(self, "_mem_consumed", set())
                key = (workspace_id, plan_digest)
                if key in seen:
                    return False
                seen.add(key)
                self._mem_consumed = seen
                return True
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO plan_consumptions(workspace_id, plan_digest, thread_id)
                    VALUES (?, ?, ?)
                    """,
                    (workspace_id, plan_digest, thread_id),
                )
                conn.commit()
                return cur.rowcount == 1

    def _encode_typed(self, value: tuple[str, bytes]) -> list[str]:
        kind, raw = value
        return [kind, base64.b64encode(raw).decode("ascii")]

    def _decode_typed(self, value: list[str]) -> tuple[str, bytes]:
        return value[0], base64.b64decode(value[1].encode("ascii"))

    def _persist_thread(self, thread_id: str) -> None:
        if not self.db_path or self.db_path == ":memory:":
            return
        with self._lock:
            storage_ns = {}
            for ns, ckpts in self.storage.get(thread_id, {}).items():
                storage_ns[ns] = {
                    ckpt_id: [
                        self._encode_typed(item[0]),
                        self._encode_typed(item[1]),
                        item[2],
                    ]
                    for ckpt_id, item in ckpts.items()
                }
            writes_ns = {}
            for (w_thread, w_ns, w_ckpt), write_map in list(self.writes.items()):
                if w_thread != thread_id:
                    continue
                writes_ns[f"{w_ns}::{w_ckpt}"] = {
                    f"{task_id}::{idx}": [task_id, channel, self._encode_typed(val), path]
                    for (task_id, idx), (orig_task_id, channel, val, path) in write_map.items()
                    for task_id in [orig_task_id]
                }
            blobs_ns = {}
            for (b_thread, b_ns, channel, ver), val in list(self.blobs.items()):
                if b_thread != thread_id:
                    continue
                blobs_ns[f"{b_ns}::{channel}::{ver}"] = self._encode_typed(val)

            owner = self._thread_owners.get(thread_id, "")
            payload = json.dumps({"storage": storage_ns, "writes": writes_ns, "blobs": blobs_ns})
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO agent_checkpoints(thread_id, workspace_id, payload_json)
                    VALUES (?, ?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET
                        workspace_id = CASE
                            WHEN agent_checkpoints.workspace_id = '' THEN excluded.workspace_id
                            ELSE agent_checkpoints.workspace_id
                        END,
                        payload_json = excluded.payload_json
                    """,
                    (thread_id, owner, payload),
                )
                conn.commit()

    def _load_all(self) -> None:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT thread_id, workspace_id, payload_json FROM agent_checkpoints").fetchall()
        for thread_id, workspace_id, payload_json in rows:
            if workspace_id:
                self._thread_owners[thread_id] = workspace_id
            data = json.loads(payload_json or "{}")
            ns_map: defaultdict[str, dict[str, Any]] = defaultdict(dict)
            for ns, ckpts in data.get("storage", {}).items():
                ns_map[ns] = {
                    ckpt_id: (
                        self._decode_typed(item[0]),
                        self._decode_typed(item[1]),
                        item[2],
                    )
                    for ckpt_id, item in ckpts.items()
                }
            self.storage[thread_id] = ns_map
            for key, write_map in data.get("writes", {}).items():
                w_ns, w_ckpt = key.split("::", 1)
                restored = {}
                for w_key, item in write_map.items():
                    _, idx = w_key.split("::", 1)
                    restored[(item[0], int(idx))] = (
                        item[0],
                        item[1],
                        self._decode_typed(item[2]),
                        item[3],
                    )
                self.writes[(thread_id, w_ns, w_ckpt)] = restored
            for key, val in data.get("blobs", {}).items():
                b_ns, channel, ver = key.split("::", 2)
                self.blobs[(thread_id, b_ns, channel, ver)] = self._decode_typed(val)

    def put(self, config, checkpoint, metadata, new_versions):
        with self._lock:
            result = super().put(config, checkpoint, metadata, new_versions)
            thread_id = config.get("configurable", {}).get("thread_id")
            if thread_id:
                self._persist_thread(str(thread_id))
            return result

    def put_writes(self, config, writes, task_id, task_path=""):
        with self._lock:
            super().put_writes(config, writes, task_id, task_path=task_path)
            thread_id = config.get("configurable", {}).get("thread_id")
            if thread_id:
                self._persist_thread(str(thread_id))
