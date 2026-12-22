import json

from fastapi.testclient import TestClient

from foundation import models
from foundation.agent_runtime import runtime as agent_runtime
from foundation.app import ORIGIN, create_app
from tests.m41_chat_fixture import ScriptedReplyChatModel


def test_conversations_are_owned_and_history_is_separate(tmp_path, monkeypatch):
    scripted = ScriptedReplyChatModel(echo_prefix="Reply to ")

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", lambda **_kwargs: scripted)
    db = f"sqlite:///{tmp_path / 'conversations.sqlite3'}"
    with TestClient(create_app(db), headers={"Origin": ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "conversation@example.test", "password": "fixture-conversation-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Conversation tests"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        path = f"/workspaces/{workspace}/chat"
        first = client.post(path, json={"question": "First conversation", "new_conversation": True})
        assert first.status_code == 200
        result = json.loads(first.text.split("event: done\ndata: ")[-1])
        assert result["runtime_engine"] == "deepagents"
        key = result["conversation_id"]
        second = client.post(path, json={"question": "Independent conversation", "new_conversation": True})
        assert second.status_code == 200 and key not in second.text
        followup = client.post(path, json={"question": "Continue first", "conversation_id": key})
        assert followup.status_code == 200
        histories = [entry["history"] for entry in scripted.record]
        assert histories[:2] == [[], []]
        assert [message["content"] for message in histories[2]] == [
            "First conversation", "Reply to First conversation",
        ]
        assert client.get(path).json() == []
        assert client.post(path, json={"question": "Wrong context", "conversation_id": key, "project_id": "other"}).status_code == 422
        cookies = dict(client.cookies)

    with TestClient(create_app(db), cookies=cookies, headers={"Origin": ORIGIN}) as restarted:
        recent = restarted.get(f"/workspaces/{workspace}/conversations").json()
        assert {item["title"] for item in recent} == {"First conversation", "Independent conversation"}
        assert restarted.get(f"/workspaces/{workspace}/conversations/{key}").json()["title"] == "First conversation"
        saved = restarted.get(path, params={"conversation_id": key}).json()
        assert [message["content"] for message in saved if message["role"] == "user"] == ["First conversation", "Continue first"]
        other_workspace = restarted.post("/workspaces", json={"name": "Another workspace"}).json()["id"]
        assert restarted.put(f"/api/v1/workspaces/{other_workspace}/model", json={"provider": "local"}).status_code == 200
        assert restarted.get(f"/workspaces/{other_workspace}/chat", params={"conversation_id": key}).status_code == 404
        assert restarted.get(f"/workspaces/{other_workspace}/conversations/{key}").status_code == 404
