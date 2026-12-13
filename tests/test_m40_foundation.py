from types import SimpleNamespace

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from foundation.agent_runtime.model_adapter import LocalEvidenceChatModel
from foundation.agent_runtime.reliability import ProviderReliabilityController
from foundation.agent_runtime.turn_budget import TurnBudget, TurnBudgetExceeded
from foundation.store import database, ensure_schema_columns
from foundation.v3.github_connector import (
    CAPABILITY_ID,
    CONNECTOR_ID,
    VERSION,
    AuthorizedSnapshot,
    built_in_connectors,
)


def test_shared_deadline_and_model_call_limit():
    clock = [0.0]
    budget = TurnBudget("groq", ProviderReliabilityController(), duration=10, model_calls=2, clock=lambda: clock[0])
    def request(label):
        return ModelRequest(model=LocalEvidenceChatModel(), messages=[HumanMessage(content=label)])
    def receive(bounded):
        assert bounded.model_settings["max_tokens"] == 4096
        return bounded.messages[-1].content
    assert budget.wrap_model_call(request("supervisor"), receive) == "supervisor"
    assert budget.wrap_model_call(request("specialist"), receive) == "specialist"
    with pytest.raises(TurnBudgetExceeded, match="model-call"):
        budget.wrap_model_call(request("supervisor"), receive)
    clock[0] = 10
    with pytest.raises(TurnBudgetExceeded, match="deadline"):
        budget.wrap_tool_call(SimpleNamespace(tool_call={"name": "read"}), lambda request: None)


def test_shared_retry_and_delegation_limits():
    budget = TurnBudget("groq", ProviderReliabilityController(), retry_seconds=3, delegations=1)
    budget.charge_retry(2)
    with pytest.raises(TurnBudgetExceeded, match="retry"):
        budget.charge_retry(2)
    delegate = SimpleNamespace(tool_call={"name": "task"})
    assert budget.wrap_tool_call(delegate, lambda request: "delegated") == "delegated"
    with pytest.raises(TurnBudgetExceeded, match="delegation"):
        budget.wrap_tool_call(delegate, lambda request: "delegated")


def test_builtin_connector_rejects_overposted_or_coerced_arguments():
    registry = built_in_connectors()
    snapshot = AuthorizedSnapshot("a" * 40, 1, False, ("app.py",))
    for inputs in ({"limit": "1"}, {"limit": 1, "endpoint": "unapproved"}):
        with pytest.raises(ValidationError):
            registry.invoke_read(CONNECTOR_ID, VERSION, CAPABILITY_ID, inputs, snapshot)


def test_sqlite_upgrade_preserves_previous_rows(tmp_path):
    engine, _ = database(f"sqlite:///{tmp_path / 'previous-schema.sqlite3'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, text VARCHAR NOT NULL)")
            conn.exec_driver_sql("INSERT INTO chat_messages VALUES (1, 'saved message')")
            conn.exec_driver_sql("CREATE TABLE audit_events (id INTEGER PRIMARY KEY, detail VARCHAR NOT NULL)")
            conn.exec_driver_sql("INSERT INTO audit_events VALUES (1, 'saved audit event')")
        ensure_schema_columns(engine)
        ensure_schema_columns(engine)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT text, project_id FROM chat_messages").one() == ("saved message", None)
            assert conn.exec_driver_sql("SELECT detail, prev_hash, event_hash FROM audit_events").one() == (
                "saved audit event", "", "",
            )
    finally:
        engine.dispose()
