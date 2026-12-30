"""The project timeline shows this project's records only, and each tool reports only its own work."""
import threading
import time

from foundation.execution import project_tests
from foundation.store import AuditEvent
from tests.test_app_run import (  # noqa: F401
    _commit,
    _finish,
    _url,
    fake,
    world,
)


def test_the_timeline_holds_this_projects_steps_and_says_who_pressed_them(world, fake):  # noqa: F811
    first = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": first}))
    second = _commit(world, 2)
    _finish(world, world.client.post(_url(world, "/run?auto=1"), json={"commit": second}))
    with world.app.state.database() as db:
        other = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").first()
        db.add(AuditEvent(workspace_id=other.workspace_id, actor_id=other.actor_id, action="app.run.approve",
                          target=f"someone/else@{'f' * 40}", decision="allowed", detail="owner_approved",
                          recorded_at=other.recorded_at))
        db.commit()

    found = world.client.get(_url(world, "").removesuffix("/app-run") + "/timeline")

    assert found.status_code == 200, found.text
    events = found.json()["events"]
    assert [(item["what"], item["who"], item["version"]) for item in reversed(events)] == [
        ("Run started", "You", first[:7]),
        ("The app is running and answering", "MercurivOps", first[:7]),
        ("Run started", "Auto-approve", second[:7]),
        ("The app is running and answering", "MercurivOps", second[:7]),
    ]


def test_running_the_tests_is_not_shown_as_the_app_starting(world, fake, monkeypatch):  # noqa: F811
    release = threading.Event()
    monkeypatch.setattr(project_tests, "run_tests",
                        lambda *_: release.wait(20) and {"state": "TESTS_PASSED", "detail": ""})
    commit = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": commit}))
    assert world.client.post(_url(world, "/tests"), json={"commit": commit}).status_code == 202

    assert world.client.get(_url(world)).json()["state"] == "HEALTHY"

    release.set()
    for _ in range(100):
        if world.client.get(_url(world, "/tests")).json()["state"] != "RUNNING":
            break
        time.sleep(0.1)
    assert world.client.get(_url(world, "/tests")).json()["state"] == "TESTS_PASSED"


def test_one_merge_recorded_twice_is_listed_once(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": commit}))
    project = _url(world, "").removesuffix("/app-run").rsplit("/", 1)[1]
    with world.app.state.database() as db:
        run = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").one()
        for detail in ("pull=11 head=abc", "pull=11 seen_on_github"):
            db.add(AuditEvent(workspace_id=run.workspace_id, actor_id=run.actor_id, action="github.pull.merge",
                              target=project, decision="allowed", detail=detail, recorded_at=run.recorded_at))
        db.commit()
    events = world.client.get(_url(world, "").removesuffix("/app-run") + "/timeline").json()["events"]
    [merge] = [item for item in events if item["what"] == "Pull request merged"]
    assert merge["link"].endswith("/pull/11")
