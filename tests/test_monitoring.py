"""Prometheus and Grafana control, and the numbers collected. Docker and Prometheus are stand-ins here."""
import json
import subprocess

import httpx
import pytest
from test_app_run import _commit, _finish, _url, fake  # noqa: F401
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.local_app import AppRunError, LocalApp
from foundation.execution.monitoring import Monitoring
from foundation.observability import metrics


def test_both_are_local_only_and_grafana_has_no_accounts(tmp_path):
    commands, running = [], set()

    def run(arguments, timeout):
        commands.append(arguments)
        if arguments[0] == "container":
            if arguments[2] not in running:
                return subprocess.CompletedProcess(arguments, 1, "", "Error: No such container")
            return subprocess.CompletedProcess(arguments, 0, "true", "")
        if arguments[0] == "run":
            running.add(arguments[3])
        return subprocess.CompletedProcess(arguments, 0, "", "")

    ok = lambda method, url, **request: httpx.Response(200, request=httpx.Request(method, url))  # noqa: E731
    monitoring = Monitoring(run=run, fetch=ok, wait=lambda seconds: None, folder=tmp_path)
    monitoring.start()

    prometheus, grafana = [command for command in commands if command[0] == "run"]
    assert prometheus[prometheus.index("--publish") + 1] == "127.0.0.2:9090:9090"
    assert grafana[grafana.index("--publish") + 1] == "127.0.0.2:3002:3000"
    assert "GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION=true" in grafana
    assert "GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer" in grafana
    assert "host.docker.internal:8100" in (tmp_path / "prometheus.yml").read_text(encoding="utf-8")
    dashboard = json.loads((tmp_path / "grafana/dashboards/apps.json").read_text(encoding="utf-8"))
    assert [panel["targets"][0]["expr"] for panel in dashboard["panels"]] == [
        "mercurivops_app_up", "mercurivops_app_response_seconds", "mercurivops_app_memory_bytes"]
    # A chart line reads as the project, not as "0c78cddb3172".
    monitoring.name_apps({"0c78cddb3172 this computer": "team/app (this computer)"})
    named = json.loads((tmp_path / "grafana/dashboards/apps.json").read_text(encoding="utf-8"))
    assert all(panel["fieldConfig"]["overrides"] == [{
        "matcher": {"id": "byName", "options": "0c78cddb3172 this computer"},
        "properties": [{"id": "displayName", "value": "team/app (this computer)"}]}] for panel in named["panels"])


def test_the_watcher_publishes_what_it_sees(world, fake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(metrics, "_APPS", {})  # measurements live in the process; other tests leave theirs
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 1)}))
    world.app.state.check_apps()
    text = world.client.get("/api/v1/metrics").text
    assert 'mercurivops_app_up{app="' in text and '",place="this computer"} 1' in text
    assert "mercurivops_app_response_seconds{" in text

    fake.exit_code = 1
    world.app.state.check_apps()
    text = world.client.get("/api/v1/metrics").text
    assert '",place="this computer"} 0' in text and "mercurivops_app_response_seconds{" not in text

    world.client.post(_url(world, "/stop"), json={})
    world.app.state.check_apps()
    assert "mercurivops_app_up{" not in world.client.get("/api/v1/metrics").text


def test_memory_is_read_from_docker(monkeypatch):
    said = subprocess.CompletedProcess([], 0, "23.5MiB / 512MiB\n", "")
    monkeypatch.setattr(LocalApp, "_docker", lambda self, *args, **more: said)
    assert LocalApp("abc").memory() == 23.5 * 1024 * 1024


def test_a_grafana_that_never_answers_ends_with_a_clear_message(tmp_path):
    def run(arguments, timeout):
        return subprocess.CompletedProcess(arguments, 0, "true", "")

    def fetch(method, url, **request):
        if ":3002" in url:
            raise httpx.ConnectError("still loading")
        return httpx.Response(200, json={"data": {"result": []}}, request=httpx.Request(method, url))

    moments = iter(range(0, 10_000, 100))
    monitoring = Monitoring(run=run, fetch=fetch, wait=lambda seconds: None, clock=lambda: next(moments),
                            folder=tmp_path)
    with pytest.raises(AppRunError, match="short of memory"):
        monitoring.start()
    status = monitoring.status()
    assert status["state"] == "PARTLY" and status["prometheus"] and not status["dashboard"]
