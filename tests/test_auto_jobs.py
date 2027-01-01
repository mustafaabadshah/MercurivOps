"""Auto-approve on the server: every decision, and that a job goes on without the page, after a restart, and only for its person."""
import inspect
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from foundation.agent_runtime.events import outlive_page
from foundation.routes.auto_jobs import AGAIN, install_auto_job_routes, next_step
from foundation.store import (
    AgentRun,
    AutoJobRecord,
    Base,
    ChatMessage,
    Conversation,
    Project,
    Session,
    User,
)
from tests.test_open_api import world  # noqa: F401

CHANGE = {"id": "c1", "status": "PROPOSED", "title": "Version 2", "commit": "a" * 40, "pull": {"number": 7}}
OPEN = {**CHANGE, "status": "EXECUTED"}
MERGED = {**OPEN, "merged": True, "merge_sha": "b" * 40}
NOW = 1000.0


def step(memory=None, **seen):
    return next_step({"now": NOW, **seen}, {"tries": 0} if memory is None else {"tries": 0, **memory})


def with_tests(state, **more):
    return {**CHANGE, "tests": {"state": state, "detail": "x", **more}}


def checks(verdict):
    return {"verdict": verdict, "reason": "r"}


STOPPED = {"state": "NOT_RUNNING", "commit": "", "detail": ""}
HEALTHY = {"state": "HEALTHY", "commit": "b" * 40, "detail": ""}
OLDER = {"state": "HEALTHY", "commit": "e" * 40, "detail": ""}
FAILED = {"change": OPEN, "checks": {"verdict": "FAILED", "reason": "\"test\" did not succeed."}}


@pytest.mark.parametrize("seen, memory, expected", [
    ({"busy": True, "change": CHANGE}, {}, "wait"),
    ({"plan": {"plan_id": "p"}}, {}, "approve-plan"),
    ({}, {}, "wait"),
    # The project's own tests come before the pull request.
    ({"change": CHANGE}, {}, "test-change"),
    ({"change": with_tests("RUNNING")}, {}, "wait"),
    ({"change": with_tests("TESTS_FAILED")}, {}, "fix"),
    ({"change": with_tests("TESTS_FAILED")}, {"tries": 3}, "you"),
    ({"change": with_tests("TESTS_PASSED", weak="test_a.py also passes without the change.")}, {}, "fix"),
    ({"change": with_tests("TESTS_PASSED", weak="test_a.py also passes without the change.")}, {"tries": 1}, "open"),  # asked for once only
    ({"change": with_tests("TESTS_PASSED")}, {}, "open"),
    ({"change": with_tests("NOT_RUN")}, {}, "open"),
    # What a person must read is left to the person.
    ({"change": {**CHANGE, "changes_workflows": True}}, {}, "you"),
    ({"change": {**CHANGE, "outside_plan": ["x.py"]}}, {}, "you"),
    ({"change": {**CHANGE, "review_problems": ["typo"]}}, {}, "fix"),
    ({"change": {**CHANGE, "review_problems": ["typo"]}}, {"tries": 3}, "you"),
    ({"change": {**CHANGE, "status": "EXECUTING"}}, {"opening": NOW - 10}, "wait"),
    ({"change": {**CHANGE, "status": "EXECUTING"}}, {"opening": NOW - 400}, "stop"),
    ({"change": {**CHANGE, "status": "EXPIRED"}}, {}, "stop"),
    # It never merges: passed, unrun or unreadable checks all end at the person.
    ({"change": OPEN}, {}, "wait"),
    ({"change": OPEN, "checks": checks("VERIFIED")}, {}, "you"),
    ({"change": OPEN, "checks": checks("INCOMPLETE")}, {}, "you"),
    ({"change": OPEN, "checks": checks("DRIFTED")}, {}, "you"),
    ({"change": OPEN, "checks": checks("NOT_RUN")}, {"seen": {"id": "c1", "at": NOW - 10}}, "wait"),
    ({"change": OPEN, "checks": checks("NOT_RUN")}, {"seen": {"id": "c1", "at": 0}}, "you"),
    ({"change": OPEN, "checks": checks("PENDING")}, {"seen": {"id": "c1", "at": NOW - 10}}, "wait"),
    ({"change": OPEN, "checks": checks("PENDING")}, {"seen": {"id": "c1", "at": NOW - 1201}}, "stop"),
    (FAILED, {}, "test"),
    ({**FAILED, "tests": {"state": "RUNNING", "detail": "", "commit": "a" * 40}}, {}, "wait"),
    (FAILED, {"tries": 3}, "stop"),
    ({"change": OPEN}, {"after": "c1"}, "again"),  # an answer that saved nothing is asked once more
    ({"change": OPEN}, {"after": "c1", "again": True}, "stop"),
    ({}, {"after": ""}, "again"),
    ({"change": MERGED}, {}, "wait"),
    ({"change": MERGED, "app": {**STOPPED, "state": "BUILDING"}}, {}, "wait"),
    ({"change": MERGED, "app": STOPPED}, {}, "run"),
    # A key is typed by the owner, never by Auto-approve.
    ({"change": MERGED, "app": STOPPED, "missing": ["OPENAI_API_KEY"]}, {}, "you"),
    ({"change": MERGED, "app": STOPPED}, {"ran": "b" * 40}, "fix"),
    ({"change": MERGED, "app": STOPPED}, {"tries": 3, "ran": "b" * 40}, "stop"),
    # The old version still answering is not the new one running.
    ({"change": MERGED, "app": OLDER}, {"ran": "b" * 40, "ran_commit": "b" * 40}, "fix"),
    # A newer merge on top of ours, which is what was started, counts.
    ({"change": MERGED, "app": OLDER}, {"ran": "b" * 40, "ran_commit": "e" * 40}, "done"),
    ({"change": MERGED, "app": HEALTHY, "slack": {"connected": True, "on": False}}, {}, "alerts"),
    ({"change": MERGED, "app": HEALTHY, "slack": {"connected": False, "on": False}}, {}, "done"),
])
def test_every_decision(seen, memory, expected):
    assert step(memory, **seen)["do"] == expected


def test_a_failed_check_sends_what_the_tests_said_and_slack_never_gets_it():
    found = step({"tries": 2}, **FAILED, tests={"state": "TESTS_FAILED", "detail": "assert 2 == 1", "commit": "a" * 40})
    assert found["do"] == "fix" and "assert 2 == 1" in found["request"]
    ended = step({"tries": 3}, change=with_tests("TESTS_FAILED"))
    assert ended["why"] == "the tests still fail"
    assert "x.py" not in step(change={**CHANGE, "outside_plan": ["x.py"]})["why"]


class Any_(BaseModel):
    model_config = {"extra": "allow"}


class Desk:
    """The buttons, a chat and a database. Each button only remembers that it was pressed."""

    def __init__(self, tmp_path):
        self.engine = create_engine(f"sqlite:///{(tmp_path / 'jobs.sqlite3').as_posix()}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        self.pressed, self.asked, self.told = [], [], []
        self.plans, self.change, self.verdict = [], None, "VERIFIED"
        self.app, self.halted, self.owner, self.approval = dict(STOPPED), False, True, {"expired": False}
        with self.factory.begin() as db:
            db.add(User(id="u", identity="email:u", label="u", password=""))
            db.flush()
            db.add_all([Session(id="s", user_id="u", expires=int(time.time()) + 600, auth_method="local", auth_version=0),
                        Project(id="p", workspace_id="w", name="Shop", updated_at=1, created_at=1)])
            db.flush()
            db.add(Conversation(id="c", workspace_id="w", user_id="u", project_id="p", title="Version 2", updated_at=1))
        self.start()

    def start(self):
        """A new server process: nothing but the database is left."""
        router, project = APIRouter(), "/workspaces/{workspace_id}/projects/{project_id}"
        chat = "/workspaces/{workspace_id}/conversations/{conversation_id}"

        def button(method, path, answer):
            name = path.rsplit("/", 1)[-1]

            def pressed(body: Any_ = None, **given):
                if method == "POST" and name != "merge-state":
                    self.pressed.append(name)
                return answer(body)
            pressed.__annotations__["body"] = Any_
            router.routes.append(SimpleNamespace(methods={method}, path=path, endpoint=pressed))

        def execute(_body):
            self.change.update(status="EXECUTED")

        def run(body):
            self.app = {"state": "HEALTHY", "commit": body.commit, "detail": ""}

        button("GET", chat + "/runs/{run_id}/events", lambda _body: {"drafted_plans": self.plans})
        button("GET", chat + "/change-proposals", lambda _body: {"proposals": [self.change] if self.change else []})
        button("POST", chat + "/runs/{run_id}/plans/{plan_id}/approve", lambda body: {"digest": body.digest})
        one = project + "/github/proposals/{proposal_id}"
        button("POST", one + "/merge-state", lambda _body: None)
        button("GET", one + "/verification", lambda _body: checks(self.verdict))
        button("POST", one + "/approve", lambda _body: self.change.update(status="APPROVED"))
        button("POST", one + "/execute", execute)
        button("POST", project + "/app-run/tests/change", lambda _body: self.change.update(tests={"state": "TESTS_PASSED", "detail": ""}))
        button("GET", project + "/app-run", lambda _body: self.app)
        button("GET", project + "/app-run/preview", lambda _body: {"commit": "b" * 40, "has_dockerfile": True})
        button("POST", project + "/app-run/run", run)
        button("GET", project + "/settings/needed", lambda _body: {"missing": []})
        button("GET", project + "/slack", lambda _body: {"state": "CONNECTED", "on": True})

        def owner_only(*_given):
            if not self.owner:
                raise HTTPException(404, "Workspace not found.")
            return "u"

        nothing = lambda *_given, **_more: None  # noqa: E731
        self.look = install_auto_job_routes(
            router, auth=nothing, get_db=nothing, session_factory=self.factory, authorize_owner=owner_only, conversation_of=nothing,
            membership=nothing, stopped=lambda *_given: self.halted, repo_of=lambda *_given: SimpleNamespace(commit="a" * 40),
            approval_of=lambda *_given: self.approval, methods={"local"}, chat=self.chat, chat_input=lambda **given: SimpleNamespace(**given),
            record_audit=nothing, alerts=SimpleNamespace(tell=lambda _workspace, text: self.told.append(text)))

    def chat(self, _workspace, body, session, _db):
        assert session.in_process and session.principal.user_id == "u"
        self.answered("COMPLETED", body.question)
        self.plans = []
        if body.mode == "execute":
            self.change = {**CHANGE, "id": f"c{len(self.asked)}", "merged": False}
        self.asked.append((body.mode, body.question))  # last, so a test that waits for it writes no record at the same moment
        yield ""

    def answered(self, status, question, at=None):
        with self.factory.begin() as db:
            number = db.query(AgentRun).count()
            db.add(AgentRun(id=f"r{number}", workspace_id="w", user_id="u", conversation_id="c", use_case_id="DX-01",
                            agent_role="software_engineer", autonomy_level="L0", status=status, summary="", created_at=at or int(time.time()) + number))
            db.add(ChatMessage(workspace_id="w", user_id="u", conversation_id="c", project_id="p", role="user", text=question))

    def turn_on(self, **memory):
        with self.factory.begin() as db:
            db.merge(AutoJobRecord(conversation_id="c", workspace_id="w", project_id="p", user_id="u", session_id="s", state="WORKING",
                                   said="", memory_json=json.dumps({"tries": 0, "old": "", **memory}), started_at=1, updated_at=1))

    def job(self):
        with self.factory() as db:
            return db.get(AutoJobRecord, "c")

    def until(self, done):
        for _ in range(200):
            self.look()
            time.sleep(0.02)
            if done(self.job()):
                return self.job()
        raise AssertionError(f"{self.job().state}: {self.job().said}")


@pytest.fixture
def desk(tmp_path):
    made = Desk(tmp_path)
    yield made
    time.sleep(0.05)
    made.engine.dispose()


def test_a_job_goes_from_the_plan_to_the_merge_and_after_it_runs_the_version(desk):
    desk.answered("COMPLETED", "Make /version return 2")
    desk.plans = [{"plan_id": "p1", "digest": "d", "status": "APPROVAL_REQUESTED", "base_commit": "a" * 40}]
    desk.turn_on()
    waits = desk.until(lambda job: job.state == "YOU")
    assert "Press “Merge pull request” for pull request 7" in waits.said
    assert desk.pressed == ["approve", "change", "approve", "execute"] and [mode for mode, _ in desk.asked] == ["execute"]
    for _ in range(5):  # it waits, and says so once
        desk.look()
        time.sleep(0.02)
    assert desk.told == ["Shop: Pull request 7 is ready to merge."]

    desk.start()  # a restart while it waits for the merge
    desk.change.update(merged=True, merge_sha="b" * 40)
    assert desk.until(lambda job: job.state == "DONE").said == "Finished: the new version started and answered."
    assert desk.pressed[4:] == ["run"] and desk.told[1:] == ["Shop: Finished, the new version runs."]


def test_an_answer_that_a_restart_cut_off_is_asked_for_again_twice_at_most(desk):
    desk.turn_on()
    desk.answered("ACTIVE", "Make /version return 2", at=int(time.time()) - 60)
    desk.until(lambda _job: desk.asked)
    assert desk.asked == [("plan", "Make /version return 2")]

    # The approval of a plan lasts 15 minutes. After that the plan is made again.
    desk.approval = {"expired": True}
    desk.answered("CANCELLED", "Approved plan p1 (digest d) by Auto-approve.")
    desk.until(lambda _job: len(desk.asked) == 2)
    assert desk.asked[1] == ("plan", AGAIN)

    desk.turn_on(cut=2)
    desk.answered("CANCELLED", "Make /version return 2")
    assert "cut off again" in desk.until(lambda job: job.state == "STOPPED").said and len(desk.asked) == 2


def test_an_answer_that_ended_before_the_switch_is_left_alone(desk):
    desk.answered("CANCELLED", "Make /version return 2")
    desk.turn_on(old="r0")
    desk.until(lambda job: job.said.startswith("Ask for a change"))
    assert not desk.asked


@pytest.mark.parametrize("end, said", [("sign_out", "Your sign-in ended"), ("role", "no longer an owner"), ("halt", "emergency stop")])
def test_it_stops_with_the_sign_in_the_role_and_the_emergency_stop(desk, end, said):
    desk.change = dict(CHANGE)
    desk.turn_on()
    if end == "sign_out":
        with desk.factory.begin() as db:
            db.delete(db.get(Session, "s"))
    desk.owner, desk.halted = end != "role", end == "halt"
    assert said in desk.until(lambda job: job.state == "STOPPED").said
    assert not desk.pressed and len(desk.told) == 1


def test_nothing_is_pressed_after_it_was_turned_off(desk):
    desk.change = dict(CHANGE)
    desk.turn_on()
    with desk.factory.begin() as db:
        db.get(AutoJobRecord, "c").state = "OFF"
    desk.look()
    time.sleep(0.05)
    assert not desk.pressed and desk.job().state == "OFF"


def test_a_closed_page_does_not_end_the_answer():
    seen = []

    def answer():
        for part in range(5):
            time.sleep(0.01)
            seen.append(part)
            yield part

    page = outlive_page(answer())
    assert next(page) == 0
    page.close()
    time.sleep(0.3)
    assert seen == [0, 1, 2, 3, 4] and list(outlive_page(iter("ab"))) == ["a", "b"]

    def broken():
        yield 1
        raise ValueError("model")

    page = outlive_page(broken())
    assert next(page) == 1
    with pytest.raises(ValueError, match="model"):
        next(page)


def test_the_switch_on_the_real_server_and_every_button_it_presses(world):  # noqa: F811
    page = world.owner.post(f"/api/v1/workspaces/{world.wid}/chat", json={
        "question": "Hello", "new_conversation": True, "project_id": world.project})
    chat = json.loads(page.text.split("event: conversation_saved\ndata: ")[1].split("\n")[0])["conversation_id"]
    switch = f"/api/v1/workspaces/{world.wid}/conversations/{chat}/auto-approve"
    assert world.owner.get(switch).json()["on"] is False
    assert world.owner.post(switch, json={"on": True}).json()["on"] is True
    [job] = world.owner.get(f"/api/v1/workspaces/{world.wid}/auto-jobs").json()
    assert (job["conversation_id"], job["state"], job["project"]) == (chat, "WORKING", "Shop")

    for _ in range(100):
        world.app.state.auto_jobs()
        time.sleep(0.05)
        if world.owner.get(switch).json()["said"]:
            break
    assert world.owner.get(switch).json()["said"] == "Ask for a change and I'll carry on from there."

    buttons = inspect.getclosurevars(inspect.getclosurevars(inspect.getclosurevars(
        world.app.state.auto_jobs).nonlocals["work"]).nonlocals["act"]).nonlocals["press"]
    known = inspect.getclosurevars(buttons).nonlocals["buttons"]
    project, one = "/workspaces/{workspace_id}/projects/{project_id}", "/github/proposals/{proposal_id}"
    for method, path, body in (
            ("POST", one + "/merge-state", None), ("GET", one + "/verification", None), ("POST", one + "/approve", {}),
            ("POST", one + "/execute", {"operation_id": "op_chat_1", "commit_message": "Version 2", "pr_title": "Version 2", "pr_body": "b"}),
            ("GET", "/app-run", None), ("GET", "/app-run/preview", None), ("POST", "/app-run/run", {"commit": "a" * 40, "create": True}),
            ("GET", "/app-run/tests", None), ("POST", "/app-run/tests", {"commit": "a" * 40}), ("POST", "/app-run/tests/change", {"proposal": "x"}),
            ("GET", "/app-run/terraform", None), ("POST", "/app-run/terraform/plan", {"commit": "a" * 40}),
            ("POST", "/app-run/terraform/apply", {"proposal": "tfap_" + "0" * 12, "digest": "d" * 64, "replaces": False}),
            ("GET", "/app-run/kubernetes", None), ("POST", "/app-run/kubernetes/plan", {"commit": "a" * 40}),
            ("POST", "/app-run/kubernetes/apply", {"digest": "d" * 64}), ("GET", "/settings/needed", None), ("GET", "/slack", None),
            ("POST", "/slack/alerts", {"on": True})):
        button = known[method, project + path]
        given = {"workspace_id": "w", "project_id": "p", "session": None, "db": None}
        if "{proposal_id}" in path:
            given["proposal_id"] = "x"
        if body is not None:
            given["body"] = button.__annotations__["body"](**body)
        inspect.signature(button).bind(**given)

    assert world.owner.post(switch, json={"on": False}).json()["on"] is False
    assert world.owner.get(f"/api/v1/workspaces/{world.wid}/auto-jobs").json() == []


def test_start_with_windows_writes_one_file_and_takes_it_away(world, tmp_path, monkeypatch):  # noqa: F811
    from foundation.routes import start_with_windows as switch

    there = tmp_path / "MercurivOps.cmd"
    monkeypatch.setattr(switch, "startup_file", lambda: there)
    monkeypatch.setattr(switch, "started_by_store_app", lambda: False)
    url = f"/api/v1/workspaces/{world.wid}/start-with-windows"
    if not world.owner.get(url).json()["possible"]:
        assert world.owner.put(url, json={"on": True}).status_code == 409
        return
    assert world.owner.get(url).json()["on"] is False
    assert world.owner.put(url, json={"on": True}).json()["on"] is True and world.owner.get(url).json()["on"] is True
    assert "start-local.ps1" in there.read_text(encoding="utf-8") and "-NoBrowser" in there.read_text(encoding="utf-8")
    assert world.owner.put(url, json={"on": False}).json()["on"] is False and not there.exists()
    # Inside another app's own copy of AppData the file would never start anything, so it is refused and not written.
    monkeypatch.setattr(switch, "started_by_store_app", lambda: True)
    assert world.owner.put(url, json={"on": True}).status_code == 409 and not there.exists()
