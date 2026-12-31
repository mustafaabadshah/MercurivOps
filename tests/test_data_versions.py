"""Data versions and training. Docker and DVC are stand-ins here; the rules and the GitHub proposal are real."""
import hashlib
import json
import subprocess

import pytest
from test_chat_plan_approval import CHAT, world  # noqa: F401 - pytest fixture

from foundation.execution.data_versions import POINTER, DataVersions, proposed_files
from foundation.execution.local_app import AppRunError
from foundation.store import GitHubProposalRecord

CSV = "a,b,flower\n1,2,x\n3,4,y\n"
RESULT = {"model": {"names": ["x", "y"], "coef": [[0.1, 0.2]], "intercept": [0.0]},
          "metrics": {"accuracy": 0.95, "rows": 2, "data_md5": "0" * 32}}


class FakeDvc:
    """``add`` keeps a copy of the data by its md5; ``checkout`` puts that copy back."""

    def __init__(self):
        self.cache = {}

    def __call__(self, command, cwd):
        args = command[1:]
        data = cwd / "data" / "data.csv"
        if args[0] == "init":
            (cwd / ".dvc").mkdir()
        elif args[0] == "add":
            md5 = hashlib.md5(data.read_bytes()).hexdigest()
            self.cache[md5] = data.read_bytes()
            (cwd / POINTER).write_text(f"outs:\n- md5: {md5}\n  path: data.csv\n", encoding="utf-8")
        else:
            md5 = (cwd / POINTER).read_text(encoding="utf-8").split("md5: ")[1].split()[0]
            data.write_bytes(self.cache[md5])
        return subprocess.CompletedProcess(command, 0, "", "")


class FakeApp:
    name = "mercurivops-app-test"

    def has(self, commit):
        return True

    def _docker(self, *args, **_more):
        self.commands = [*getattr(self, "commands", []), args]
        if args[0] == "rm":
            return subprocess.CompletedProcess(args, 0, "", "")
        assert "none" in args and "--cap-drop" in args  # no network, limited
        return subprocess.CompletedProcess(args, 0, json.dumps(RESULT) + "\n", "")


def _store(tmp_path, dvc=None):
    return DataVersions("k", run=dvc or FakeDvc(), tool=lambda: "dvc", root=tmp_path)


def test_going_back_restores_the_old_data_and_keeps_the_new(tmp_path):
    store = _store(tmp_path)
    store.prepare()
    store.data.write_text(CSV, encoding="utf-8")
    first = store.track()
    store.remember(first)
    store.data.write_text(CSV + "5,6,x\n", encoding="utf-8")
    second = store.track()
    store.remember(second)
    store.restore(first["md5"])
    assert store.data.read_text(encoding="utf-8") == CSV
    store.restore(second["md5"])
    assert store.data.read_text(encoding="utf-8").endswith("5,6,x\n")
    with pytest.raises(AppRunError):
        store.restore("f" * 32)


def test_a_training_that_takes_too_long_leaves_nothing_running(tmp_path):
    store, removed = _store(tmp_path), []
    store.prepare()
    store.data.write_text(CSV, encoding="utf-8")

    class SlowApp(FakeApp):
        def _docker(self, *args, **_more):
            if args[0] == "run":
                self.started = args[args.index("--name") + 1]
                raise AppRunError("Docker did not finish within 600 seconds.")
            removed.append(args[-1])

    app = SlowApp()
    with pytest.raises(AppRunError, match="did not finish"):
        store.train(app, "image")
    assert removed[-1] == app.started == "mercurivops-train-test"  # not an app name, so it never counts as an app


def test_only_an_app_with_a_train_function_is_changed_and_data_stays_out_of_git():
    with pytest.raises(AppRunError):
        proposed_files({"model.py": b"x = 1\n"}, "pointer", RESULT)
    files = {"model.py": b"def train():\n    pass\n", ".gitignore": b"*.pyc"}
    changed = proposed_files(files, "pointer\n", RESULT)
    assert changed[".gitignore"] == "*.pyc\n/data/data.csv\n"
    assert "data/data.csv" not in changed and changed[POINTER] == "pointer\n"
    again = {name: text.encode() for name, text in changed.items()}
    assert proposed_files(again, "pointer\n", RESULT) == {}


@pytest.fixture
def data(world, tmp_path, monkeypatch):  # noqa: F811
    dvc = FakeDvc()
    monkeypatch.setenv("MERCURIVOPS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("foundation.execution.data_versions.program", lambda: "dvc")
    monkeypatch.setattr(DataVersions.__init__, "__kwdefaults__", {"run": dvc, "tool": lambda: "dvc", "root": None})
    monkeypatch.setattr("foundation.execution.local_app.LocalApp.has", lambda self, commit: True)
    monkeypatch.setattr("foundation.execution.local_app.LocalApp._docker", FakeApp._docker.__get__(FakeApp()))
    world.harness.trees[world.head] = {"model.py": "def train():\n    pass\n"}
    return world


def test_training_prepares_one_change_in_the_chat_and_needs_data_first(data):
    url = f"/api/v1/workspaces/{data.wid}/projects/p/data"
    shown = data.client.get(url).json()
    assert shown["has_data"] is False
    asked = data.client.post(url + "/train", json={"conversation_id": CHAT})
    assert asked.status_code == 409 and "Put your data" in asked.json()["detail"]
    with open(shown["file"], "w", encoding="utf-8") as file:
        file.write(CSV)
    goal = f"/api/v1/workspaces/{data.wid}/conversations/{CHAT}/goal"
    assert data.client.get(goal).json() == {"goal": None}
    assert data.client.put(goal, json={"text": "track my data and train"}).json()["goal"]["trained"] is None
    for _ in range(2):  # the second replaces the first proposal
        asked = data.client.post(url + "/train", json={"conversation_id": CHAT})
        assert asked.status_code == 200, asked.text
        assert asked.json()["proposed"] and asked.json()["versions"][0]["accuracy"] == 0.95
    with data.app.state.database() as db:
        rows = list(db.query(GitHubProposalRecord))
        assert sorted(row.status for row in rows) == ["PROPOSED", "SUPERSEDED"]
    found = data.client.get(f"/api/v1/workspaces/{data.wid}/conversations/{CHAT}/change-proposals").json()
    # The saved goal notes which change training prepared, without the page doing anything.
    assert data.client.get(goal).json()["goal"]["trained"] == found["proposals"][0]["id"]
    paths = {item["path"] for item in found["proposals"][0]["files"]}
    assert {"model.json", "metrics.json", "train.py", POINTER} <= paths and "data/data.csv" not in paths
    with data.app.state.database() as db:
        db.query(GitHubProposalRecord).filter_by(status="PROPOSED").one().status = "EXECUTED"
        db.commit()
    asked = data.client.post(url + "/train", json={"conversation_id": CHAT})
    assert "already in a pull request" in asked.json()["detail"]
    with data.app.state.database() as db:
        assert sorted(row.status for row in db.query(GitHubProposalRecord)) == ["EXECUTED", "SUPERSEDED"]


def test_data_that_moved_since_training_is_noticed():
    from foundation.execution.data_versions import column_stats, drifted

    then = column_stats("a,b,answer\n1,10,x\n2,10,y\n3,10,x\n")
    assert drifted(then, column_stats("a,b,answer\n2,10,x\n1,10,y\n3,10,x\n")) == []
    [note] = drifted(then, column_stats("a,b,answer\n11,10,x\n12,10,y\n13,10,x\n"))
    assert note.startswith("a: average was 2")
