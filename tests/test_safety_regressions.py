"""Regressions: sign-in throttling, coverage honesty and Local Agent safety."""
from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from foundation.agent_runtime.tool_adapter import repository_inventory
from foundation.login_throttle import MAX_FAILURES_PER_ACCOUNT, WINDOW_SECONDS, LoginThrottle
from services.local_agent.agent import LocalAgentClient
from services.local_agent.terminal_exec import CommandRequest, _sandbox_command


def test_repeated_failures_are_refused_until_the_window_passes():
    clock = [0.0]
    throttle = LoginThrottle(clock=lambda: clock[0])
    for _ in range(MAX_FAILURES_PER_ACCOUNT):
        throttle.check("a@b.co", "host")
        throttle.failed("a@b.co", "host")
    with pytest.raises(HTTPException) as refused:
        throttle.check("a@b.co", "host")
    assert refused.value.status_code == 429 and int(refused.value.headers["Retry-After"]) > 0
    throttle.check("other@b.co", "host")
    throttle.check("a@b.co", "elsewhere")
    clock[0] = WINDOW_SECONDS
    throttle.check("a@b.co", "host")


def test_truncated_index_is_never_reported_complete():
    documents = [SimpleNamespace(path="requirements.txt"), *(SimpleNamespace(path=f"m{i}.py") for i in range(39))]
    assert repository_inventory(documents)["coverage_status"] == "complete"
    bounded = repository_inventory(documents, partial_index=True)
    assert bounded["coverage_status"] == "partial" and "bounded subset" in bounded["coverage_warning"]


def test_sandboxed_command_has_no_network_and_mounts_only_the_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("services.local_agent.terminal_exec.shutil.which", lambda *a, **k: "docker")
    request = CommandRequest(executable="python", args=["x.py"], cwd=str(tmp_path))
    command = _sandbox_command(request, "python", tmp_path, tmp_path, "python:3.12-slim", "name")
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("-v") + 1] == f"{tmp_path}:/work"
    assert command[command.index("-w") + 1] == "/work"
    assert command.count("-v") == 1 and command[-3:] == ["python:3.12-slim", "python", "x.py"]


def _agent(tmp_path, handler, **kwargs):
    agent = LocalAgentClient(state_file=tmp_path / "agent.json",
                             http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs)
    agent.state = {"device_id": "d", "workspace_id": "w", "device_session_token": "t"}
    return agent


def test_agent_survives_outages_but_stops_on_a_rejected_credential(tmp_path):
    calls = []

    def outage(request):
        calls.append(1)
        raise httpx.ConnectError("down", request=request)

    _agent(tmp_path, outage).run_loop(max_polls=3, interval_s=0)
    assert len(calls) == 3
    with pytest.raises(httpx.HTTPStatusError):
        _agent(tmp_path, lambda request: httpx.Response(401)).run_loop(max_polls=3, interval_s=0)


def test_agent_blocks_malformed_operations_and_unisolated_commands(tmp_path):
    agent = _agent(tmp_path, lambda request: httpx.Response(200), allow_execution=True)
    agent.grant_capabilities["g"] = {"EXECUTE_APPROVED_COMMANDS"}
    agent.sandbox._validate_grant = lambda *args: None
    agent._execution_workspace = lambda *args: SimpleNamespace(workspace_root=str(tmp_path), exec_workspace_id="e")

    def run(op_id, op_type):
        return agent._execute_operation({"id": op_id, "operation_type": op_type, "grant_id": "g",
                                         "lease_expires_at": time.time() + 60,
                                         "payload": {"executable": "python", "args": ["-V"]}}, "normal", "w")

    assert run("malformed", "ssh_private_op")["status"] == "BLOCKED"
    assert run("unisolated", "run_command")["status"] == "BLOCKED"
    agent.allow_unsandboxed_commands = True
    assert run("opted-in", "run_command")["status"] == "SUCCEEDED"


def test_metrics_are_served_once_with_http_and_managed_series(tmp_path):
    from fastapi.testclient import TestClient

    from foundation.app import create_app

    app = create_app("sqlite:///" + (tmp_path / "metrics.sqlite3").as_posix())
    with TestClient(app) as client:
        client.get("/health")
        client.get("/no-such-path")
        body = client.get("/metrics").text
    assert 'method="GET",route_group="health",status_class="2xx"' in body
    assert 'route_group="unmatched",status_class="4xx"' in body
    assert "mercurivops_managed_execution_mode" in body


def test_broker_calls_are_counted_by_outcome():
    from foundation.integrations.openconnector_adapter import _broker_client
    from foundation.observability.metrics import render_prometheus_metrics

    def down(request):
        raise httpx.ConnectError("down", request=request)

    with _broker_client("probe", httpx.MockTransport(lambda request: httpx.Response(200)), 1) as client:
        client.get("https://broker.test/")
    with pytest.raises(httpx.ConnectError), _broker_client("probe", httpx.MockTransport(down), 1) as client:
        client.get("https://broker.test/")
    body = render_prometheus_metrics()
    assert 'operation="probe",outcome="success"' in body and 'operation="probe",outcome="unreachable"' in body
