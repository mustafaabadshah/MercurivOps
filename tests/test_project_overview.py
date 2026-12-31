"""The project timeline shows this project's records only, and each tool reports only its own work."""
import json
import re
import threading
import time
from pathlib import Path

from foundation.agent_runtime.runtime import SUPERVISOR_CORE_RULES
from foundation.execution import project_tests
from foundation.execution.data_versions import DataVersions
from foundation.routes.project_overview import (
    GUIDE,
    TOOL_LABELS,
    code_facts,
    correct_from_records,
    delivery_numbers,
    project_facts,
    projects_note,
    running_app_note,
    services_note,
    space_note,
)
from foundation.store import AuditEvent
from tests.test_app_run import (  # noqa: F401
    _commit,
    _finish,
    _url,
    fake,
    world,
)

ROOT = Path(__file__).resolve().parents[1]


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


def test_a_chat_without_a_project_knows_what_runs_in_each():
    said = projects_note([("me/shop", {"state": "HEALTHY", "url": "http://127.0.0.2:5/", "commit": "a" * 40, "incident": None}, "last 7 days: 2"),
                          ("me/ct", {"state": "STOPPED", "url": "", "commit": "b" * 40, "incident": {"reason": "It stopped (exit code 137)."}}, "last 7 days: 1"), ("me/x", None, "")])
    assert "me/shop: running at http://127.0.0.2:5/, version aaaaaaa; last 7 days: 2" in said and "me/ct: stopped by itself. Open problem: It stopped" in said
    assert "me/x: not known, Docker did not answer" in said and projects_note([]) == ""
    app = {"state": "HEALTHY", "url": "http://127.0.0.2:5/", "commit": "a" * 40, "can_go_back": True, "back_to": "b" * 40, "memory": 110 * 1024 ** 2}
    assert "uses 110 MB" in running_app_note(app, {}) and "returns to version bbbbbbb" in running_app_note(app, {})
    assert "the same code on the base system" in running_app_note({**app, "back_to": "a" * 40}, {})
    assert "GB free" in space_note() and "Never advise deleting backups" in space_note()


def test_down_time_and_versions_are_counted_from_all_records():
    """Seen live: three stops in one day were told as one stop of a minute."""
    day, now = 86400, 10 * 86400
    steps = [("app.watch.failed", "p", "", now - 9 * day), ("app.watch.resolved", "p", "", now - 8 * day),
             ("github.proposal.create", "c1", "", now - 7000), ("github.pull.merge", "c1", "", now - 5000),
             ("app.run.approve", "r@1", "", now - 4600), ("app.run.result", "r@1", "HEALTHY", now - 4000),
             ("app.run.result", "r@tests", "TESTS_FAILED", now - 3900),  # nothing was started: not a failed version
             ("app.watch.failed", "p", "", now - 3000), ("app.watch.failed", "p", "", now - 2990), ("app.watch.resolved", "p", "", now - 2900),
             ("app.run.approve", "r@2", "", now - 2000), ("app.run.result", "r@2", "ROLLED_BACK", now - 1900),
             ("app.watch.failed", "p", "", now - 60)]
    rows = [AuditEvent(action=a, target=t, detail=d, decision="allowed", recorded_at=at) for a, t, d, at in reversed(steps)]

    assert delivery_numbers(rows, 1, now) == {"days": 1, "live": 1, "failed": 1, "stops": 2, "down_seconds": 160, "down_now": True,
                                              "to_live_seconds": 3000}
    assert delivery_numbers(rows, 8.5, now)["down_seconds"] == 160 + day / 2  # only the part inside the time that was asked for
    assert delivery_numbers([], 7, now)["to_live_seconds"] is None


def test_chat_gets_the_merges_runs_and_tools_that_really_happened(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": commit}))
    base = _url(world, "").removesuffix("/app-run")
    project, repository = base.rsplit("/", 1)[1], world.client.get(base + "/timeline").json()["repository"]
    with world.app.state.database() as db:
        run = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").one()
        db.add(AuditEvent(workspace_id=run.workspace_id, actor_id="watcher", action="app.watch.failed", target=project,
                          decision="allowed", detail=f"{commit} The app stopped (exit code 137).", recorded_at=run.recorded_at))
        db.flush()
        change = {"status": "EXECUTED", "merged": True}
        still_open = [{"status": "EXECUTED", "merged": False, "title": f"Old {n}", "number": n, "merge_sha": ""} for n in range(20, 32)]
        said = project_facts(db, run.workspace_id, project, repository, run.actor_id, commit, [
            {**change, "title": "New page", "number": 3, "merge_sha": "f" * 40},
            {**change, "title": "Opening hours", "number": 2, "merge_sha": commit[:12]},
            {**change, "title": "First files", "number": 1, "merge_sha": "a" * 40},
            {"status": "PROPOSED", "merged": False, "title": "Prices", "number": None, "merge_sha": ""}, *still_open],
            [".github/workflows/ci.yml", "tests/test_app.py"], newest="d" * 40)
    # Seen live: six of 29 open pull requests were named as all of them, and "no tests" was said about a project with four.
    assert "not merged from here: 12. GitHub was not asked now" in said and "pull request 31: Old 31" in said
    with world.app.state.database() as db:
        asked = project_facts(db, run.workspace_id, project, repository, run.actor_id, commit, still_open, [],
                              [{"number": 31, "title": "Old 31", "opened": "2026-12-30"}, {"number": 1, "title": "By hand", "opened": "2026-12-01"}])
    assert "right now, none of them merged (2), newest first: 31 Old 31 (opened 2026-12-30); 1 By hand (opened 2026-12-01)" in asked
    assert "Opened per day: 2026-12-30: 1 (31); 2026-12-01: 1 (1)" in asked
    assert "pull request 31: Old 31: pull request open" in asked and "Old 20: closed on GitHub, not merged from here" in asked
    with world.app.state.database() as db:
        older = [{**change, "title": f"Merged {n}", "number": n, "merge_sha": ""} for n in range(40, 28, -1)]
        dropped = {"status": "CANCELLED", "merged": False, "title": "Dropped", "number": None, "merge_sha": ""}
        history = project_facts(db, run.workspace_id, project, repository, run.actor_id, commit, [*older, dropped], [], [])
    # Seen live: only the newest eight were given, and the chat said that an older merge never happened.
    assert "pull request 29: Merged 29: merged" in history and "1 older changes that were not merged are left out" in history
    assert "main branch that was read: ddddddd" in said and "Which one is not recorded" in said and "This is a chatbot" not in said
    assert "Files you can read here (2;" in said and "tests/test_app.py" in said
    assert f"The app failed (version {commit[:7]}): The app stopped (exit code 137)." in said
    assert "checks run on GitHub from .github/workflows/ci.yml" in said
    assert "wait for the user's approval: Prices" in said
    assert f"version {commit[:7]}. Recorded reason: The app stopped (exit code 137)." in said
    assert "pull request 3: New page: merged, not running yet" in said
    assert "pull request 2: Opening hours: merged, running now: it is the newest change" in said
    assert "pull request 1: First files: merged, part of the running version" in said
    assert "- Prices: waits for the user's approval" in said
    assert "Docker on this computer" in said and "Terraform" not in said.split("How a change")[0]
    assert f"The app is running and answering (version {commit[:7]}), MercurivOps" in said


def test_chat_gets_the_shape_of_the_data_but_never_its_rows(tmp_path):
    store = DataVersions("k", root=tmp_path)
    assert store.summary() == ""
    store.data.parent.mkdir(parents=True)
    text = "petal,flower\n1.25,setosa\n2.75,virginica\n"
    store.data.write_text(text, encoding="utf-8")
    assert store.summary().startswith("3 lines in 2 columns.") and "petal" not in store.summary()  # not trained yet
    trained = tmp_path / "k" / ".dvc" / "cache" / "files" / "md5" / "aa" / ("a" * 30)
    trained.parent.mkdir(parents=True)
    trained.write_text(text, encoding="utf-8")
    store.remember({"md5": "a" * 32, "pointer": ""})
    said = store.summary()
    assert said.startswith("2 rows with the columns petal, flower (") and str(store.data) in said
    assert "1.25" not in said and "setosa" not in said
    # Replaced by a file without column names: its first row is somebody's data.
    store.data.write_text("2027-01-05,ali@example.test,yes\n", encoding="utf-8")
    assert store.summary().startswith("1 lines in 3 columns.") and "ali" not in store.summary()
    store.data.write_text('a,"' + "x" * 200_000 + "\n1,2\n", encoding="utf-8")  # a quote that never ends
    assert store.summary() == ""


def test_chat_gets_the_web_framework_and_the_rows_behind_the_accuracy():
    from types import SimpleNamespace as Doc

    train = "from sklearn.model_selection import train_test_split\nparts = train_test_split(rows, list(names), {}random_state=0)\n"
    metrics = Doc(path="metrics.json", text='{"accuracy": 0.9737, "rows": 150}')
    server = Doc(path="app.py", text="import json\nfrom http.server import HTTPServer\n")
    said = code_facts([server, Doc(path="train.py", text=train.format("")), metrics, Doc(path="tests/test_app.py", text="import flask\n")])
    assert "app.py serves its pages with Python's own http.server" in said and "Flask" not in said
    assert "38 of the 150 rows. 0.9737 means 37 of 38 right" in said
    assert "30 of the 150 rows." in code_facts([Doc(path="train.py", text=train.format("test_size=0.2, ")), metrics])
    # What the files do not say is not worked out.
    for size, numbers in (("test_size=SIZE, ", metrics), ("", Doc(path="metrics.json", text="broken"))):
        assert "held back from training, not on all rows." in code_facts([Doc(path="train.py", text=train.format(size)), numbers])
    assert code_facts([Doc(path="README.md", text="import flask")]) == ""
    # Seen live: a page that only the README names was given as working, and the results file was called missing.
    server.text += "if url.path in ('/', '/health'):\n    pass\nelif path == '/model':\n    pass\n"
    said = code_facts([server, Doc(path="scores.json", text='{\n  "auc": 0.91\n}')])
    assert "Pages in the code of app.py: /, /health, /model." in said and 'scores.json: { "auc": 0.91 }' in said


def test_every_button_the_chat_names_is_on_the_page():
    pages = "".join(file.read_text(encoding="utf-8") for file in (ROOT / "apps/web/components").rglob("*.tsx"))
    names = set(re.findall(r"'([A-Z][\w -]+)'", GUIDE + SUPERVISOR_CORE_RULES + running_app_note({"url": "x", "commit": "c", "state": "HEALTHY"}, {})))
    assert {"Go back", "Share with teammates", "Documents and tests", "Settings and keys"} <= names
    assert not [name for name in names if not re.search(rf"[>\"`}}]\s*{name}\s*[<\"`{{]", pages)]


def test_the_chat_is_given_what_every_old_question_needs(world, fake, tmp_path):  # noqa: F811
    """Each fact that a wrong answer once missed is in the text the model gets, whatever the words of the question."""
    commit = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": commit}))
    base = _url(world, "").removesuffix("/app-run")
    project, repository = base.rsplit("/", 1)[1], world.client.get(base + "/timeline").json()["repository"]
    with world.app.state.database() as db:
        run = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").one()
        for action, target, detail in (("app.watch.failed", project, f"{commit} The app stopped (exit code 137)."),
                                       ("github.pull.merge", f"{project} change-2", "pull=2")):
            db.add(AuditEvent(workspace_id=run.workspace_id, actor_id=run.actor_id, action=action, target=target,
                              decision="allowed", detail=detail, recorded_at=run.recorded_at))
        db.flush()
        merged = {"status": "EXECUTED", "merged": True}
        facts = project_facts(db, run.workspace_id, project, repository, run.actor_id, commit, [
            {**merged, "id": "change-3", "title": "New page", "number": 3, "merge_sha": "f" * 40},
            {**merged, "id": f"{project} change-2", "title": "Opening hours", "number": 2, "merge_sha": commit[:12]},
            {**merged, "id": "change-1", "title": "First files", "number": 1, "merge_sha": "a" * 40}],
            ["facts.md", "instructions.md", "tests/test_app.py"], [], "d" * 40,
            "150 rows with the columns petal, flower (the last one is the answer). The file is on this computer: data.csv")
    app = {"url": "http://127.0.0.2:5000/", "commit": commit, "state": "HEALTHY", "terraform": True}
    tools = dict(zip(TOOL_LABELS, ({"state": "NOT_RUNNING"}, {"state": "RUNNING", "link": "http://127.0.0.1:5000"}), strict=True))
    beside = {"services": [{"id": "db", "name": "Postgres", "running": True, "memory": 5e7}, {"id": "cache", "name": "Redis", "running": True, "memory": None}],
              "backups": [{"name": "x", "at": 1.0, "size": 5}] * 7, "folder": "E:/backups"}
    given = "\n".join((SUPERVISOR_CORE_RULES, GUIDE, running_app_note(app, tools), services_note(beside), facts))
    questions = json.loads((ROOT / "docs/evaluations/chat_questions.json").read_text(encoding="utf-8"))
    assert len({item["id"] for item in questions}) == len(questions) >= 64
    assert re.search(r"Opening hours: merged \d\d \w{3} \d\d:\d\d by You, running now", given)
    assert re.search(r"is not counted\): \d\d \w{3}: 1 \(2\)", given)
    missing = [(item["id"], need) for item in questions for need in item.get("needs", []) if need not in given]
    # A question without a fact to look for says where its answer comes from, so none passes by having nothing to check.
    unclear = [item["id"] for item in questions if not item.get("needs") and item.get("from") not in ("files", "general")]
    assert (missing, unclear) == ([], [])


def test_an_answer_that_contradicts_the_records_is_corrected():
    facts = {"url": "http://127.0.0.1:5000/", "version": "c" * 40}
    seen_live = "I haven't deployed anything yet — the facts.md change is still waiting for your approval."
    fixed = correct_from_records(seen_live, waiting=False, **facts)
    assert "version ccccccc runs now at http://127.0.0.1:5000/" in fixed and "no file change is waiting" in fixed
    assert fixed.endswith(seen_live)
    assert "no file change" not in correct_from_records(seen_live, waiting=True, **facts)
    known = {"facts": "version ccccccc, version ddddddd\nis pull request 7 merged", "pulls": {17, 18}, "waiting": False, "stopped": ("Grafana",)}
    for wrong, said in (("Pull requests 17, 18 and 99 were merged.", "no record of pull request 99"),
                        ("Version `abcdef1` runs.", "no record of version abcdef1. Version ccccccc runs now"),
                        ("The version ddddddd is running.", "version ccccccc runs now, not ddddddd"),
                        ("See the charts. Grafana is running at its link.", "Grafana is stopped now")):
        assert said in correct_from_records(wrong, **known, **facts)
    for fine in ("Pull requests 17 and 18 were merged 2 days ago, PR 7 was not.", "Version ddddddd came before.", "Use version 2.0.",
                 "When Grafana is running, open its link.", "Grafana is not running.", "Pull requests 17 days old are fine."):
        assert correct_from_records(fine, **known, **facts) == fine
    for fine in ("It is deployed and running.", "If it is not running, press Run.", "This was not merged."):
        assert correct_from_records(fine, waiting=False, **facts) == fine
    assert correct_from_records("I have not deployed it.", url="", version="", waiting=True) == "I have not deployed it."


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
        said = project_facts(db, run.workspace_id, project, "", run.actor_id, "", [
            {"id": project, "status": "EXECUTED", "merged": True, "title": "Version page", "number": 11, "merge_sha": "a" * 40}])
        assert re.search(r"pull request 11: Version page: merged \d\d \w{3} \d\d:\d\d by You", said), said
    events = world.client.get(_url(world, "").removesuffix("/app-run") + "/timeline").json()["events"]
    [merge] = [item for item in events if item["what"] == "Pull request merged"]
    assert merge["link"].endswith("/pull/11")


def test_a_nearly_full_drive_is_named(world, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from foundation.routes import project_overview

    url = f"/api/v1/workspaces/{world.wid}/low-space"
    monkeypatch.setattr(project_overview.shutil, "disk_usage", lambda _path: SimpleNamespace(free=3 * 1024 ** 3))
    assert all(drive["free_gb"] == 3.0 for drive in world.client.get(url).json()["drives"])
    assert world.client.get(url).json()["drives"]
    monkeypatch.setattr(project_overview.shutil, "disk_usage", lambda _path: SimpleNamespace(free=6 * 1024 ** 3))
    assert world.client.get(url).json() == {"drives": []}
