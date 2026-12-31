"""Two mistakes a model made in real changes are now sent back to it before the person sees them."""
import json
import re

from langchain_core.messages import AIMessage
from sqlalchemy import select

from foundation.store import AgentRun
from foundation.v3.change_review import _problems_in, review_changes, syntax_problems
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


def test_a_stand_in_for_a_whole_module_is_sent_back():
    """Seen live: it stayed in place for every other test of the run."""
    for line in ('sys.modules["app"] = fake', "sys.modules.update(fakes)", 'sys.modules.setdefault("app", fake)'):
        [problem] = syntax_problems({}, {"tests/test_a.py": f"import sys\nfake = fakes = {{}}\n{line}\n"})
        assert "sys.modules" in problem
    for path, line in (("tests/test_a.py", 'assert sys.modules["app"] == 1'), ("app.py", 'sys.modules["app"] = 1')):
        assert syntax_problems({}, {path: f"import sys\n{line}\n"}) == []


def test_a_normal_user_in_a_folder_of_root_is_sent_back():
    """Seen live: the app could not save the uploaded picture any more, and no GitHub check would have noticed."""
    recipe = "FROM python:3.10-slim\nWORKDIR /app\nRUN useradd appuser\n{}COPY --chown=appuser app.py .\nUSER {}\n"
    [problem] = syntax_problems({}, {"Dockerfile": recipe.format("", "appuser")})
    assert "RUN chown appuser /app" in problem
    for good in (recipe.format("RUN chown appuser /app\n", "appuser"), recipe.format("", "root")):
        assert syntax_problems({}, {"Dockerfile": good}) == []
    # A file that was already like this is not blamed on the change.
    old = recipe.format("", "appuser")
    assert syntax_problems({"Dockerfile": old}, {"Dockerfile": old + "EXPOSE 80\n"}) == []


def test_a_test_tool_in_what_the_live_app_installs_is_sent_back():
    [problem] = syntax_problems({"requirements-serve.txt": "joblib\n"}, {"requirements-serve.txt": "joblib\npytest\n"})
    assert "pytest does not belong there" in problem
    assert syntax_problems({}, {"requirements-dev.txt": "pytest\n", "requirements.txt": "joblib\n"}) == []
    assert syntax_problems({"requirements.txt": "pytest\n"}, {"requirements.txt": "pytest\njoblib\n"}) == []


def test_the_verdict_is_read_even_when_the_answer_quotes_code():
    assert _problems_in('The code `{"a": 1}` is fine.\n{"problems": ["one"]} Done {x}.') == ["one"]
    assert _problems_in('{"problems": []}') == []
    for unreadable in ("Looks fine.", '{"problems": "none"}', '{"problems": [1]}', '{"problems": ['):
        assert _problems_in(unreadable) is None


def test_the_second_check_asks_again_for_an_unreadable_answer_but_not_for_one_that_ran_out():
    """Seen live: the model used up its answer with thinking and wrote nothing."""
    class Model:
        def __init__(self, *answers):
            self.answers, self.limits = list(answers), []

        def invoke(self, _messages, max_tokens, config, reasoning_effort=None):
            assert config == {"tags": ["nostream"]}  # seen live: {"problems": []} stood in the answer on the screen
            self.limits.append(max_tokens)
            self.last = reasoning_effort
            text, ended = self.answers.pop(0)
            return AIMessage(content=text, response_metadata={"finish_reason": ended})

    def check(model):
        return review_changes(model, request="x", plan="y", files={"a.py": "x = 1\n"})

    again = Model(("Looks fine.", "stop"), ('{"problems": ["one"]}', "stop"))
    assert check(again) == ["one"] and min(again.limits) >= 8000
    # A second try with little thinking; when that also fails, the change is shown as not checked.
    cut = Model(("", "length"), ('{"problems": ["two"]}', "stop"))
    assert check(cut) == ["two"] and cut.last == "low"
    assert check(Model(("", "length"), ("", "length"))) is None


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


def test_a_folder_for_saved_files_has_to_be_kept():
    recipe = "FROM python:3.10-slim\nRUN useradd bot\nRUN mkdir -p /data && chown bot:bot /data\n{}USER bot\n"
    [said] = syntax_problems({}, {"Dockerfile": recipe.format("")})
    assert "VOLUME /data" in said
    assert not syntax_problems({}, {"Dockerfile": recipe.format("VOLUME /data\n")})
    assert not syntax_problems({}, {"Dockerfile": recipe.format('VOLUME ["/data"]\n')})
    assert not syntax_problems({}, {"Dockerfile": "FROM python:3.10-slim\nRUN mkdir -p /app/data /database\n"})


def test_the_second_look_can_compare_facts_with_the_unchanged_files():
    """Seen live: a README named an accuracy that no file of the project holds."""
    from types import SimpleNamespace as Doc

    asked = []
    model = Doc(invoke=lambda messages, max_tokens, config: asked.append(messages[0].content) or AIMessage(content='{"problems": []}'))
    review_changes(model, request="x", plan="y", files={"README.md": "Accuracy 0.9778"}, project=[
        Doc(path="metrics.json", text='{"accuracy": 0.9737}'), Doc(path="README.md", text="old text"),
        Doc(path="big.csv", text="1,2\n" * 9000)])
    assert "0.9737" in asked[0] and "old text" not in asked[0] and "big.csv" not in asked[0]


def test_the_line_for_postgres_in_the_rules_is_one_the_real_package_accepts():
    """Seen live: the rule put an option in the wrong place, the model copied it, and the app would not have started."""
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    from foundation.v3.plan_changes import SERVICES_RULES

    line = re.search(r"ConnectionPool\(url.*?\}\)", SERVICES_RULES)[0].replace("open=True", "open=False")
    pool = eval(line, {"ConnectionPool": ConnectionPool, "dict_row": dict_row, "url": "postgresql://nowhere"})
    assert pool.kwargs == {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}


def test_two_storage_packages_that_cannot_be_installed_together_are_caught():
    old = "langgraph==1.3.6\nlanggraph-checkpoint-sqlite==3.2.0\n"
    [problem] = syntax_problems({"requirements.txt": old}, {"requirements.txt": old + "langgraph-checkpoint-postgres==2.0.23\n"})
    assert "same number as langgraph-checkpoint-sqlite (3)" in problem
    for right in ("langgraph-checkpoint-postgres==3.3.1\n", "langgraph-checkpoint-postgres\n", "redis==8.2.1\n"):
        assert syntax_problems({"requirements.txt": old}, {"requirements.txt": old + right}) == [], right
