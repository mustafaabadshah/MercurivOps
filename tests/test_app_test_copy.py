"""A test copy of an open pull request: beside the live app, on copied data, and gone again without touching the live app.

Docker is a fake here, one for each app, so a call that belongs to the wrong app shows. ``test_real_docker_*`` uses the real one and is
skipped unless MERCURIVOPS_LIVE_DOCKER=1.
"""
import json
import os
import subprocess
import time

import httpx
import pytest
from sqlalchemy import select

from foundation.execution import app_services
from foundation.execution.app_services import AppServices
from foundation.execution.local_app import LocalApp
from foundation.routes import app_runs
from foundation.routes.app_test_copy import copy_key
from foundation.routes.app_test_copy import test_copy_note as note
from foundation.store import AuditEvent, GitHubOperationRecord, GitHubProposalRecord
from tests.test_app_run import _commit, _url, no_images_left, world  # noqa: F401
from tests.test_app_services import Docker, _run, _settings, _version


def _pull(env, number, proposal="ghp_1", project="p", **files):
    """An open pull request made by MercurivOps, as the records keep it."""
    live = env.harness.branches[env.harness.default_branch]
    commit = _commit(env, number, **files)
    env.harness.trees[commit] = {**env.harness.trees[live], "app.py": env.harness.trees[commit]["app.py"]}
    env.harness.branches[env.harness.default_branch] = live
    with env.app.state.database() as db:
        db.add(GitHubProposalRecord(
            id=proposal, workspace_id=env.wid, project_id=project, repository_id="r", installation_id="i", base_commit=live, target_branch="b",
            proposal_digest="d", approval_digest=f"a{number}", status="EXECUTED", proposal_json=json.dumps({"title": f"Change {number}"}), created_at=number))
        for kind, refs in (("github.commit.create", {"commit_sha": commit}), ("github.pull.create", {"pr_number": number})):
            db.add(GitHubOperationRecord(
                id=f"{kind}-{number}", workspace_id=env.wid, project_id=project, repository_id="r", operation_type=kind, params_digest="x", state="SUCCEEDED",
                receipt_json=json.dumps({"approval_digest": f"a{number}", "state": "SUCCEEDED", "external_refs": refs}), updated_at=1))
        db.commit()
    return commit


def _copy(env, tail=""):
    return _url(env, "/test-copy") + tail


def _try(env, proposal="ghp_1"):
    answer = env.client.post(_copy(env), json={"proposal": proposal})
    assert answer.status_code == 202, answer.text
    deadline = time.monotonic() + 300
    while (found := env.client.get(_copy(env)).json())["state"] == "BUILDING":
        assert time.monotonic() < deadline
        time.sleep(0.1)
    return found


def _merged(env, proposal="ghp_1"):
    with env.app.state.database() as db:
        db.add(AuditEvent(workspace_id=env.wid, actor_id="me", action="github.pull.merge", target=proposal, decision="allowed", detail="merge=abc",
                          recorded_at=int(time.time()), prev_hash="0", event_hash="1"))
        db.commit()


@pytest.fixture
def two(monkeypatch, tmp_path):
    """One fake Docker for each app."""
    fakes: dict[str, Docker] = {}

    def call(app, *args, **more):
        if args[:2] == ("container", "ls") and args[-1] == "{{.Names}}":
            return subprocess.CompletedProcess(args, 0, "\n".join(name for name, fake in fakes.items() if fake.container), "")
        fake = fakes.setdefault(app.name, Docker())
        if "--rm" in args:  # a helper that is gone when it is done, not the app
            fake.calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        return fake(app, *args, **more)

    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(LocalApp, "_docker", call)
    monkeypatch.setattr(LocalApp, "trouble", lambda app, port: "" if fakes[app.name].images[fakes[app.name].container[0]]["healthy"] else "error 500")
    monkeypatch.setattr(app_runs, "_jobs", {})
    monkeypatch.setitem(LocalApp.__init__.__kwdefaults__, "health_seconds", 2)
    monkeypatch.setattr("foundation.execution.local_app.WORKER_SECONDS", 1)
    monkeypatch.setattr(app_services, "free_memory", lambda: None)
    return fakes


def _live(env):
    return env.app.state.check_apps.app(env.wid, "p")


def test_the_copy_has_its_own_names_passwords_and_data_and_leaves_the_live_app_alone(world, two):  # noqa: F811
    _run(world, _version(world, 1))
    live, copy_name = _live(world), f"mercurivops-app-{copy_key(world.wid, 'p')}"
    world.client.post(_settings(world), json={"name": "API_KEY", "value": "secret-key-value"})
    two[live.name].volumes = {"/data": {}}
    two[copy_name] = copy = Docker()
    copy.volumes = {"/data": {}}
    before, saved = len(two[live.name].calls), live.settings()
    commit = _pull(world, 2)

    found = _try(world)
    assert (found["state"], found["commit"], found["pull"], found["title"]) == ("RUNNING", commit, 2, "Change 2"), found
    assert found["url"] in note(found) and "not the live app" in note(found)
    assert found["url"].startswith("http://127.0.0.3:")  # the live app is on .2, and a browser shares cookies between ports
    # The live app was only read: its backup was taken, and its folder opened read-only.
    for call in two[live.name].calls[before:]:
        assert call[0] in ("container", "image", "volume", "exec", "cp") or "--rm" in call, call
    [files] = [call for call in two[live.name].calls if "--rm" in call]
    assert f"{live.name}-data:/from:ro" in files and f"{copy_name}-data:/to" in files and "none" in files
    # Everything that is made or removed for the copy carries the copy's own key.
    said = " ".join(str(part) for call in copy.calls for part in call if call[0] != "cp")
    assert live.services.key not in said and f"mercurivops-net-{copy.name.rsplit('-')[-1]}" in said
    assert set(copy.env) == {"DATABASE_URL", "REDIS_URL", "API_KEY"}
    assert copy.env["DATABASE_URL"] != saved["DATABASE_URL"] and copy.env["REDIS_URL"] != saved["REDIS_URL"]
    assert copy.hosts() == {"db": "running", "cache": "running", "worker": "running"}
    assert not any(value in said for value in copy.env.values())
    assert live.settings() == saved  # and the copy's passwords are saved nowhere

    assert world.client.get(_url(world)).json()["commit"] != commit
    assert world.client.get(_copy(world, "/logs?part=db")).json()["parts"] == ["app", "db", "cache", "worker"]
    gone = world.client.post(_copy(world, "/remove"), json={}).json()
    assert gone["state"] == "NONE" and copy.container is None and copy.beside == {} and not copy.images
    removed = [call[-1] for call in copy.calls if call[:2] == ("volume", "rm")]
    assert removed and all(copy.name.rsplit("-")[-1] in name for name in removed)
    assert two[live.name].container and two[live.name].hosts()["db"] == "running"


def test_what_may_not_be_tried(world, two, monkeypatch):  # noqa: F811
    _run(world, _version(world, 1))
    _pull(world, 2, proposal="ghp_other", project="q")
    _pull(world, 3)
    for proposal in ("ghp_other", "ghp_none"):
        assert world.client.post(_copy(world), json={"proposal": proposal}).status_code == 409
    _merged(world)
    assert world.client.post(_copy(world), json={"proposal": "ghp_1"}).status_code == 409
    assert world.client.get(_copy(world)).json()["offer"] is None
    assert "nothing to try" in note(world.client.get(_copy(world)).json())

    _pull(world, 4, proposal="ghp_4")
    monkeypatch.setattr(app_services, "free_memory", lambda: 100 * 1024 ** 2)
    assert "only 100 MB of memory free" in _try(world, "ghp_4")["detail"]
    world.client.post(_settings(world), json={"name": "OTHER_DB", "value": "postgresql+psycopg://me:pw@db.example.com/real"})
    refused = world.client.post(_copy(world), json={"proposal": "ghp_4"})
    assert refused.status_code == 409 and "OTHER_DB leads to your own database" in refused.text and "pw@" not in refused.text


def test_a_copy_that_fails_leaves_nothing_and_says_why(world, two):  # noqa: F811
    _run(world, _version(world, 1))
    _pull(world, 2, status=500)
    found = _try(world)
    copy = two[f"mercurivops-app-{copy_key(world.wid, 'p')}"]
    assert found["state"] == "FAILED" and "ZeroDivisionError" in found["detail"] and not found["url"], found
    assert copy.container is None and copy.beside == {} and not copy.images
    assert world.client.get(_url(world)).json()["state"] == "HEALTHY"
    with world.app.state.database() as db:  # no start of the live app, so it is no failed start in its numbers
        assert db.scalars(select(AuditEvent.detail).where(AuditEvent.action == "app.run.result")).all() == ["HEALTHY", "TEST_COPY_FAILED"]


def test_it_goes_after_the_merge_or_four_hours_and_never_alerts(world, two):  # noqa: F811
    _run(world, _version(world, 1))
    _pull(world, 2)
    check, name = world.app.state.check_apps, f"mercurivops-app-{copy_key(world.wid, 'p')}"
    _try(world)
    two[name].exit_code = 1
    check()
    assert two[name].container and world.client.get(_copy(world)).json()["state"] == "STOPPED"
    assert world.client.get(_url(world)).json()["incident"] is None
    with world.app.state.database() as db:
        db.query(AuditEvent).filter(AuditEvent.action == "app.test_copy.approve").update({"recorded_at": int(time.time()) - 4 * 3600 - 1})
        db.commit()
    check()
    assert two[name].container is None and two[_live(world).name].container

    _try(world)
    _merged(world)
    check()
    assert two[name].container is None and two[_live(world).name].container
    with world.app.state.database() as db:
        said = db.scalars(select(AuditEvent.detail).where(AuditEvent.action == "app.test_copy.remove")).all()
    assert said == ["Its 4 hours were over", "Its pull request was merged"]


@pytest.mark.skipif(os.getenv("MERCURIVOPS_LIVE_DOCKER") != "1", reason="NOT RUN: needs MERCURIVOPS_LIVE_DOCKER=1")
def test_real_docker_changes_in_the_copy_never_reach_the_live_data(world, no_images_left, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(app_runs, "_jobs", {})
    monkeypatch.setattr("foundation.execution.local_app.WORKER_SECONDS", 2)
    live = _live(world)
    copy = LocalApp(copy_key(world.wid, "p"))
    copy.services = AppServices(copy.services.key if copy.services else copy_key(world.wid, "p"), copy._docker)

    def docker(*args):
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)

    def sql(app, text):
        return docker("exec", f"mercurivops-db-{app.services.key}", "psql", "-X", "-A", "-t", "-U", "postgres", "-d", "app", "-c", text).stdout.strip()

    try:
        first = _version(world, 1, worker="sleep 999")
        tree = world.harness.trees[first]
        tree["Dockerfile"] = tree["Dockerfile"].replace("USER 1000\n", "RUN mkdir /data && chown 1000 /data\nVOLUME /data\nUSER 1000\n")
        assert _run(world, first)["state"] == "HEALTHY"
        sql(live, "CREATE TABLE note (text text); ALTER TABLE note OWNER TO app; INSERT INTO note VALUES ('live')")
        docker("exec", live.name, "sh", "-c", "echo live > /data/note")
        world.client.post(_url(world).replace("app-run", "app-services") + "/backup", json={})
        _pull(world, 2)

        found = _try(world)
        assert found["state"] == "RUNNING", found
        assert httpx.get(found["url"], trust_env=False).text == "v2"
        assert sql(copy, "SELECT text FROM note") == "live" and docker("exec", copy.name, "cat", "/data/note").stdout == "live\n"
        sql(copy, "INSERT INTO note VALUES ('copy')")
        assert docker("exec", copy.name, "sh", "-c", "echo copy > /data/note").returncode == 0  # the app's own user may write there
        assert sql(live, "SELECT text FROM note") == "live" and docker("exec", live.name, "cat", "/data/note").stdout == "live\n"
        reach = docker("exec", copy.name, "python", "-c", f"import socket; socket.create_connection(('mercurivops-db-{live.services.key}', 5432), 3)")
        assert reach.returncode != 0

        assert world.client.post(_copy(world, "/remove"), json={}).json()["state"] == "NONE"
        for kind in (("ps", "--all"), ("volume", "ls"), ("network", "ls"), ("images", "--filter", f"reference={copy.name}")):
            assert docker(*kind, "--quiet", *(() if kind[0] == "images" else ("--filter", f"name={copy.services.key}"))).stdout == "", kind
        state = world.client.get(_url(world)).json()
        assert state["state"] == "HEALTHY" and httpx.get(state["url"], trust_env=False).text == "v1" and sql(live, "SELECT text FROM note") == "live"
    finally:  # only what this test made, by its own random workspace's id
        for app in (live, copy):
            names = [app.name, *(f"mercurivops-{host}-{app.services.key}" for host in ("db", "cache", "worker"))]
            docker("rm", "--force", *names)
            docker("volume", "rm", "--force", *(f"{name}-data" for name in names))
            docker("network", "rm", app.services.network)
