"""Controlled qualification of R0.1 boundaries, with explicit defect oracles."""
import json
import subprocess
import sys

import pytest

from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver, TenantCheckpointError
from foundation.agent_runtime.model_adapter import LocalEvidenceChatModel, build_chat_model
from foundation.agent_runtime.turn_budget import TurnBudget
from foundation.store import MageOperationRecord
from foundation.v3.mage_worker import pending_mage_operation_ids
from tests.test_m61_1_mage_worker import _propose_approve_enqueue, _setup_app


@pytest.mark.parametrize("access", ["bind", "resume"])
def test_stale_process_rejects_foreign_checkpoint(tmp_path, access):
    path = tmp_path / "checkpoint.sqlite3"
    stale = SqliteCheckpointSaver(path)
    code = (
        "from foundation.agent_runtime.checkpointer import SqliteCheckpointSaver;"
        "import sys;"
        "SqliteCheckpointSaver(sys.argv[1]).bind_thread_owner('thread', 'foreign')"
    )
    subprocess.run([sys.executable, "-B", "-c", code, str(path)], check=True, timeout=45)
    with pytest.raises(TenantCheckpointError):
        if access == "bind":
            stale.bind_thread_owner("thread", "caller")
        else:
            stale.assert_thread_owner("thread", "caller")


def test_restart_preserves_plan_consumption(tmp_path):
    path = tmp_path / "checkpoint.sqlite3"
    first = SqliteCheckpointSaver(path)
    first.bind_thread_owner("thread", "workspace")
    assert first.try_consume_plan_digest("workspace", "digest", "thread")
    second = SqliteCheckpointSaver(path)
    second.assert_thread_owner("thread", "workspace")
    assert not second.try_consume_plan_digest("workspace", "digest", "other")


def test_missing_key_does_not_substitute_local_evidence(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="authorized workspace API key"):
        build_chat_model(provider="openai", model="fixture-openai-model", api_key="")


def test_unknown_provider_does_not_substitute_local_evidence():
    with pytest.raises(ValueError, match="unsupported"):
        build_chat_model(provider="unsupported-r0-fixture")


def test_explicit_local_evidence():
    assert isinstance(build_chat_model(provider="local"), LocalEvidenceChatModel)


def test_new_invocation_currently_resets_budget():
    first = TurnBudget("local", None, model_calls=1)
    first.model_calls = 0
    resumed = TurnBudget("local", None, model_calls=1)
    assert first.model_calls == 0 and resumed.model_calls == 1


def test_claimed_mage_operation_has_no_recovery_scan(tmp_path, monkeypatch):
    app, client, ws, conn, state = _setup_app(tmp_path, monkeypatch, "r0claim")
    try:
        _propose_approve_enqueue(client, ws, conn, "r0-op")
        with app.state.database.begin() as db:
            row = db.get(MageOperationRecord, "r0-op")
            row.state = "DISPATCHING"
        with app.state.database() as db:
            assert "r0-op" not in pending_mage_operation_ids(db)
            assert "r0-op" not in pending_mage_operation_ids(db, reconcile=True)
        assert json.loads(state.read_text())["trigger_count"] == 0
    finally:
        client.__exit__(None, None, None)
