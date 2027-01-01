"""Running a merged version: approval is bound to one commit, and a bad version returns to the previous one.

GitHub is the stateful harness. Docker is a fake here; ``test_real_docker_*`` uses the real one and is
skipped unless MERCURIVOPS_LIVE_DOCKER=1.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.audit_log import record_audit
from foundation.execution.app_server import server_problem
from foundation.execution.local_app import AppRunError, LocalApp, ServerApp, write_source
from foundation.routes import app_runs
from foundation.store import AuditEvent, IncidentRecord
from foundation.v3 import validation_contract
from services.local_agent import terminal_exec

SERVER = """import http.server, os


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/crash":
            print("RuntimeError: the total was never set", flush=True)
            os._exit(3)
        self.send_response({status})
        self.end_headers()
        self.wfile.write(b"{body}")


http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
"""
DOCKERFILE = 'FROM python:3.12-slim\nUSER 1000\nCOPY app.py /app.py\nEXPOSE 8080\nCMD ["python", "/app.py"]\n'


class FakeDocker:
    """Enough of the Docker CLI for one app: images with labels, and one container."""

    def __init__(self):
        self.images, self.container = {}, None
        self.calls, self.env, self.volumes = [], {}, {}
        self.name, self.started, self.exit_code, self.off = "", 0, 0, False

    def __call__(self, app, *args, timeout=60.0, check=True, env=None):
        self.calls.append(args)
        def done(out="", code=0):
            return subprocess.CompletedProcess(args, code, out, "Error: No such container" if code else "")

        if args[0] == "build":
            folder, image = args[-1], args[2]
            text = open(os.path.join(folder, "app.py"), encoding="utf-8").read()
            self.images[image] = {"Labels": {"mercurivops.commit": args[4].split("=")[1]},
                                  "ExposedPorts": {"8080/tcp": {}}, "Volumes": self.volumes, "healthy": "send_response(200)" in text}
        elif args[:2] == ("image", "ls"):
            return done("\n".join(self.images))
        elif args[:2] == ("image", "rm"):
            del self.images[args[2]]
        elif args[:2] == ("image", "inspect"):
            if args[2] not in self.images:
                return done(code=1)
            return done(json.dumps([{"Config": self.images[args[2]]}]))
        elif args[:2] == ("container", "inspect"):
            if not self.container or args[2] != self.name:
                return done(code=1)
            image, labels = self.container
            return done(json.dumps([{"Id": f"{self.started:012x}", "Config": {"Image": image, "Labels": labels,
                                                "Env": [f"{name}={value}" for name, value in self.env.items()]},
                                     "State": {"Running": not self.exit_code, "ExitCode": self.exit_code}}]))
        elif args[:2] == ("container", "ls"):
            if self.off:
                raise AppRunError("Docker is not running.")
            if "exited=255" in args and self.exit_code != 255:
                return done()
            return done(f"{self.name}\n" if self.container else "")
        elif args[0] == "logs":
            check = '172.17.0.1 - - [27/Dec/2026] "GET /health HTTP/1.1" 200 -\n'
            said = "".join(f"cannot sign in with {value}\n" for value in self.env.values())
            return done("ZeroDivisionError: division by zero\npassword=hunter2hunter2\n" + said + check * 40)
        elif args[0] == "run":
            labels = dict(args[i + 1].split("=", 1) for i, item in enumerate(args) if item == "--label")
            self.container, self.name, self.env = (args[-1], labels), args[3], dict(env or {})
            self.started, self.exit_code = self.started + 1, 0
        elif args[0] == "start":
            self.exit_code = 0
        elif args[0] == "rm":
            self.container = None
        return done()


@pytest.fixture
def no_images_left(monkeypatch):
    """The live tests' images carry a commit of zeros and one digit, which no real change has."""
    # The 7 minutes are for apps that load a model. This server answers in a second.
    monkeypatch.setitem(LocalApp.__init__.__kwdefaults__, "health_seconds", 30)
    yield
    ours = subprocess.run(["docker", "images", "--filter", "reference=mercurivops-app-*:" + "0" * 39 + "?",
                           "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True, check=True).stdout.split()
    if ours:
        subprocess.run(["docker", "rmi", *ours], capture_output=True, check=True)


def _commit(env, number, status=200):
    commit = f"{number:040x}"
    env.harness.trees[commit] = {"Dockerfile": DOCKERFILE, "app.py": SERVER.format(status=status, body=f"v{number}")}
    env.harness.branches[env.harness.default_branch] = commit
    return commit


def _url(env, tail=""):
    return f"/api/v1/workspaces/{env.wid}/projects/p/app-run{tail}"


def _finish(env, response):
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        state = env.client.get(_url(env)).json()
        if state["state"] != "BUILDING":
            return state
        time.sleep(0.2)
    raise AssertionError("still building")


def _run(env, commit):
    return _finish(env, env.client.post(_url(env, "/run"), json={"commit": commit}))


@pytest.fixture
def fake(monkeypatch):
    docker = FakeDocker()
    monkeypatch.setattr(LocalApp, "_docker", lambda app, *a, **k: docker(app, *a, **k))
    monkeypatch.setattr(LocalApp, "trouble", lambda app, port: "" if docker.images[docker.container[0]]["healthy"]
                        else "The app answers with error 500 on /health.")
    monkeypatch.setattr(app_runs, "_jobs", {})
    # The real wait is minutes long, for slow model libraries; the stand-in answers at once.
    monkeypatch.setitem(LocalApp.__init__.__kwdefaults__, "health_seconds", 3)
    return docker


def test_the_owner_reads_the_logs_in_order_and_without_secrets(world, fake, monkeypatch):  # noqa: F811
    _run(world, _commit(world, 1))
    docker = LocalApp._docker

    def logs(app, *args, **kwargs):
        if args[0] != "logs":
            return docker(app, *args, **kwargs)
        assert args[-1] == app.name and "--timestamps" in args
        out = '2027-01-01T02:00:03.1Z started\n2027-01-01T02:00:05.1Z "GET /health HTTP/1.1" 200 -\n2027-01-01T02:00:06.1Z \n'
        return subprocess.CompletedProcess(args, 0, out, "2027-01-01T02:00:04.1Z ValueError: password=hunter2hunter2\n")

    monkeypatch.setattr(LocalApp, "_docker", logs)
    found = world.client.get(_url(world, "/logs")).json()
    assert found["parts"] == ["app"] and [line["text"].split(":")[0] for line in found["lines"]] == ["started", "ValueError"]
    assert "hunter2" not in str(found) and found["lines"][0]["at"] == "2027-01-01T02:00:03.1Z"
    assert world.client.get(_url(world, "/logs?part=db")).json()["lines"] == []  # this app has none, so no other container is read
    assert world.client.get(_url(world, "/logs?part=other")).status_code == 422


def test_running_again_takes_the_newest_base_and_keeps_the_way_back(world, fake, monkeypatch):  # noqa: F811
    commit = _commit(world, 1)
    _run(world, commit)
    docker, offline = LocalApp._docker, []

    def build(app, *args, **kwargs):
        if args[0] == "build" and "--pull" in args and offline:
            raise AppRunError("ERROR: failed to do request: Head https://registry-1.docker.io: no such host")
        return docker(app, *args, **kwargs)

    monkeypatch.setattr(LocalApp, "_docker", build)
    _run(world, commit)
    seen = world.client.get(_url(world)).json()
    assert (seen["state"], seen["commit"], seen["can_go_back"]) == ("HEALTHY", commit, True)
    assert [call for call in fake.calls if call[0] == "build"][-1][-2] == "--pull"
    offline.append(True)
    _run(world, _commit(world, 2))  # no internet: the base image that is here is used
    assert world.client.get(_url(world)).json()["state"] == "HEALTHY"
    assert "--pull" not in [call for call in fake.calls if call[0] == "build"][-1]


def test_preview_names_the_exact_commit_and_builds_nothing(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    preview = world.client.get(_url(world, "/preview")).json()
    assert (preview["commit"], preview["has_dockerfile"]) == (commit, True)
    assert not fake.images and not fake.container


def test_a_bad_version_returns_to_the_previous_one_and_go_back_works(world, fake):  # noqa: F811
    first = _commit(world, 1)
    state = _run(world, first)
    assert (state["state"], state["commit"], state["can_go_back"]) == ("HEALTHY", first, False)
    url = state["url"]

    broken = _commit(world, 2, status=500)
    state = _run(world, broken)
    assert (state["state"], state["commit"], state["url"]) == ("ROLLED_BACK", first, url)
    assert state["failed_commit"] == broken
    with world.app.state.database() as db:  # the version that runs here failed somewhere else, for example on the server
        last = db.query(AuditEvent).filter(AuditEvent.action == "app.run.result").order_by(AuditEvent.id.desc()).first()
        record_audit(db, world.wid, "x", last.action, last.target.replace(broken, first), "allowed", "ROLLED_BACK")
        db.commit()
    assert world.client.get(_url(world)).json()["failed_commit"] == ""
    with world.app.state.database() as db:
        db.delete(db.query(AuditEvent).order_by(AuditEvent.id.desc()).first())
        db.commit()

    second = _commit(world, 3)
    state = _run(world, second)
    assert (state["state"], state["commit"], state["can_go_back"]) == ("HEALTHY", second, True)
    assert state["failed_commit"] == ""
    state = _finish(world, world.client.post(_url(world, "/go-back"), json={"commit": second}))
    assert (state["state"], state["commit"]) == ("HEALTHY", first)

    with world.app.state.database() as db:
        results = [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.run.result")
                   .order_by(AuditEvent.id)]
        approvals = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").count()
    assert approvals == 3 and results == ["HEALTHY", "ROLLED_BACK", "HEALTHY", "HEALTHY"]


def _incident(env):
    return env.client.get(_url(env)).json()["incident"]


def test_a_stopped_app_raises_one_incident_with_its_output_and_going_back_closes_it(world, fake):  # noqa: F811
    first = _commit(world, 1)
    _run(world, first)
    second = _commit(world, 2)
    _run(world, second)
    check = world.app.state.check_apps
    check()
    assert _incident(world) is None

    fake.exit_code = 3
    check()
    check()
    incident = _incident(world)
    assert incident["reason"] == "The app stopped (exit code 3)."
    assert "ZeroDivisionError" in incident["logs"] and "hunter2" not in incident["logs"]
    assert "GET /health" not in incident["logs"]
    assert world.client.get(_url(world)).json()["state"] == "STOPPED"
    with world.app.state.database() as db:
        assert db.query(IncidentRecord).count() == 1
    assert fake.container[0].endswith(second)  # the watcher changes nothing itself

    state = _finish(world, world.client.post(_url(world, "/go-back"), json={"commit": second}))
    assert (state["state"], state["commit"], state["incident"]) == ("HEALTHY", first, None)
    check()
    with world.app.state.database() as db:
        assert [row.status for row in db.query(IncidentRecord)] == ["resolved"]
        watched = [(row.action, row.actor_id) for row in db.query(AuditEvent)
                   .filter(AuditEvent.action.like("app.watch.%")).order_by(AuditEvent.id)]
    assert watched == [("app.watch.failed", "app-watch"), ("app.watch.resolved", "app-watch")]


def test_a_short_hiccup_is_not_a_failure_and_a_recovered_app_clears_its_alert(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    _run(world, commit)
    image, check = fake.images[fake.container[0]], world.app.state.check_apps
    image["healthy"] = False
    check()
    check()
    image["healthy"] = True
    check()
    image["healthy"] = False
    check()
    check()
    assert _incident(world) is None
    check()
    assert _incident(world)["reason"] == "The app answers with error 500 on /health."
    image["healthy"] = True
    check()
    assert _incident(world) is None


def test_docker_being_off_or_a_build_is_not_an_app_failure(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    _run(world, commit)
    fake.exit_code, fake.off = 1, True
    with pytest.raises(AppRunError):
        world.app.state.check_apps()
    fake.off = False
    key = fake.name.removeprefix("mercurivops-app-")
    app_runs._jobs[key] = {"state": "BUILDING"}
    world.app.state.check_apps()
    app_runs._jobs.pop(key)
    assert _incident(world) is None


def test_an_app_that_stopped_with_docker_is_started_again_once(world, fake):  # noqa: F811
    _run(world, _commit(world, 1))
    fake.exit_code, fake.off = 255, True
    with pytest.raises(AppRunError):
        world.app.state.check_apps()
    fake.off = False
    world.app.state.check_apps()
    assert fake.exit_code == 0 and ("start", fake.name) in fake.calls and _incident(world) is None
    with world.app.state.database() as db:
        assert db.query(AuditEvent).filter(AuditEvent.action == "app.watch.woken").count() == 1

    fake.exit_code = 255  # it ended by itself this time: that is a failure to show, not one to hide
    world.app.state.check_apps()
    assert fake.calls.count(("start", fake.name)) == 1 and _incident(world)


def test_a_server_that_stops_answering_raises_an_alert(world, fake, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "none"))
    _use_server(monkeypatch)
    commit = _commit(world, 1)
    assert world.client.post(_server(world, "/run"), json={"commit": commit}).status_code == 202
    deadline = time.monotonic() + 30
    while world.client.get(_server(world)).json()["state"] == "BUILDING" and time.monotonic() < deadline:
        time.sleep(0.05)
    check = world.app.state.check_server_apps
    check()

    def down(app, *a, **k):
        raise AppRunError("Docker could not be asked: ssh: connect timed out")

    monkeypatch.setattr(LocalApp, "_docker", down)
    for _ in range(4):
        with pytest.raises(AppRunError):
            check()
    seen = world.client.get(_server(world)).json()
    assert seen["state"] == "UNAVAILABLE" and seen["incident"]["reason"] == "The server cannot be reached."
    with world.app.state.database() as db:
        assert db.query(IncidentRecord).count() == 1
    monkeypatch.setattr(LocalApp, "_docker", lambda app, *a, **k: fake(app, *a, **k))
    check()
    assert world.client.get(_server(world)).json()["incident"] is None


def test_only_the_running_version_and_the_one_to_go_back_to_are_kept(world, fake):  # noqa: F811
    commits = [_commit(world, 1)]
    _run(world, commits[0])
    for number in (2, 3):
        commits.append(_commit(world, number))
        _run(world, commits[-1])
    assert sorted(image.rsplit(":", 1)[1] for image in fake.images) == sorted(commits[1:])


def _use_server(monkeypatch, host="ssh://ubuntu@203.0.113.10", url="https://app.example.com"):
    monkeypatch.setenv("MERCURIVOPS_APP_SERVER", host)
    monkeypatch.setenv("MERCURIVOPS_APP_SERVER_URL", url)


def _server(env, tail=""):
    return _url(env).replace("app-run", "app-run-server") + tail


def test_the_server_is_a_separate_place_with_its_own_approval(world, fake, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "none"))
    commit = _commit(world, 1)
    monkeypatch.delenv("MERCURIVOPS_APP_SERVER", raising=False)
    monkeypatch.delenv("MERCURIVOPS_APP_SERVER_URL", raising=False)
    refused = world.client.post(_server(world, "/run"), json={"commit": commit})
    assert (refused.status_code, refused.json()["detail"]) == (409, "No server is connected yet.")
    world.app.state.check_server_apps()  # nothing to watch, and no error

    _use_server(monkeypatch)
    assert world.client.post(_server(world, "/run"), json={"commit": commit}).status_code == 202
    deadline = time.monotonic() + 30
    while (state := world.client.get(_server(world)).json())["state"] == "BUILDING" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert (state["state"], state["url"]) == ("HEALTHY", "https://app.example.com/")
    assert fake.container[1]["mercurivops.port"] == str(ServerApp.PORT)
    assert world.client.get(_url(world)).json()["state"] == "NOT_RUNNING"

    fake.exit_code = 1
    world.app.state.check_server_apps()
    assert world.client.get(_server(world)).json()["incident"]["reason"] == "The app stopped (exit code 1)."
    assert _incident(world) is None


def test_one_server_holds_one_project(fake):
    fake.container, fake.name = ("x", {}), "mercurivops-app-other"
    fake.images["img"] = {"ExposedPorts": {"8080/tcp": {}}, "Labels": {}, "healthy": True}
    app = ServerApp("mine", docker_host="ssh://ubuntu@203.0.113.10", url="https://app.example.com")
    with pytest.raises(AppRunError, match="another project"):
        app.deploy("img")
    assert fake.name == "mercurivops-app-other" and fake.container


@pytest.mark.parametrize("host,url", [
    ("ssh://ubuntu@203.0.113.10", ""), ("tcp://203.0.113.10:2375", "https://app.example.com"),
    ("ssh://-oProxyCommand=x@h", "https://app.example.com"), ("ssh://ubuntu@-x", "https://app.example.com"),
    ("ssh://ubuntu@203.0.113.10", "http://app.example.com"), ("ssh://ubuntu@h", "https://app.example.com/a?b")])
def test_unsafe_or_partial_server_settings_are_refused(monkeypatch, host, url):
    _use_server(monkeypatch, host, url)
    assert server_problem()


def test_an_unreachable_server_is_not_mistaken_for_no_app(monkeypatch):
    seen = []

    def run(command, **_):
        seen.append(command)
        return subprocess.CompletedProcess(command, 1, "", "error during connect: ssh: Connection timed out")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("shutil.which", lambda _: "docker")
    app = ServerApp("mine", docker_host="ssh://ubuntu@203.0.113.10", url="https://app.example.com")
    with pytest.raises(AppRunError, match="could not be asked"):
        app.current()
    assert seen[0][:3] == ["docker", "--host", "ssh://ubuntu@203.0.113.10"]


def test_one_failed_look_does_not_end_the_watch():
    looks, stop = [], threading.Event()

    def check():
        looks.append(1)
        if len(looks) == 3:
            stop.set()
        raise RuntimeError("database is locked")

    app_runs.watch_apps(check, stop, seconds=0.01)
    assert len(looks) == 3


def test_approval_does_not_carry_over_to_a_newer_commit(world, fake):  # noqa: F811
    old = _commit(world, 1)
    _commit(world, 2)
    refused = world.client.post(_url(world, "/run"), json={"commit": old})
    assert refused.status_code == 409 and not fake.images


def test_a_version_without_a_dockerfile_is_not_run(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    del world.harness.trees[commit]["Dockerfile"]
    state = _run(world, commit)
    assert state["state"] == "FAILED" and "no Dockerfile" in state["detail"]


@pytest.mark.parametrize("name", ["../x", "/etc/passwd", "a\\b", "C:/x"])
def test_unsafe_paths_are_not_written(tmp_path, name):
    with pytest.raises(AppRunError):
        write_source({name: b"x"}, tmp_path)


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_runs_rolls_back_and_goes_back(world, no_images_left, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_runs, "_jobs", {})
    try:
        first = _commit(world, 1)
        state = _run(world, first)
        assert state["state"] == "HEALTHY", state
        url = state["url"]
        assert httpx.get(url, trust_env=False).text == "v1"

        state = _run(world, _commit(world, 2, status=500))
        assert (state["state"], state["commit"]) == ("ROLLED_BACK", first), state
        assert httpx.get(url, trust_env=False).text == "v1"

        third = _commit(world, 3)
        state = _run(world, third)
        assert state["state"] == "HEALTHY", state
        assert httpx.get(url, trust_env=False).text == "v3"
        state = _finish(world, world.client.post(_url(world, "/go-back"), json={"commit": third}))
        assert (state["state"], state["commit"]) == ("HEALTHY", first), state
        assert httpx.get(url, trust_env=False).text == "v1"
    finally:
        stopped = world.client.post(_url(world, "/stop"), json={})
        assert stopped.status_code == 200, stopped.text


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_crash_is_noticed_and_going_back_repairs_it(world, no_images_left, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_runs, "_jobs", {})
    stop = threading.Event()
    watcher = threading.Thread(target=app_runs.watch_apps, args=(world.app.state.check_apps, stop, 1.0), daemon=True)
    try:
        first = _commit(world, 1)
        assert _run(world, first)["state"] == "HEALTHY"
        second = _commit(world, 2)
        state = _run(world, second)
        assert state["state"] == "HEALTHY", state
        watcher.start()
        with pytest.raises(httpx.HTTPError):
            httpx.get(state["url"] + "crash", trust_env=False)

        deadline = time.monotonic() + 60
        while not (incident := _incident(world)) and time.monotonic() < deadline:
            time.sleep(0.5)
        assert incident and incident["reason"] == "The app stopped (exit code 3).", incident
        assert "the total was never set" in incident["logs"]

        state = _finish(world, world.client.post(_url(world, "/go-back"), json={"commit": second}))
        assert (state["state"], state["commit"], state["incident"]) == ("HEALTHY", first, None), state
        assert httpx.get(state["url"], trust_env=False).text == "v1"
    finally:
        stop.set()
        if watcher.is_alive():
            watcher.join(timeout=30)
        assert world.client.post(_url(world, "/stop"), json={}).status_code == 200


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_server_place_runs_and_goes_back(no_images_left, monkeypatch):
    """This computer's Docker, chosen by address, stands in for the server. NOT RUN here: SSH, AWS and HTTPS."""
    monkeypatch.setattr(ServerApp, "names", lambda app: set())  # this computer may run other apps; a server may not
    host = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
    app = ServerApp("stage3test", docker_host=host, url=f"http://127.0.0.1:{ServerApp.PORT}", health_seconds=30)
    try:
        # Each version is built just before it is deployed, as a real run does: a deploy removes unused old images.
        states = [app.deploy(app.build({"Dockerfile": DOCKERFILE.encode(), "app.py": SERVER.format(
            status=status, body=f"v{number}").encode()}, f"{number:040x}"))["state"]
            for number, status in ((1, 200), (2, 500), (3, 200))]
        assert states == ["HEALTHY", "ROLLED_BACK", "HEALTHY"]
        assert httpx.get(app.url, trust_env=False).text == "v3"
        assert app.deploy(app.current()["previous"])["state"] == "HEALTHY"
        assert httpx.get(app.url, trust_env=False).text == "v1"
    finally:
        app.stop()


def test_the_server_template_keeps_its_safety_settings():
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: {suffix: getattr(node, "value", None)})
    text = (Path(__file__).resolve().parents[1] / "deploy/aws-app-server/server.yaml").read_text(encoding="utf-8")
    parts = yaml.load(text, Loader)["Resources"]
    server = parts["Server"]["Properties"]
    assert server["MetadataOptions"] == {"HttpTokens": "required", "HttpPutResponseHopLimit": 1}
    assert "IamInstanceProfile" not in server
    rules = {rule["FromPort"]: rule["CidrIp"] for rule in parts["Firewall"]["Properties"]["SecurityGroupIngress"]}
    assert rules == {80: "0.0.0.0/0", 443: "0.0.0.0/0", 22: {"Ref": "MyIpAddress"}}
    assert f"127.0.0.1:{ServerApp.PORT}" in text


def test_scrubbed_validation_still_finds_its_own_python_library(tmp_path, monkeypatch):
    """A shared Python build (as on GitHub's runners) keeps its library path, taken from itself, not the host."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "libpython3.12.so.1.0").write_bytes(b"")
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/somewhere/untrusted")
    assert validation_contract.interpreter_library_path(sys.executable) == {
        "LD_LIBRARY_PATH": str(tmp_path / "lib")}
    assert validation_contract.interpreter_library_path(str(tmp_path / "other-python")) == {}


def test_validation_sees_a_same_size_fix_made_within_the_same_second(tmp_path):
    env = validation_contract.sanitize_environment(tmp_path)
    source = tmp_path / "calc.py"

    def multiply():
        done = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); import calc; "
                               "print(calc.multiply(3, 4))"], cwd=tmp_path, env=env, capture_output=True, text=True,
                              check=True)
        return done.stdout.strip()

    source.write_bytes(b"def multiply(a, b):\n    return a + b\n")
    stamp = source.stat()
    assert multiply() == "7"
    source.write_bytes(b"def multiply(a, b):\n    return a * b\n")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert multiply() == "12"


def test_the_older_command_runner_also_writes_no_bytecode():
    assert terminal_exec._scrubbed_subprocess_env()["PYTHONDONTWRITEBYTECODE"] == "1"


def test_an_app_the_owner_stopped_is_not_reported_like_one_never_started(world, fake):  # noqa: F811
    assert world.client.get(_url(world)).json()["stopped_by_owner"] is False
    commit = _commit(world, 1)
    _run(world, commit)
    assert world.client.post(_url(world, "/stop"), json={}).json()["stopped_by_owner"] is True
    again = world.client.get(_url(world)).json()
    assert (again["state"], again["stopped_by_owner"]) == ("NOT_RUNNING", True)
    assert _run(world, commit)["stopped_by_owner"] is False
