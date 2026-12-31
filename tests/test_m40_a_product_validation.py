"""The workspace chat over the real routes with an offline scripted model.

It proves that answers use the project's saved files, that the stores for chat, documents and memory
stay apart, and that they survive a restart. It says nothing about the quality of a real model.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from m40_a_product_validation import (
    make_offline_scripted_agent_model,
    make_offline_scripted_chat_model,
)
from sqlalchemy import select
from test_m40_a_workflow_e2e import _dispose_app
from test_p7_1_workflow_integration import _bootstrap, _login_headers

import foundation.app as app_module
from foundation import models
from foundation.agent_runtime import runtime as agent_runtime
from foundation.store import (
    Document,
    Project,
    ProjectSourceRecord,
    Repository,
    WorkingMemoryRecord,
)

FAKE_WS_KEY = "sk-offline-fixture-not-a-real-key-m40a"


def _clear_workflow_env(monkeypatch):
    for key in (
        "MERCURIVOPS_WORKFLOW_LIVE_PROVIDER",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL",
        "MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD",
        "MERCURIVOPS_WORKFLOW_LIVE_VERIFIED_ZERO_COST",
        "MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED",
        "MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION",
        "MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", "")
    monkeypatch.delenv("MERCURIVOPS_LOCAL_VAULT_DIR", raising=False)


def _make_assistant_app(tmp_path: Path, monkeypatch, db_name: str):
    _clear_workflow_env(monkeypatch)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault-chat"))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "m40a-pv-chat-secret")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_PROPOSER_MODE", "offline_deterministic")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE", "disabled")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR", str(tmp_path / "pv_chat_wf"))
    return app_module.create_app(database_url=f"sqlite:///{tmp_path / db_name}")


def _parse_sse(text: str) -> list[dict]:
    events = []
    current = None
    for line in text.splitlines():
        if line.startswith("event: "):
            current = line[len("event: ") :].strip()
        elif line.startswith("data: ") and current:
            raw = line[len("data: ") :]
            try:
                data = json.loads(raw)
            except ValueError:
                data = raw
            events.append({"event": current, "data": data})
    return events


def _chat_request(client: TestClient, headers: dict[str, str], workspace_id: str, **payload):
    response = client.post(f"/workspaces/{workspace_id}/chat", headers=headers, json=payload)
    if response.status_code != 200:
        return SimpleNamespace(
            status_code=response.status_code,
            answer="",
            conversation_id=None,
            events=[],
            error=response.text[:1000],
        )
    events = _parse_sse(response.text)
    answer = "".join(
        event["data"] for event in events if event["event"] == "delta" and isinstance(event["data"], str)
    )
    conversation_id = None
    error = None
    for event in events:
        if event["event"] == "done" and isinstance(event["data"], dict):
            conversation_id = event["data"].get("conversation_id")
        if event["event"] == "error":
            error = str(event["data"])
    return SimpleNamespace(
        status_code=200,
        answer=answer,
        conversation_id=conversation_id,
        events=events,
        error=error,
    )


def _configure_offline_workspace_model(client: TestClient, ctx) -> None:
    stored = client.post(
        f"/workspaces/{ctx.ws_id}/model", headers=ctx.headers, json={"key": FAKE_WS_KEY}
    )
    assert stored.status_code == 200, stored.text
    routed = client.put(
        f"/workspaces/{ctx.ws_id}/model",
        headers=ctx.headers,
        json={"provider": "openai", "model": "offline-scripted-fixture"},
    )
    assert routed.status_code == 200, routed.text


SNAPSHOT_FILES = [
    {
        "path": "README.md",
        "blob": "fixture-readme",
        "text": "# Fixture Application\n\nArchitecture overview: a small Python service with a calculator module, a pytest suite, and a local API layer.\n",
    },
    {
        "path": "calculator.py",
        "blob": "fixture-calc",
        "text": "def multiply(a, b):\n    return a + b\n",
    },
    {
        "path": "test_calculator.py",
        "blob": "fixture-test",
        "text": "from calculator import multiply\n\n\ndef test_multiply():\n    assert multiply(3, 4) == 12\n",
    },
    {
        "path": "docs/architecture.md",
        "blob": "fixture-arch",
        "text": (
            "# Uploaded Architecture Document\n\n"
            "Design target: a single Python service with an explicit calculator module and a pytest suite. "
            "Compare this design with the current repository files before recommending changes.\n"
        ),
    },
]


def _seed_snapshot_project(app, ctx, *, name: str, commit_sha: str) -> str:
    with app.state.database() as db:
        project = Project(
            id=f"proj_{int(time.time() * 1000) % 100000:05d}",
            workspace_id=ctx.ws_id,
            name=name,
            constraints_json=json.dumps({"context_layer": "project_constraints"}),
            created_at=int(time.time()),
            updated_at=int(time.time()),
        )
        db.add(project)
        db.flush()
        source_id = f"src_{project.id}"
        db.add(
            ProjectSourceRecord(
                id=source_id,
                project_id=project.id,
                workspace_id=ctx.ws_id,
                source_type="upload",
                label="offline-knowledge",
                provider="local",
                commit_sha=commit_sha,
                snapshot_json=json.dumps(SNAPSHOT_FILES),
                maturity="T1",
                stale=False,
                created_at=int(time.time()),
                updated_at=int(time.time()),
            )
        )
        project.active_source_id = source_id
        db.add(
            Repository(
                id="offline_repo_doc",
                workspace_id=ctx.ws_id,
                connected_by=ctx.user_id,
                github_id=424242,
                installation_id=17,
                name="offline/docs",
                revoked=False,
                commit=commit_sha,
                head_epoch=0,
                needs_index=False,
                partial_index=False,
            )
        )
        db.flush()
        db.add(
            Document(
                repository_id="offline_repo_doc",
                path="docs/repository-index.md",
                blob_sha="e" * 40,
                text="Repository index document stored separately from project snapshot and conversation.",
            )
        )
        db.commit()
        return project.id


def _snapshot_state(app, *, project_id: str, conv_id: str | None, message_id: int | None) -> dict:
    with app.state.database() as db:
        project = db.get(Project, project_id)
        doc = db.get(Document, ("offline_repo_doc", "docs/repository-index.md"))
        mem = db.scalar(select(WorkingMemoryRecord).where(WorkingMemoryRecord.project_id == project_id))
        return {
            "project_constraints": project.constraints_json if project else None,
            "doc_text": doc.text if doc else None,
            "doc_sha": doc.blob_sha if doc else None,
            "mem_json": mem.memory_json if mem else None,
            "mem_revision": mem.revision if mem else None,
        }


def test_chat_answers_from_project_files_and_survives_a_restart(tmp_path, monkeypatch):
    chat_log: list[dict] = []
    scripted = make_offline_scripted_chat_model(chat_log)
    monkeypatch.setattr(models, "stream_model", scripted)
    # Workspace chat runs through the agent runtime; without this the fixture key reaches the real provider.
    monkeypatch.setattr(agent_runtime, "build_chat_model", make_offline_scripted_agent_model(scripted))

    chat_app = _make_assistant_app(tmp_path, monkeypatch, "pv-chat.db")
    try:
        with TestClient(chat_app) as client:
            actx = _bootstrap(client, workspace_name="PV Assistant Workspace", project_name="PV Initial Project")
            _configure_offline_workspace_model(client, actx)
            commit_sha = "a" * 40
            knowledge_project_id = _seed_snapshot_project(
                chat_app, actx, name="PV Knowledge Project", commit_sha=commit_sha
            )
            mem_write = client.post(
                f"/workspaces/{actx.ws_id}/projects/{knowledge_project_id}/working-memory",
                headers=actx.headers,
                json={
                    "thread_id": "default",
                    "kind": "finding",
                    "content": "Working memory marker distinct from chat and documents",
                },
            )
            assert mem_write.status_code in (200, 201), mem_write.text
            mem_id = mem_write.json()["memory_id"]

            # Scenario A — Engineering assistant investigation (no deployment logs connected).
            qa = (
                "My application is returning HTTP 500 after deployment. "
                "Investigate the likely causes and tell me how to fix it."
            )
            chat_log.clear()
            a_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qa,
                mode="ask",
                new_conversation=True,
            )
            assert a_resp.status_code == 200, a_resp.error
            assert a_resp.conversation_id
            assert "No repository, document, log, or deployment evidence was retrieved" in a_resp.answer
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in a_resp.answer
            assert chat_log and chat_log[-1]["evidence_paths"] == []

            # Scenario B — Repository understanding from project snapshot evidence.
            qb = "Explain the architecture of this repository and identify its biggest maintainability problems."
            chat_log.clear()
            b_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qb,
                project_id=knowledge_project_id,
                mode="ask",
                new_conversation=True,
            )
            assert b_resp.status_code == 200, b_resp.error
            assert b_resp.conversation_id
            b_turn = chat_log[-1]
            assert b_turn["evidence_paths"], "project snapshot evidence should be retrieved"
            assert "Confirmed" in b_resp.answer and "Suggestions" in b_resp.answer
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in b_resp.answer
            b_evidence_by_path = {item["path"]: item for item in SNAPSHOT_FILES}
            for path in b_turn["evidence_paths"]:
                assert path in b_evidence_by_path
            project_state_before = _snapshot_state(
                chat_app, project_id=knowledge_project_id, conv_id=b_resp.conversation_id, message_id=None
            )

            # Scenario D — Knowledge document comparison + follow-up after restart.
            qd = "Use the architecture document I uploaded earlier. Compare its design with our current repository."
            chat_log.clear()
            d_resp = _chat_request(
                client,
                actx.headers,
                actx.ws_id,
                question=qd,
                project_id=knowledge_project_id,
                mode="ask",
                new_conversation=True,
            )
            assert d_resp.status_code == 200, d_resp.error
            assert d_resp.conversation_id
            d_turn = chat_log[-1]
            assert "docs/architecture.md" in d_turn["evidence_paths"], d_turn["evidence_paths"]
            assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in d_resp.answer
            d_state_before = _snapshot_state(
                chat_app, project_id=knowledge_project_id, conv_id=d_resp.conversation_id, message_id=None
            )
            assert d_state_before == project_state_before
            assert "Working memory marker" not in json.dumps(d_resp.answer)
            assert "Repository index document stored separately" not in json.dumps(d_resp.answer)

            a_conv_id = a_resp.conversation_id
            b_conv_id = b_resp.conversation_id
            d_conv_id = d_resp.conversation_id

        # Restart assistant app: history and context layers persist; follow-up retains context.
        _dispose_app(chat_app)
        chat_app2 = _make_assistant_app(tmp_path, monkeypatch, "pv-chat.db")
        try:
            with TestClient(chat_app2) as client2:
                headers2 = _login_headers(client2, actx.email)
                a_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{a_conv_id}/messages", headers=headers2
                )
                assert a_msgs.status_code == 200, a_msgs.text
                assert any(
                    "HTTP 500" in item["content"] for item in a_msgs.json()["items"]
                ) or any(
                    "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in item["content"]
                    for item in a_msgs.json()["items"]
                )
                d_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{d_conv_id}/messages", headers=headers2
                )
                assert d_msgs.status_code == 200, d_msgs.text
                d_items = d_msgs.json()["items"]
                assert any("architecture document" in item["content"].lower() for item in d_items)
                assert any("OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in item["content"] for item in d_items)
                assert d_items[0]["role"] == "user" and d_items[-1]["role"] == "assistant"

                chat_log.clear()
                followup = _chat_request(
                    client2,
                    headers2,
                    actx.ws_id,
                    question="Which of those observations are confirmed by repository tests?",
                    conversation_id=d_conv_id,
                    mode="ask",
                )
                assert followup.status_code == 200, followup.error
                assert chat_log[-1]["history_turns"] >= 2
                assert "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY" in followup.answer
                b_msgs = client2.get(
                    f"/workspaces/{actx.ws_id}/conversations/{b_conv_id}/messages", headers=headers2
                )
                assert b_msgs.status_code == 200, b_msgs.text
                a_state_after = _snapshot_state(
                    chat_app2, project_id=knowledge_project_id, conv_id=None, message_id=None
                )
                assert a_state_after == project_state_before
                mem_read = client2.get(
                    f"/workspaces/{actx.ws_id}/projects/{knowledge_project_id}/working-memory?thread_id=default",
                    headers=headers2,
                )
                assert mem_read.status_code == 200, mem_read.text
                assert mem_read.json()["memory_id"] == mem_id
                # Cross-workspace context access denied server-side.
                other = client2.post("/workspaces", headers=headers2, json={"name": "PV Assistant Other"})
                assert other.status_code == 201
                other_id = other.json()["id"]
                cross_conv = client2.get(
                    f"/workspaces/{other_id}/conversations/{d_conv_id}", headers=headers2
                )
                assert cross_conv.status_code == 404
        finally:
            _dispose_app(chat_app2)
    finally:
        try:
            _dispose_app(chat_app)
        except Exception:
            pass
