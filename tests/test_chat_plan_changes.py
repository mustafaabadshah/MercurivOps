"""An approved chat plan leads to exact changes, a second approval, and only then a pull request."""
import json

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from m41_uch_fixture import new_client, register
from pydantic import TypeAdapter, ValidationError
from test_chat_plan_approval import CHAT, DIGEST, _approve, _change, world  # noqa: F401 - pytest fixture

from foundation import plans
from foundation.agent_runtime.discovery import _PLAN_REQUEST
from foundation.agent_runtime.repository_intent import annotate_planning_evidence_status
from foundation.store import (
    AuditEvent,
    Conversation,
    GitHubOperationRecord,
    GitHubProposalRecord,
    Member,
    Plan,
    Project,
    ProjectSourceRecord,
    Repository,
)
from foundation.v3.github_engineering import LiveGitHubClient, StatefulGitHubHarness, prepare_github_change_proposal
from foundation.v3.plan_changes import (
    ChangeList,
    PlanChangeError,
    PlanFileChange,
    outside_plan,
    resolve_plan_files,
    shape_problems,
)

EDIT = [{"path": "app.py", "edits": [{"find_lines": ["debug=True"], "replace_lines": ["debug=False"]}]}]
STATE: dict = {}


class _Agent(BaseChatModel):
    """Calls propose_plan_changes once with STATE['args'], then answers."""
    tools: tuple[str, ...] = ()

    @property
    def _llm_type(self):
        return "scripted-fixture"

    def bind_tools(self, tools, **_kwargs):
        return self.model_copy(update={"tools": tuple(getattr(tool, "name", "") for tool in tools)})

    def _generate(self, messages, stop=None, run_manager=None, **_kwargs):
        if messages[-1].text.startswith("You check a code change"):
            STATE.setdefault("reviewed", []).append(messages[-1].text)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=STATE.get("review", "")))])
        start = max(i for i, item in enumerate(messages) if isinstance(item, HumanMessage))
        results = [item.text for item in messages[start + 1:] if isinstance(item, ToolMessage)]
        STATE.setdefault("offered", set()).update(self.tools)
        STATE["prompt"] = "\n".join(str(item.content) for item in messages if item.type == "system")
        if len(results) < STATE.get("calls", 1) and STATE.get("force", True):
            message = AIMessage(content="", tool_calls=[
                {"id": f"call-{len(messages)}", "name": STATE["tool"], "args": STATE["args"]}])
        else:
            STATE["results"] = results
            message = AIMessage(content="The changes are ready for your review.")
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.fixture
def chat(world, monkeypatch):  # noqa: F811
    STATE.clear()
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: _Agent())
    world.harness.trees[world.head]["app.py"] = "app.run(debug=True)\n"
    world.api = f"/api/v1/workspaces/{world.wid}"

    def send(changes=EDIT, *, digest=None, mode="execute", title="Turn off debug mode",
             question="Proceed with the approved plan.", tool="propose_plan_changes", args=None, conversation=CHAT, task="coding"):
        STATE.update(args=args or {"plan_digest": digest or world.digest, "title": title,
                                   "summary": "Debug mode exposes a console.", "changes": changes},
                     tool=tool, offered=set(), results=[])
        response = world.client.post(f"{world.api}/chat", json={
            "question": question, "conversation_id": conversation, "mode": mode,
            "task_type": task})
        assert response.status_code == 200, response.text
        return json.loads(STATE["results"][0]) if STATE["results"] and STATE["results"][0].startswith("{") else STATE["results"]

    world.send = send
    world.digest = "0" * 64
    return world


def _shown(env):
    response = env.client.get(f"{env.api}/conversations/{CHAT}/change-proposals")
    assert response.status_code == 200, response.text
    return response.json()["proposals"]


def _approval(env):
    return env.client.get(f"{env.api}/conversations/{CHAT}/change-proposals").json()["approval"]


def _untouched(env):
    return env.harness.pulls == {} and len(env.harness.branches) == 1


def _post(env, proposal, action, **body):
    return env.client.post(f"{env.api}/projects/p/github/proposals/{proposal['id']}/{action}", json=body)


def _execute(env, proposal):
    return _post(env, proposal, "execute", operation_id="op_chat_one", commit_message=proposal["title"],
                 pr_title=proposal["title"], pr_body=proposal["summary"])


def test_the_whole_journey_from_approved_plan_to_pull_request(chat):
    chat.digest = _approve(chat).json()["digest"]
    result = chat.send()
    assert result["status"] == "awaiting_user_approval" and result["written_to_github"] is False
    assert _untouched(chat)

    [proposal] = _shown(chat)
    assert (proposal["status"], proposal["plan_id"], proposal["outside_plan"]) == ("PROPOSED", "plan-1", [])
    [changed] = proposal["files"]
    assert "-app.run(debug=True)\n+app.run(debug=False)\n" in changed["diff"]

    # The plan approval alone never opens a pull request.
    assert _execute(chat, proposal).status_code == 409
    assert _untouched(chat)
    assert _post(chat, proposal, "approve").status_code == 200
    assert _untouched(chat)
    opened = _execute(chat, proposal)
    assert opened.status_code == 200, opened.text
    [pull] = chat.harness.pulls.values()
    assert (pull["title"], pull["head_branch"]) == ("Turn off debug mode", proposal["target_branch"])
    assert chat.harness.trees[pull["head_sha"]]["app.py"] == "app.run(debug=False)\n"
    [after] = _shown(chat)
    assert after["status"] == "EXECUTED" and after["pull"]["number"] == pull["pr_number"] and after["pull"]["verified"]

    # A repeated click returns the same pull request; the used changes cannot be approved again.
    assert _execute(chat, proposal).status_code == 200
    assert _post(chat, proposal, "approve").status_code == 409
    assert len(chat.harness.pulls) == 1
    with chat.app.state.database() as db:
        assert "github.proposal.create" in {row.action for row in db.query(AuditEvent)}


def test_a_change_that_breaks_a_file_is_not_saved(chat):
    chat.digest = _approve(chat).json()["digest"]
    broken = [{"path": "app.py", "edits": [{"find_lines": ["debug=True)"], "replace_lines": ["debug=False"]}]}]
    refused = chat.send(broken)
    assert refused["status"] == "blocked" and "'app.py' cannot be read" in refused["reason"]
    assert _shown(chat) == []


def test_what_the_check_finds_is_sent_back_once_and_then_shown_to_the_user(chat):
    chat.digest = _approve(chat).json()["digest"]
    STATE.update(review='Result: {"problems": ["The forced failure is still there."]}', calls=2)
    chat.send()
    first, second = [json.loads(item) for item in STATE["results"]]
    assert first["status"] == "blocked" and first["problems"] == ["The forced failure is still there."]
    assert second["status"] == "awaiting_user_approval" and second["unresolved_problems"] == first["problems"]
    assert "do not call this again" in second["next"]
    [proposal] = _shown(chat)
    assert proposal["review_checked"] is True and proposal["review_problems"] == first["problems"]
    assert "app.run(debug=False)" in STATE["reviewed"][0]


def test_failing_project_tests_are_sent_back_twice_and_then_shown_to_the_user(chat, monkeypatch):
    chat.digest = _approve(chat).json()["digest"]
    asked = []

    def test_change(_workspace, _project, _read, _base, changed, seconds):
        assert 0 < seconds <= 45
        asked.append(changed)
        return {"state": "TESTS_FAILED", "detail": detail}

    detail = "assert 2 == 1\nFAILED tests/test_old.py::test_home - assert 2 == 1"
    monkeypatch.setattr(chat.app.state.check_apps, "test_change", test_change)
    STATE["calls"] = 3
    chat.send()
    first, again, second = [json.loads(item) for item in STATE["results"]]
    assert first["status"] == again["status"] == "blocked" and first["problems"] == [detail]
    assert "were there before and passed: tests/test_old.py::test_home" in first["reason"]
    assert second["status"] == "awaiting_user_approval" and second["tests"] == "TESTS_FAILED"
    [proposal] = _shown(chat)
    assert proposal["tests"] == {"state": "TESTS_FAILED", "detail": detail}
    assert asked[0] == {"app.py": b"app.run(debug=False)\n"}


def test_a_clean_check_is_recorded_and_an_unreadable_answer_counts_as_not_checked(chat):
    chat.digest = _approve(chat).json()["digest"]
    STATE["review"] = '{"problems": []}'
    chat.send()
    [proposal] = _shown(chat)
    assert (proposal["review_checked"], proposal["review_problems"]) == (True, [])
    STATE["review"] = "Looks fine to me."
    chat.send()
    [proposal] = _shown(chat)
    assert proposal["review_checked"] is False


def test_without_an_approved_plan_the_tool_is_not_offered(chat):
    chat.send()
    assert "propose_plan_changes" not in STATE["offered"] and _shown(chat) == []


def test_an_order_needs_a_plan_but_a_question_about_deployment_does_not(chat):
    STATE["force"] = False
    chat.send(question="Describe the pages in the README as a list", mode="plan")
    assert "[The user orders a change" in STATE["prompt"]
    # The server's own guess calls this "plan" too, which once turned a good answer into a question back.
    chat.send(question="What architecture and tools did you use for the deployment plan?", mode="auto", task="auto")
    assert "[The user orders a change" not in STATE["prompt"]


def test_asking_again_in_plan_mode_saves_the_approved_changes(chat):
    chat.digest = _approve(chat).json()["digest"]
    again = "No file changes were saved. The plan is approved, so save its exact edits now, for every file it names."
    assert chat.send(question=again, mode="plan")["status"] == "awaiting_user_approval"
    assert "[The user orders a change" not in STATE["prompt"]


def test_ask_mode_and_an_expired_approval_do_not_offer_it(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send(mode="ask")
    assert "propose_plan_changes" not in STATE["offered"]
    with chat.app.state.database() as db:
        approved = db.get(Plan, "plan-1").approved_at
    _change(chat, Plan, "plan-1", approved_at=approved - plans.APPROVAL_TTL)
    chat.send()
    assert "propose_plan_changes" not in STATE["offered"] and _shown(chat) == []
    # The agent is told why, instead of guessing that it lacks a tool.
    assert "[Plan approval expired (authoritative)]" in STATE["prompt"]
    assert _approval(chat)["expired"] is True


def test_a_valid_approval_is_not_reported_as_expired(chat):
    chat.digest = _approve(chat).json()["digest"]
    assert _approval(chat)["expired"] is False
    chat.send()
    assert "Plan approval expired" not in STATE["prompt"]
    # Once the changes are saved they have their own approval, so the plan's running out no longer matters.
    assert _shown(chat) and _approval(chat) is None


def test_the_code_shown_in_chat_names_the_same_approved_plan(chat):
    chat.digest = _approve(chat).json()["digest"]
    # Models often repeat the code from their earlier reply instead of the one sent at approval.
    assert DIGEST != chat.digest
    assert chat.send(digest=DIGEST)["status"] == "awaiting_user_approval"
    assert [item["plan_id"] for item in _shown(chat)] == ["plan-1"] and _untouched(chat)


def test_another_digest_and_newer_commits_save_nothing(chat):
    chat.digest = _approve(chat).json()["digest"]
    refused = chat.send(digest="f" * 64)
    assert refused["status"] == "blocked" and refused["approved_plan_digests"] == [chat.digest]
    chat.harness.branches[chat.harness.default_branch] = "f" * 40
    assert "newer commits" in chat.send()["reason"]
    assert _shown(chat) == []


def test_a_wrong_edit_returns_the_real_file_and_a_newer_proposal_replaces_the_old(chat):
    chat.digest = _approve(chat).json()["digest"]
    failed = chat.send([{"path": "app.py", "edits": [{"find_lines": ["DEBUG"], "replace_lines": ["x"]}]}])
    assert failed["status"] == "blocked" and failed["current_text"] == "app.run(debug=True)\n"
    chat.send()
    [first] = _shown(chat)
    chat.send([*EDIT, {"path": "docs/notes.md", "new_file_lines": ["Debug is off."]}])
    [second] = _shown(chat)
    assert second["id"] != first["id"] and second["outside_plan"] == ["docs/notes.md"]
    assert _post(chat, first, "approve").status_code == 409
    assert _untouched(chat)


def test_expired_changes_viewers_and_other_accounts(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    with new_client(chat) as other:
        register(other, email="other@example.test", workspace_name="Other")
        assert other.get(f"{chat.api}/conversations/{CHAT}/change-proposals").status_code == 404
    _change(chat, Member, (chat.wid, chat.uid), role="viewer")
    assert _post(chat, proposal, "approve").status_code in {403, 404}
    _change(chat, Member, (chat.wid, chat.uid), role="owner")
    with chat.app.state.database() as db:
        row = db.get(GitHubProposalRecord, proposal["id"])
        row.proposal_json = json.dumps({**json.loads(row.proposal_json), "expires_at": 1})
        db.commit()
    assert _shown(chat)[0]["status"] == "EXPIRED"
    _post(chat, proposal, "approve")
    assert _execute(chat, proposal).status_code == 403 and _untouched(chat)


def test_a_revoked_repository_cannot_receive_the_pull_request(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    assert _post(chat, proposal, "approve").status_code == 200
    _change(chat, Repository, "r" * 32, revoked=True)
    assert _execute(chat, proposal).status_code == 403 and _untouched(chat)


def _resolve(changes, files):
    return resolve_plan_files([PlanFileChange.model_validate(item) for item in changes], files.get)


def test_edits_keep_windows_line_endings_and_refuse_anything_unclear():
    edit = {"path": "a.txt", "edits": [{"find_lines": ["one", "two"], "replace_lines": ["1", "2"]}]}
    assert _resolve([edit], {"a.txt": "one\r\ntwo\r\n"}) == {"a.txt": "1\r\n2\r\n"}
    for changes, files in [
        ([edit], {}), ([edit], {"a.txt": "one\ntwo\none\ntwo"}), ([edit, edit], {"a.txt": "one\ntwo"}), ([], {}),
        ([{"path": "a.txt", "new_file_lines": ["x"]}], {"a.txt": "one\ntwo\nthree\n"}),  # loses the whole file
        ([edit], {"a.txt": "one\ntwo\ufffd"}),
        ([{"path": "../a.txt", "new_file_lines": ["x"]}], {}),
    ]:
        with pytest.raises(ValueError):
            _resolve(changes, files)
    with pytest.raises(ValueError):
        PlanFileChange.model_validate({"path": "a.txt"})
    with pytest.raises(PlanChangeError) as refused:
        _resolve([{"path": "a.txt", "edits": [{"find_lines": ["zz"], "replace_lines": ["y"]}]}], {"a.txt": 'password = "hunter2hunter2"\n'})
    assert refused.value.current_text is None
    assert outside_plan(["src/app.py", "ci.yml"], "Edit app.py") == ["ci.yml"]


def test_call_forms_that_can_mean_only_one_thing_are_taken():
    edit = [{"find_lines": ["a"], "replace_lines": ["b"]}]
    for sent in ({"path": "a.py", "edits": edit, "new_file_lines": []}, {"file_path": "a.py", "edits": edit, "new_file_lines": None}):
        [change] = TypeAdapter(ChangeList).validate_python(sent)
        assert change.path == "a.py" and change.edits and change.new_file_lines is None
    for unclear in ({"edits": edit}, {"path": "a.py", "file": "b.py", "edits": edit}, {"path": "a.py", "edits": edit, "new_file_lines": ["x"]}):
        with pytest.raises(ValueError):
            TypeAdapter(ChangeList).validate_python([unclear])


def test_a_whole_file_is_taken_instead_of_edits_unless_it_loses_a_large_part():
    old = "one\r\ntwo\r\nthree\r\nfour\r\n"
    whole = {"path": "a.txt", "new_file_lines": ["one", "2", "three", "four", "five"]}
    assert _resolve([whole], {"a.txt": old}) == {"a.txt": "one\r\n2\r\nthree\r\nfour\r\nfive\r\n"}
    with pytest.raises(PlanChangeError, match="drop 2 of its 4"):
        _resolve([{"path": "a.txt", "new_file_lines": ["one", "two", "# rest unchanged"]}], {"a.txt": old})
    many = [f"line {n}" for n in range(90)]
    with pytest.raises(PlanChangeError, match="drop 30 of its 90"):  # cut off at the end
        _resolve([{"path": "a.txt", "new_file_lines": [*many[:60], "# ... rest unchanged"]}], {"a.txt": "\n".join(many) + "\n"})


def test_the_shown_diff_never_joins_lines_when_a_file_has_no_final_newline():
    harness = StatefulGitHubHarness(base_commit="b" * 40, initial_files={"a.txt": "old"})
    proposal = prepare_github_change_proposal(
        workspace_id="w", project_id="p", repository_id=harness.repository_id, repository_name=harness.full_name,
        installation_id=harness.installation_id, base_branch="main", base_commit="b" * 40, target_branch="x",
        proposed_files={"a.txt": "new"}, provider=harness)
    assert "\n-old\n\\ No newline at end of file\n+new\n" in proposal.files[0].diff


def test_a_file_github_will_not_return_is_never_treated_as_missing(monkeypatch):
    client = LiveGitHubClient()
    monkeypatch.setattr(client, "_repo_path", lambda *_args: ("token", "/repos/a/b", {}))
    reply = {"encoding": "none", "content": "", "size": 2_000_000}
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: reply)
    with pytest.raises(ValueError):
        client.read_file_pinned(1, 2, "big.txt", "c" * 40)
    reply["encoding"] = "base64"
    assert client.read_file_pinned(1, 2, "empty.txt", "c" * 40) == ""


def test_naming_a_file_returns_its_whole_text_so_an_exact_edit_can_be_written() -> None:
    from types import SimpleNamespace

    from foundation.agent_runtime.tool_adapter import _files_named_in

    script = "import flask\n" * 60 + "app.run(debug= True)\n"
    documents = [
        SimpleNamespace(path="app.py", text=script),
        SimpleNamespace(path="demo/app.py", text="other"),
        SimpleNamespace(path="big.py", text="x" * 9000),
        SimpleNamespace(path="secrets.py", text='password = "hunter2hunter2"'),
    ]

    assert _files_named_in("Read the file app.py.", documents) == {"app.py": script}
    assert _files_named_in("show /demo/app.py", documents) == {"demo/app.py": "other"}
    assert _files_named_in("debug=True", documents) == {}
    assert _files_named_in("secrets.py", documents) == {}


def test_a_long_file_gives_its_exact_start_and_end_so_text_can_be_added() -> None:
    from types import SimpleNamespace

    from foundation.agent_runtime.tool_adapter import _files_named_in

    readme = "".join(f"line {number}\n" for number in range(2000))
    shown = _files_named_in("README.md", [SimpleNamespace(path="README.md", text=readme)])["README.md"]
    assert shown.startswith("line 0\n") and shown.endswith("line 1998\nline 1999\n")
    assert "left out the middle" in shown and "line 1000\n" not in shown and len(shown) < 8000
    # Every shown line is a whole line of the file.
    assert all(not line or line.startswith(("line ", "[MercurivOps")) for line in shown.split("\n"))
    assert all(int(line.split()[1]) < 2000 for line in shown.split("\n") if line.startswith("line "))


def test_a_typed_follow_up_in_auto_mode_can_still_save_the_changes(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send(mode="auto")
    assert "propose_plan_changes" in STATE["offered"] and len(_shown(chat)) == 1
    assert chat.harness.pulls == {}  # saved for review only


def test_a_workflow_change_without_permission_saves_nothing_and_says_why(chat, monkeypatch):
    chat.digest = _approve(chat).json()["digest"]
    monkeypatch.setattr(chat.harness, "workflow_permission_problem", lambda files: "No workflow access.", raising=False)

    result = chat.send()

    assert result["status"] == "blocked" and "No workflow access." in result["reason"]
    assert _shown(chat) == []


def test_an_approved_plan_is_not_drafted_a_second_time(chat):
    asks = "Proceed with the execution plan."  # names a plan without asking for a new one
    chat.send(question=asks)
    assert "draft_governed_plan" in STATE["offered"]
    chat.digest = _approve(chat).json()["digest"]
    chat.send(question=asks)
    assert "propose_plan_changes" in STATE["offered"] and "draft_governed_plan" not in STATE["offered"]
    # The changes are saved now, so the next request may plan again.
    chat.send(question=asks)
    assert "draft_governed_plan" in STATE["offered"]


def test_asking_for_another_plan_still_works_after_approval(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send(mode="auto", question="Draft a different plan instead.")
    assert "draft_governed_plan" in STATE["offered"]


def test_a_second_plan_the_model_drafts_anyway_is_refused(chat):
    chat.digest = _approve(chat).json()["digest"]
    with chat.app.state.database() as db:
        before = db.query(Plan).count()

    result = chat.send(tool="draft_governed_plan", args={"objective": "Turn off debug", "steps_summary": "Set debug=False in app.py"})

    assert result.get("approved_plan_digests") == [chat.digest], result
    with chat.app.state.database() as db:
        assert db.query(Plan).count() == before


def test_the_status_line_says_what_happened_after_approval():
    note = annotate_planning_evidence_status(
        "Done.", intent="repository_investigation", has_snapshot_evidence=True, has_tool_receipts=True,
        has_drafted_plan=False, plan_awaiting_changes=True)
    assert "changes not saved yet" in note and "No plan has been registered" not in note
    saved = annotate_planning_evidence_status(
        "Done.", intent="repository_investigation", has_snapshot_evidence=True, has_tool_receipts=True,
        has_drafted_plan=False, plan_awaiting_changes=True, changes_saved=True)
    assert "Changes saved for your review" in saved


@pytest.mark.parametrize("asked", ["Make a plan for this one change so I can approve it.",
                                   "Prepare a short plan first", "Write me a plan", "Create a plan"])
def test_everyday_ways_of_asking_for_a_plan_are_recognised(asked):
    assert _PLAN_REQUEST.search(asked)


def test_a_forgotten_list_end_is_repaired_and_cut_off_text_is_not():
    changes = TypeAdapter(ChangeList)
    whole = [{"path": "a.py", "edits": [{"find_lines": ["x = {}"], "replace_lines": ["x = {\"a]\": 1}"]}]},
             {"path": "b.txt", "new_file_lines": ["b"]}]
    text = json.dumps(whole)
    broken = text.replace('1}"]}]}, {', '1}"}]}, {')
    assert broken != text and [item.model_dump() for item in changes.validate_python(broken)] == [
        item.model_dump() for item in changes.validate_python(whole)]
    unclosed = text.replace('1}"]}]}, {', '1}"]}, {')
    assert unclosed != text and changes.validate_python(unclosed) == changes.validate_python(whole)
    with pytest.raises(ValidationError) as wrong:
        changes.validate_python(text[:-9])
    said = shape_problems(wrong.value)
    assert "Nothing was saved" in said and "b.txt" not in said


def test_lines_that_bring_their_own_line_break_do_not_become_double():
    """Seen live: a README table with an empty line after every row."""
    files = _resolve([{"path": "R.md", "edits": [{"find_lines": ["old\n"], "replace_lines": ["| a |\n", "| - |\n", "\n", "end"]}]},
                      {"path": "n.txt", "new_file_lines": ["x\n", "y\n"]}], {"R.md": "top\nold\n"})
    assert files == {"R.md": "top\n| a |\n| - |\n\nend\n", "n.txt": "x\ny\n"}


def test_new_file_lines_become_the_whole_file():
    lines = ["FROM python:3.12-slim", "", "EXPOSE 8080"]
    files = _resolve([{"path": "Dockerfile", "new_file_lines": lines}], {})
    assert files == {"Dockerfile": "FROM python:3.12-slim\n\nEXPOSE 8080\n"}
    # A single multi-line string is no longer accepted: it is the shape that arrived cut off.
    with pytest.raises(ValueError):
        PlanFileChange.model_validate({"path": "Dockerfile", "new_file_content": "FROM x\nEXPOSE 1\n"})


def test_changes_sent_as_json_text_are_read_and_other_text_is_refused():
    changes = TypeAdapter(ChangeList)
    [change] = changes.validate_python(json.dumps([{"path": "a.txt", "new_file_lines": ["x"]}]))
    assert change.new_file_content == "x\n"
    with pytest.raises(ValueError):
        changes.validate_python("[{'path': 'a.txt'")
    # Seen live: the last ']' was missing, and every edit carried the file's own field, left empty.
    sent = '[{"path": "a.txt", "edits": [{"find_lines": ["x}"], "replace_lines": ["y"], "new_file_lines": null}]}'
    [change] = changes.validate_python(sent)
    assert (change.edits[0].find, change.edits[0].replace) == ("x}", "y")
    for cut_off in (sent[:-1], sent[:-2], sent + ","):
        with pytest.raises(ValueError):
            changes.validate_python(cut_off)


def test_an_approval_counts_only_in_the_chat_where_it_was_given(chat):
    chat.digest = _approve(chat).json()["digest"]
    other = "e" * 32
    with chat.app.state.database() as db:
        db.add(Conversation(id=other, workspace_id=chat.wid, user_id=chat.uid, title="Other", updated_at=2,
                            project_id="p"))
        db.commit()
    chat.send(conversation=other, question="Save the changes now.")
    assert "propose_plan_changes" not in STATE["offered"]
    assert chat.client.get(f"{chat.api}/conversations/{other}/change-proposals").json()["proposals"] == []
    # The chat where the plan was approved can still save.
    assert chat.send()["status"] == "awaiting_user_approval"


def test_each_finished_step_is_saved_while_the_pull_request_is_still_opening(chat, monkeypatch):
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    assert proposal["steps"] == []
    assert _post(chat, proposal, "approve").status_code == 200
    saved, real = [], chat.harness.create_pull

    def create_pull(*args, **kwargs):
        with chat.app.state.database() as db:
            saved.extend(sorted(row.operation_type for row in db.query(GitHubOperationRecord)))
        return real(*args, **kwargs)

    monkeypatch.setattr(chat.harness, "create_pull", create_pull)
    assert _execute(chat, proposal).status_code == 200
    assert saved == ["github.branch.create", "github.commit.create"]
    assert _shown(chat)[0]["steps"] == ["branch", "commit", "pull"]


class _Broker:
    """The Open Connector calls that bring a project's copy up to GitHub's newest commit."""

    def __init__(self, env):
        self.env, self.reads, self.down, self.looks = env, [], False, 0

    def repository_now(self, *, user_id, full_name):
        self.looks += 1
        if self.down:
            raise RuntimeError("Open Connector proxy returned HTTP 502.")
        return {"commit": self.env.harness.branches[self.env.harness.default_branch], "pulls": []}

    def find_github_repository(self, *, user_id, full_name):
        if self.down:
            raise RuntimeError("Open Connector proxy returned HTTP 502.")
        harness = self.env.harness
        return {"installation_id": harness.installation_id, "github_id": harness.repository_id,
                "name": harness.full_name, "commit": harness.branches[harness.default_branch]}

    def read_repository_documents(self, *, user_id, full_name, commit, known=None):
        self.reads.append(commit)
        return [{"path": "app.py", "blob": "b2", "text": "app.run(debug=True)  # merged\n"}]


def _copy_commit(env):
    with env.app.state.database() as db:
        return db.get(ProjectSourceRecord, "s").commit_sha


def test_chat_reads_the_new_version_after_the_branch_moved(chat, monkeypatch):
    broker = _Broker(chat)
    monkeypatch.setattr("foundation.app.active_integration_broker", lambda: broker)
    chat.send(question="Make a plan for the next change.", mode="plan")
    assert broker.reads == []  # nothing moved, nothing is read again

    merged = "f" * 40
    chat.harness.trees[merged] = dict(chat.harness.trees[chat.head])
    chat.harness.branches[chat.harness.default_branch] = merged
    broker.down = True
    chat.send(question="Make a plan for the next change.", mode="plan")  # GitHub trouble never blocks the chat
    assert _copy_commit(chat) == chat.head

    broker.down = False
    chat.send(question="Make a plan for the next change.", mode="plan")
    assert _copy_commit(chat) == merged and broker.reads == [merged]

    chat.send(question="What does this project do?", mode="ask")
    looks = broker.looks
    chat.send(question="And how is it tested?", mode="ask")
    assert broker.looks == looks  # questions within a minute share one look at GitHub
    chat.send(question="Make a plan for the next change.", mode="plan")
    assert broker.looks > looks  # a change always starts from what GitHub has now
    with chat.app.state.database() as db:
        assert db.query(Project).count() == 1


def test_another_chats_change_to_the_same_file_is_pointed_out(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    assert proposal["overlaps"] == []
    with chat.app.state.database() as db:
        row = db.get(GitHubProposalRecord, proposal["id"])
        copy = {column.name: getattr(row, column.name) for column in GitHubProposalRecord.__table__.columns}
        copy.update(id="other-change", approval_digest=None, proposal_json=json.dumps(
            {**json.loads(row.proposal_json), "conversation_id": "another-chat", "title": "Add a route"}))
        db.add(GitHubProposalRecord(**copy))
        db.commit()
    [shown] = _shown(chat)
    assert shown["overlaps"] == [{"title": "Add a route", "files": ["app.py"], "pull": None}]


def test_a_newer_version_that_drops_a_file_is_questioned_and_then_shown(chat):
    chat.digest = _approve(chat).json()["digest"]
    chat.send([*EDIT, {"path": "docs/notes.md", "new_file_lines": ["Debug is off."]}])
    asked = chat.send()  # the same request again, without the second file
    assert asked["status"] == "blocked" and "docs/notes.md" in json.dumps(asked)
    [kept] = _shown(chat)
    assert [item["path"] for item in kept["files"]] == ["app.py", "docs/notes.md"]


def test_the_model_sees_how_the_project_is_tested_and_run():
    from types import SimpleNamespace as Doc

    from foundation.v3.plan_changes import project_sheet

    said = project_sheet([
        Doc(path="app.py", text='@app.route("/predict", methods=["POST"])\ndef predict(): ...\n'),
        Doc(path="web.py", text='elif url.path == "/model":\n'),
        Doc(path="tests/test_app.py", text="import sys\nfrom app import Handler\n\ndef test_home():\n    pass\n"),
        Doc(path="Dockerfile", text="FROM python:3.12-slim\nWORKDIR /app\nRUN pip install flask\nUSER bot\n"),
        Doc(path="README.md", text="hello")])
    for expected in ("app.py: /predict", "web.py: /model", "from app import Handler", "has: test_home", "USER bot"):
        assert expected in said, expected
    assert "pip install" not in said and "hello" not in said
    assert project_sheet([Doc(path="README.md", text="hello")]) == ""
