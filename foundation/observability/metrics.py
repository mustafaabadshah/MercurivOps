"""Bounded-label Prometheus exposition metrics for MercurivOps (zero heavy dependencies).

Strict cardinality invariant:
- Never include user_id, workspace_id, repository_id, game_id, tokens, or raw prompts in labels.
- Only bounded enums (method, route_group, status_class, provider, outcome) are permitted.
"""
from __future__ import annotations

import threading
from collections import Counter

_LOCK = threading.Lock()
_HTTP_REQUESTS: Counter[tuple[str, str, str]] = Counter()
_AGENT_RUNS: Counter[tuple[str, str]] = Counter()
_BROKER_CALLS: Counter[tuple[str, str, str]] = Counter()

# The newest look at each running app, by (app short id, place). At most two per project.
_APPS: dict[tuple[str, str], dict[str, float]] = {}
_APP_METRICS = {"up": ("mercurivops_app_up", "1 when the app passes its health check."),
                "seconds": ("mercurivops_app_response_seconds", "How long the health check took."),
                "memory": ("mercurivops_app_memory_bytes", "Memory the app uses.")}
_ALLOWED_STATUS_CLASSES = frozenset({"2xx", "3xx", "4xx", "5xx", "other"})


def _status_class(code: int) -> str:
    if 200 <= code < 300:
        return "2xx"
    if 300 <= code < 400:
        return "3xx"
    if 400 <= code < 500:
        return "4xx"
    if 500 <= code < 600:
        return "5xx"
    return "other"


def record_http_request(*, method: str, route_group: str, status_code: int) -> None:
    m = (method or "OTHER").upper()[:10]
    rg = (route_group or "other").lower()[:32]
    sc = _status_class(int(status_code))
    if sc not in _ALLOWED_STATUS_CLASSES:
        sc = "other"
    with _LOCK:
        _HTTP_REQUESTS[(m, rg, sc)] += 1


def record_agent_run(*, outcome: str) -> None:
    out = (outcome or "unknown").lower()[:32]
    with _LOCK:
        _AGENT_RUNS[(out,)] += 1


def record_broker_call(*, provider: str, operation: str, outcome: str) -> None:
    prov = (provider or "unknown").lower()[:24]
    op = (operation or "other").lower()[:32]
    out = (outcome or "unknown").lower()[:24]
    with _LOCK:
        _BROKER_CALLS[(prov, op, out)] += 1


def record_app(app: str, place: str, values: dict[str, float] | None) -> None:
    """Keep the newest measurements of one app, or forget it when there is no app."""
    with _LOCK:
        if values is None:
            _APPS.pop((app, place), None)
        else:
            _APPS[(app, place)] = values


def render_prometheus_metrics() -> str:
    """Render Prometheus text exposition format (version 0.0.4)."""
    lines = [
        "# HELP mercurivops_http_requests_total Total HTTP requests by method, bounded route group, and status class.",
        "# TYPE mercurivops_http_requests_total counter",
    ]
    with _LOCK:
        for (m, rg, sc), count in sorted(_HTTP_REQUESTS.items()):
            lines.append(f'mercurivops_http_requests_total{{method="{m}",route_group="{rg}",status_class="{sc}"}} {count}')
        lines.append("# HELP mercurivops_agent_runs_total Total agent runs by terminal outcome.")
        lines.append("# TYPE mercurivops_agent_runs_total counter")
        for (out,), count in sorted(_AGENT_RUNS.items()):
            lines.append(f'mercurivops_agent_runs_total{{outcome="{out}"}} {count}')
        lines.append("# HELP mercurivops_broker_calls_total Total integration broker calls by provider, operation, and outcome.")
        lines.append("# TYPE mercurivops_broker_calls_total counter")
        for (prov, op, out), count in sorted(_BROKER_CALLS.items()):
            lines.append(f'mercurivops_broker_calls_total{{provider="{prov}",operation="{op}",outcome="{out}"}} {count}')
        for measure, (name, help_text) in _APP_METRICS.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} gauge")
            for (app, place), values in sorted(_APPS.items()):
                if measure in values:
                    lines.append(f'{name}{{app="{app}",place="{place}"}} {values[measure]:g}')
    return "\n".join(lines) + "\n"
