"""Terraform for the app on this computer. Docker and Terraform are stand-ins here; the rules are real."""
import json
import subprocess
from pathlib import Path

import pytest
from test_app_run import _commit, _finish, _run, _url, fake  # noqa: F401
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.terraform_app import TerraformApp
from foundation.store import AuditEvent, IacOperationRecord, IacProposalRecord


class FakeTerraform:
    """Enough of the Terraform CLI: a saved plan holds the values, and applying it makes that container."""

    def __init__(self, docker):
        self.docker, self.calls, self.envs, self.extra, self.fail = docker, [], [], [], ""

    def __call__(self, command, cwd, env, timeout):
        args = command[1:]
        self.calls.append(args[0])
        self.envs.append(env)

        def done(out="", code=0):
            return subprocess.CompletedProcess(command, code, out, self.fail if code == 1 else "")

        if args[0] == "version":
            return done(json.dumps({"terraform_version": "1.17.3"}))
        if args[0] == self.fail.split(":")[0]:
            return done(code=1)
        values = json.loads((cwd / "terraform.tfvars.json").read_text(encoding="utf-8"))
        ours = bool(self.docker.container and self.docker.container[1].get("mercurivops.managed_by"))
        same = ours and self.docker.container[1]["mercurivops.commit"] == values["app_commit"]
        if args[0] == "plan":
            if "-detailed-exitcode" in args:
                return done(code=0 if same else 2)
            actions = (["delete"] if "-destroy" in args else ["no-op"] if same and "-replace=docker_container.app" not in args
                       else ["delete", "create"] if ours else ["create"])
            (cwd / "plan.bin").write_text(json.dumps([actions, values, len(self.calls)]), encoding="utf-8")
        elif args[0] == "show":
            actions = json.loads((cwd / args[-1]).read_text(encoding="utf-8"))[0]
            return done(json.dumps({"resource_changes": [
                {"address": "docker_container.app", "mode": "managed", "change": {"actions": actions}}, *self.extra]}))
        elif args[0] == "apply":
            actions, values, _ = json.loads((cwd / args[-1]).read_text(encoding="utf-8"))
            self.docker.container = None
            if "create" in actions:
                image = f"{values['app_name']}:{values['app_commit']}"
                self.docker.name, self.docker.started, self.docker.exit_code = values["app_name"], self.docker.started + 1, 0
                self.docker.container = (image, {
                    "mercurivops.commit": values["app_commit"], "mercurivops.port": str(values["app_port"]),
                    "mercurivops.managed_by": "terraform"})
        return done()


@pytest.fixture
def tool(world, fake, tmp_path, monkeypatch):  # noqa: F811
    terraform = FakeTerraform(fake)
    monkeypatch.setattr(TerraformApp, "_docker_host", lambda self: "npipe:////./pipe/docker")
    world.app.state.terraform_app = lambda key, app: TerraformApp(
        key, app, run=terraform, tool=lambda: "terraform", root=tmp_path / "tf")
    monkeypatch.setattr("foundation.routes.terraform_app._last", {})
    return terraform


def _tf(env, tail=""):
    return env.client.get(_url(env, "/terraform")).json() if not tail else _url(env, "/terraform" + tail)


def _plan(env, commit="", **more):
    asked = env.client.post(_tf(env, "/plan"), json={"commit": commit, **more})
    _finish(env, asked)
    return _tf(env)


def _apply(env, plan, **more):
    return env.client.post(_tf(env, "/apply"), json={
        "proposal": plan["id"], "digest": plan["digest"], "replaces": plan["replaces"], **more})


def test_a_plan_changes_nothing_and_its_approval_works_once(world, fake, tool):  # noqa: F811
    commit = _commit(world, 1)
    shown = _plan(world, commit)
    assert (shown["state"], shown["manages"], shown["plan"]["action"], shown["plan"]["commit"]) == (
        "PLANNED", False, "create", commit)
    assert fake.container is None and "apply" not in tool.calls

    assert _apply(world, shown["plan"], digest="0" * 64).status_code == 409
    assert fake.container is None
    _finish(world, _apply(world, shown["plan"]))
    after = _tf(world)
    assert (after["state"], after["manages"], after["plan"]) == ("HEALTHY", True, None)
    assert _apply(world, shown["plan"]).status_code == 409
    with world.app.state.database() as db:
        assert db.query(IacOperationRecord).one().state == "SUCCEEDED"
        kinds = [row.action for row in db.query(AuditEvent) if row.action.startswith("app.terraform")]
    assert kinds == ["app.terraform.plan", "app.terraform.approve"]

    assert _plan(world, commit)["state"] == "NO_CHANGES"


def test_only_the_owner_makes_or_approves_a_plan(world, fake, tool):  # noqa: F811
    plan = _plan(world, _commit(world, 1))["plan"]
    from foundation.store import Member
    with world.app.state.database() as db:
        db.query(Member).filter_by(workspace_id=world.wid).update({"role": "member"})
        db.commit()
    assert _apply(world, plan).status_code == 403
    assert world.client.post(_tf(world, "/plan"), json={"remove": True}).status_code == 403
    assert fake.container is None


def test_taking_over_the_running_app_must_be_approved_too(world, fake, tool):  # noqa: F811
    commit = _commit(world, 1)
    url = _run(world, commit)["url"]
    plan = _plan(world, commit)["plan"]
    assert plan["takes_over"] and plan["replaces"]
    assert _apply(world, plan, replaces=False).status_code == 409
    state = _finish(world, _apply(world, plan))
    assert (state["state"], state["url"], state["terraform"]) == ("HEALTHY", url, True)
    # One owner per app.
    for tail, body in (("/run", {"commit": commit}), ("/stop", {})):
        refused = world.client.post(_url(world, tail), json=body)
        assert refused.status_code == 409 and "Terraform runs this app" in refused.text


def test_a_plan_is_refused_after_a_newer_commit_or_an_outside_change(world, fake, tool):  # noqa: F811
    plan = _plan(world, _commit(world, 1))["plan"]
    second = _commit(world, 2)
    assert "newer commit" in _apply(world, plan).text
    plan = _plan(world, second)["plan"]
    fake.container, fake.name = (next(iter(fake.images)), {}), world_name(world)
    _finish(world, _apply(world, plan))
    after = _tf(world)
    assert after["state"] == "FAILED" and "The app changed after the plan was made" in after["detail"]
    assert "apply" not in tool.calls


def world_name(env):
    import hashlib
    return "mercurivops-app-" + hashlib.sha256(f"{env.wid}:p".encode()).hexdigest()[:12]


def test_a_changed_file_or_an_unexpected_change_is_refused(world, fake, tool, tmp_path):  # noqa: F811
    commit = _commit(world, 1)
    plan = _plan(world, commit)["plan"]
    next(Path(tmp_path / "tf").glob("*/plan.bin")).write_text("[]", encoding="utf-8")
    _finish(world, _apply(world, plan))
    assert "The plan changed after it was shown" in _tf(world)["detail"]

    tool.extra = [{"address": "docker_volume.other", "mode": "managed", "change": {"actions": ["delete"]}}]
    shown = _plan(world, commit)
    assert shown["plan"] is None and "something unexpected (docker_volume.other)" in shown["detail"]
    assert "apply" not in tool.calls


def test_a_failed_apply_brings_the_old_version_back(world, fake, tool):  # noqa: F811
    first = _commit(world, 1)
    _run(world, first)
    plan = _plan(world, _commit(world, 2))["plan"]
    tool.fail = "apply: Error password=hunter2hunter2"
    state = _finish(world, _apply(world, plan))
    assert (state["state"], state["commit"], state["terraform"]) == ("HEALTHY", first, False)
    after = _tf(world)
    assert after["state"] == "FAILED" and "The previous version is running again" in after["detail"]
    assert "hunter2hunter2" not in after["detail"]
    with world.app.state.database() as db:
        assert {row.status for row in db.query(IacProposalRecord)} == {"FAILED"}


def test_terraform_removes_the_app_and_gets_no_keys(world, fake, tool, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", "never-pass-this")
    _finish(world, _apply(world, _plan(world, _commit(world, 1))["plan"]))
    plan = _plan(world, remove=True)["plan"]
    assert plan["action"] == "delete" and plan["replaces"]
    _finish(world, _apply(world, plan))
    assert _tf(world)["state"] == "REMOVED" and fake.container is None
    assert not [name for env in tool.envs for name in env if name.startswith("MERCURIVOPS")]


def test_without_terraform_it_says_so(world, fake, tool, tmp_path):  # noqa: F811
    world.app.state.terraform_app = lambda key, app: TerraformApp(key, app, tool=lambda: None, root=tmp_path / "none")
    assert _tf(world)["state"] == "NOT_INSTALLED"
