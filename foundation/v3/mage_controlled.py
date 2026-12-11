"""Environment-gated controlled Mage provider transport for separate-process worker tests.

Production never uses this: it is selected only when MERCURIVOPS_MAGE_CONTROLLED_STATE is set,
and it models the verified Mage OSS endpoints (pipelines, schedules, trigger, runs) backed by a
shared JSON state file so an independent worker process can exercise the real governed path.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

DEFAULT_STATE = {
    "content_version": "v1",
    "config_version": "c1",
    "volatile": "t0",
    "schedule_pipeline": "p1",
    "mode": "success",
    "trigger_count": 0,
    "runs": {},
    "next_id": 1000,
}


def _read(path: Path) -> dict:
    if not path.is_file():
        return dict(DEFAULT_STATE)
    try:
        return {**DEFAULT_STATE, **json.loads(path.read_text(encoding="utf-8"))}
    except (ValueError, OSError):
        return dict(DEFAULT_STATE)


def _write(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


class ControlledMageTransport(httpx.BaseTransport):
    def __init__(self, state_path: str | Path):
        self.path = Path(state_path)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        state = _read(self.path)
        url = request.url
        path = url.path
        if "/api/pipeline_schedules/" in path and request.method == "POST":
            state["trigger_count"] = int(state.get("trigger_count", 0)) + 1
            mode = state.get("mode", "success")
            if mode == "error":
                _write(self.path, state)
                return httpx.Response(200, json={"error": {"code": 500, "message": "trigger failed"}})
            if mode == "ambiguous":
                _write(self.path, state)
                return httpx.Response(200, json={"pipeline_run": {}})
            run_id = str(state.get("next_id", 1000))
            state["next_id"] = int(run_id) + 1
            if mode == "unrelated":
                state.setdefault("runs", {})["1000"] = {"pipeline_uuid": "p1", "status": "success"}
                _write(self.path, state)
                return httpx.Response(200, json={"pipeline_run": {"id": 999}})
            state.setdefault("runs", {})[run_id] = {
                "pipeline_uuid": state.get("schedule_pipeline", "p1"),
                "status": "running" if mode == "pending" else "success",
            }
            _write(self.path, state)
            return httpx.Response(200, json={"pipeline_run": {"id": int(run_id)}})
        if path.startswith("/api/pipeline_schedules/"):
            return httpx.Response(200, json={"pipeline_schedule": {"pipeline_uuid": state.get("schedule_pipeline", "p1")}})
        if path.endswith("/api/pipeline_runs"):
            wanted = url.params.get("pipeline_uuid")
            runs = [{"id": int(rid), "status": r["status"]} for rid, r in state.get("runs", {}).items()
                    if r.get("pipeline_uuid") == wanted]
            return httpx.Response(200, json={"pipeline_runs": runs})
        if path.startswith("/api/pipelines/"):
            pipeline = {
                "uuid": path.rsplit("/", 1)[-1],
                "name": state.get("content_version", "v1"),
                "blocks": [{"type": "loader", "config": {"config_version": state.get("config_version", "c1")}}],
                "updated_at": state.get("volatile", "t0"),
            }
            if state.get("mode") == "no_blocks":
                pipeline.pop("blocks")
            return httpx.Response(200, json={"pipeline": pipeline})
        if path.endswith("/api/pipelines"):
            return httpx.Response(200, json={"pipelines": [{"uuid": state.get("schedule_pipeline", "p1"), "name": "orders", "blocks": []}]})
        return httpx.Response(200, json={})


def maybe_controlled_transport() -> ControlledMageTransport | None:
    state_path = os.getenv("MERCURIVOPS_MAGE_CONTROLLED_STATE")
    return ControlledMageTransport(state_path) if state_path else None
