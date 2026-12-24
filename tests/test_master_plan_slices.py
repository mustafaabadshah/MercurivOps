from __future__ import annotations

import base64

import httpx

from foundation.agent_runtime.repository_intent import (
    annotate_planning_evidence_status,
    strip_ascii_progress_bars,
)
from foundation.integrations.broker import IntegrationBroker, OpenConnectorBroker
from foundation.integrations.openconnector_adapter import fetch_github_repo_snapshot_via_openconnector
from foundation.observability.metrics import (
    record_agent_run,
    record_broker_call,
    record_http_request,
    render_prometheus_metrics,
)


def test_openconnector_implements_integration_broker_protocol() -> None:
    broker = OpenConnectorBroker(environ={})
    assert isinstance(broker, IntegrationBroker)
    assert broker.provider == "openconnector"


def test_strip_ascii_progress_bars() -> None:
    raw = "Plan ready\n\nWeek 1: ████████████████████░░░░\n\nDone."
    cleaned = strip_ascii_progress_bars(raw)
    assert "█" not in cleaned
    assert "Plan ready" in cleaned and "Done." in cleaned


def test_annotate_planning_evidence_status() -> None:
    unverified = annotate_planning_evidence_status(
        "Here is a draft plan.",
        intent="deployment_analysis",
        has_snapshot_evidence=False,
        has_tool_receipts=False,
        has_drafted_plan=False,
    )
    assert "`Draft (unverified)`" in unverified

    verified_plan = annotate_planning_evidence_status(
        "Here is a verified plan.",
        intent="cicd_audit",
        has_snapshot_evidence=True,
        has_tool_receipts=False,
        has_drafted_plan=True,
    )
    assert "`Plan registered (repository reviewed)`" in verified_plan

    advisory = annotate_planning_evidence_status(
        "Here is an analysis.",
        intent="repository_investigation",
        has_snapshot_evidence=False,
        has_tool_receipts=True,
        has_drafted_plan=False,
    )
    assert "`Repository reviewed`" in advisory

    self_claimed = annotate_planning_evidence_status(
        "Status: PLAN_VERIFIED",
        intent="deployment_analysis",
        has_snapshot_evidence=False,
        has_tool_receipts=False,
        has_drafted_plan=False,
    )
    assert "`Draft (unverified)`" in self_claimed


def test_prometheus_metrics_bounded_labels() -> None:
    record_http_request(method="GET", route_group="integrations", status_code=200)
    record_agent_run(outcome="completed")
    record_broker_call(provider="openconnector", operation="list_repos", outcome="ok")
    text = render_prometheus_metrics()
    assert "mercurivops_http_requests_total" in text
    assert 'route_group="integrations"' in text
    assert 'status_class="2xx"' in text
    assert "mercurivops_agent_runs_total" in text
    assert "mercurivops_broker_calls_total" in text
    assert "user_id" not in text
    assert "repository_id" not in text


def test_fetch_github_repo_snapshot_skips_secrets() -> None:
    env = {
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "https://api.openconnector.dev",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_key",
    }
    encoded_df = base64.b64encode(b"FROM python:3.12-slim\n").decode("ascii")

    def handler(req: httpx.Request) -> httpx.Response:
        body = req.content.decode("utf-8")
        if '"/repos/org/app"' in body:
            return httpx.Response(200, json={"status": 200, "data": {"default_branch": "main", "private": True}})
        if "/commits/main" in body:
            return httpx.Response(200, json={"status": 200, "data": {"sha": "abc123def456"}})
        if "/git/trees/abc123def456" in body:
            return httpx.Response(200, json={"status": 200, "data": {"tree": [
                {"path": "Dockerfile", "type": "blob"},
                {"path": ".env", "type": "blob"},
                {"path": "keys/prod.pem", "type": "blob"},
            ]}})
        if "/contents/Dockerfile" in body:
            return httpx.Response(200, json={"status": 200, "data": {"encoding": "base64", "size": 22, "content": encoded_df}})
        return httpx.Response(404, json={"error": "unexpected"})

    snap = fetch_github_repo_snapshot_via_openconnector(
        connection_id="conn_1",
        full_name="org/app",
        environ=env,
        transport=httpx.MockTransport(handler),
    )
    assert snap["ok"] is True
    assert snap["commit_sha"] == "abc123def456"
    assert snap["private"] is True
    assert snap["has_dockerfile"] is True
    assert snap["selected_files"] == ["Dockerfile"]
    assert ".env" not in snap["selected_files"]
    assert "keys/prod.pem" not in snap["selected_files"]
