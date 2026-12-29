"""Slack alerts for the apps MercurivOps runs. Docker and Slack are stand-ins here."""
import json

import httpx
import pytest
from test_app_run import _commit, _finish, _url, fake  # noqa: F401
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.local_app import MEMORY_BYTES, LocalApp
from foundation.execution.slack_alerts import KEEP_TRYING, SlackAlerts

ADDRESS = "https://hooks.slack.com/services/T0EXAMPLE/B0EXAMPLE/" + "x" * 24


@pytest.fixture
def slack(world, monkeypatch, tmp_path):  # noqa: F811
    alerts = world.app.state.slack
    alerts.sent, alerts.answer, alerts.time = [], 200, 1000

    def post(address, **request):
        if alerts.answer is None:
            raise httpx.ConnectError("offline")
        if alerts.answer == 200:
            alerts.sent.append((address, request["json"]["text"]))
        return httpx.Response(alerts.answer)

    monkeypatch.setattr(alerts, "_post", post)
    monkeypatch.setattr(alerts, "_path", tmp_path / "slack.json")
    monkeypatch.setattr(alerts, "_clock", lambda: alerts.time)
    return alerts


def _connect(env, address=ADDRESS):
    return env.client.post(_slack(env, "/connect"), json={"address": address})


def _slack(env, tail=""):
    return _url(env).rsplit("/", 1)[0] + "/slack" + tail


def _start(env, slack):
    _finish(env, env.client.post(_url(env, "/run"), json={"commit": _commit(env, 1)}))
    env.app.state.check_apps()
    slack.sent.clear()


def test_the_address_is_checked_with_slack_and_kept_secret(world, slack):  # noqa: F811
    for wrong in ("https://example.com/services/T0EXAMPLE/B0EXAMPLE/" + "x" * 24, "http" + ADDRESS[5:],
                  ADDRESS + "@example.com", "http://127.0.0.1:8100/"):
        refused = _connect(world, wrong)
        assert refused.status_code == 409 and wrong not in refused.text
    assert slack.sent == []
    slack.answer = 404
    assert _connect(world).status_code == 409
    assert world.client.get(_slack(world)).json()["state"] == "NOT_CONNECTED"

    slack.answer = 200
    connected = _connect(world)
    assert connected.json()["state"] == "CONNECTED" and len(slack.sent) == 1
    assert "x" * 24 not in connected.text + world.client.get(_slack(world)).text
    assert "x" * 24 not in slack._path.read_text(encoding="utf-8")


def test_one_message_when_the_app_breaks_and_one_when_it_recovers(world, fake, slack):  # noqa: F811
    _connect(world)
    _start(world, slack)
    fake.exit_code = 1
    for _ in range(4):
        world.app.state.check_apps()
    assert len(slack.sent) == 1 and "failed. The app stopped (exit code 1)." in slack.sent[0][1]
    fake.exit_code = 0
    world.client.post(_url(world, "/stop"), json={})
    for _ in range(3):
        world.app.state.check_apps()
    assert len(slack.sent) == 2 and "This problem is closed." in slack.sent[1][1]


def test_an_alert_waits_for_slack_and_a_lost_one_is_shown(world, fake, slack):  # noqa: F811
    _connect(world)
    _start(world, slack)
    slack.answer, fake.exit_code = None, 1
    world.app.state.check_apps()
    shown = world.client.get(_slack(world)).json()
    assert shown["state"] == "PROBLEM" and shown["waiting"] == 1 and "Trying again" in shown["last"]["detail"]
    slack.answer = 200
    world.app.state.check_apps()
    assert len(slack.sent) == 1 and world.client.get(_slack(world)).json()["waiting"] == 0

    slack.answer = 503
    slack.tell(world.wid, "late")
    slack.time += KEEP_TRYING
    slack.deliver()
    shown = world.client.get(_slack(world)).json()
    assert shown["waiting"] == 0 and "This alert was not sent." in shown["last"]["detail"]


def test_alerts_can_be_paused_and_removed(world, fake, slack):  # noqa: F811
    _connect(world)
    _start(world, slack)
    assert world.client.post(_slack(world, "/alerts"), json={"on": False}).json()["on"] is False
    fake.exit_code = 1
    world.app.state.check_apps()
    assert slack.sent == []
    assert world.client.post(_slack(world, "/remove"), json={}).json()["state"] == "NOT_CONNECTED"
    assert json.loads(slack._path.read_text(encoding="utf-8")) == {}


def test_high_memory_is_told_once(world, fake, slack, monkeypatch):  # noqa: F811
    _connect(world)
    _start(world, slack)
    used = [MEMORY_BYTES * 0.95]
    monkeypatch.setattr(LocalApp, "memory", lambda self: used[0])
    for _ in range(3):
        world.app.state.check_apps()
    used[0] = MEMORY_BYTES * 0.2
    for _ in range(3):
        world.app.state.check_apps()
    assert ["95% of its memory" in slack.sent[0][1], "normal again" in slack.sent[1][1], len(slack.sent)] == [True, True, 2]


def test_text_from_a_project_name_cannot_become_a_slack_mention(tmp_path):
    sent = []
    alerts = SlackAlerts(seal=str, unseal=str, path=tmp_path / "s.json",
                         post=lambda address, **more: sent.append(more["json"]["text"]) or httpx.Response(200))
    alerts.connect("w", ADDRESS)
    alerts.tell("w", "<!channel> broke")
    alerts.deliver()
    assert sent[-1] == "&lt;!channel&gt; broke"
