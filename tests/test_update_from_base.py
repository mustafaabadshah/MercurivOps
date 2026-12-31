"""A pull request that newer work clashes with is redone on the latest code and approved again."""
from foundation.v3.combine_changes import combine
from tests.test_chat_plan_changes import _approve, _execute, _post, _shown, chat, world  # noqa: F401


def test_edits_to_neighbouring_lines_are_combined():
    base = "def main():\n    load()\n    run(8080)\n"
    ours = "def main():\n    load()\n    run(PORT)\n"
    theirs = "def main():\n    run(8080)\n"
    assert combine(base, ours, theirs) == ("def main():\n    run(PORT)\n", False)


def test_additions_at_one_place_are_both_kept_and_flagged():
    assert combine("a\nb\n", "a\nours\nb\n", "a\ntheirs\nb\n") == ("a\nours\ntheirs\nb\n", True)


def test_an_import_both_sides_add_is_kept_once():
    assert combine("import os\n\nx = 1\n", "import os\nimport json\n\nx = 1\n", "import os\nimport json\nimport re\n\nx = 1\n") \
        == ("import os\nimport json\nimport re\n\nx = 1\n", True)


def test_two_edits_of_one_line_are_not_guessed():
    assert combine("port = 1\n", "port = 2\n", "port = 3\n") is None


def test_an_open_pull_request_is_redone_on_the_newest_main(chat):  # noqa: F811
    base = "app.run(debug=True)\n\n\ndef extra():\n    return 1\n"
    harness = chat.harness
    harness.trees[chat.head]["app.py"] = base
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [first] = _shown(chat)
    assert _post(chat, first, "approve").status_code == 200
    assert _execute(chat, first).status_code == 200

    assert _post(chat, first, "update").status_code == 409  # main has not moved
    newer = "f" * 40
    harness.trees[newer] = {**harness.trees[chat.head], "app.py": base.replace("return 1", "return 2")}
    harness.commits[newer] = {**harness.commits[chat.head], "sha": newer}
    harness.branches["main"] = newer

    done = _post(chat, first, "update")
    assert done.status_code == 200, done.text
    [second] = _shown(chat)
    assert second["id"] != first["id"] and second["status"] == "PROPOSED"
    [changed] = second["files"]
    assert "+app.run(debug=False)" in changed["diff"] and "return 1" not in changed["diff"]
    assert _post(chat, second, "approve").status_code == 200
    opened = _post(chat, second, "execute", operation_id="op_chat_two", commit_message="Turn off debug mode",
                   pr_title="Turn off debug mode", pr_body="Redone on the latest main.")
    assert opened.status_code == 200, opened.text
