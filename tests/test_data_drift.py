"""What people send is compared with the training data. Docker is a stand-in; the real check is run live."""
import hashlib
import json
import subprocess

import pytest
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.data_drift import DAY, DataDrift
from foundation.execution.data_versions import DataVersions
from foundation.execution.local_app import AppRunError
from foundation.store import AuditEvent


class App:
    name = "mercurivops-app-abc"

    def current(self):
        return {"running": True}


class Docker:
    def __init__(self, said, volume=True):
        self.said, self.volume, self.commands = said, volume, []

    def __call__(self, arguments, timeout):
        self.commands.append(arguments)
        code = 1 if arguments[0] == "volume" and not self.volume else 0
        return subprocess.CompletedProcess(arguments, code, self.said if arguments[0] == "run" else "", "")


def _store(tmp_path):
    store = DataVersions("k", root=tmp_path)
    store.prepare()
    store.data.write_text("a,flower\n1,x\n", encoding="utf-8")
    store.remember({"md5": "a" * 32, "pointer": ""})
    return store


def _columns(changed):
    return json.dumps({"rows": 60, "enough": 30, "columns": [{"name": "petal", "changed": changed, "then": 1.2, "now": 4.5}]})


@pytest.mark.parametrize(("said", "volume", "state", "words"), [
    (_columns(False), True, "SAME", "looks the same"),
    (_columns(True), True, "CHANGED", "petal (average was 1.2, now 4.5)"),
    (json.dumps({"rows": 4, "enough": 30, "columns": []}), True, "NOT_ENOUGH", "4 of at least 30"),
    (json.dumps({"error": "missing"}), True, "NOT_READY", "does not save"),
    ("", False, "NOT_READY", "does not save")])
def test_each_result_is_said_in_plain_words_and_kept(tmp_path, said, volume, state, words):
    docker, store = Docker(said, volume), _store(tmp_path)
    clock = [5.0 * DAY]
    drift = DataDrift(run=docker, clock=lambda: clock[0])
    assert not drift.due(store)  # the first check is the owner's
    result = drift.check(App(), store)
    assert result["state"] == state and words in result["detail"]
    assert drift.last(store) == result and not drift.due(store)
    clock[0] += DAY
    assert drift.due(store)
    assert docker.commands[-1][0] == "volume" or docker.commands[-1][:2] == ["rm", "--force"]  # nothing stays running
    for command in docker.commands:
        if command[0] == "run":  # no internet, and both files can only be read
            assert command[command.index("--network") + 1] == "none"
            assert [part[-3:] for part in command if "/then/" in part or "/now" in part] == [":ro", ":ro"]


def test_a_strange_answer_or_no_training_is_an_error(tmp_path):
    with pytest.raises(AppRunError):
        DataDrift(run=Docker("not json")).check(App(), _store(tmp_path))
    with pytest.raises(AppRunError, match="Train the model"):
        DataDrift(run=Docker("")).check(App(), DataVersions("new", root=tmp_path))


def test_the_exact_training_file_is_used_while_dvc_has_it(tmp_path):
    store = _store(tmp_path)
    assert store.trained_on() == store.data
    kept = store.folder / ".dvc" / "cache" / "files" / "md5" / "aa" / ("a" * 30)
    kept.parent.mkdir(parents=True)
    kept.write_text("a,flower\n1,x\n", encoding="utf-8")
    assert store.trained_on() == kept


def test_the_owner_checks_by_button_and_it_is_recorded(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_DATA_DIR", str(tmp_path))
    url = f"/api/v1/workspaces/{world.wid}/projects/p/data/incoming"
    assert world.client.get(url).json() == {"trained": False, "last": None, "columns": []}
    refused = world.client.post(url + "/check")
    assert refused.status_code == 409 and "Train the model" in refused.json()["detail"]
    monkeypatch.setattr(DataDrift, "check", lambda *_a: {"state": "CHANGED", "detail": "The data has changed: petal.", "at": 1})
    assert world.client.post(url + "/check").json()["last"]["state"] == "CHANGED"
    with world.app.state.database() as db:
        assert [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "data.drift")] == ["The data has changed: petal."]


def test_the_daily_look_goes_on_after_one_project_fails(world, tmp_path, monkeypatch):  # noqa: F811
    from foundation.store import Project

    monkeypatch.setenv("MERCURIVOPS_DATA_DIR", str(tmp_path))
    with world.app.state.database() as db:
        first = db.get(Project, "p")
        db.add(Project(id="q", workspace_id=world.wid, name="second", constraints_json=first.constraints_json,
                       created_at=1, updated_at=1))
        db.commit()
    asked = []

    def check(_self, app, _store):
        asked.append(app.name)
        raise AppRunError("Docker did not answer.")

    monkeypatch.setattr("foundation.execution.local_app.LocalApp.current", lambda _self: {"running": True})
    monkeypatch.setattr(DataDrift, "check", check)
    for project in ("p", "q"):
        store = DataVersions(hashlib.sha256(f"{world.wid}:{project}".encode()).hexdigest()[:12])
        store.prepare()
        store.remember({"md5": "a" * 32, "pointer": ""})
        DataDrift(clock=lambda: 1.0).keep(store, {"state": "SAME", "detail": ""})
    world.app.state.watch_data()
    world.app.state.watch_data()  # not again before tomorrow
    assert len(set(asked)) == len(asked) == 2
    assert world.client.get(f"/api/v1/workspaces/{world.wid}/projects/q/data/incoming").json()["last"]["state"] == "FAILED"
