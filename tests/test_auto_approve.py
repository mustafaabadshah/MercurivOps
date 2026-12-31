"""Auto-approve leaves records that say so, and the local test run reports what really happened."""
import os
import threading
import time
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from foundation.execution import project_tests
from foundation.execution.local_app import AppRunError, LocalApp
from foundation.store import AuditEvent, GitHubProposalRecord
from foundation.v3.github_engineering import prepare_github_change_proposal
from tests.test_app_run import (  # noqa: F401
    _commit,
    _finish,
    _url,
    fake,
    world,
)


class App:
    """Stands in for Docker: remembers the calls and ends the test run with ``code``."""

    name = "mercurivops-app-abc"

    def __init__(self, code):
        self.code, self.calls, self.dockerfile = code, [], ""

    def has(self, commit):
        return True

    def _docker(self, *args, timeout=60.0, check=True):
        self.calls.append(args)
        if args[0] == "build":
            self.dockerfile = (Path(args[-1]) / "Dockerfile").read_text(encoding="utf-8")
        return CompletedProcess(args, self.code if args[0] == "run" else 0, "assert 2 == 1", "")


def test_a_failing_test_run_reports_its_output_and_runs_with_no_network():
    app = App(code=1)
    found = project_tests.run_tests(app, {"tests/test_a.py": b"", "requirements-dev.txt": b"pytest"}, "a" * 40)
    assert found["state"] == "TESTS_FAILED" and "assert 2 == 1" in found["detail"]
    [run] = [call for call in app.calls if call[0] == "run"]
    assert "--network" in run and run[run.index("--network") + 1] == "none" and "--memory" in run
    assert "-r requirements-dev.txt" in app.dockerfile
    assert app.calls[-1][0] == "rmi"


def test_no_tests_and_nothing_collected_are_not_run_never_passed():
    app = App(code=0)
    assert project_tests.run_tests(app, {"app.py": b""}, "a" * 40)["state"] == "NOT_RUN" and not app.calls
    assert project_tests.run_tests(App(code=5), {"test_a.py": b""}, "a" * 40)["state"] == "NOT_RUN"
    assert project_tests.run_tests(App(code=0), {"test_a.py": b""}, "a" * 40)["state"] == "TESTS_PASSED"


def test_an_automatic_approval_is_recorded_as_automatic(world, fake):  # noqa: F811
    first = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": first}))
    second = _commit(world, 2)
    _finish(world, world.client.post(_url(world, "/run?auto=1"), json={"commit": second}))
    with world.app.state.database() as db:
        details = [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve")
                   .order_by(AuditEvent.id)]
    assert details == ["owner_approved", "owner_approved (auto-approve)"]


def test_a_test_that_never_ends_is_stopped_and_counts_as_failed():
    class Stuck(App):
        said = "Timeout (0:01:00)!\n  File test_a.py line 3 in test_waits"

        def _docker(self, *args, timeout=60.0, check=True):
            if args[0] == "run":
                self.calls.append(args)
                raise AppRunError(f"Docker did not finish within {int(timeout)} seconds.")
            done = super()._docker(*args, timeout=timeout, check=check)
            if args[0] == "logs":
                done.stdout = self.said
            return done

    assert project_tests.run_tests(Stuck(code=0), {"test_a.py": b""}, "a" * 40, quick=True) is None
    app = Stuck(code=0)
    found = project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40)
    assert found["state"] == "TESTS_FAILED" and "did not finish within 4 minutes" in found["detail"]
    [run] = [call for call in app.calls if call[0] == "run"]
    name = run[run.index("--name") + 1]
    assert "line 3 in test_waits" in found["detail"]
    # Seen live: a test that failed long before the limit, one that was only slow to load, and one that never closes.
    app.said = "FAILED test_a.py::test_x - assert 2 == 1\n1 failed, 7 passed in 96.01s (0:01:36)"
    found_failed = project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40)
    assert found_failed["state"] == "TESTS_FAILED" and "did not finish" not in found_failed["detail"]
    app.said = ""
    assert project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40)["state"] == "NOT_RUN"
    app.said = "3 passed in 0.10s"
    assert project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40)["state"] == "TESTS_FAILED"
    # Removed after the time limit, not only before the run.
    assert app.calls.index(run) < len(app.calls) - 1 - app.calls[::-1].index(("rm", "--force", "--volumes", name))


def test_a_change_that_installs_something_is_not_run_before_it_is_read():
    for path in ("Dockerfile", "requirements.txt", "api/requirements-dev.txt", "pyproject.toml", "uv.lock"):
        app = App(code=0)
        found = project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40, {path: b"x"})
        assert found["state"] == "NOT_RUN" and path in found["detail"] and not app.calls


def test_a_dockerfile_that_installs_nothing_new_does_not_stop_the_tests():
    old = b"FROM python:3.12-slim\nRUN pip install flask\nRUN useradd bot\nUSER bot\nEXPOSE 80\n"
    kept = old.replace(b"USER", b"# saved\nRUN mkdir -p /data && \\\n    chown bot /data\nVOLUME /data\nUSER")
    assert project_tests.same_installs(old, kept) and not project_tests.same_installs(None, old)
    for line in (b"RUN pip install x", b"RUN mkdir /a && curl x", b"RUN mkdir $(id)", b"RUN chmod 1 a; id", b"COPY a b", b"ENV A=1"):
        assert not project_tests.same_installs(old, old + line + b"\n")
    app, files = App(code=0), {"Dockerfile": old, "app.py": b"1", "test_a.py": b""}
    assert project_tests.run_tests(app, files, "a" * 40, {"Dockerfile": kept, "app.py": b"2"})["state"] == "TESTS_PASSED"
    assert project_tests.run_tests(App(code=0), files, "a" * 40, {"Dockerfile": kept})["state"] == "NOT_RUN"


def _proposal(world):  # noqa: F811
    base = _commit(world, 1)
    world.harness.trees[base]["test_app.py"] = "def test_a():\n    assert True\n"
    ids = {"repository_id": world.harness.repository_id, "installation_id": world.harness.installation_id}
    prop = prepare_github_change_proposal(
        workspace_id=world.wid, project_id="p", repository_name="acme/app", **ids,
        base_branch="main", base_commit=base, proposed_files={"app.py": "changed = True\n"},
        provider=world.harness, target_branch="mercurivops/plan-x")
    with world.app.state.database() as db:
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=world.wid, project_id="p", **ids, base_commit=base, target_branch=prop.target_branch,
            proposal_digest=prop.proposal_digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_at=int(time.time())))
        db.commit()
    return base, prop.proposal_id


def test_a_prepared_change_is_tested_on_top_of_the_code_it_was_made_for(world, fake, monkeypatch):  # noqa: F811
    asked = []

    def run_tests(_app, files, commit, changed=None, quick=False):
        asked.append((commit, b"changed" in files["app.py"], changed))
        return {"state": "TESTS_FAILED", "detail": "assert 2 == 1"}

    monkeypatch.setattr(project_tests, "run_tests", run_tests)
    base, proposal = _proposal(world)
    started = world.client.post(_url(world, "/tests/change"), json={"proposal": proposal})
    assert started.status_code == 202, started.text
    for _ in range(100):
        found = world.client.post(_url(world, "/tests/change"), json={"proposal": proposal}).json()
        if found["state"] != "RUNNING":
            break
        time.sleep(0.1)
    assert found == {"state": "TESTS_FAILED", "detail": "assert 2 == 1"}
    # Asked again it answers from the first run, and the merged code itself stayed as it was.
    assert asked == [(base, False, {"app.py": b"changed = True\n"})]
    assert world.client.post(_url(world, "/tests/change"), json={"proposal": "ghp_other"}).status_code == 404


def test_a_change_is_not_blamed_for_tests_that_fail_without_it_too():
    """Seen live: a README change was "failed", because the test needs a model that only the image build makes."""
    class Output(App):
        def __init__(self, *outputs):
            super().__init__(code=1)
            self.outputs, self.recipes = list(outputs), []

        def _docker(self, *args, timeout=60.0, check=True):
            if args[0] == "build":
                self.recipes.append((Path(args[-1]) / "Dockerfile").read_text(encoding="utf-8"))
            done = super()._docker(*args, timeout=timeout, check=check)
            if args[0] == "run":
                done.stdout = self.outputs.pop(0)
            return done

    old, new = "FAILED test_a.py::test_old - no model\n", "FAILED test_a.py::test_new - assert 2 == 1\n"
    files, change = {"test_a.py": b""}, {"app.py": b"x"}
    same = Output(old, old)
    found = project_tests.run_tests(same, files, "a" * 40, change)
    assert found["state"] == "NOT_RUN" and "test_a.py::test_old" in found["detail"]
    # The image's own files come first, the source goes on top, and nothing runs after it is there.
    assert all(recipe.index("cp -r . /src/") < recipe.index("COPY src/ /src/") for recipe in same.recipes)
    assert all(recipe.rstrip().endswith("COPY src/ /src/") for recipe in same.recipes)

    for outputs in ((old + new, old), (new, "")):  # one new failure is enough, whatever failed before
        assert project_tests.run_tests(Output(*outputs), files, "a" * 40, change)["state"] == "TESTS_FAILED"
    assert project_tests.run_tests(Output(old), files, "a" * 40)["state"] == "TESTS_FAILED"  # no change to blame


def test_a_test_that_passes_without_the_change_too_is_named_as_weak():
    """Seen live: a new test read a list in the code and never opened the changed page."""
    class Codes(App):
        def __init__(self, *codes):
            super().__init__(code=0)
            self.codes, self.runs = list(codes), []

        def _docker(self, *args, timeout=60.0, check=True):
            if args[0] == "run":
                self.runs.append(args)
                self.code = self.codes.pop(0)
            return super()._docker(*args, timeout=timeout, check=check)

    files = {"app.py": b"old", "test_old.py": b""}
    change = {"app.py": b"new", "test_new.py": b""}
    weak = Codes(0, 0)
    found = project_tests.run_tests(weak, files, "a" * 40, change)
    assert found["state"] == "TESTS_PASSED" and "test_new.py also passes without the change" in found["weak"]
    assert "test_new.py" in weak.runs[1] and "test_new.py" not in weak.runs[0]  # only the new test on the old code
    assert "weak" not in project_tests.run_tests(Codes(0, 1), files, "a" * 40, change)
    for one_sided in ({"app.py": b"new"}, {"test_new.py": b""}):  # nothing to compare
        app = Codes(0)
        assert "weak" not in project_tests.run_tests(app, files, "a" * 40, one_sided) and len(app.runs) == 1


def test_a_change_to_documents_only_does_not_run_the_tests():
    app = App(code=0)
    found = project_tests.run_tests(app, {"test_a.py": b""}, "a" * 40, {"README.md": b"x"})
    assert found["state"] == "NOT_RUN" and "Only documents change" in found["detail"]


def test_tests_inside_a_chat_never_hold_it_longer_than_allowed(world, fake, monkeypatch):  # noqa: F811
    """Seen live: a slow download inside this step used up the whole answer."""
    checks = world.app.state.check_apps
    slow, ended = threading.Event(), threading.Event()

    def run_tests(*_args):
        slow.wait(20)
        ended.set()
        return {"state": "TESTS_PASSED", "detail": ""}

    monkeypatch.setattr(project_tests, "run_tests", run_tests)
    monkeypatch.setattr(LocalApp, "has", lambda *_: True)
    ask = lambda seconds: checks.test_change("w", "p", dict, "a" * 40, {"app.py": b"x"}, seconds)  # noqa: E731
    started = time.monotonic()
    assert ask(0.2) is None and time.monotonic() - started < 5
    assert ask(5) is None  # the first one still runs, and only one may
    slow.set()
    assert ended.wait(5)
    deadline = time.monotonic() + 5
    while (found := ask(5)) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert found == {"state": "TESTS_PASSED", "detail": ""}
    assert ask(0) is None


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_tests_find_packages_installed_for_the_apps_own_user():
    """`pip install --user` in a closed home folder. Before the fix every such project said "Tests: not run"."""
    app, commit = LocalApp("usertest"), "b" * 40
    files = {"Dockerfile": b"FROM python:3.11-slim\nWORKDIR /app\nRUN useradd --create-home appuser && chmod 700 /home/appuser\n"
                           b"USER appuser\nRUN pip install --no-cache-dir --user idna\nCOPY . .\n",
             "test_a.py": b"import idna\n\n\ndef test_it():\n    assert '.local' in idna.__file__\n"}
    try:
        assert project_tests.run_tests(app, files, commit)["state"] == "TESTS_PASSED"
    finally:
        app._docker("rmi", "--force", f"{app.name}:{commit}", check=False)
