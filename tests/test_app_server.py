"""Creating the owner's AWS server: approval is bound to the account and description, and nothing is made twice.

AWS, SSH and the internet are simulated here. NOT RUN: a real AWS account.
"""
import json
import subprocess
import time

import httpx
import pytest
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution import app_server
from foundation.execution.app_server import AppServer
from foundation.store import AuditEvent

ACCOUNT = "123456789012"
STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/mercurivops-app-server/1"


class FakeWorld:
    def __init__(self):
        self.calls, self.signed_in, self.account = [], True, ACCOUNT
        self.statuses, self.web_up, self.docker_up, self.lose_answer = ["CREATE_IN_PROGRESS", "CREATE_COMPLETE"], True, True, False
        self.request, self.allowed, self.address = None, ["198.51.100.1/32"], "203.0.113.7"

    def run(self, command, timeout):
        self.calls.append(command)

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess(command, code, out if isinstance(out, str) else json.dumps(out), err)

        if command[0] == "ssh-keygen":
            path = app_server.folder() / "ssh_key"
            path.write_text("SECRET-HALF", encoding="utf-8")
            path.with_suffix(".pub").write_text("ssh-ed25519 AAAA mercurivops\n", encoding="utf-8")
            return done()
        if command[0] == "docker":
            return done("web-proxy\n") if self.docker_up else done(code=1, err="ssh: connect timed out")
        name = command[2]
        if command[1] in {"login", "configure"}:
            return done()
        if not self.signed_in:
            return done(code=255, err="Your session has expired. Please reauthenticate using 'aws login'.")
        if name == "get-caller-identity":
            return done({"Account": self.account})
        if name == "create-stack":
            path = command[command.index("--cli-input-json") + 1].removeprefix("file://")
            self.request = json.loads(open(path, encoding="utf-8").read())
            if self.lose_answer:
                raise app_server.AppRunError("aws did not finish within 60 seconds.")
            return done({"StackId": STACK_ID})
        if name == "describe-stacks":
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return done({"Stacks": [{"StackId": STACK_ID, "StackStatus": status,
                                     "Outputs": [{"OutputKey": "ServerAddress", "OutputValue": "203.0.113.10"}]}]})
        if name == "describe-stack-events":
            return done({"StackEvents": [
                {"ResourceStatus": "CREATE_FAILED", "ResourceStatusReason": "Resource creation cancelled"},
                {"ResourceStatus": "CREATE_FAILED", "ResourceStatusReason": "Instance limit reached"}]})
        if name == "delete-stack":
            self.statuses = ["DELETE_IN_PROGRESS", "DELETE_COMPLETE"]
            return done()
        if name == "describe-stack-resource":
            return done({"StackResourceDetail": {"PhysicalResourceId": "sg-1"}})
        if name == "describe-security-groups":
            return done({"SecurityGroups": [{"IpPermissions": [
                {"FromPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
                {"FromPort": 22, "IpRanges": [{"CidrIp": item} for item in self.allowed]}]}]})
        if name.endswith("security-group-ingress"):
            cidr = command[command.index("--cidr") + 1]
            (self.allowed.append if name.startswith("authorize") else self.allowed.remove)(cidr)
            return done({"Return": True})
        raise AssertionError(command)

    def fetch(self, url, timeout):
        if "checkip" in url:
            return httpx.Response(200, text=self.address + "\n")
        if not self.web_up:
            raise httpx.ConnectError("no certificate yet")
        return httpx.Response(502)

    def made(self, name):
        return [call for call in self.calls if name in call]


@pytest.fixture
def cloud(world, tmp_path, monkeypatch):  # noqa: F811
    fake = FakeWorld()
    monkeypatch.delenv("MERCURIVOPS_APP_SERVER", raising=False)
    monkeypatch.delenv("MERCURIVOPS_APP_SERVER_URL", raising=False)
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    config = tmp_path / "ssh" / "config"
    config.parent.mkdir()
    config.write_bytes(b"Host mine\n  User me")
    monkeypatch.setattr(app_server, "ssh_config", lambda: config)
    fake.config, fake.server = config, world.app.state.app_server
    fake.server.__init__(run=fake.run, fetch=fake.fetch, tool=lambda name: name, wait=lambda seconds: None)
    return fake


def _url(env, tail=""):
    return f"/api/v1/workspaces/{env.wid}/projects/p/app-server{tail}"


def _status(env):
    return env.client.get(_url(env)).json()


def _approval(env, **change):
    seen = _status(env)
    return {"account": seen["account"], "template": seen["template"], "region": "us-east-1",
            "alert_email": "owner@example.test", "monthly_limit_usd": 25, **change}


def _settled(env, response):
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 30
    while (state := _status(env))["state"] in {"CREATING", "REMOVING"} and time.monotonic() < deadline:
        time.sleep(0.05)
    return state


def test_one_approval_creates_connects_and_removes_the_server(world, cloud):  # noqa: F811
    state = _status(world)
    assert (state["state"], state["account"]) == ("READY", ACCOUNT)
    assert not cloud.made("create-stack") and app_server.server_problem()

    state = _settled(world, world.client.post(_url(world, "/create"), json=_approval(world)))
    assert (state["state"], state["url"]) == ("CONNECTED", "https://203-0-113-10.sslip.io"), state
    sent = {item["ParameterKey"]: item["ParameterValue"] for item in cloud.request["Parameters"]}
    assert sent == {"SshPublicKey": "ssh-ed25519 AAAA mercurivops", "MyIpAddress": "203.0.113.7/32",
                    "AlertEmail": "owner@example.test", "MonthlyLimitUsd": "25"}
    assert cloud.request["OnFailure"] == "DELETE" and "SECRET-HALF" not in json.dumps(cloud.request)
    text = cloud.config.read_text(encoding="utf-8")
    assert text.startswith("Host mine\n  User me\n") and "HostName 203.0.113.10" in text
    assert app_server.server_problem() == ""
    app = app_server.server_app("k")
    assert (app.host, app.url) == (("--host", "ssh://mercurivops-server"), "https://203-0-113-10.sslip.io")
    assert not (app_server.folder() / "create-stack.json").exists()

    assert world.client.post(_url(world, "/create"), json={
        **_approval_like(cloud), "region": "eu-central-1"}).status_code == 409
    assert len(cloud.made("create-stack")) == 1

    state = _settled(world, world.client.post(_url(world, "/remove"), json={"stack": "mercurivops-app-server"}))
    assert state["state"] == "READY" and cloud.config.read_text(encoding="utf-8") == "Host mine\n  User me\n"
    assert not list(app_server.folder().iterdir())
    with world.app.state.database() as db:
        rows = [(row.action, row.detail) for row in db.query(AuditEvent).filter(AuditEvent.action.like("app.server.%"))
                .order_by(AuditEvent.id)]
    assert ("app.server.create.approve", f"account={ACCOUNT},region=us-east-1,warn_at_usd=25") in rows
    assert ("app.server.create.result", "done") in rows and ("app.server.remove.result", "done") in rows
    assert "owner@example.test" not in str(rows)


def _approval_like(cloud):
    return {"account": ACCOUNT, "template": app_server.template_digest(), "alert_email": "a@b.co", "monthly_limit_usd": 5}


def test_an_approval_for_another_account_or_description_creates_nothing(world, cloud):  # noqa: F811
    approval = _approval(world)
    assert world.client.post(_url(world, "/create"), json={**approval, "template": "0" * 64}).status_code == 409
    cloud.account = "999999999999"
    refused = world.client.post(_url(world, "/create"), json=approval)
    assert refused.status_code == 409 and "another AWS account" in refused.json()["detail"]
    assert not cloud.made("create-stack") and app_server.read_record() is None


def test_a_refused_server_gives_the_real_reason_and_leaves_nothing(world, cloud):  # noqa: F811
    cloud.statuses = ["DELETE_COMPLETE"]
    state = _settled(world, world.client.post(_url(world, "/create"), json=_approval(world)))
    assert state["state"] == "READY" and "Instance limit reached" in state["detail"]
    assert app_server.read_record() is None and "mercurivops-server" not in cloud.config.read_text(encoding="utf-8")


def test_a_lost_answer_or_a_slow_server_is_finished_without_creating_a_second_one(world, cloud):  # noqa: F811
    cloud.lose_answer = True
    state = _settled(world, world.client.post(_url(world, "/create"), json=_approval(world)))
    assert state["state"] == "UNFINISHED"
    cloud.web_up = False
    state = _settled(world, world.client.post(_url(world, "/finish"), json={"stack": "mercurivops-app-server"}))
    assert state["state"] == "UNFINISHED" and "may already cost money" in state["detail"]
    assert app_server.server_problem() == "No server is connected yet."
    cloud.web_up = True
    state = _settled(world, world.client.post(_url(world, "/finish"), json={"stack": "mercurivops-app-server"}))
    assert state["state"] == "CONNECTED" and len(cloud.made("create-stack")) == 1


def test_only_the_current_address_may_manage_the_server(world, cloud):  # noqa: F811
    _settled(world, world.client.post(_url(world, "/create"), json=_approval(world)))
    cloud.address = "203.0.113.99"
    done = world.client.post(_url(world, "/allow-address"), json={"stack": "mercurivops-app-server"})
    assert done.status_code == 202 and cloud.allowed == ["203.0.113.99/32"]


def test_signed_out_or_without_the_tool_it_says_so(world, cloud):  # noqa: F811
    cloud.signed_in = False
    assert _status(world)["state"] == "SIGNED_OUT"
    assert world.client.post(_url(world, "/sign-in"), json={"region": "us-east-1"}).status_code == 202
    assert world.client.post(_url(world, "/sign-in"), json={"region": "x; rm"}).status_code == 422
    deadline = time.monotonic() + 5
    while not cloud.made("login") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert cloud.made("login") == [["aws", "login", "--profile", "mercurivops"]]
    cloud.server._tool = lambda name: None
    assert _status(world)["state"] == "NO_TOOL"


def test_the_real_ssh_keygen_makes_a_usable_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "a folder"))
    server = AppServer()
    if not server._tool("ssh-keygen"):
        pytest.skip("NOT RUN: ssh-keygen is not installed")
    server._job = {"done": []}
    assert server._make_key().startswith("ssh-ed25519 ") and server._make_key()


def test_one_approval_installs_the_aws_tool(world, cloud):  # noqa: F811
    installed = []

    def run(command, timeout):
        if command[0] == "winget":
            installed.append(command)
            return subprocess.CompletedProcess(command, 0, "Successfully installed", "")
        return cloud.run(command, timeout)

    cloud.server._command = run
    cloud.server._tool = lambda name: name if name != "aws" or installed else None
    assert _status(world) == {**_status(world), "state": "NO_TOOL", "can_install": True}
    assert installed == []  # looking installs nothing
    response = world.client.post(_url(world, "/install-tool"), json={"stack": "mercurivops-app-server"})
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 10
    while _status(world)["state"] == "INSTALLING" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert _status(world)["state"] == "READY"
    assert [call[1:4] for call in installed] == [["install", "--id", "Amazon.AWSCLI"]]
    with world.app.state.database() as db:
        assert db.query(AuditEvent).filter(AuditEvent.action == "app.server.install_tool.approve").count() == 1
