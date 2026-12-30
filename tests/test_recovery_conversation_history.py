import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation import models
from foundation.agent_runtime import runtime as agent_runtime
from foundation.chat_titles import short_title
from tests.m41_chat_fixture import ScriptedReplyChatModel


def test_saved_prompt_survives_stream_failure_and_history_is_private(tmp_path, monkeypatch):
    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    active = {"model": ScriptedReplyChatModel(fail=True, fail_message="Fixture stream interrupted")}
    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", lambda **_kwargs: active["model"])
    app = app_module.create_app(f"sqlite:///{tmp_path / 'history.sqlite3'}")
    headers = {"Origin": app_module.ORIGIN}
    with TestClient(app, headers=headers) as owner, TestClient(app, headers=headers) as outsider:
        for client, label in ((owner, "owner"), (outsider, "outsider")):
            created = client.post("/auth/register", json={
                "email": f"{label}@example.test", "password": "fixture-password-long",
            })
            assert created.status_code == 201
        base = "/workspaces/" + owner.post("/workspaces", json={"name": "History"}).json()["id"]
        assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
        interrupted_turn = owner.post(base + "/chat", json={"question": "Review 100% uptime", "new_conversation": True})
        assert "event: conversation_saved" in interrupted_turn.text
        assert "event: error" in interrupted_turn.text and "event: done" not in interrupted_turn.text
        result = owner.get(base + "/conversation-history", params={"q": "100%"}).json()
        first, = result["items"]
        assert first["title"] == "Review 100% uptime"
        assert owner.get(base + "/conversation-history", params={"q": "%x"}).json()["items"] == []
        route = base + "/conversations/" + first["id"] + "/messages"
        history = owner.get(route).json()
        saved, = history["items"]
        assert history["next_cursor"] is None
        assert saved == {
            "id": saved["id"], "message_id": saved["id"], "role": "user", "content": "Review 100% uptime",
            "run_id": saved["run_id"], "project_id": None, "workflow_links": [],
        }
        assert outsider.get(base + "/conversation-history").status_code == 404
        assert outsider.get(route).status_code == 404

        active["model"] = ScriptedReplyChatModel(answer="Verified fixture reply")
        complete = owner.post(base + "/chat", json={"question": "Follow up", "conversation_id": first["id"]})
        assert "event: done" in complete.text
        newest = owner.get(route, params={"limit": 2}).json()
        assert [m["content"] for m in newest["items"]] == ["Follow up", "Verified fixture reply"]
        assert owner.get(route, params={"before": newest["next_cursor"]}).json()["items"][0]["content"] == "Review 100% uptime"
        assert "event: done" in owner.post(base + "/chat", json={"question": "Inspect artifacts", "new_conversation": True}).text
        recent = owner.get(base + "/conversation-history", params={"limit": 1}).json()
        earlier = owner.get(base + "/conversation-history", params={"limit": 1, "cursor": recent["next_cursor"]}).json()
        assert recent["items"][0]["id"] != earlier["items"][0]["id"]
        assert earlier["next_cursor"] is None


def test_search_reads_messages_and_a_long_first_question_is_named_shortly_until_renamed(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_runtime, "build_chat_model",
                        lambda **_kwargs: ScriptedReplyChatModel(answer="Added a smoke test for the health page."))
    app = app_module.create_app(f"sqlite:///{tmp_path / 'names.sqlite3'}")
    headers = {"Origin": app_module.ORIGIN}
    with TestClient(app, headers=headers) as owner, TestClient(app, headers=headers) as outsider:
        for client, label in ((owner, "owner"), (outsider, "outsider")):
            assert client.post("/auth/register", json={
                "email": f"{label}@example.test", "password": "fixture-password-long"}).status_code == 201
        base = "/workspaces/" + owner.post("/workspaces", json={"name": "Names"}).json()["id"]
        assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
        question = "Add GitHub checks. Create a workflow that runs on every push and open a pull request."
        assert "event: done" in owner.post(base + "/chat", json={"question": question, "new_conversation": True}).text
        chat, = owner.get(base + "/conversations").json()
        assert chat["title"] == "Add GitHub checks"

        # Found by a word only the reply holds, with the passage around it.
        found, = owner.get(base + "/conversation-history", params={"q": "SMOKE"}).json()["items"]
        assert found["id"] == chat["id"] and "smoke test" in found["match"]
        assert owner.get(base + "/conversation-history", params={"q": "nowhere-in-it"}).json()["items"] == []

        route = f"{base}/conversations/{chat['id']}/title"
        assert outsider.put(route, json={"title": "Mine now"}).status_code == 404
        assert owner.put(route, json={"title": "   "}).status_code == 422
        renamed = owner.put(route, json={"title": "  CI checks   for the demo, with the long name kept  "}).json()
        assert renamed["title"] == "CI checks for the demo, with the long name kept"
        assert renamed["updated_at"] == chat["updated_at"]
        assert owner.get(f"{base}/conversations/{chat['id']}").json()["title"] == renamed["title"]


@pytest.mark.parametrize(("question", "title"), [
    ("Add a file requirements-dev.txt that lists pytest. Open a pull request.", "Add a file requirements-dev.txt that lists"),
    ("In app.py, make /version return the APP_VERSION environment variable", "In app.py, make /version return"),
    ("Hello", "Hello"),
    ("Assess deployment for Chest-CT-Scan-Classification-MLOps-production", "Assess deployment"),
    ("x" * 90, "x" * 48),
])
def test_a_short_title_keeps_whole_words(question, title):
    assert short_title(question) == title

