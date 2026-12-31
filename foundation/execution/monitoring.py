"""Prometheus and Grafana on this computer, watching the apps MercurivOps runs.

MercurivOps measures each app while it watches it and publishes the numbers on ``/api/v1/metrics``.
Prometheus collects them and Grafana draws them. Both are published on loopback only and get none of
MercurivOps's settings or secrets. Grafana has no accounts: anyone on this computer can view, not change.
"""
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from foundation.execution.local_app import AppRunError
from foundation.execution.model_tracking import _failed, _run

NETWORK = "mercurivops-monitoring"
PROMETHEUS, GRAFANA = "mercurivops-prometheus", "mercurivops-grafana"
PROMETHEUS_URL, GRAFANA_URL = "http://127.0.0.1:9090", "http://127.0.0.1:3002"
DASHBOARD = "mercurivops-apps"
START_SECONDS = 180
STILL_LOADING = ("Monitoring is started but not answering yet, which happens when this computer is short of "
                 "memory. Look again in a few minutes, or press Stop.")
MEASURES = {"up": "mercurivops_app_up", "seconds": "mercurivops_app_response_seconds",
            "memory": "mercurivops_app_memory_bytes"}

_SCRAPE = """global:
  scrape_interval: 15s
scrape_configs:
  - job_name: mercurivops
    metrics_path: /api/v1/metrics
    static_configs:
      - targets: ["host.docker.internal:8100"]
"""
_DATASOURCE = f"""apiVersion: 1
datasources:
  - name: Prometheus
    uid: mercurivops
    type: prometheus
    access: proxy
    url: http://{PROMETHEUS}:9090
    isDefault: true
"""
_PROVIDER = """apiVersion: 1
providers:
  - name: mercurivops
    type: file
    options:
      path: /etc/grafana/provisioning/dashboards
"""


def _dashboard(names: dict[str, str]) -> str:
    # The open measurements page has short ids only; the readable names stay in Grafana's own file on this computer.
    readable = [{"matcher": {"id": "byName", "options": label}, "properties": [{"id": "displayName", "value": name}]}
                for label, name in sorted(names.items())]
    panels = [
        {"id": number, "title": title, "type": "timeseries", "datasource": {"type": "prometheus", "uid": "mercurivops"},
         "gridPos": {"x": 0, "y": (number - 1) * 7, "w": 24, "h": 7},
         "fieldConfig": {"defaults": {"unit": unit, "min": 0}, "overrides": readable},
         "targets": [{"refId": "A", "expr": MEASURES[measure], "legendFormat": "{{app}} {{place}}"}]}
        for number, (title, measure, unit) in enumerate(
            [("Is the app answering? (1 = yes)", "up", "none"), ("Response time", "seconds", "s"),
             ("Memory", "memory", "bytes")], start=1)]
    return json.dumps({"uid": DASHBOARD, "title": "Your apps", "panels": panels, "refresh": "15s",
                       "time": {"from": "now-30m", "to": "now"}, "schemaVersion": 39})


class Monitoring:
    def __init__(self, *, run: Callable = _run, fetch: Callable = httpx.request,
                 wait: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 folder: Path | None = None):
        self._docker, self._fetch, self._wait, self._clock = run, fetch, wait, clock
        self._folder = folder or Path.home() / ".mercurivops" / "monitoring"
        self._names: dict[str, str] = {}

    def name_apps(self, names: dict[str, str]) -> None:
        """What the charts call each app, by its label. Grafana reads its file again by itself."""
        if names != self._names:
            self._names = names
            file = self._folder / "grafana" / "dashboards" / "apps.json"
            if file.exists():
                file.write_text(_dashboard(names), encoding="utf-8", newline="\n")

    def _container(self, name: str) -> str:
        found = self._docker(["container", "inspect", name, "--format", "{{.State.Running}}"], 30.0)
        if found.returncode == 0:
            return "running" if found.stdout.strip() == "true" else "stopped"
        if "no such container" in found.stderr.lower():
            return "absent"
        raise _failed("Docker could not be asked", found)

    def _answers(self, url: str) -> bool:
        try:
            return self._fetch("GET", url, timeout=3.0, trust_env=False).status_code == 200
        except httpx.HTTPError:
            return False

    def _write_settings(self) -> None:
        files = {"prometheus.yml": _SCRAPE, "grafana/datasources/prometheus.yml": _DATASOURCE,
                 "grafana/dashboards/provider.yml": _PROVIDER, "grafana/dashboards/apps.json": _dashboard(self._names)}
        for name, text in files.items():
            target = self._folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")

    def _ensure(self, name: str, arguments: list[str]) -> None:
        state = self._container(name)
        if state == "running":
            return
        done = self._docker(["start", name] if state == "stopped" else [
            "run", "--detach", "--name", name, "--pull", "never", "--network", NETWORK, "--cpus", "1",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", *arguments], 120.0)
        if done.returncode != 0:
            raise _failed(f"{name} could not be started", done)

    def start(self) -> None:
        self._write_settings()
        if self._docker(["network", "inspect", NETWORK], 30.0).returncode != 0:
            made = self._docker(["network", "create", NETWORK], 30.0)
            if made.returncode != 0:
                raise _failed("The monitoring network could not be made", made)
        self._ensure(PROMETHEUS, [
            "--memory", "300m", "--publish", "127.0.0.1:9090:9090",
            "--volume", f"{self._folder / 'prometheus.yml'}:/etc/prometheus/prometheus.yml:ro",
            "--volume", "mercurivops-prometheus:/prometheus", "prom/prometheus:latest"])
        settings = {"GF_AUTH_ANONYMOUS_ENABLED": "true", "GF_AUTH_ANONYMOUS_ORG_ROLE": "Viewer",
                    "GF_AUTH_DISABLE_LOGIN_FORM": "true", "GF_AUTH_BASIC_ENABLED": "false",
                    "GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION": "true", "GF_ANALYTICS_REPORTING_ENABLED": "false",
                    "GF_ANALYTICS_CHECK_FOR_UPDATES": "false", "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
                    "GF_PLUGINS_PREINSTALL_DISABLED": "true"}
        self._ensure(GRAFANA, [
            "--memory", "400m", "--publish", "127.0.0.1:3002:3000",
            "--volume", f"{self._folder / 'grafana'}:/etc/grafana/provisioning:ro",
            *[part for key, value in settings.items() for part in ("--env", f"{key}={value}")],
            "grafana/grafana:latest"])
        deadline = self._clock() + START_SECONDS
        while True:
            if self._answers(f"{PROMETHEUS_URL}/-/ready") and self._answers(f"{GRAFANA_URL}/api/health"):
                return
            for name in (PROMETHEUS, GRAFANA):
                if self._container(name) != "running":
                    raise AppRunError(f"{name} stopped while starting. It may not have had enough memory.")
            if self._clock() >= deadline:
                raise AppRunError(STILL_LOADING)
            self._wait(2.0)

    def stop(self) -> None:
        for name in (GRAFANA, PROMETHEUS):
            if self._container(name) == "running":
                done = self._docker(["stop", name], 60.0)
                if done.returncode != 0:
                    raise _failed(f"{name} could not be stopped", done)

    def status(self) -> dict[str, Any]:
        view: dict[str, Any] = {"state": "NOT_RUNNING", "detail": "", "dashboard": "", "prometheus": "", "apps": {}}
        try:
            states = {self._container(PROMETHEUS), self._container(GRAFANA)}
        except AppRunError as error:
            return {**view, "state": "UNAVAILABLE", "detail": str(error)}
        if "running" not in states:
            return view
        if states != {"running"}:
            return {**view, "state": "PARTLY", "detail": "Only one of the two is running."}
        apps: dict[str, dict[str, float]] = {}
        try:
            for measure, metric in MEASURES.items():
                answer = self._fetch("GET", f"{PROMETHEUS_URL}/api/v1/query", params={"query": metric},
                                     timeout=10.0, trust_env=False)
                answer.raise_for_status()
                for item in answer.json()["data"]["result"]:
                    key = f"{item['metric'].get('app', '')}:{item['metric'].get('place', '')}"
                    apps.setdefault(key, {})[measure] = float(item["value"][1])
        except (httpx.HTTPError, ValueError, KeyError):
            return {**view, "state": "STARTING"}
        if not self._answers(f"{GRAFANA_URL}/api/health"):
            return {**view, "state": "PARTLY", "apps": apps, "prometheus": PROMETHEUS_URL + "/",
                    "detail": "Prometheus is working. Grafana is not answering yet, so there are no charts."}
        return {**view, "state": "RUNNING", "dashboard": f"{GRAFANA_URL}/d/{DASHBOARD}",
                "prometheus": PROMETHEUS_URL + "/", "apps": apps}
