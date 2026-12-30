"""Auto-approve leaves records that say so, and the local test run reports what really happened."""
from pathlib import Path
from subprocess import CompletedProcess

from foundation.execution import project_tests
from foundation.store import AuditEvent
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
    assert ("--network", "none") == run[2:4] and "--memory" in run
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
