"""Running a merged version: approval is bound to one commit, and a bad version returns to the previous one.

GitHub is the stateful harness. Docker is a fake here; ``test_real_docker_*`` uses the real one and is
skipped unless MERCURIVOPS_LIVE_DOCKER=1.
"""
import json
import os
import subprocess
import sys
import time

import httpx
import pytest
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.local_app import AppRunError, LocalApp, write_source
from foundation.routes import app_runs
from foundation.store import AuditEvent
from foundation.v3 import validation_contract
from services.local_agent import terminal_exec

SERVER = """import http.server, os


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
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

    def __call__(self, app, *args, timeout=60.0, check=True):
        def done(out="", code=0):
            return subprocess.CompletedProcess(args, code, out, "")

        if args[0] == "build":
            folder, image = args[-1], args[2]
            text = open(os.path.join(folder, "app.py"), encoding="utf-8").read()
            self.images[image] = {"Labels": {"mercurivops.commit": args[4].split("=")[1]},
                                  "ExposedPorts": {"8080/tcp": {}}, "healthy": "send_response(200)" in text}
        elif args[:2] == ("image", "inspect"):
            if args[2] not in self.images:
                return done(code=1)
            return done(json.dumps([{"Config": self.images[args[2]]}]))
        elif args[:2] == ("container", "inspect"):
            if not self.container:
                return done(code=1)
            image, labels = self.container
            return done(json.dumps([{"Config": {"Image": image, "Labels": labels}, "State": {"Running": True}}]))
        elif args[0] == "run":
            labels = dict(args[i + 1].split("=", 1) for i, item in enumerate(args) if item == "--label")
            self.container = (args[-1], labels)
        elif args[0] == "rm":
            self.container = None
        return done()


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
    monkeypatch.setattr(LocalApp, "healthy", lambda app, port: docker.images[docker.container[0]]["healthy"])
    monkeypatch.setattr(app_runs, "_jobs", {})
    return docker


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

    second = _commit(world, 3)
    state = _run(world, second)
    assert (state["state"], state["commit"], state["can_go_back"]) == ("HEALTHY", second, True)
    state = _finish(world, world.client.post(_url(world, "/go-back"), json={"commit": second}))
    assert (state["state"], state["commit"]) == ("HEALTHY", first)

    with world.app.state.database() as db:
        results = [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.run.result")
                   .order_by(AuditEvent.id)]
        approvals = db.query(AuditEvent).filter(AuditEvent.action == "app.run.approve").count()
    assert approvals == 3 and results == ["HEALTHY", "ROLLED_BACK", "HEALTHY", "HEALTHY"]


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
def test_real_docker_runs_rolls_back_and_goes_back(world, monkeypatch):  # noqa: F811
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
