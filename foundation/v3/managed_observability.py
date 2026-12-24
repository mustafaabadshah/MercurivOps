"""Lightweight in-process observability for MercurivOps managed Composio execution (P6.7L).

This module intentionally avoids adding a heavyweight telemetry dependency. It provides
bounded-cardinality in-process counters/gauges, Prometheus text rendering for /metrics,
and structured log-based alert events with an optional sink hook for external alerting.
No secrets, tenant IDs, user IDs, session IDs, or vendor credentials are recorded here.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from foundation.v3.github_engineering import redact_ci_logs

logger = logging.getLogger("mercurivops.managed_execution")

ALLOWED_COUNTERS = frozenset({
    "mercurivops_managed_tool_executions_total",
    "mercurivops_managed_tool_denials_total",
    "mercurivops_managed_tool_unavailable_total",
    "mercurivops_managed_vendor_tool_requests_total",
    "mercurivops_managed_session_creations_total",
    "mercurivops_managed_session_reuse_total",
    "mercurivops_managed_session_evictions_total",
    "mercurivops_managed_auth_events_total",
    "mercurivops_managed_repository_grant_events_total",
    "mercurivops_managed_db_fail_closed_total",
    "mercurivops_managed_alerts_total",
})

ALLOWED_GAUGES = frozenset({
    "mercurivops_managed_execution_mode",
    "mercurivops_managed_execution_configured",
    "mercurivops_managed_session_cache_entries",
})

ALLOWED_LABEL_KEYS = frozenset({
    "mode",
    "outcome",
    "reason",
    "event",
    "tool",
    "severity",
    "code",
    "purpose",
})

_LABEL_VALUE_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_APP_METRICS_LOCK = threading.Lock()


def _clean_label(value: Any) -> str:
    cleaned = _LABEL_VALUE_RE.sub("_", str(value))[:64]
    return cleaned or "unknown"


def _format_value(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


class ManagedExecutionMetrics:
    """Thread-safe bounded-cardinality counters, gauges, and alert emission."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._alert_sinks: list[Callable[[dict[str, Any]], None]] = []

    @staticmethod
    def _label_key(labels: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        key: list[tuple[str, str]] = []
        for name, value in labels.items():
            if name not in ALLOWED_LABEL_KEYS:
                raise ValueError(f"Unsupported managed metric label: {name}")
            key.append((name, _clean_label(value)))
        return tuple(sorted(key))

    def add_alert_sink(self, sink: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if sink not in self._alert_sinks:
                self._alert_sinks.append(sink)

    def increment(self, name: str, amount: int | float = 1, **labels: Any) -> None:
        if name not in ALLOWED_COUNTERS:
            raise ValueError(f"Unsupported managed counter: {name}")
        key = (name, self._label_key(labels))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0.0) + float(amount)

    def set_gauge(self, name: str, value: int | float, **labels: Any) -> None:
        if name not in ALLOWED_GAUGES:
            raise ValueError(f"Unsupported managed gauge: {name}")
        key = (name, self._label_key(labels))
        with self._lock:
            self._gauges[key] = float(value)

    def counter_value(self, name: str, **labels: Any) -> float:
        key = (name, self._label_key(labels))
        with self._lock:
            return float(self._counters.get(key, 0.0))

    def gauge_value(self, name: str, **labels: Any) -> float:
        key = (name, self._label_key(labels))
        with self._lock:
            return float(self._gauges.get(key, 0.0))

    def emit_alert(
        self,
        code: str,
        *,
        severity: str = "warning",
        detail: str = "",
        **labels: Any,
    ) -> dict[str, Any]:
        """Record an alert counter and emit a structured log line for external routing.

        Alert codes are fixed, short identifiers; detail is redacted and truncated.
        An optional sink may be registered for tests or external alert dispatch.
        """
        normalized_code = _clean_label(code).replace(".", "_")
        normalized_severity = (
            "critical" if severity in {"critical", "fatal"}
            else "error" if severity == "error"
            else "warning"
        )
        self.increment(
            "mercurivops_managed_alerts_total",
            code=normalized_code,
            severity=normalized_severity,
        )
        safe_detail, _, _ = redact_ci_logs(str(detail or ""), max_bytes=300)
        event: dict[str, Any] = {
            "event": "managed_execution_alert",
            "code": normalized_code,
            "severity": normalized_severity,
            "detail": safe_detail or "",
        }
        if labels:
            event["labels"] = {k: _clean_label(v) for k, v in sorted(labels.items()) if k in ALLOWED_LABEL_KEYS}
        line = json.dumps(event, sort_keys=True, separators=(",", ":"))
        if normalized_severity in {"critical", "error"}:
            logger.error("managed_execution_alert %s", line)
        else:
            logger.warning("managed_execution_alert %s", line)
        with self._lock:
            sinks = list(self._alert_sinks)
        for sink in sinks:
            try:
                sink(event)
            except Exception:
                logger.debug("managed alert sink raised; continuing", exc_info=True)
        return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = [
                {"name": name, "labels": dict(labels), "value": value}
                for (name, labels), value in sorted(self._counters.items())
            ]
            gauges = [
                {"name": name, "labels": dict(labels), "value": value}
                for (name, labels), value in sorted(self._gauges.items())
            ]
        return {"counters": counters, "gauges": gauges}

    @staticmethod
    def _render_metric_line(name: str, labels: dict[str, str], value: float) -> str:
        if labels:
            rendered = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
            return f"{name}{{{rendered}}} {_format_value(value)}"
        return f"{name} {_format_value(value)}"

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), value in sorted(self._counters.items()):
                lines.append(self._render_metric_line(name, dict(labels), value))
            for (name, labels), value in sorted(self._gauges.items()):
                lines.append(self._render_metric_line(name, dict(labels), value))
        return "\n".join(lines) + ("\n" if lines else "")


def get_app_managed_metrics(app_state: Any) -> ManagedExecutionMetrics:
    """Return the shared ManagedExecutionMetrics bound to FastAPI app.state."""
    existing = getattr(app_state, "managed_execution_metrics", None)
    if isinstance(existing, ManagedExecutionMetrics):
        return existing
    with _APP_METRICS_LOCK:
        existing = getattr(app_state, "managed_execution_metrics", None)
        if isinstance(existing, ManagedExecutionMetrics):
            return existing
        metrics = ManagedExecutionMetrics()
        app_state.managed_execution_metrics = metrics
        return metrics
