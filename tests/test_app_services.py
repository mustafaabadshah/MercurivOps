"""An app's own Postgres, Redis and worker: made with one approval, private, backed up, and removed only on purpose.

Docker is a fake here; ``test_real_docker_*`` uses the real one and is skipped unless MERCURIVOPS_LIVE_DOCKER=1.
"""
import json
import os
import re
import subprocess

import pytest

from foundation.execution import app_services
from foundation.execution.app_services import AppServices
from foundation.execution.local_app import AppRunError, LocalApp
from foundation.routes import app_runs
from foundation.store import AuditEvent, Base, Project
from tests.test_app_run import (  # noqa: F401
    DOCKERFILE,
    SERVER,
    FakeDocker,
    _commit,
    _finish,
    _incident,
    _url,
    no_images_left,
    world,
)

CODE = 'import os\nCHATS = os.environ.get("DATABASE_URL")\nLIMIT = os.environ.get("REDIS_URL", "")\n'


class Docker(FakeDocker):
    """FakeDocker with the containers beside the app, each a name and a state."""

    def __init__(self):
        super().__init__()
        self.beside, self.given, self.broken = {}, {}, ""

    def __call__(self, app, *args, timeout=60.0, check=True, env=None):
        name = next((item for item in args if re.fullmatch(r"mercurivops-(db|cache|worker)-\w+", str(item))), "")
        if self.broken and self.broken in args:
            self.calls.append(args)
            raise AppRunError(f"Docker could not {args[0]}: broken on purpose")
        if args[:2] == ("container", "ls") and "{{.State}}" in args[-1]:
            return subprocess.CompletedProcess(args, 0, "".join(
                f"{one}\t{state}\t{'Up 2 hours' if state == 'running' else 'Exited (137) 1 second ago'}\n" for one, state in self.beside.items()), "")
        if args[:2] == ("network", "inspect") and not any(call[:2] == ("network", "create") for call in self.calls):
            return subprocess.CompletedProcess(args, 1, "", "No such network")
        if args[:2] == ("image", "inspect") and args[2] in {service.image for service in app_services.SERVICES.values()}:
            return subprocess.CompletedProcess(args, 0, "[{}]", "")
        if args[0] == "cp" and ":" in args[1][3:]:
            with open(args[2], "wb") as file:
                file.write(b"a backup")
        if not name or args[0] in ("container", "logs"):
            done = super().__call__(app, *args, timeout=timeout, check=check, env=env)
            if args[0] == "build" and (worker := [item for item in args if item.startswith("mercurivops.worker=")]):
                self.images[args[2]]["Labels"]["mercurivops.worker"] = worker[0].split("=", 1)[1]
            return done
        self.calls.append(args)
        if args[0] == "start" and name not in self.beside:
            return subprocess.CompletedProcess(args, 1, "", "No such container")
        if args[0] in ("run", "start"):
            self.beside[name] = "running"
            self.given.setdefault(name.split("-")[1], (args, dict(env or {})))
        elif args[0] == "stop":
            self.beside[name] = "exited"
        elif args[0] == "rm":
            self.beside.pop(name, None)
        return subprocess.CompletedProcess(args, 0, "", "")

    def hosts(self):
        return {name.split("-")[1]: state for name, state in self.beside.items()}


@pytest.fixture
def docker(monkeypatch, tmp_path):
    fake = Docker()
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(LocalApp, "_docker", lambda app, *a, **k: fake(app, *a, **k))
    monkeypatch.setattr(LocalApp, "trouble", lambda app, port: "" if fake.images[fake.container[0]]["healthy"] else "error 500")
    monkeypatch.setattr(app_runs, "_jobs", {})
    monkeypatch.setitem(LocalApp.__init__.__kwdefaults__, "health_seconds", 3)
    monkeypatch.setattr("foundation.execution.local_app.WORKER_SECONDS", 1)
    monkeypatch.setattr(app_services, "free_memory", lambda: None)
    return fake


def _version(env, number, status=200, worker="python worker.py"):
    commit = _commit(env, number, status)
    env.harness.trees[commit].update({"bot.py": CODE, "Procfile": f"web: python app.py\nworker: {worker}\n"})
    return commit


def _run(env, commit, create=True):
    return _finish(env, env.client.post(_url(env, "/run"), json={"commit": commit, "create": create}))


def _services(env, tail=""):
    return _url(env).replace("app-run", "app-services") + tail


def _settings(env, tail=""):
    return _url(env).replace("app-run", "settings") + tail


def _saved(env):
    return {item["name"]: item["made_here"] for item in env.client.get(_settings(env)).json()["settings"]}


def _backups(env):
    return [item["name"] for item in env.client.get(_services(env)).json()["backups"]]


def test_one_approval_makes_them_and_no_password_is_seen_anywhere(world, docker):  # noqa: F811
    first = _version(world, 1)
    asked = world.client.get(_settings(world, "/needed")).json()
    assert (asked["missing"], asked["services"], asked["worker"]) == ([], ["Postgres", "Redis"], "python worker.py")
    assert _run(world, first, create=False)["state"] == "HEALTHY"  # the owner may also run it without them
    assert docker.hosts() == {"worker": "running"} and docker.env == {} and _saved(world) == {}

    state = _run(world, first)
    assert state["state"] == "HEALTHY", state
    assert docker.hosts() == {"db": "running", "cache": "running", "worker": "running"}
    assert _saved(world) == {"DATABASE_URL": True, "REDIS_URL": True}
    passwords = [re.search(r":(\w{48})@", docker.env[name])[1] for name in ("DATABASE_URL", "REDIS_URL")]
    assert docker.given["worker"][1] == {} and docker.container[1]["mercurivops.beside"] == "db,cache,worker"
    for host in ("db", "cache"):
        args, _given = docker.given[host]
        assert "--publish" not in args and args[args.index("--network") + 1].startswith("mercurivops-net-")
    assert any(call[:4] == ("network", "create", "--internal", docker.given["db"][0][docker.given["db"][0].index("--network") + 1]) for call in docker.calls)
    seen = json.dumps(docker.calls) + world.client.get(_services(world)).text + world.client.get(_settings(world)).text
    with world.app.state.database() as db:
        seen += "".join(repr(db.execute(table.select()).all()) for table in Base.metadata.sorted_tables)
        assert [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.services.create")] == ["Postgres and Redis"]
    assert not [word for word in passwords if word in seen]

    before = dict(docker.env)
    assert _run(world, _version(world, 2))["state"] == "HEALTHY"
    assert docker.env == before  # a new version keeps its database


def test_an_address_the_owner_typed_is_used_and_not_replaced(world, docker):  # noqa: F811
    own = "postgresql://me:my-own-password@db.example.com/app"
    assert world.client.post(_settings(world), json={"name": "DATABASE_URL", "value": own}).status_code == 200
    _run(world, _version(world, 1))
    assert docker.env["DATABASE_URL"] == own and "db" not in docker.hosts() and _saved(world) == {"DATABASE_URL": False, "REDIS_URL": True}
    assert world.client.post(_settings(world, "/remove"), json={"name": "DATABASE_URL"}).status_code == 200
    refused = world.client.post(_settings(world, "/remove"), json={"name": "REDIS_URL"})
    assert refused.status_code == 409 and "delete that database first" in refused.json()["detail"]
    assert world.client.post(_settings(world), json={"name": "REDIS_URL", "value": "redis://elsewhere"}).status_code == 409


def test_the_worker_belongs_to_its_version_and_one_that_stops_brings_the_old_version_back(world, docker, monkeypatch):  # noqa: F811
    first = _version(world, 1, worker="python one.py")
    _run(world, first)
    assert docker.given.pop("worker")[0][-2:] == ("-c", "python one.py")
    states = AppServices.states

    def dies(self):  # only the worker of the second version
        now = states(self)
        started = docker.given.get("worker")
        return {**now, "worker": ("exited", "Exited (1) now")} if started and started[0][-1] == "python two.py" and "worker" in now else now

    monkeypatch.setattr(AppServices, "states", dies)
    second = _version(world, 2, worker="python two.py")
    docker.given.pop("worker", None)
    calls = len(docker.calls)
    state = _run(world, second)
    assert (state["state"], state["commit"]) == ("ROLLED_BACK", first) and "background worker" in state["detail"]
    ran = [call[-1] for call in docker.calls[calls:] if call[0] == "run" and "-c" in call]
    assert ran == ["python two.py", "python one.py"]


def test_a_new_version_waits_for_its_backup(world, docker):  # noqa: F811
    first = _version(world, 1)
    _run(world, first)
    assert _backups(world) == []
    second = _version(world, 2)
    _run(world, second)
    assert len(_backups(world)) == 1
    docker.broken = "pg_dump"
    state = _run(world, _version(world, 3))
    assert state["state"] == "FAILED" and "The backup could not be made" in state["detail"]
    assert docker.container[0].endswith(second) and not docker.exit_code  # still the version that ran
    assert not list(app_services.home().rglob("*.part"))
    docker.broken = ""
    world.client.post(_url(world, "/stop"), json={})
    assert _run(world, _version(world, 4))["state"] == "HEALTHY" and len(_backups(world)) == 2  # also when nothing ran before it


def test_only_the_newest_seven_backups_are_kept_apart_from_mercurivops_own(docker, tmp_path):
    services = AppServices("abc", lambda *a, **k: docker(None, *a, **k))
    for day in range(1, 9):
        services.folder().mkdir(parents=True, exist_ok=True)
        (services.folder() / f"2026010{day}-080000.dump").write_bytes(b"old")
    (services.folder() / "notes.dump").write_bytes(b"not one of ours")
    assert services.backup_is_due()
    newest = services.backup()
    assert [item["name"] for item in services.backups()] == [newest, *(f"2026010{day}-080000" for day in range(8, 2, -1))]
    assert not services.backup_is_due() and (services.folder() / "notes.dump").exists()
    assert services.folder().parent == tmp_path / "home" / "app-backups"


def test_restore_saves_today_first_and_a_bad_backup_changes_nothing(world, docker):  # noqa: F811
    first = _version(world, 1)
    _run(world, first)
    assert world.client.post(_services(world, "/backup"), json={}).status_code == 200
    [wanted] = _backups(world)
    assert world.client.post(_services(world, "/restore"), json={"backup": "20200101-000000"}).status_code == 404
    calls = len(docker.calls)
    state = _finish(world, world.client.post(_services(world, "/restore"), json={"backup": wanted}))
    assert (state["state"], state["commit"]) == ("HEALTHY", first) and len(_backups(world)) == 2
    order = [("pg_dump" if "pg_dump" in call else "stop" if call[:1] == ("stop",) else "restore" if "restoring" in call else "run")
             for call in docker.calls[calls:] if "pg_dump" in call or call[0] in ("stop", "run") or "restoring" in call]
    assert order == ["pg_dump", "stop", "restore", "run", "run"]  # the app and its worker

    docker.broken = "restoring"
    state = _finish(world, world.client.post(_services(world, "/restore"), json={"backup": wanted}))
    assert state["state"] == "HEALTHY" and "your data was not changed" in state["detail"]
    assert docker.hosts() == {"db": "running", "cache": "running", "worker": "running"}


def test_stop_keeps_the_data_and_delete_needs_the_name_and_a_last_backup(world, docker):  # noqa: F811
    _run(world, _version(world, 1))
    assert world.client.post(_url(world, "/stop"), json={}).status_code == 200
    assert docker.hosts() == {"db": "exited", "cache": "exited"} and not [call for call in docker.calls if call[:2] == ("volume", "rm")]
    with world.app.state.database() as db:
        name = db.query(Project).filter(Project.id == "p").one().name
    assert world.client.post(_services(world, "/delete"), json={"project_name": "something else"}).status_code == 409
    docker.broken = "pg_dump"
    assert world.client.post(_services(world, "/delete"), json={"project_name": name}).status_code == 409
    assert set(docker.hosts()) == {"db", "cache"} and set(_saved(world)) == {"DATABASE_URL", "REDIS_URL"}
    docker.broken = ""
    gone = world.client.post(_services(world, "/delete"), json={"project_name": name})
    assert gone.status_code == 200 and gone.json()["services"] == [] and len(gone.json()["backups"]) == 1
    assert docker.hosts() == {} and _saved(world) == {}
    assert len([call for call in docker.calls if call[:2] == ("volume", "rm")]) == 2


def test_the_watcher_tells_when_one_stops_and_makes_the_daily_backup(world, docker, monkeypatch):  # noqa: F811
    told = []
    monkeypatch.setattr(type(world.app.state.slack), "tell", lambda self, workspace, text: told.append(text))
    monkeypatch.setattr(AppServices, "memory", lambda self: {host: 5.0 for host, (state, _) in self.states().items() if state == "running"})
    _run(world, _version(world, 1))
    check = world.app.state.check_apps
    docker.broken = "pg_dump"
    check()
    check()
    assert len([text for text in told if "daily backup" in text]) == 1 and _backups(world) == []  # asked again after an hour, not at every look
    monkeypatch.setattr("foundation.routes.app_services.RETRY_SECONDS", 0)
    docker.broken = ""
    check()
    check()
    assert len(_backups(world)) == 1

    db = next(name for name in docker.beside if "-db-" in name)
    docker.beside[db] = "exited"
    for _ in range(app_runs.MISSES):
        check()
    state = world.client.get(_url(world)).json()
    assert (state["state"], state["beside"]) == ("HEALTHY", "Postgres stopped (exit code 137).") and state["incident"]["reason"] == state["beside"]
    assert "Postgres stopped" in told[-1]
    state = _finish(world, world.client.post(_services(world, "/start"), json={}))
    assert (state["state"], state["beside"]) == ("HEALTHY", "") and docker.beside[db] == "running"


def test_a_computer_without_free_memory_starts_nothing(world, docker, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_services, "free_memory", lambda: 100 * 1024 ** 2)
    state = _run(world, _version(world, 1))
    assert state["state"] == "FAILED" and "only 100 MB of memory free" in state["detail"]
    assert docker.hosts() == {} and not docker.container and _saved(world) == {}


def test_terraform_and_kubernetes_say_that_they_have_no_worker_yet(docker):
    app = LocalApp("abc")
    app.build({"Dockerfile": b"FROM x", "app.py": b"send_response(200)", "Procfile": b"worker: python worker.py\r\n"}, "c" * 40)
    with pytest.raises(AppRunError, match="Kubernetes cannot run one yet"):
        app.refuse_worker("c" * 40, "Kubernetes")
    app.build({"Dockerfile": b"FROM x", "app.py": b"send_response(200)"}, "d" * 40)
    app.refuse_worker("d" * 40, "Kubernetes")


def test_only_an_address_made_here_counts_as_ours():
    made = app_services.new_address("DATABASE_URL")
    assert set(app_services.owned({"DATABASE_URL": made})) == {"DATABASE_URL"}
    for other in (made.replace("@db:", "@db.example.com:"), made.replace("app:", "me:"), "postgresql://app:short@db:5432/app", ""):
        assert app_services.owned({"DATABASE_URL": other}) == {}
    assert app_services.needed({"a.py": b'os.getenv("REDIS_URL")', "tests/test_a.py": b'"DATABASE_URL"', "README.md": b'"DATABASE_URL"',
                                "b.ts": b"process.env.DATABASE_URL ?? ''"}) == ["DATABASE_URL", "REDIS_URL"]


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_keeps_backs_up_restores_and_removes_an_apps_data(world, no_images_left, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(app_runs, "_jobs", {})
    monkeypatch.setattr("foundation.execution.local_app.WORKER_SECONDS", 3)
    app = world.app.state.check_apps.app(world.wid, "p")
    names = [app.name, app.worker, *(f"mercurivops-{host}-{app.services.key}" for host in ("db", "cache"))]

    def docker(*args, **env):
        return subprocess.run(["docker", *args], capture_output=True, text=True, env={**os.environ, **env}, check=False)

    def sql(text, address=""):
        """As the app does it: over the network, with the address it was given."""
        return docker("run", "--rm", "--pull", "never", "--network", app.services.network, "--env", "ADDRESS", "postgres:17.7-alpine", "sh", "-c",
                      'psql -X -A -t "$ADDRESS" -c "$0"', text, ADDRESS=address or app.settings()["DATABASE_URL"])

    def notes():
        return sql("SELECT string_agg(text, ' ' ORDER BY text) FROM note").stdout.strip()

    # The worker runs only when it reaches Redis, and shows that a command with quotes arrives whole.
    worker = """python -c 'import socket, time; socket.create_connection(("cache", 6379), 5); time.sleep(999)'"""
    try:
        state = _run(world, _version(world, 1, worker=worker))
        assert (state["state"], state["beside"]) == ("HEALTHY", ""), state
        assert sql("CREATE TABLE note (text text); INSERT INTO note VALUES ('first')").returncode == 0
        assert world.client.post(_services(world, "/backup"), json={}).status_code == 200
        [saved] = _backups(world)
        sql("INSERT INTO note VALUES ('second')")

        password = re.search(r":(\w{48})@", app.settings()["DATABASE_URL"])[1]
        assert "password authentication failed" in sql("SELECT 1", app.settings()["DATABASE_URL"].replace(password, "0" * 48)).stderr
        assert "permission denied" in sql("CREATE ROLE other SUPERUSER").stderr
        assert docker("port", names[2]).stdout == docker("port", names[3]).stdout == ""
        assert docker("exec", names[2], "nc", "-z", "-w", "3", "1.1.1.1", "443").returncode != 0
        assert password not in docker("logs", names[2]).stderr + docker("inspect", names[2]).stdout

        state = _run(world, _version(world, 2, worker=worker))
        assert state["state"] == "HEALTHY" and notes() == "first second" and len(_backups(world)) == 2, state
        state = _finish(world, world.client.post(_services(world, "/restore"), json={"backup": saved}))
        assert (state["state"], state["detail"]) == ("HEALTHY", "") and notes() == "first" and len(_backups(world)) == 3, state
        (app.services.folder() / "20200101-000000.dump").write_bytes(b"not a backup")
        state = _finish(world, world.client.post(_services(world, "/restore"), json={"backup": "20200101-000000"}))
        assert "your data was not changed" in state["detail"] and state["state"] == "HEALTHY" and notes() == "first", state
        left = docker("exec", names[2], "sh", "-c", "ls /tmp; psql -U postgres -A -t -c 'SELECT datname FROM pg_database'").stdout.split()
        assert sorted(left) == ["app", "postgres", "template0", "template1"]

        docker("kill", names[2])
        assert world.client.get(_url(world)).json()["beside"] == "Postgres stopped (exit code 137)."
        state = _finish(world, world.client.post(_services(world, "/start"), json={}))
        assert (state["state"], state["beside"]) == ("HEALTHY", "") and notes() == "first", state

        assert world.client.post(_url(world, "/stop"), json={}).status_code == 200
        assert docker("ps", "--quiet", "--filter", f"name=-{app.services.key}$").stdout == ""
        with world.app.state.database() as db:
            project = db.query(Project).filter(Project.id == "p").one().name
        gone = world.client.post(_services(world, "/delete"), json={"project_name": project})
        assert gone.status_code == 200 and gone.json()["services"] == [] and gone.json()["backups"], gone.text
        for kind in (("ps", "--all"), ("volume", "ls"), ("network", "ls")):
            assert docker(*kind, "--quiet", "--filter", f"name={app.services.key}").stdout == "", kind
    finally:  # only what this test made, by its own random workspace's id
        docker("rm", "--force", *names)
        docker("volume", "rm", "--force", *(f"{name}-data" for name in names))
        docker("network", "rm", app.services.network)
