"""M42-B focused PostgreSQL qualification for M41 chat persistence and recovery.

All tests run against the disposable PostgreSQL database supplied through
``MERCURIVOPS_TEST_POSTGRES``. No SQLite fallback is used and no live provider
is contacted.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from foundation import app as application
from foundation.agent_runtime.chat_contract import (
    CHAT_EVENT_CONTRACT_VERSION,
    UNPERSISTED_RUNTIME_EVENTS,
)
from foundation.agent_runtime.events import RunControl
from foundation.agent_runtime.persistence import PostgresExecutionStore
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.identity import digest
from foundation.store import (
    AgentRun,
    AuditEvent,
    ChatMessage,
    Conversation,
    GraphRunEvent,
    GraphThread,
    Repository,
    RunAllowance,
    WorkingMemoryRecord,
)
from tests.m41_uch_fixture import (
    PROVIDER_ENV_KEYS,
    RAW_LOG_SECRET,
    create_project,
    deterministic_thread_id,
    get_run_events,
    login_and_workspace,
    register,
    run_chat,
    seed_local_project,
)
from tests.test_r11_postgres import context, initialize, seed
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres
REPO_ROOT = Path(__file__).resolve().parents[1]


def _configure_environment(tmp_path: Path, monkeypatch) -> None:
    for key in PROVIDER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key in (
        "MERCURIVOPS_DATABASE",
        "COMPOSIO_EXECUTION_MODE",
        "MERCURIVOPS_DESKTOP_ORIGIN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setenv("MERCURIVOPS_WEB_ORIGIN", "https://workspace.example.test")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "https://workspace.example.test")
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(application, "ORIGIN", "https://workspace.example.test")


def _create_app(engine):
    return application.create_app(engine.url.render_as_string(hide_password=False))


def _client(app):
    return TestClient(
        app,
        base_url=application.ORIGIN,
        headers={"Origin": application.ORIGIN},
        raise_server_exceptions=False,
    )


def _assert_postgres(db) -> None:
    assert db.get_bind().dialect.name == "postgresql"


def _seed_repository(app, *, repo_id: str, workspace_id: str, user_id: str, name: str, commit: str) -> None:
    with app.state.database.begin() as db:
        db.add(Repository(
            id=repo_id,
            workspace_id=workspace_id,
            connected_by=user_id,
            github_id=int(hashlib.sha256(repo_id.encode()).hexdigest()[:8], 16),
            installation_id=1,
            name=name,
            revoked=False,
            commit=commit,
            head_epoch=0,
            needs_index=False,
            partial_index=False,
        ))


def _event_pairs(db, run_id: str) -> list[tuple[int, str]]:
    rows = list(db.scalars(
        select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
    ))
    return [(row.sequence, row.kind) for row in rows]


def _assert_contiguous_events(rows: list[GraphRunEvent]) -> None:
    assert rows, "expected persisted graph run events"
    assert [row.sequence for row in rows] == list(range(1, len(rows) + 1))
    assert all(row.kind not in UNPERSISTED_RUNTIME_EVENTS for row in rows)
    for row in rows:
        payload = json.loads(row.payload_json)
        assert isinstance(payload, dict)
        assert RAW_LOG_SECRET not in row.payload_json


def _api_message(row):
    """The full record the conversation messages endpoint returns for a stored message."""
    return {"id": row.id, "message_id": row.id, "role": row.role, "content": row.text,
            "run_id": row.run_id, "project_id": row.project_id, "workflow_links": []}


def test_b3_conversation_reload_and_tenant_isolation_postgres(pg, tmp_path, monkeypatch):
    engine, factory = pg
    assert engine.dialect.name == "postgresql"
    initialize(engine)
    _configure_environment(tmp_path, monkeypatch)
    commit_a = "a" * 40
    docs = [
        {"path": "runbook.md", "blob": "blob-b3", "text": "Alpha deployment notes.\nRestart order: api, worker.\n"},
        {"path": "calculator.py", "blob": "calc-b3", "text": "def multiply(a, b):\n    return a + b\n"},
    ]

    app = _create_app(engine)
    with _client(app) as client_a:
        owner_a = register(client_a, email="m42b-b3-a@example.test", workspace_name="B3 Workspace A")
        wid_a, uid_a = owner_a["workspace_id"], owner_a["user_id"]
        pid_a = create_project(client_a, wid_a, "B3 Project")
        repo_id = "repo_b3_a"
        _seed_repository(
            app, repo_id=repo_id, workspace_id=wid_a, user_id=uid_a,
            name="sandbox/b3-repo", commit=commit_a,
        )
        source_id = seed_local_project(
            app, workspace_id=wid_a, project_id=pid_a, commit_sha=commit_a,
            snapshot_docs=docs, label="sandbox/b3-repo", source_id="src_b3_local",
        )
        assert source_id == "src_b3_local"

        first = run_chat(
            client_a, wid_a,
            {"question": "Explain runbook.md", "project_id": pid_a, "new_conversation": True, "mode": "ask"},
        )
        assert first["status_code"] == 200, first["error_text"]
        assert first["errors"] == []
        meta = first["meta"]
        conv_id = meta["conversation_id"]
        run_id = meta["run_id"]
        thread_id = meta["thread_id"]
        assert conv_id and len(conv_id) == 32
        assert meta["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
        assert meta["runtime_engine"] == "deepagents"
        assert meta["model_mode"] == "local_evidence"
        assert meta["status"] == "COMPLETED"
        assert thread_id == deterministic_thread_id(wid_a, uid_a, conv_id)
        assert "Alpha deployment notes" in first["answer"]
        provenance = meta["provenance"]
        assert provenance["project_id"] == pid_a
        assert provenance["repository_id"] is None
        assert provenance["internal_repository_id"] == repo_id
        assert provenance["repository_name"] == "sandbox/b3-repo"
        assert provenance["commit_sha"] == commit_a
        assert provenance["source"] == "project"
        assert provenance["grounded"] is True
        assert provenance["evidence_revision"]

        with factory() as db:
            _assert_postgres(db)
            conversation = db.get(Conversation, conv_id)
            assert conversation is not None
            assert (conversation.workspace_id, conversation.user_id, conversation.project_id) == (wid_a, uid_a, pid_a)
            assert conversation.repository_id is None
            messages = list(db.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
            ))
            assert [m.role for m in messages] == ["user", "assistant"]
            assert messages[0].text == "Explain runbook.md"
            assert messages[1].text == first["answer"]
            assert messages[1].run_id == run_id
            assert all(m.workspace_id == wid_a and m.user_id == uid_a and m.project_id == pid_a for m in messages)
            assert all(m.commit_sha == commit_a for m in messages)
            for message in messages:
                parsed = json.loads(message.provenance_json)
                assert parsed["commit_sha"] == commit_a
                assert parsed["evidence_revision"] == provenance["evidence_revision"]
                assert parsed["grounded"] is True
            run = db.get(AgentRun, run_id)
            assert run is not None and run.status == "COMPLETED"
            assert (run.workspace_id, run.user_id, run.conversation_id, run.thread_id) == (wid_a, uid_a, conv_id, thread_id)
            stored_result = json.loads(run.result_json)
            assert stored_result["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
            assert stored_result["answer"] == first["answer"]
            assert stored_result["provenance"]["commit_sha"] == commit_a
            thread = db.get(GraphThread, thread_id)
            assert thread is not None
            assert (thread.workspace_id, thread.user_id, thread.conversation_id, thread.project_id) == (
                wid_a, uid_a, conv_id, pid_a,
            )
            assert thread.repository_id is None
            assert (thread.active_run_id, thread.generation, thread.status) == (run_id, 1, "COMPLETED")
            rows = list(db.scalars(
                select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
            ))
            _assert_contiguous_events(rows)
            kinds = [row.kind for row in rows]
            assert kinds[0] == "run_started"
            assert kinds[-1] == "run_completed"
            assert "tool_started" in kinds and "tool_completed" in kinds

    # Reload through a fresh application instance and session.
    app_reload = _create_app(engine)
    with _client(app_reload) as reloaded:
        login_and_workspace(
            reloaded, email=owner_a["email"], password=owner_a["password"], workspace_id=wid_a,
        )
        messages_resp = reloaded.get(f"/api/v1/workspaces/{wid_a}/conversations/{conv_id}/messages")
        assert messages_resp.status_code == 200, messages_resp.text
        with factory() as db:
            stored = list(db.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
            ))
        assert [(row.role, row.text) for row in stored] == [
            ("user", "Explain runbook.md"), ("assistant", first["answer"]),
        ]
        assert messages_resp.json()["items"] == [_api_message(row) for row in stored]
        history_resp = reloaded.get(f"/api/v1/workspaces/{wid_a}/chat", params={"conversation_id": conv_id})
        assert history_resp.status_code == 200, history_resp.text
        assert history_resp.json() == [
            {"role": "user", "content": "Explain runbook.md"},
            {"role": "assistant", "content": first["answer"]},
        ]
        events_resp = get_run_events(reloaded, wid_a, conv_id, run_id, after=0)
        assert events_resp.status_code == 200, events_resp.text
        events_body = events_resp.json()
        assert events_body["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
        assert events_body["status"] == "COMPLETED"
        assert events_body["answer"] == first["answer"]
        assert events_body["response"] == first["answer"]
        assert events_body["provenance"]["commit_sha"] == commit_a
        assert events_body["provenance"]["internal_repository_id"] == repo_id
        assert events_body["thread_id"] == thread_id
        assert events_body["conversation_id"] == conv_id
        assert [e["sequence"] for e in events_body["events"]] == list(range(1, len(events_body["events"]) + 1))
        allowance_resp = reloaded.get(
            f"/api/v1/workspaces/{wid_a}/conversations/{conv_id}/runs/{run_id}/allowance"
        )
        assert allowance_resp.status_code == 200, allowance_resp.text
        assert allowance_resp.json()["state"] != "NOT_AVAILABLE"

        # Follow-up turn in the same conversation persists under the same thread.
        second = run_chat(
            reloaded, wid_a, {"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"},
        )
        assert second["status_code"] == 200, second["error_text"]
        second_run_id = second["meta"]["run_id"]
        assert second_run_id and second_run_id != run_id
        assert second["meta"]["conversation_id"] == conv_id
        assert second["meta"]["thread_id"] == thread_id
        assert "Alpha deployment notes" in second["answer"]

        with factory() as db:
            messages = list(db.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
            ))
            assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]
            assert messages[2].text == "Explain runbook.md" and messages[2].run_id is None
            assert messages[3].run_id == second_run_id and messages[3].text == second["answer"]
            assert all(m.commit_sha == commit_a for m in messages)
            assert all(json.loads(m.provenance_json)["evidence_revision"] == provenance["evidence_revision"] for m in messages)
            thread = db.get(GraphThread, thread_id)
            assert (thread.active_run_id, thread.generation, thread.status) == (second_run_id, 2, "COMPLETED")
            assert [r.sequence for r in db.scalars(
                select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
            )] == list(range(1, len(rows) + 1))
        baseline_counts = None
        with factory() as db:
            baseline_counts = {
                "messages": len(list(db.scalars(select(ChatMessage).where(ChatMessage.workspace_id == wid_a)))),
                "runs": len(list(db.scalars(select(AgentRun).where(AgentRun.workspace_id == wid_a)))),
                "conversations": len(list(db.scalars(select(Conversation).where(Conversation.workspace_id == wid_a)))),
                "events": len(list(db.scalars(select(GraphRunEvent)))),
            }

        # Same user in another workspace cannot address workspace A conversation/project.
        ws_a2 = reloaded.post("/workspaces", json={"name": "B3 Workspace A2"})
        assert ws_a2.status_code == 201, ws_a2.text
        wid_a2 = ws_a2.json()["id"]
        model_a2 = reloaded.put(f"/api/v1/workspaces/{wid_a2}/model", json={"provider": "local"})
        assert model_a2.status_code == 200, model_a2.text
        denied_other_ws = [
            reloaded.get(f"/api/v1/workspaces/{wid_a2}/conversations/{conv_id}/messages"),
            reloaded.get(f"/api/v1/workspaces/{wid_a2}/chat", params={"conversation_id": conv_id}),
            reloaded.get(f"/api/v1/workspaces/{wid_a2}/conversations/{conv_id}/runs/{run_id}/events"),
            reloaded.get(f"/api/v1/workspaces/{wid_a2}/chat", params={"project_id": pid_a}),
            reloaded.post(f"/api/v1/workspaces/{wid_a2}/chat", json={"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"}),
            reloaded.post(f"/api/v1/workspaces/{wid_a2}/chat", json={"question": "Explain runbook.md", "project_id": pid_a, "new_conversation": True, "mode": "ask"}),
        ]
        for response in denied_other_ws:
            assert response.status_code in (403, 404, 422), response.text
            assert first["answer"] not in response.text

    # Cross-tenant user B cannot read/write workspace A state or use A context in workspace B.
    app_b = _create_app(engine)
    with _client(app_b) as client_b:
        owner_b = register(client_b, email="m42b-b3-b@example.test", workspace_name="B3 Workspace B")
        wid_b = owner_b["workspace_id"]
        denied_cross_tenant = [
            client_b.get(f"/api/v1/workspaces/{wid_a}/conversations/{conv_id}/messages"),
            client_b.get(f"/api/v1/workspaces/{wid_a}/chat", params={"conversation_id": conv_id}),
            client_b.get(f"/api/v1/workspaces/{wid_a}/conversations/{conv_id}/runs/{run_id}/events"),
            client_b.get(f"/api/v1/workspaces/{wid_a}/chat", params={"project_id": pid_a}),
            client_b.post(f"/api/v1/workspaces/{wid_a}/chat", json={"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"}),
            client_b.get(f"/api/v1/workspaces/{wid_b}/conversations/{conv_id}/messages"),
            client_b.get(f"/api/v1/workspaces/{wid_b}/chat", params={"conversation_id": conv_id}),
            client_b.get(f"/api/v1/workspaces/{wid_b}/agent/runs/{run_id}/events"),
            client_b.post(f"/api/v1/workspaces/{wid_b}/chat", json={"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"}),
            client_b.post(f"/api/v1/workspaces/{wid_b}/chat", json={"question": "Explain runbook.md", "project_id": pid_a, "new_conversation": True, "mode": "ask"}),
        ]
        for response in denied_cross_tenant:
            assert response.status_code in (403, 404, 422), response.text
            assert first["answer"] not in response.text
        assert not any(
            row.workspace_id == wid_b
            for row in _db_all(factory, ChatMessage)
        )

    # Denied attempts created no duplicate messages/runs/conversations.
    with factory() as db:
        final_counts = {
            "messages": len(list(db.scalars(select(ChatMessage).where(ChatMessage.workspace_id == wid_a)))),
            "runs": len(list(db.scalars(select(AgentRun).where(AgentRun.workspace_id == wid_a)))),
            "conversations": len(list(db.scalars(select(Conversation).where(Conversation.workspace_id == wid_a)))),
            "events": len(list(db.scalars(select(GraphRunEvent)))),
        }
    assert final_counts == baseline_counts


def _db_all(factory, model):
    with factory() as db:
        return list(db.scalars(select(model)))


def test_b4_working_memory_isolation_and_durability_postgres(pg, tmp_path, monkeypatch):
    engine, factory = pg
    assert engine.dialect.name == "postgresql"
    initialize(engine)
    _configure_environment(tmp_path, monkeypatch)
    captured: list[dict] = []
    original_run_turn = MercurivOpsAgentRuntime.run_turn

    def spy_run_turn(self, **kwargs):
        captured.append({
            "question": kwargs.get("question"),
            "history": list(kwargs.get("history") or []),
            "ctx": kwargs.get("ctx"),
        })
        return original_run_turn(self, **kwargs)

    monkeypatch.setattr(MercurivOpsAgentRuntime, "run_turn", spy_run_turn)
    docs = [
        {"path": "runbook.md", "blob": "blob-b4", "text": "Alpha deployment notes.\nRestart order: api, worker.\n"},
    ]
    note = "Failure signature: assert 7 == 12 in test_multiply"
    repo_id = "repo_b4_a"

    app = _create_app(engine)
    with _client(app) as client_a:
        owner_a = register(client_a, email="m42b-b4-a@example.test", workspace_name="B4 Workspace A")
        wid_a, uid_a = owner_a["workspace_id"], owner_a["user_id"]
        pid_a = create_project(client_a, wid_a, "B4 Project A")
        pid_b = create_project(client_a, wid_a, "B4 Project B")
        _seed_repository(
            app, repo_id=repo_id, workspace_id=wid_a, user_id=uid_a,
            name="sandbox/repo-b4", commit="a" * 40,
        )
        seed_local_project(
            app, workspace_id=wid_a, project_id=pid_a, commit_sha="a" * 40,
            snapshot_docs=docs, label="sandbox/local-repo", source_id="src_b4_local",
        )
        first = run_chat(
            client_a, wid_a,
            {"question": "Explain runbook.md", "project_id": pid_a, "new_conversation": True, "mode": "ask"},
        )
        assert first["status_code"] == 200, first["error_text"]
        conv_id = first["meta"]["conversation_id"]

        added = client_a.post(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            json={
                "project_id": pid_a, "repository_id": repo_id, "conversation_id": conv_id,
                "kind": "finding", "content": note, "note_id": "note-1",
            },
        )
        assert added.status_code == 200, added.text
        added_body = added.json()
        assert added_body["authoritative"] is False
        assert added_body["scope"] == pid_a
        assert added_body["thread_id"] == conv_id
        assert any(e.get("content") == note for e in added_body["entries"])

        listed = client_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "repository_id": repo_id, "conversation_id": conv_id},
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["authoritative"] is False
        assert listed.json()["repository_id"] == repo_id
        assert any(e.get("content") == note for e in listed.json()["entries"])

        with factory() as db:
            _assert_postgres(db)
            memory_rows = list(db.scalars(select(WorkingMemoryRecord).where(
                WorkingMemoryRecord.workspace_id == wid_a,
            )))
            assert len(memory_rows) == 1
            row = memory_rows[0]
            assert (row.workspace_id, row.project_id, row.conversation_id, row.repository_id, row.thread_id) == (
                wid_a, pid_a, conv_id, repo_id, conv_id,
            )
            assert row.user_id == uid_a
            assert row.revision >= 1
            stored_memory = json.loads(row.memory_json)
            assert any(e.get("content") == note and e.get("kind") == "finding" for e in stored_memory["entries"])
            assert RAW_LOG_SECRET not in row.memory_json

        # Credential-like evidence_ref is rejected and never persisted.
        rejected = client_a.post(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            json={
                "project_id": pid_a, "conversation_id": conv_id, "kind": "evidence_ref",
                "content": "bad ref", "evidence_ref": RAW_LOG_SECRET,
            },
        )
        assert rejected.status_code == 422, rejected.text
        with factory() as db:
            assert all(RAW_LOG_SECRET not in row.memory_json for row in db.scalars(select(WorkingMemoryRecord)))

        # The PostgreSQL unique scope constraint is enforced by the real database.
        before_count = len(_db_all(factory, WorkingMemoryRecord))
        with pytest.raises(IntegrityError), factory.begin() as db:
            db.add(WorkingMemoryRecord(
                id="mem_duplicate_b4",
                workspace_id=wid_a,
                project_id=pid_a,
                conversation_id=conv_id,
                repository_id=repo_id,
                thread_id=conv_id,
                revision=1,
                memory_json="{}",
                updated_at=int(time.time()),
                user_id=uid_a,
            ))
        assert len(_db_all(factory, WorkingMemoryRecord)) == before_count

        # Conversation turn loads the durable scoped working memory from PostgreSQL.
        second = run_chat(
            client_a, wid_a, {"question": "What can you help me with?", "conversation_id": conv_id, "mode": "ask"},
        )
        assert second["status_code"] == 200, second["error_text"]
        assert captured, "expected runtime run_turn capture"
        ctx = captured[-1]["ctx"]
        assert ctx.working_memory is not None
        entries = ctx.working_memory.entries if hasattr(ctx.working_memory, "entries") else []
        assert any(getattr(e, "content", None) == note for e in entries)

        # Cross-project and cross-thread scopes do not expose the entry.
        other_project = client_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_b, "conversation_id": conv_id},
        )
        assert other_project.status_code == 200, other_project.text
        assert other_project.json()["entries"] == []
        other_thread = client_a.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "thread_id": "other-thread"},
        )
        assert other_thread.status_code == 200, other_thread.text
        assert other_thread.json()["entries"] == []

        # Same user in another workspace cannot use workspace A project/conversation scope.
        ws_a2 = client_a.post("/workspaces", json={"name": "B4 Workspace A2"})
        assert ws_a2.status_code == 201, ws_a2.text
        wid_a2 = ws_a2.json()["id"]
        assert client_a.get(
            f"/api/v1/workspaces/{wid_a2}/working-memory", params={"project_id": pid_a},
        ).status_code in (403, 404)
        assert client_a.get(
            f"/api/v1/workspaces/{wid_a2}/working-memory", params={"conversation_id": conv_id},
        ).status_code in (403, 404)
        assert client_a.post(
            f"/api/v1/workspaces/{wid_a2}/working-memory",
            json={"project_id": pid_a, "conversation_id": conv_id, "kind": "finding", "content": "cross-ws"},
        ).status_code in (403, 404)
        assert client_a.delete(
            f"/api/v1/workspaces/{wid_a2}/working-memory", params={"project_id": pid_a, "conversation_id": conv_id},
        ).status_code in (403, 404)

    # Reload: exact scoped entry is returned from PostgreSQL.
    app_reload = _create_app(engine)
    with _client(app_reload) as reloaded:
        login_and_workspace(reloaded, email=owner_a["email"], password=owner_a["password"], workspace_id=wid_a)
        after_reload = reloaded.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "repository_id": repo_id, "conversation_id": conv_id},
        )
        assert after_reload.status_code == 200, after_reload.text
        assert any(e.get("content") == note for e in after_reload.json()["entries"])
        assert after_reload.json()["repository_id"] == repo_id

        # Another tenant cannot read, write, or clear workspace A working memory.
    app_b = _create_app(engine)
    with _client(app_b) as client_b:
        owner_b = register(client_b, email="m42b-b4-b@example.test", workspace_name="B4 Workspace B")
        wid_b = owner_b["workspace_id"]
        for response in (
            client_b.get(
                f"/api/v1/workspaces/{wid_a}/working-memory",
                params={"project_id": pid_a, "conversation_id": conv_id},
            ),
            client_b.post(
                f"/api/v1/workspaces/{wid_a}/working-memory",
                json={"project_id": pid_a, "conversation_id": conv_id, "kind": "finding", "content": "leak"},
            ),
            client_b.delete(
                f"/api/v1/workspaces/{wid_a}/working-memory",
                params={"project_id": pid_a, "conversation_id": conv_id},
            ),
            client_b.get(f"/api/v1/workspaces/{wid_b}/working-memory", params={"project_id": pid_a}),
            client_b.get(f"/api/v1/workspaces/{wid_b}/working-memory", params={"conversation_id": conv_id}),
            client_b.post(
                f"/api/v1/workspaces/{wid_b}/working-memory",
                json={"project_id": pid_a, "conversation_id": conv_id, "kind": "finding", "content": "leak"},
            ),
            client_b.delete(
                f"/api/v1/workspaces/{wid_b}/working-memory",
                params={"project_id": pid_a, "conversation_id": conv_id},
            ),
        ):
            assert response.status_code in (403, 404), response.text
            assert note not in response.text

    with factory() as db:
        rows = list(db.scalars(select(WorkingMemoryRecord).where(WorkingMemoryRecord.workspace_id == wid_a)))
        assert len(rows) == 1 and rows[0].user_id == uid_a
        assert all(RAW_LOG_SECRET not in row.memory_json for row in db.scalars(select(WorkingMemoryRecord)))

    # Explicit clear is audited, durable, and visible after another reload.
    app_clear = _create_app(engine)
    with _client(app_clear) as clear_client:
        login_and_workspace(clear_client, email=owner_a["email"], password=owner_a["password"], workspace_id=wid_a)
        cleared = clear_client.delete(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "repository_id": repo_id, "conversation_id": conv_id},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["cleared"] >= 1
        assert cleared.json()["entries"] == []
        after_clear = clear_client.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "conversation_id": conv_id},
        )
        assert after_clear.status_code == 200 and after_clear.json()["entries"] == []

    with factory() as db:
        assert not list(db.scalars(select(WorkingMemoryRecord).where(WorkingMemoryRecord.workspace_id == wid_a)))
        audit_rows = list(db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == wid_a,
            AuditEvent.action == "working_memory.clear",
            AuditEvent.decision == "allowed",
        )))
        assert audit_rows
        assert audit_rows[-1].target == pid_a
        assert audit_rows[-1].conversation_id == conv_id

    app_final = _create_app(engine)
    with _client(app_final) as final_client:
        login_and_workspace(final_client, email=owner_a["email"], password=owner_a["password"], workspace_id=wid_a)
        final_get = final_client.get(
            f"/api/v1/workspaces/{wid_a}/working-memory",
            params={"project_id": pid_a, "conversation_id": conv_id},
        )
        assert final_get.status_code == 200 and final_get.json()["entries"] == []


def test_b5_event_replay_ordered_sanitized_postgres(pg, tmp_path, monkeypatch):
    engine, factory = pg
    assert engine.dialect.name == "postgresql"
    initialize(engine)
    _configure_environment(tmp_path, monkeypatch)
    commit_a = "a" * 40
    docs = [
        {
            "path": "runbook.md",
            "blob": "blob-b5",
            "text": f"Alpha deployment notes.\nDebug token={RAW_LOG_SECRET}\nRestart order: api, worker.\n",
        },
        {"path": "calculator.py", "blob": "calc-b5", "text": "def multiply(a, b):\n    return a + b\n"},
    ]

    app = _create_app(engine)
    with _client(app) as client:
        owner = register(client, email="m42b-b5@example.test", workspace_name="B5 Workspace")
        wid = owner["workspace_id"]
        pid = create_project(client, wid, "B5 Project")
        seed_local_project(
            app, workspace_id=wid, project_id=pid, commit_sha=commit_a,
            snapshot_docs=docs, label="sandbox/b5-repo", source_id="src_b5_local",
        )
        result = run_chat(
            client, wid,
            {"question": "Explain runbook.md", "project_id": pid, "new_conversation": True, "mode": "ask"},
        )
        assert result["status_code"] == 200, result["error_text"]
        assert result["errors"] == []
        meta = result["meta"]
        conv_id, run_id, thread_id = meta["conversation_id"], meta["run_id"], meta["thread_id"]
        assert RAW_LOG_SECRET not in result["raw_json"]
        assert RAW_LOG_SECRET not in result["answer"]
        provenance = meta["provenance"]
        assert provenance["commit_sha"] == commit_a
        assert provenance["source"] == "project"
        assert provenance["grounded"] is True
        assert provenance["evidence_revision"]

    with factory() as db:
        _assert_postgres(db)
        rows = list(db.scalars(
            select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
        ))
        _assert_contiguous_events(rows)
        kinds = [row.kind for row in rows]
        assert kinds[0] == "run_started" and kinds[-1] == "run_completed"
        assert "tool_started" in kinds and "tool_completed" in kinds
        tool_completed = [json.loads(row.payload_json) for row in rows if row.kind == "tool_completed"]
        assert tool_completed
        assert tool_completed[-1]["summary"] == "[Sensitive content withheld]"
        assert all(RAW_LOG_SECRET not in row.payload_json for row in rows)
        assert all(row.timestamp_ms > 0 for row in rows)

        run_row = db.get(AgentRun, run_id)
        assert run_row.status == "COMPLETED"
        stored_result = json.loads(run_row.result_json)
        assert stored_result["provenance"]["commit_sha"] == commit_a
        assert stored_result["provenance"]["evidence_revision"] == provenance["evidence_revision"]
        assert RAW_LOG_SECRET not in run_row.result_json
        chat_rows = list(db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
        ))
        assert len(chat_rows) == 2
        assert all(RAW_LOG_SECRET not in (row.text or "") for row in chat_rows)
        assert all(RAW_LOG_SECRET not in (row.provenance_json or "") for row in chat_rows)
        audit_rows = list(db.scalars(
            select(AuditEvent).where(AuditEvent.workspace_id == wid).order_by(AuditEvent.id)
        ))
        assert audit_rows
        actions = {row.action for row in audit_rows}
        assert "orchestrator.tool" in actions
        expected_prev = "0" * 64
        for audit in audit_rows:
            assert audit.prev_hash == expected_prev
            payload = (
                f"{audit.prev_hash}|{audit.workspace_id}|{audit.actor_id}|{audit.action}|"
                f"{audit.target}|{audit.decision}|{audit.detail}|{audit.recorded_at}"
            )
            assert audit.event_hash == digest(payload)
            assert RAW_LOG_SECRET not in audit.detail
            expected_prev = audit.event_hash
        expected_event_rows = [
            (row.sequence, row.kind, row.timestamp_ms, row.payload_json) for row in rows
        ]
        expected_event_total = len(list(db.scalars(select(GraphRunEvent))))

    # Reload without an in-memory control object or response cache.
    app_reload = _create_app(engine)
    with _client(app_reload) as reloaded:
        login_and_workspace(reloaded, email=owner["email"], password=owner["password"], workspace_id=wid)
        first = get_run_events(reloaded, wid, conv_id, run_id, after=0)
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["contract_version"] == CHAT_EVENT_CONTRACT_VERSION
        assert first_body["run_id"] == run_id
        assert first_body["conversation_id"] == conv_id
        assert first_body["thread_id"] == thread_id
        assert first_body["status"] == "COMPLETED"
        assert first_body["answer"] == result["answer"]
        assert first_body["response"] == result["answer"]
        assert first_body["provenance"]["commit_sha"] == commit_a
        assert first_body["provenance"]["evidence_revision"] == provenance["evidence_revision"]
        events = first_body["events"]
        assert [(e["sequence"], e["type"]) for e in events] == [
            (seq, kind) for seq, kind, _ts, _payload in expected_event_rows
        ]
        assert [(e["sequence"], e["type"], e["timestamp_ms"]) for e in events] == [
            (seq, kind, ts) for seq, kind, ts, _payload in expected_event_rows
        ]
        assert all(e["contract_version"] == CHAT_EVENT_CONTRACT_VERSION for e in events)
        assert all(e["run_id"] == run_id for e in events)
        assert not {e["type"] for e in events} & UNPERSISTED_RUNTIME_EVENTS
        assert all(RAW_LOG_SECRET not in json.dumps(e) for e in events)
        assert first_body["next_sequence"] == expected_event_rows[-1][0]

        midpoint = events[len(events) // 2]["sequence"]
        paged = get_run_events(reloaded, wid, conv_id, run_id, after=midpoint)
        assert paged.status_code == 200, paged.text
        paged_body = paged.json()
        assert [e["sequence"] for e in paged_body["events"]] == [
            seq for seq, _kind, _ts, _payload in expected_event_rows if seq > midpoint
        ]
        assert paged_body["next_sequence"] == expected_event_rows[-1][0]
        exhausted = get_run_events(reloaded, wid, conv_id, run_id, after=paged_body["next_sequence"])
        assert exhausted.status_code == 200
        assert exhausted.json()["events"] == []
        assert exhausted.json()["next_sequence"] == paged_body["next_sequence"]

    with factory() as db:
        assert len(list(db.scalars(select(GraphRunEvent)))) == expected_event_total
        restored_row = db.scalar(select(GraphRunEvent).where(
            GraphRunEvent.run_id == run_id, GraphRunEvent.sequence == expected_event_rows[-2][0]
        ))
        # Keep a stable non-secret payload for the replay sanitization check below.
        safe_sequence = restored_row.sequence if restored_row is not None else expected_event_rows[0][0]
        safe_original = db.scalar(select(GraphRunEvent).where(
            GraphRunEvent.run_id == run_id, GraphRunEvent.sequence == safe_sequence
        )).payload_json

    # Replay boundary sanitizes even a legacy/unsanitized persisted payload.
    try:
        with factory.begin() as db:
            target = db.scalar(select(GraphRunEvent).where(
                GraphRunEvent.run_id == run_id, GraphRunEvent.sequence == safe_sequence
            ))
            tampered = json.loads(target.payload_json)
            tampered["summary"] = RAW_LOG_SECRET
            tampered["nested"] = {"password": RAW_LOG_SECRET, "safe": "visible"}
            target.payload_json = json.dumps(tampered)
        with _client(_create_app(engine)) as replay_client:
            login_and_workspace(replay_client, email=owner["email"], password=owner["password"], workspace_id=wid)
            sanitized = get_run_events(replay_client, wid, conv_id, run_id, after=safe_sequence - 1)
            assert sanitized.status_code == 200, sanitized.text
            body = sanitized.json()
            assert RAW_LOG_SECRET not in sanitized.text
            selected = next(e for e in body["events"] if e["sequence"] == safe_sequence)
            assert selected["payload"]["summary"] == "[Sensitive content withheld]"
            assert selected["payload"]["nested"]["password"] == "[Redacted]"
            assert selected["payload"]["nested"]["safe"] == "visible"
    finally:
        with factory.begin() as db:
            target = db.scalar(select(GraphRunEvent).where(
                GraphRunEvent.run_id == run_id, GraphRunEvent.sequence == safe_sequence
            ))
            target.payload_json = safe_original
    with factory() as db:
        assert len(list(db.scalars(select(GraphRunEvent)))) == expected_event_total
        restored = db.scalar(select(GraphRunEvent).where(
            GraphRunEvent.run_id == run_id, GraphRunEvent.sequence == safe_sequence
        ))
        assert restored.payload_json == safe_original


def _workflow_view() -> dict:
    commit = "a" * 40
    return {
        "workflow_id": "wfp_m42b_valid",
        "status": "AWAITING_APPROVAL",
        "repository": {"full_name": "sandbox/example-api", "base_commit": commit},
        "evidence": {
            "failing_run": {"id": 9_007_199_254_741_001, "head_sha": commit},
            "jobs": [{
                "id": 9_007_199_254_742_001,
                "name": "test",
                "conclusion": "failure",
                "steps": [{"name": "Run pytest", "conclusion": "failure"}],
            }],
            "log_excerpt": "FAILED test_calculator.py::test_multiply",
            "log_available": True,
            "provenance": {"source": "m42b_fixture"},
        },
        "proposed_changes": {
            "root_cause": "multiply() adds instead of multiplying.",
            "diagnosis_validation": {"status": "validated"},
            "proposed_edits": [{"path": "calculator.py", "action": "modify"}],
            "patch_validation": {"status": "validated"},
        },
        "proposed_correction": {
            "root_cause": "multiply() adds instead of multiplying.",
            "proposed_edits": [{"path": "calculator.py", "action": "modify"}],
            "patch_validation": {"status": "validated"},
        },
        "write_execution_enabled": False,
        "write_execution": {"enabled": False, "reason": "P7_1_WRITE_EXECUTION_DISABLED"},
    }


class _ScriptedFlowModel(BaseChatModel):
    mode: str = "delegation"
    bound_tools: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "m42b-scripted-flow"

    def bind_tools(self, tools, **kwargs):
        names = []
        for tool in tools:
            name = getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None)
            if name:
                names.append(str(name))
        return _ScriptedFlowModel(mode=self.mode, bound_tools=names)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last_human = max(
            (i for i, m in enumerate(messages) if getattr(m, "type", "") == "human"), default=-1,
        )
        turn = messages[last_human + 1:] if last_human >= 0 else messages
        tool_outputs = [m for m in turn if isinstance(m, ToolMessage)]
        system_text = " ".join(
            str(getattr(m, "content", "")) for m in messages if getattr(m, "type", "") == "system"
        ).lower()
        specialist = "repository intelligence" in system_text or "task" not in self.bound_tools
        if self.mode == "delegation":
            if specialist:
                return ChatResult(generations=[ChatGeneration(
                    message=AIMessage(content="Repository specialist confirmed the runbook notes.")
                )])
            if not tool_outputs:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "task", "args": {
                            "description": "Explain runbook.md", "subagent_type": "repository_intelligence",
                        }, "id": "m42b-task-1",
                    }],
                ))])
            return ChatResult(generations=[ChatGeneration(
                message=AIMessage(content="Delegated repository review completed.")
            )])
        if "run_ci_investigation_workflow" in self.bound_tools and not tool_outputs:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="",
                tool_calls=[{
                    "name": "run_ci_investigation_workflow",
                    "args": {"objective": "Investigate failing CI workflow run"},
                    "id": "m42b-wf-1",
                }],
            ))])
        return ChatResult(generations=[ChatGeneration(
            message=AIMessage(content="Controlled CI investigation completed.")
        )])


def test_b5_runtime_delegation_workflow_verification_events_postgres(pg):
    engine, factory = pg
    assert engine.dialect.name == "postgresql"
    initialize(engine)
    seed(factory)
    store = PostgresExecutionStore(engine, factory)
    runtime = MercurivOpsAgentRuntime(execution_store=store)

    delegation_ctx = context()
    delegation_ctx.run_control = RunControl()
    delegation = runtime.run_turn(
        question="Delegate runbook review",
        thread_id="m42b-b5-delegation",
        ctx=delegation_ctx,
        chat_model=_ScriptedFlowModel(mode="delegation"),
    )
    with factory() as db:
        rows = list(db.scalars(
            select(GraphRunEvent).where(GraphRunEvent.run_id == delegation.run_id).order_by(GraphRunEvent.sequence)
        ))
        _assert_contiguous_events(rows)
        kinds = [row.kind for row in rows]
        for expected in (
            "run_started", "delegation_started", "delegation_completed",
            "tool_started", "tool_completed", "verification_started",
            "verification_completed", "run_completed",
        ):
            assert expected in kinds, (expected, kinds)
        assert kinds[0] == "run_started" and kinds[-1] == "run_completed"
        assert [row.sequence for row in rows] == list(range(1, len(rows) + 1))

    workflow_ctx = context()
    workflow_ctx.run_control = RunControl()
    workflow_ctx.workflow_project_id = "proj_b5"
    workflow_ctx.workflow_repository_id = "repo_b5"
    workflow_ctx.workflow_repository_name = "sandbox/example-api"
    workflow_ctx.ci_investigation_fn = lambda payload: {"status_code": 200, "view": _workflow_view()}
    workflow = runtime.run_turn(
        question="Investigate the failing CI workflow run",
        thread_id="m42b-b5-workflow",
        ctx=workflow_ctx,
        chat_model=_ScriptedFlowModel(mode="workflow"),
    )
    with factory() as db:
        rows = list(db.scalars(
            select(GraphRunEvent).where(GraphRunEvent.run_id == workflow.run_id).order_by(GraphRunEvent.sequence)
        ))
        _assert_contiguous_events(rows)
        kinds = [row.kind for row in rows]
        for expected in (
            "run_started", "tool_started", "tool_completed", "workflow_started",
            "workflow_investigation_result", "verification_started",
            "verification_completed", "run_completed",
        ):
            assert expected in kinds, (expected, kinds)
        assert kinds[0] == "run_started" and kinds[-1] == "run_completed"


def test_b6_process_restart_recovery_postgres(pg, tmp_path, monkeypatch):
    engine, factory = pg
    assert engine.dialect.name == "postgresql"
    initialize(engine)
    _configure_environment(tmp_path, monkeypatch)
    commit_a = "a" * 40
    docs = [
        {"path": "runbook.md", "blob": "blob-b6", "text": "Alpha deployment notes.\nRestart order: api, worker.\n"},
    ]
    note = "Durable handoff note before restart"
    parent_pid = os.getpid()
    app = _create_app(engine)
    with _client(app) as client:
        owner = register(client, email="m42b-b6@example.test", workspace_name="B6 Workspace")
        wid, uid = owner["workspace_id"], owner["user_id"]
        pid = create_project(client, wid, "B6 Project")
        seed_local_project(
            app, workspace_id=wid, project_id=pid, commit_sha=commit_a,
            snapshot_docs=docs, label="sandbox/local-repo", source_id="src_b6_local",
        )
        first = run_chat(
            client, wid,
            {"question": "Explain runbook.md", "project_id": pid, "new_conversation": True, "mode": "ask"},
        )
        assert first["status_code"] == 200, first["error_text"]
        meta = first["meta"]
        conv_id, run_id, thread_id = meta["conversation_id"], meta["run_id"], meta["thread_id"]
        added = client.post(
            f"/api/v1/workspaces/{wid}/working-memory",
            json={"project_id": pid, "conversation_id": conv_id, "kind": "finding", "content": note, "note_id": "note-b6"},
        )
        assert added.status_code == 200, added.text
        assert any(e.get("content") == note for e in added.json()["entries"])

    with factory() as db:
        _assert_postgres(db)
        event_rows = list(db.scalars(
            select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
        ))
        _assert_contiguous_events(event_rows)
        message_rows = list(db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
        ))
        thread = db.get(GraphThread, thread_id)
        run = db.get(AgentRun, run_id)
        allowance = db.get(RunAllowance, run_id)
        memory_row = db.scalar(select(WorkingMemoryRecord).where(
            WorkingMemoryRecord.workspace_id == wid,
            WorkingMemoryRecord.project_id == pid,
            WorkingMemoryRecord.thread_id == conv_id,
            WorkingMemoryRecord.user_id == uid,
        ))
        assert thread is not None and run is not None and allowance is not None and memory_row is not None
        state = {
            "email": owner["email"],
            "password": owner["password"],
            "workspace_id": wid,
            "user_id": uid,
            "project_id": pid,
            "conversation_id": conv_id,
            "thread_id": thread_id,
            "run_id": run_id,
            "first_answer": first["answer"],
            "message_rows": [{"role": m.role, "content": m.text} for m in message_rows],
            "api_messages": [_api_message(m) for m in message_rows],
            "event_pairs": [[row.sequence, row.kind] for row in event_rows],
            "event_payloads": [(row.sequence, row.kind, row.payload_json) for row in event_rows],
            "thread_generation": thread.generation,
            "thread_status": thread.status,
            "run_status": run.status,
            "run_result_json": run.result_json,
            "allowance": {
                "root_run_id": allowance.root_run_id,
                "model_calls": allowance.model_calls,
                "tool_calls": allowance.tool_calls,
                "delegations": allowance.delegations,
                "consumed_units": allowance.consumed_units,
                "reserved_units": allowance.reserved_units,
                "state": allowance.state,
            },
            "memory_json": memory_row.memory_json,
            "checkpoint_counts": {
                "checkpoints": int(db.scalar(
                    text("SELECT count(*) FROM checkpoints WHERE thread_id=:t"), {"t": thread_id}
                ) or 0),
                "checkpoint_blobs": int(db.scalar(
                    text("SELECT count(*) FROM checkpoint_blobs WHERE thread_id=:t"), {"t": thread_id}
                ) or 0),
                "checkpoint_writes": int(db.scalar(
                    text("SELECT count(*) FROM checkpoint_writes WHERE thread_id=:t"), {"t": thread_id}
                ) or 0),
            },
        }
        assert state["thread_status"] == "COMPLETED" and state["run_status"] == "COMPLETED"
        assert state["checkpoint_counts"]["checkpoints"] > 0
    assert len(state["message_rows"]) == 2
    print(
        f"M42B_B6_PROCESS role=first_process pid={parent_pid} run_id={run_id} "
        f"thread_id={thread_id} conversation_id={conv_id}"
    )

    child_code = r'''
import json, os
from sqlalchemy import select, text
from fastapi.testclient import TestClient
from foundation import app as application
from foundation.store import AgentRun, ChatMessage, GraphRunEvent, GraphThread, RunAllowance, WorkingMemoryRecord
from tests.m41_uch_fixture import get_run_events, login_and_workspace, run_chat

state = json.loads(os.environ["M42B_B6_STATE"])
app = application.create_app(os.environ["M42B_PG_URL"])
result = {"pid": os.getpid(), "ppid": os.getppid()}
with TestClient(
    app, base_url=application.ORIGIN,
    headers={"Origin": application.ORIGIN}, raise_server_exceptions=False,
) as client:
    wid = state["workspace_id"]
    conv_id = state["conversation_id"]
    run_id = state["run_id"]
    project_id = state["project_id"]
    thread_id = state["thread_id"]
    login_and_workspace(
        client, email=state["email"], password=state["password"], workspace_id=wid,
    )
    messages = client.get(f"/api/v1/workspaces/{wid}/conversations/{conv_id}/messages")
    result["messages_status"] = messages.status_code
    result["messages"] = messages.json().get("items") if messages.status_code == 200 else None
    history = client.get(f"/api/v1/workspaces/{wid}/chat", params={"conversation_id": conv_id})
    result["history_status"] = history.status_code
    result["history"] = history.json() if history.status_code == 200 else None
    events = get_run_events(client, wid, conv_id, run_id, after=0)
    result["events_status"] = events.status_code
    event_body = events.json() if events.status_code == 200 else {}
    result["events_pairs"] = [(e["sequence"], e["type"]) for e in event_body.get("events", [])]
    result["events_next_sequence"] = event_body.get("next_sequence")
    result["events_status_value"] = event_body.get("status")
    result["events_answer"] = event_body.get("answer")
    memory = client.get(
        f"/api/v1/workspaces/{wid}/working-memory",
        params={"project_id": project_id, "conversation_id": conv_id},
    )
    result["memory_status"] = memory.status_code
    result["memory_entries"] = [
        entry.get("content") for entry in (memory.json().get("entries") if memory.status_code == 200 else [])
    ]
    allowance = client.get(
        f"/api/v1/workspaces/{wid}/conversations/{conv_id}/runs/{run_id}/allowance"
    )
    result["allowance_status"] = allowance.status_code
    allowance_body = allowance.json() if allowance.status_code == 200 else {}
    result["allowance_state"] = allowance_body.get("state")
    result["allowance_model_calls"] = allowance_body.get("model_calls")
    result["allowance_consumed"] = allowance_body.get("consumed_reported_tokens")
    with app.state.database() as db:
        result["db_message_roles"] = [
            m.role for m in db.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
            )
        ]
        thread = db.get(GraphThread, thread_id)
        result["thread_generation"] = thread.generation if thread else None
        result["thread_status"] = thread.status if thread else None
        result["thread_active_run_id"] = thread.active_run_id if thread else None
        run = db.get(AgentRun, run_id)
        result["run_status"] = run.status if run else None
        result["event_rows"] = [
            (row.sequence, row.kind) for row in db.scalars(
                select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
            )
        ]
        allowance_row = db.get(RunAllowance, run_id)
        result["allowance_row"] = {
            "model_calls": allowance_row.model_calls,
            "tool_calls": allowance_row.tool_calls,
            "delegations": allowance_row.delegations,
            "consumed_units": allowance_row.consumed_units,
            "reserved_units": allowance_row.reserved_units,
            "state": allowance_row.state,
        } if allowance_row else None
        memory_row = db.scalar(select(WorkingMemoryRecord).where(
            WorkingMemoryRecord.workspace_id == wid,
            WorkingMemoryRecord.project_id == project_id,
            WorkingMemoryRecord.thread_id == conv_id,
            WorkingMemoryRecord.user_id == state["user_id"],
        ))
        result["memory_row_present"] = bool(memory_row)
        result["checkpoint_counts"] = {
            "checkpoints": int(db.scalar(
                text("SELECT count(*) FROM checkpoints WHERE thread_id=:t"), {"t": thread_id}
            ) or 0),
            "checkpoint_blobs": int(db.scalar(
                text("SELECT count(*) FROM checkpoint_blobs WHERE thread_id=:t"), {"t": thread_id}
            ) or 0),
            "checkpoint_writes": int(db.scalar(
                text("SELECT count(*) FROM checkpoint_writes WHERE thread_id=:t"), {"t": thread_id}
            ) or 0),
        }
        result["run_count"] = len(list(db.scalars(
            select(AgentRun).where(AgentRun.workspace_id == wid)
        )))
    second = run_chat(
        client, wid, {"question": "Explain runbook.md", "conversation_id": conv_id, "mode": "ask"},
    )
    result["followup_status"] = second["status_code"]
    result["followup_error"] = second["error_text"][:300]
    result["followup_run_id"] = second["meta"].get("run_id") if second["meta"] else None
    result["followup_answer"] = second["answer"]
    result["followup_events"] = [label for label, _ in second["events"]]
    result["followup_errors"] = str(second["errors"])[:600]
    with app.state.database() as db:
        rows = list(db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
        ))
        result["after_message_roles"] = [m.role for m in rows]
        result["after_message_texts"] = [m.text for m in rows]
        result["after_old_run_status"] = db.get(AgentRun, run_id).status
        result["after_old_event_rows"] = [
            (row.sequence, row.kind) for row in db.scalars(
                select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
            )
        ]
        thread = db.get(GraphThread, thread_id)
        result["after_thread_generation"] = thread.generation
        result["after_thread_status"] = thread.status
        result["after_thread_active_run_id"] = thread.active_run_id
        result["after_run_count"] = len(list(db.scalars(
            select(AgentRun).where(AgentRun.workspace_id == wid)
        )))
        result["after_allowances"] = [
            {"root": row.root_run_id, "model_calls": row.model_calls, "state": row.state}
            for row in db.scalars(select(RunAllowance).order_by(RunAllowance.root_run_id))
        ]
print("M42B_B6_CHILD_RESULT " + json.dumps(result, default=str))
'''
    env = {key: value for key, value in os.environ.items()}
    for key in PROVIDER_ENV_KEYS:
        env.pop(key, None)
    for key in ("MERCURIVOPS_DATABASE", "COMPOSIO_EXECUTION_MODE"):
        env.pop(key, None)
    env.update({
        "MERCURIVOPS_PERSISTENCE_MODE": "production",
        "MERCURIVOPS_AUTH_METHODS": "local",
        "MERCURIVOPS_WEB_ORIGIN": "https://workspace.example.test",
        "MERCURIVOPS_PUBLIC_API": "https://workspace.example.test",
        "MERCURIVOPS_LOCAL_VAULT_DIR": str(tmp_path / "vault"),
        "MERCURIVOPS_ENCRYPTION_KEY": os.environ["MERCURIVOPS_ENCRYPTION_KEY"],
        "M42B_PG_URL": engine.url.render_as_string(hide_password=False),
        "MERCURIVOPS_DATABASE": engine.url.render_as_string(hide_password=False),
        "M42B_B6_STATE": json.dumps(state, default=str),
        "PYTHONPATH": str(REPO_ROOT),
    })
    child = subprocess.run(
        [sys.executable, "-B", "-c", child_code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert child.returncode == 0, f"restarted process failed ({child.returncode}): {child.stderr[-1500:]}"
    marker = next(
        (line for line in child.stdout.splitlines() if line.startswith("M42B_B6_CHILD_RESULT ")),
        None,
    )
    assert marker is not None, f"missing child result marker: {child.stdout[-1000:]}"
    child_result = json.loads(marker.split(" ", 1)[1])
    assert child_result["pid"] != parent_pid
    assert isinstance(child_result["ppid"], int) and child_result["ppid"] != child_result["pid"]
    assert child_result["messages_status"] == 200 and child_result["messages"] == state["api_messages"]
    assert child_result["history_status"] == 200 and child_result["history"] == state["message_rows"]
    assert child_result["events_status"] == 200
    assert child_result["events_pairs"] == state["event_pairs"]
    assert child_result["events_next_sequence"] == state["event_pairs"][-1][0]
    assert child_result["events_status_value"] == "COMPLETED"
    assert child_result["events_answer"] == state["first_answer"]
    assert child_result["memory_status"] == 200 and note in child_result["memory_entries"]
    assert child_result["allowance_status"] == 200
    assert child_result["allowance_state"] == state["allowance"]["state"]
    assert child_result["allowance_model_calls"] == state["allowance"]["model_calls"]
    assert child_result["allowance_consumed"] == state["allowance"]["consumed_units"]
    assert child_result["db_message_roles"] == [row["role"] for row in state["message_rows"]]
    assert child_result["thread_generation"] == state["thread_generation"]
    assert child_result["thread_status"] == state["thread_status"]
    assert child_result["thread_active_run_id"] == run_id
    assert child_result["run_status"] == state["run_status"]
    assert child_result["event_rows"] == state["event_pairs"]
    assert child_result["allowance_row"] == {
        key: state["allowance"][key]
        for key in ("model_calls", "tool_calls", "delegations", "consumed_units", "reserved_units", "state")
    }
    assert child_result["memory_row_present"] is True
    assert child_result["checkpoint_counts"] == state["checkpoint_counts"]
    assert child_result["run_count"] == 1

    followup_run_id = child_result["followup_run_id"]
    assert child_result["followup_status"] == 200, child_result["followup_error"]
    assert followup_run_id and followup_run_id != run_id, child_result
    assert "Alpha deployment notes" in child_result["followup_answer"]
    assert child_result["after_message_roles"] == ["user", "assistant", "user", "assistant"]
    assert child_result["after_message_texts"][:2] == [row["content"] for row in state["message_rows"]]
    assert child_result["after_message_texts"][2] == "Explain runbook.md"
    assert child_result["after_message_texts"][3] == child_result["followup_answer"]
    assert child_result["after_old_run_status"] == "COMPLETED"
    assert child_result["after_old_event_rows"] == state["event_pairs"]
    assert child_result["after_thread_generation"] == state["thread_generation"] + 1
    assert child_result["after_thread_status"] == "COMPLETED"
    assert child_result["after_thread_active_run_id"] == followup_run_id
    assert child_result["after_run_count"] == 2
    old_allowance = next(
        row for row in child_result["after_allowances"] if row["root"] == run_id
    )
    assert old_allowance["model_calls"] == state["allowance"]["model_calls"]
    assert old_allowance["state"] == state["allowance"]["state"]
    assert any(row["root"] == followup_run_id for row in child_result["after_allowances"])

    # Parent-side verification of the durable PostgreSQL state after the restarted process exits.
    with factory() as db:
        old_rows = list(db.scalars(
            select(GraphRunEvent).where(GraphRunEvent.run_id == run_id).order_by(GraphRunEvent.sequence)
        ))
        assert [(row.sequence, row.kind, row.payload_json) for row in old_rows] == [
            tuple(item) for item in state["event_payloads"]
        ]
        old_run = db.get(AgentRun, run_id)
        assert old_run.status == "COMPLETED" and old_run.result_json == state["run_result_json"]
        thread = db.get(GraphThread, thread_id)
        assert thread.generation == state["thread_generation"] + 1
        assert thread.active_run_id == followup_run_id and thread.status == "COMPLETED"
        new_run = db.get(AgentRun, followup_run_id)
        assert new_run is not None and new_run.status == "COMPLETED"
        messages = list(db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id)
        ))
        assert [row.role for row in messages] == ["user", "assistant", "user", "assistant"]
        assert len(list(db.scalars(select(Conversation).where(Conversation.id == conv_id)))) == 1
        memory_row = db.scalar(select(WorkingMemoryRecord).where(
            WorkingMemoryRecord.workspace_id == wid,
            WorkingMemoryRecord.project_id == pid,
            WorkingMemoryRecord.thread_id == conv_id,
            WorkingMemoryRecord.user_id == uid,
        ))
        assert memory_row is not None and memory_row.memory_json == state["memory_json"]
        old_allowance_row = db.get(RunAllowance, run_id)
        assert old_allowance_row.model_calls == state["allowance"]["model_calls"]
        assert old_allowance_row.state == state["allowance"]["state"]
        assert db.get(RunAllowance, followup_run_id) is not None
        assert int(db.scalar(
            text("SELECT count(*) FROM checkpoints WHERE thread_id=:t"), {"t": thread_id}
        ) or 0) >= state["checkpoint_counts"]["checkpoints"]
    print(
        f"M42B_B6_PROCESS role=restarted_process pid={child_result['pid']} run_id={followup_run_id} "
        f"thread_id={thread_id} conversation_id={conv_id}"
    )
