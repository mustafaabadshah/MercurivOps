"""One sentence prepares a whole chatbot as a change to approve, and "done" needs a real answer from it."""
import base64
import io
import json

import httpx
import pytest
from pypdf import PdfWriter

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


def _put(env, files, number=9):
    commit = f"{number:040x}"
    env.harness.trees[commit] = files
    env.harness.branches[env.harness.default_branch] = commit
    return commit


def _paths(env, done):
    assert done.status_code == 200, done.text
    chat = done.json()["conversation"]["id"]
    [shown] = env.client.get(f"/api/v1/workspaces/{env.wid}/conversations/{chat}/change-proposals").json()["proposals"]
    return {item["path"] for item in shown["files"]}


def _document(name, text):
    return {"name": name, "data": base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()}


def test_documents_and_questions_become_one_change_and_nothing_else_is_touched(world):  # noqa: F811
    _put(world, chatbot.chatbot_files("Asha", "Help.", world.harness.default_branch))
    seen = world.client.get(_bot(world, "/change")).json()
    assert (seen["documents"], seen["old_program"], seen["public"]) == ([], False, False)
    done = world.client.post(_bot(world, "/change"), json={
        "documents": [_document("Price List (2026).txt", "Tea 40")], "questions": [{"ask": "Tea?", "must": ["40"]}]})
    assert _paths(world, done) == {"documents/price-list-2026.txt", "questions.json"}
    for bad in ([_document("a.docx", "x")], [_document("a.txt", b"\xff\xfe\x00")], [_document("a.txt", " ")],
                [_document("a.pdf", "not a pdf")], [_document("a b.txt", "x"), _document("a-b.txt", "y")]):
        refused = world.client.post(_bot(world, "/change"), json={"documents": bad})
        assert refused.status_code == 409, bad
    assert world.client.post(_bot(world, "/change"), json={"questions": [{"ask": "Tea?"}]}).status_code == 409


def test_a_pdf_without_text_is_refused_and_one_with_text_is_read(monkeypatch):
    empty = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(empty)
    with pytest.raises(ValueError, match="only pictures"):
        chatbot.document_text(chatbot.ChatbotDocument(**_document("scan.pdf", empty.getvalue())))
    monkeypatch.setattr("pypdf._page.PageObject.extract_text", lambda _page: "Tea 40")
    assert chatbot.document_text(chatbot.ChatbotDocument(**_document("Menu.PDF", empty.getvalue()))) == (
        "documents/menu.txt", "Tea 40\n")


def test_an_older_chatbot_is_updated_but_the_owners_own_work_is_never_replaced_silently(world):  # noqa: F811
    _empty(world)
    made = world.client.post(_bot(world, "/proposal"), json=ASK).json()["proposal_id"]
    with world.app.state.database() as db:
        row = db.get(chatbot.GitHubProposalRecord, made)
        old = json.loads(row.proposal_json)
        for item in old["files"]:
            if item["path"] == "app.py":
                item["content"] = "old = 1\n"
        row.status, row.proposal_json = "EXECUTED", json.dumps(old, separators=(",", ":"))
        db.commit()
    files = {item["path"]: item["content"] for item in old["files"] if item["path"] not in ("documents/README.md", "questions.json")}
    files |= {"facts.md": "We sell tea.\n"}
    _put(world, files)
    assert world.client.get(_bot(world, "/change")).json()["changed_by_you"] == []
    assert _paths(world, world.client.post(_bot(world, "/change"), json={"program": True})) == {
        "app.py", "documents/README.md", "questions.json"}

    _put(world, {**files, "app.py": "my own = 1\n"}, 10)
    assert world.client.get(_bot(world, "/change")).json()["changed_by_you"] == ["app.py"]
    new = {"documents": [_document("tea.txt", "Green")]}
    refused = world.client.post(_bot(world, "/change"), json=new)
    assert refused.status_code == 409 and "app.py" in refused.json()["detail"]
    assert "app.py" in _paths(world, world.client.post(_bot(world, "/change"), json={**new, "overwrite": True}))


def test_a_version_that_answers_wrongly_is_taken_back(world, fake, monkeypatch):  # noqa: F811
    said = ["We open at 9.", "I do not know."]
    monkeypatch.setattr(chatbot.httpx, "post", lambda *_a, **_k: httpx.Response(200, json={"answer": said[0]}))

    def version(number):
        commit = _commit(world, number)
        world.harness.trees[commit] |= {"instructions.md": "x", "questions.json": '[{"ask": "When?", "must": ["9"]}]'}
        return commit

    good = version(1)
    assert _finish(world, world.client.post(_url(world, "/run"), json={"commit": good}))["state"] == "HEALTHY"
    assert world.client.get(_bot(world)).json()["answered"] is True
    said.pop(0)
    after = _finish(world, world.client.post(_url(world, "/run"), json={"commit": version(2)}))
    assert after["state"] == "ROLLED_BACK" and after["commit"] == good
    assert 'does not say "9"' in after["detail"] and "do not know" not in after["detail"]


def test_a_missing_key_or_a_used_up_limit_says_nothing_about_the_version(monkeypatch):
    for status, answer in ((503, ("", 0)), (429, ("", 0)), (502, ('It did not answer "When?".', 0))):
        monkeypatch.setattr(chatbot.httpx, "post", lambda *_a, status=status, **_k: httpx.Response(status, json={"detail": "x"}))
        assert chatbot.ask_questions("http://127.0.0.1:1/", [chatbot.ChatbotTest(ask="When?", must=["9"])]) == answer
