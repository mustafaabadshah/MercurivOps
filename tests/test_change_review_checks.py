"""Two mistakes a model made in real changes are now sent back to it before the person sees them."""
import json

from sqlalchemy import select

from foundation.store import AgentRun
from foundation.v3.change_review import syntax_problems
from tests.test_chat_plan_changes import _approve, chat, world  # noqa: F401

TABLE = "## Endpoints\n\n| Route | Returns |\n| --- | --- |\n| `/health` | OK |\n"

SERVER_TEST = """import threading
import unittest
from http.server import HTTPServer


class InfoTest(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), None)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        {cleanups}
"""


def _server_test(*cleanups):
    return SERVER_TEST.replace("{cleanups}", "\n        ".join(cleanups))


def test_a_sentence_straight_under_a_table_is_caught():
    joined = TABLE + "The build fails if accuracy is too low.\n"
    [problem] = syntax_problems({}, {"README.md": joined})
    assert "line 6" in problem and "empty line" in problem
    assert syntax_problems({}, {"README.md": TABLE + "\nThe build fails if accuracy is too low.\n"}) == []


def test_what_may_follow_a_table_is_left_alone():
    for after in ("## Next\n", "- a list\n", "```sh\nmake\n```\n", "a | b\n", ""):
        assert syntax_problems({}, {"README.md": TABLE + after}) == [], after
    assert syntax_problems({}, {"README.md": "```\n" + TABLE + "shown as written\n```\n"}) == []
    # A table that was already like this is not blamed on the change.
    old = TABLE + "Old sentence.\n"
    assert syntax_problems({"README.md": old}, {"README.md": old + "\nMore.\n"}) == []


def test_a_clean_up_order_that_never_ends_is_caught():
    hangs = _server_test("self.addCleanup(self.server.shutdown)", "self.addCleanup(self.thread.join)",
                         "self.addCleanup(self.server.server_close)")
    [problem] = syntax_problems({}, {"tests/test_info.py": hangs})
    assert "never ends" in problem


def test_a_clean_up_order_that_ends_is_left_alone():
    right = _server_test("self.addCleanup(self.server.server_close)", "self.addCleanup(self.thread.join)",
                         "self.addCleanup(self.server.shutdown)")
    limited = _server_test("self.addCleanup(self.server.shutdown)", "self.addCleanup(self.thread.join, 5)")
    assert syntax_problems({}, {"tests/test_info.py": right}) == []
    assert syntax_problems({}, {"tests/test_info.py": limited}) == []


def test_recovering_a_finished_run_without_a_reply_is_not_an_error(chat):  # noqa: F811
    """A finished document review stores pages, not a chat reply; asking to recover it used to fail."""
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    with chat.app.state.database() as db:
        run = db.scalar(select(AgentRun))
        run.result_json = json.dumps({"pages": []})
        db.commit()
        url = f"{chat.api}/conversations/{run.conversation_id}/runs/{run.id}/recover"
    response = chat.client.post(url)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "COMPLETED", "reply_available": False}
