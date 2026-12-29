"""One owner click merges the pull request the chat opened, and nothing else."""
from sqlalchemy import select

from foundation.integrations import openconnector_adapter as adapter
from foundation.store import AgentRun
from tests.test_chat_plan_changes import _approve, _execute, _post, _shown, chat, world  # noqa: F401


def test_the_proxy_allows_put_only_to_merge_a_pull_request(monkeypatch):
    import pytest

    monkeypatch.setattr(adapter, "_require_openconnector", lambda environ: None)
    monkeypatch.setattr(adapter, "_require_connection_id", lambda value: value)
    with pytest.raises(adapter.UnsupportedBrokerCapabilityError):
        adapter.openconnector_github_proxy(connection_id="c", user_id="u", method="PUT",
                                           endpoint="/repos/a/b/contents/app.py")
    with pytest.raises(adapter.UnsupportedBrokerCapabilityError):
        adapter.openconnector_github_proxy(connection_id="c", user_id="u", method="DELETE",
                                           endpoint="/repos/a/b/pulls/1/merge")


def test_only_the_approved_commit_is_merged_and_only_after_the_click(chat):  # noqa: F811
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    url = f"{chat.api}/projects/p/github/proposals/{proposal['id']}"
    assert _post(chat, proposal, "approve").status_code == 200
    opened = _execute(chat, proposal)
    assert opened.status_code == 200, opened.text
    [after] = _shown(chat)
    head, merges = after["commit"], []
    pull = {"number": after["pull"]["number"], "state": "open", "merged": False,
            "head": {"sha": head}, "base": {"ref": after["base_branch"]}}
    checks = {"state": "pending"}
    chat.harness.read_pull = lambda *_: dict(pull)
    chat.harness.ci_status = lambda *_: checks
    chat.harness.has_workflows = lambda *_: True
    chat.harness.merge_pull = lambda *args: (merges.append(args[-1]), pull.update(merged=True))

    def merge(sha):
        return chat.client.post(f"{url}/merge", json={"head_sha": sha})

    assert merge("f" * 40).status_code == 409  # not the commit that was approved
    assert merge(head).status_code == 409  # checks still running
    pull["head"] = {"sha": "e" * 40}
    checks["state"] = "success"
    assert merge(head).status_code == 409  # someone pushed to the branch
    assert merges == [] and _shown(chat)[0]["merged"] is False
    pull["head"] = {"sha": head}
    checks["state"] = "none"
    assert merge(head).status_code == 409  # the repository has checks that have not started
    assert chat.client.post(f"{url}/merge-state").json() == {"merged": False}
    checks["state"] = "success"
    done = merge(head)
    assert done.status_code == 200, done.text
    assert merges == [head] and _shown(chat)[0]["merged"] is True


def test_a_workflow_step_that_does_nothing_is_caught():
    from foundation.v3.change_review import syntax_problems

    broken = "on: [push]\njobs:\n  b:\n    runs-on: ubuntu-latest\n    steps:\n      - name: Set up Python\n      - uses: actions/setup-python@v5\n"
    [problem] = syntax_problems({}, {".github/workflows/ci.yml": broken})
    assert "Set up Python" in problem
    assert syntax_problems({}, {".github/workflows/ci.yml": broken.replace("      - uses", "        uses")}) == []


def test_plain_pytest_beside_a_tests_folder_is_caught():
    from foundation.v3.change_review import syntax_problems

    flow = "on: [push]\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest\n"
    files = {".github/workflows/ci.yml": flow, "tests/test_model.py": "from model import train\n"}
    [problem] = syntax_problems({}, files)
    assert "python -m pytest" in problem
    assert syntax_problems({}, {**files, ".github/workflows/ci.yml": flow.replace("pytest", "python -m pytest")}) == []


def test_a_pull_request_merged_on_github_is_noticed(chat):  # noqa: F811
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    assert _post(chat, proposal, "approve").status_code == 200
    assert _execute(chat, proposal).status_code == 200
    chat.harness.read_pull = lambda *_: {"merged": True, "merge_commit_sha": "a" * 40}
    assert _post(chat, proposal, "merge-state").json() == {"merged": True}
    assert _shown(chat)[0]["merged"] is True


def test_a_reply_nobody_is_working_on_is_not_shown_as_working(chat):  # noqa: F811
    """A page closed mid-reply could leave its run marked active for good."""
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    with chat.app.state.database() as db:
        run = db.scalar(select(AgentRun))
        run.status, run.created_at = "ACTIVE", 1
        db.commit()
        conversation, run_id = run.conversation_id, run.id
    url = f"{chat.api}/conversations/{conversation}/runs/{run_id}/events"
    assert chat.client.get(url).json()["status"] == "CANCELLED"


def test_a_test_that_needs_an_app_nobody_starts_is_flagged():
    from foundation.v3.change_review import syntax_problems

    calls = {"tests/test_app.py": 'import requests\n\n\ndef test_home():\n    requests.get("http://127.0.0.1:8080/")\n'}
    assert "nothing starts" in syntax_problems({}, calls)[0]
    starts = {"tests/test_app.py": "import subprocess\n" + calls["tests/test_app.py"]}
    assert syntax_problems({}, starts) == []
