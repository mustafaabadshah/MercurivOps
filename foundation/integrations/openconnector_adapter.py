"""Open Connector (openconnector.dev) drop-in self-hosted integration broker adapter.

Official contract:
- Open Connector is Composio SDK compatible: override `base_url` and pass your
  `OPEN_CONNECTOR_PROJECT_KEY` as `api_key`.
- Keeps OAuth tokens inside your own self-hosted AES-256-GCM vault.
- Never logs, prints, or returns API key values.
- Zero breaking change: `INTEGRATION_PROVIDER` defaults to `"composio"`.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

SUPPORTED_INTEGRATION_PROVIDERS = frozenset({"composio", "openconnector"})


@dataclass(frozen=True)
class IntegrationBrokerConfig:
    provider: str
    base_url: str
    credential_configured: bool
    self_hosted: bool
    status: str
    reason: str

    def public(self) -> dict[str, Any]:
        """Return secret-free status metadata safe for API responses and model context."""
        return {
            "provider": self.provider,
            "base_url": self.base_url or None,
            "credential_configured": self.credential_configured,
            "self_hosted": self.self_hosted,
            "status": self.status,
            "reason": self.reason,
        }


def _validate_base_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        return ""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("OPEN_CONNECTOR_BASE_URL must be an http(s) URL without embedded credentials.")
    return url


def resolve_integration_broker_config(
    *,
    environ: Mapping[str, str] | None = None,
) -> IntegrationBrokerConfig:
    """Lazily resolve the active integration broker (`composio` default or `openconnector`)."""
    env = os.environ if environ is None else environ
    raw_provider = str(env.get("INTEGRATION_PROVIDER", "composio") or "composio").strip().lower()
    if raw_provider not in SUPPORTED_INTEGRATION_PROVIDERS:
        return IntegrationBrokerConfig(
            provider=raw_provider,
            base_url="",
            credential_configured=False,
            self_hosted=False,
            status="unsupported",
            reason=f"Unsupported INTEGRATION_PROVIDER '{raw_provider}'. Use 'composio' or 'openconnector'.",
        )

    if raw_provider == "composio":
        configured = bool(str(env.get("COMPOSIO_API_KEY", "") or "").strip())
        return IntegrationBrokerConfig(
            provider="composio",
            base_url="",
            credential_configured=configured,
            self_hosted=False,
            status="configured" if configured else "not_configured",
            reason=(
                "Composio API key is loaded in the process environment."
                if configured
                else "COMPOSIO_API_KEY is not loaded in the process environment."
            ),
        )

    raw_base = str(env.get("OPEN_CONNECTOR_BASE_URL") or env.get("OPENCONNECTOR_BASE_URL") or "").strip()
    try:
        base_url = _validate_base_url(raw_base)
    except ValueError as exc:
        return IntegrationBrokerConfig(
            provider="openconnector",
            base_url="",
            credential_configured=False,
            self_hosted=True,
            status="invalid_configuration",
            reason=str(exc),
        )

    api_key = str(env.get("OPEN_CONNECTOR_PROJECT_KEY") or env.get("OPENCONNECTOR_API_KEY") or "").strip()
    configured = bool(base_url and api_key)
    if not base_url:
        reason = "OPEN_CONNECTOR_BASE_URL is not configured (set e.g. http://localhost:3001)."
    elif not api_key:
        reason = "OPEN_CONNECTOR_PROJECT_KEY is not loaded in the process environment."
    else:
        reason = "Open Connector is configured locally (live reachability not yet verified)."
    return IntegrationBrokerConfig(
        provider="openconnector",
        base_url=base_url,
        credential_configured=configured,
        self_hosted=True,
        status="configured" if configured else "not_configured",
        reason=reason,
    )


def build_openconnector_headers(
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build auth headers for Open Connector HTTP calls without exposing the key elsewhere."""
    env = os.environ if environ is None else environ
    api_key = str(env.get("OPEN_CONNECTOR_PROJECT_KEY") or env.get("OPENCONNECTOR_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("OPEN_CONNECTOR_PROJECT_KEY is not configured.")
    return {"x-api-key": api_key, "Accept": "application/json"}


def probe_openconnector_health(
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    """Read-only reachability check against Open Connector `/health` (never prints credentials)."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"reachable": False, "status": cfg.status, "reason": cfg.reason, "http_status": None}
    url = f"{cfg.base_url}/health"
    try:
        with httpx.Client(transport=transport, timeout=timeout_sec) as client:
            resp = client.get(url, headers=build_openconnector_headers(environ=environ))
        ok = resp.status_code == 200
        return {
            "reachable": ok,
            "status": "reachable" if ok else "http_error",
            "reason": "Open Connector responded HTTP 200." if ok else f"Open Connector returned HTTP {resp.status_code}.",
            "http_status": resp.status_code,
        }
    except httpx.HTTPError as exc:
        return {
            "reachable": False,
            "status": "unreachable",
            "reason": f"Open Connector unreachable ({type(exc).__name__}).",
            "http_status": None,
        }
