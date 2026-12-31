"""One sentence prepares a whole chatbot as a change to approve, and "done" needs a real answer from it."""
import httpx
import pytest

from foundation.execution import app_settings
from foundation.routes import chatbot
from foundation.store import AuditEvent, ChatGoalRecord, ChatMessage
from tests.test_app_run import (  # noqa: F401
    _commit,
    _finish,
    _url,
    fake,
    world,
)

ASK = {"text": "Deploy a chatbot that answers questions about my company", "name": "Asha <b>",
       "purpose": "Answer questions about {{BRANCH}} my company."}


def _bot(env, tail=""):
    return _url(env, "").removesuffix("/app-run") + "/chatbot" + tail


def _empty(env):
    env.harness.trees[env.harness.branches[env.harness.default_branch]] = {"README.md": "# New\n"}


def test_one_sentence_in_a_new_chat_prepares_the_whole_chatbot(world):  # noqa: F811
    _empty(world)
    done = world.client.post(_bot(world, "/proposal"), json=ASK)
    assert done.status_code == 200, done.text
    chat = done.json()["conversation"]["id"]
    [shown] = world.client.get(f"/api/v1/workspaces/{world.wid}/conversations/{chat}/change-proposals").json()["proposals"]
    assert shown["status"] == "PROPOSED" and shown["changes_workflows"] is True
    assert {item["path"] for item in shown["files"]} == set(chatbot.FILES)
    assert world.harness.pulls == {}  # nothing is on GitHub yet
    with world.app.state.database() as db:
        assert db.get(ChatGoalRecord, chat).text == ASK["text"]
        assert [row.role for row in db.query(ChatMessage).filter(ChatMessage.conversation_id == chat)
                .order_by(ChatMessage.id)] == ["user", "assistant"]


def test_a_repository_with_its_own_app_is_never_overwritten(world):  # noqa: F811
    _commit(world, 1)
    refused = world.client.post(_bot(world, "/proposal"), json=ASK)
    assert refused.status_code == 409 and "Dockerfile, app.py" in refused.json()["detail"]
    with world.app.state.database() as db:
        assert db.query(ChatGoalRecord).count() == 0


def test_what_the_owner_typed_cannot_change_the_page_or_fill_other_places():
    files = chatbot.chatbot_files(ASK["name"], ASK["purpose"], "main")
    assert "Asha &lt;b&gt;" in files["page.html"] and "<b>" not in files["page.html"]
    assert "about {{BRANCH}} my company" in files["instructions.md"]
    assert not any("{{" in text for path, text in files.items() if path != "instructions.md" and not path.endswith(".yml"))
    assert '["main"]' in files[".github/workflows/chatbot-tests.yml"]
    with pytest.raises(ValueError):
        chatbot.chatbot_files("A", "B", 'main"]\nx: [')


def test_the_template_asks_for_exactly_the_keys_the_steps_ask_for():
    files = {path: text.encode() for path, text in chatbot.chatbot_files("A", "B", "main").items()}
    assert app_settings.needed(files) == sorted(chatbot.KEYS)


def test_done_needs_a_real_answer_from_the_version_that_runs(world, fake, monkeypatch):  # noqa: F811
    replies = [httpx.Response(503, json={"detail": "This chatbot still needs OPENAI_API_KEY."}),
               httpx.Response(200, json={"answer": " "}), httpx.Response(200, json={"answer": "We open at 9."})]
    monkeypatch.setattr(chatbot.httpx, "post", lambda *_a, **_k: replies.pop(0))
    question = {"question": "When do you open?"}
    assert world.client.post(_bot(world, "/ask"), json=question).status_code == 409  # nothing runs
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 1)}))
    refused = world.client.post(_bot(world, "/ask"), json=question)
    assert refused.status_code == 409 and "OPENAI_API_KEY" in refused.json()["detail"]
    assert world.client.post(_bot(world, "/ask"), json=question).status_code == 409
    assert world.client.get(_bot(world)).json()["answered"] is False

    assert world.client.post(_bot(world, "/ask"), json=question).json()["answer"] == "We open at 9."
    assert world.client.get(_bot(world)).json()["answered"] is True
    with world.app.state.database() as db:
        assert "We open" not in repr([row.detail for row in db.query(AuditEvent)])
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 2)}))
    assert world.client.get(_bot(world)).json()["answered"] is False


def test_what_the_app_saves_is_kept_outside_each_version(world, fake):  # noqa: F811
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 1)}))
    fake.volumes = {"/data": {}}
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 2)}))
    first, second = [call for call in fake.calls if call[0] == "run"]
    kept = f"{fake.name}-data:/data"
    assert kept not in first and kept in second
