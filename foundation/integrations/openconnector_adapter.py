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
import re
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache, partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx

from foundation.observability.metrics import record_broker_call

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
    hostname = (urlsplit(base_url).hostname or "").lower() if base_url else ""
    self_hosted = not (
        hostname == "openconnector.dev" or hostname.endswith(".openconnector.dev")
    )
    if not base_url:
        reason = "OPEN_CONNECTOR_BASE_URL is not configured (set e.g. https://api.openconnector.dev or http://localhost:3001)."
    elif not api_key:
        reason = "OPEN_CONNECTOR_PROJECT_KEY is not loaded in the process environment."
    elif self_hosted:
        reason = "Open Connector (self-hosted) is configured (live reachability not yet verified)."
    else:
        reason = "Open Connector Cloud is configured (live reachability not yet verified)."
    return IntegrationBrokerConfig(
        provider="openconnector",
        base_url=base_url,
        credential_configured=configured,
        self_hosted=self_hosted,
        status="configured" if configured else "not_configured",
        reason=reason,
    )


@lru_cache(maxsize=1)
def _shared_client() -> httpx.Client:
    """One thread-safe client per process, so consecutive broker calls skip the TLS handshake.

    It holds no credential: every call passes its own headers, and cookies are not kept.
    """
    return httpx.Client(cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])))


@contextmanager
def _broker_client(operation: str, transport: Any, timeout: float):
    """An HTTP client whose every broker call is counted by operation and outcome."""
    def count(outcome: str) -> None:
        record_broker_call(provider="openconnector", operation=operation, outcome=outcome)

    def send(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = client.request(method, url, timeout=timeout, **kwargs)
        count("success" if response.status_code < 400 else "error")
        return response

    def calls(client: httpx.Client) -> SimpleNamespace:
        return SimpleNamespace(get=partial(send, client, "GET"), post=partial(send, client, "POST"))

    try:
        if transport is None:
            yield calls(_shared_client())
        else:
            with httpx.Client(transport=transport) as client:
                yield calls(client)
    except httpx.TransportError:
        count("unreachable")
        raise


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
    """Read-only reachability check against Open Connector `/api/v1/connections` (never prints credentials)."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"reachable": False, "status": cfg.status, "reason": cfg.reason, "http_status": None}
    url = f"{cfg.base_url}/api/v1/connections"
    try:
        with _broker_client("health", transport, timeout_sec) as client:
            resp = client.get(url, headers=build_openconnector_headers(environ=environ))
        ok = resp.status_code == 200
        connections_total: int | None = None
        if ok and "json" in (resp.headers.get("content-type") or "").lower():
            payload = resp.json()
            if isinstance(payload, dict) and isinstance(payload.get("total"), int):
                connections_total = payload["total"]
        return {
            "reachable": ok,
            "status": "reachable" if ok else "http_error",
            "reason": "Open Connector responded HTTP 200." if ok else f"Open Connector returned HTTP {resp.status_code}.",
            "http_status": resp.status_code,
            "connections_total": connections_total,
        }
    except httpx.HTTPError as exc:
        return {
            "reachable": False,
            "status": "unreachable",
            "reason": f"Open Connector unreachable ({type(exc).__name__}).",
            "http_status": None,
        }


def _safe_extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return [item for item in payload["items"] if isinstance(item, dict)]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def list_openconnector_auth_configs(
    *,
    toolkit: str | None = None,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """List secret-free Auth Config metadata from Open Connector (`GET /api/v1/auth-configs`)."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"ok": False, "status": cfg.status, "items": [], "reason": cfg.reason}
    try:
        with _broker_client("list_auth_configs", transport, timeout_sec) as client:
            resp = client.get(f"{cfg.base_url}/api/v1/auth-configs", headers=build_openconnector_headers(environ=environ))
        if resp.status_code != 200:
            return {
                "ok": False,
                "status": "http_error",
                "http_status": resp.status_code,
                "items": [],
                "reason": f"Open Connector auth-configs returned HTTP {resp.status_code}.",
            }
        raw_items = _safe_extract_items(resp.json())
        target = (toolkit or "").strip().lower()
        items: list[dict[str, Any]] = []
        for row in raw_items:
            row_toolkit = str(row.get("toolkit") or row.get("toolkitSlug") or row.get("provider") or "").strip().lower()
            if target and row_toolkit != target:
                continue
            items.append({
                "id": str(row.get("id") or row.get("authConfigId") or ""),
                "toolkit": row_toolkit,
                "name": str(row.get("name") or row.get("displayName") or ""),
                "auth_method_id": str(row.get("authMethodId") or row.get("authMethod") or ""),
                "status": str(row.get("status") or "active"),
            })
        return {"ok": True, "status": "ok", "http_status": 200, "items": items, "reason": f"Found {len(items)} auth config(s)."}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "unreachable", "items": [], "reason": f"Open Connector unreachable ({type(exc).__name__})."}


def list_openconnector_connections(
    *,
    toolkit: str | None = None,
    user_id: str | None = None,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """List secret-free connection metadata from Open Connector (`GET /api/v1/connections`)."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"ok": False, "status": cfg.status, "items": [], "reason": cfg.reason}
    try:
        with _broker_client("list_connections", transport, timeout_sec) as client:
            resp = client.get(f"{cfg.base_url}/api/v1/connections", headers=build_openconnector_headers(environ=environ))
        if resp.status_code != 200:
            return {
                "ok": False,
                "status": "http_error",
                "http_status": resp.status_code,
                "items": [],
                "reason": f"Open Connector connections returned HTTP {resp.status_code}.",
            }
        raw_items = _safe_extract_items(resp.json())
        target_toolkit = (toolkit or "").strip().lower()
        target_user = (user_id or "").strip()
        items: list[dict[str, Any]] = []
        for row in raw_items:
            row_toolkit = str(row.get("toolkit") or row.get("toolkitSlug") or row.get("provider") or "").strip().lower()
            row_user = str(row.get("userId") or row.get("user_id") or "").strip()
            if target_toolkit and row_toolkit != target_toolkit:
                continue
            if target_user and row_user != target_user:
                continue
            items.append({
                "id": str(row.get("id") or row.get("connectionId") or ""),
                "toolkit": row_toolkit,
                "user_id": row_user,
                "status": str(row.get("status") or "unknown").lower(),
                "label": str(row.get("label") or row.get("displayName") or ""),
                "auth_config_id": str(row.get("authConfigId") or ""),
                "created_at": str(row.get("createdAt") or row.get("created_at") or ""),
            })
        return {"ok": True, "status": "ok", "http_status": 200, "items": items, "reason": f"Found {len(items)} connection(s)."}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "unreachable", "items": [], "reason": f"Open Connector unreachable ({type(exc).__name__})."}


# Governed access needs a GitHub App sign-in. ``github.app`` is that by definition.
# ``github.oauth2`` also works with a GitHub App's client ID, but the same method signs in
# classic OAuth Apps with account-wide ``repo`` scope, so it needs proof from GitHub.
GITHUB_APP_AUTH_METHOD = "github.app"
GITHUB_OAUTH_AUTH_METHOD = "github.oauth2"


class UnsupportedBrokerCapabilityError(RuntimeError):
    """The active integration broker cannot perform the requested operation."""


class ConnectorUnavailable(RuntimeError):
    """A read did not get an answer. Nothing was changed, so trying again is safe."""


def _require_openconnector(environ: Mapping[str, str] | None) -> IntegrationBrokerConfig:
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        raise PermissionError(f"Open Connector is not usable: {cfg.reason}")
    return cfg


def _require_connection_id(connection_id: str) -> str:
    cid = (connection_id or "").strip()
    if not cid or any(token in cid for token in ("/", "..", "?", "#")):
        raise PermissionError("Invalid Open Connector connection ID.")
    return cid


def require_active_openconnector_github_connection(
    *,
    connection_id: str,
    user_id: str,
    auth_config_id: str | None = None,
    github_app_proven: bool = False,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """Re-read one connection and fail closed unless it is this user's active GitHub connection.

    ``github_app_proven`` skips only the extra GitHub call that proves the token kind, for a caller
    that has just made it. The connection itself is always read again.
    """
    cfg = _require_openconnector(environ)
    cid = _require_connection_id(connection_id)
    try:
        with _broker_client("get_connection", transport, timeout_sec) as client:
            resp = client.get(f"{cfg.base_url}/api/v1/connections/{cid}", headers=build_openconnector_headers(environ=environ))
        row = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise PermissionError(f"Open Connector connection could not be verified ({type(exc).__name__}).") from None
    if not isinstance(row, dict):
        raise PermissionError(f"Open Connector connection could not be verified (HTTP {resp.status_code}).")
    if str(row.get("id") or "") != cid or str(row.get("toolkitSlug") or row.get("toolkit") or "").lower() != "github":
        raise PermissionError("Open Connector connection does not match the requested GitHub connection.")
    if not user_id or str(row.get("userId") or "") != user_id:
        raise PermissionError("Open Connector connection belongs to a different user.")
    if str(row.get("status") or "").lower() != "active" or row.get("disabled"):
        raise PermissionError("Open Connector GitHub connection is revoked, disabled or inactive.")
    if auth_config_id and str(row.get("authConfigId") or "") != auth_config_id:
        raise PermissionError("Open Connector connection was not created with the configured GitHub App auth config.")
    method = str(row.get("authMethodId") or "")
    if method == GITHUB_APP_AUTH_METHOD:
        return row
    if method == GITHUB_OAUTH_AUTH_METHOD and auth_config_id and row.get("grantedScopes") == []:
        if github_app_proven:
            return row
        # GitHub answers this only for GitHub App user tokens; classic tokens get 403.
        status, _ = openconnector_github_proxy(
            connection_id=cid, user_id=user_id, method="GET", endpoint="/user/installations",
            environ=environ, transport=transport, timeout_sec=timeout_sec,
        )
        if status == 200:
            return row
    raise PermissionError("Open Connector connection is not a GitHub App sign-in.")


def openconnector_github_proxy(
    *,
    connection_id: str,
    user_id: str,
    method: str,
    endpoint: str,
    query: dict[str, str] | None = None,
    body: Any = None,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 20.0,
) -> tuple[int, Any]:
    """Send one GitHub REST request through the connection proxy; return (upstream status, data).

    A write whose outcome cannot be known raises TimeoutError so the caller reconciles
    by reading, never by retrying.
    """
    cfg = _require_openconnector(environ)
    cid = _require_connection_id(connection_id)
    verb = method.upper()
    # PUT is allowed for one thing only: merging a pull request the owner approved.
    merging = verb == "PUT" and re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/\d+/merge", endpoint)
    if verb not in {"GET", "POST", "PATCH"} and not merging:
        raise UnsupportedBrokerCapabilityError(f"HTTP method {verb} is not permitted through the GitHub proxy.")
    request: dict[str, Any] = {"userId": user_id, "method": verb, "endpoint": endpoint}
    if query:
        request["query"] = query
    if body is not None:
        request["body"] = body
    unknown = TimeoutError if verb != "GET" else ConnectorUnavailable
    # Reading again changes nothing; a write is sent once.
    attempts = 2 if verb == "GET" else 1
    for attempt in range(1, attempts + 1):
        try:
            with _broker_client("github_proxy", transport, timeout_sec) as client:
                resp = client.post(
                    f"{cfg.base_url}/api/v1/connections/{cid}/proxy",
                    headers={**build_openconnector_headers(environ=environ), "Content-Type": "application/json"},
                    json=request,
                )
        except httpx.TransportError as exc:
            if attempt < attempts:
                continue
            raise unknown(f"Open Connector did not answer ({type(exc).__name__}).") from None
        if attempt == attempts or not (resp.status_code >= 500 or resp.status_code == 408):
            break
    if resp.status_code in {401, 403, 404, 409, 410}:
        # The broker itself refused; GitHub errors arrive inside a 200 envelope.
        raise PermissionError(f"Open Connector refused the GitHub request (HTTP {resp.status_code}).")
    if resp.status_code >= 500 or resp.status_code in {408, 429}:  # 429: too many requests just now
        raise unknown(f"Open Connector proxy returned HTTP {resp.status_code}.")
    if resp.status_code != 200:
        raise RuntimeError(f"Open Connector proxy returned HTTP {resp.status_code}.")
    try:
        payload = resp.json()
        upstream = payload["status"]
    except (ValueError, KeyError, TypeError):
        raise unknown("Open Connector proxy returned an unrecognised response.") from None
    if not isinstance(upstream, int):
        raise unknown("Open Connector proxy returned an unrecognised response.")
    return upstream, payload.get("data")


def create_openconnector_connect_link(
    *,
    toolkit: str,
    user_id: str,
    auth_config_id: str | None = None,
    scopes: list[str] | None = None,
    ttl_ms: int = 600_000,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 10.0,
) -> dict[str, Any]:
    """Create a hosted OAuth/credential connect link via `POST /api/v1/toolkits/{toolkit}/connect-links`."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"ok": False, "status": cfg.status, "code": "NOT_CONFIGURED", "message": cfg.reason, "fix": None, "url": None}
    slug = (toolkit or "").strip().lower()
    if not slug or "/" in slug or ".." in slug:
        return {"ok": False, "status": "invalid_request", "code": "INVALID_TOOLKIT", "message": "Invalid toolkit slug.", "fix": None, "url": None}
    body: dict[str, Any] = {"userId": user_id, "ttlMs": ttl_ms}
    if auth_config_id:
        body["authConfigId"] = auth_config_id
    if scopes:
        body["scopes"] = list(scopes)
    try:
        with _broker_client("create_connect_link", transport, timeout_sec) as client:
            resp = client.post(
                f"{cfg.base_url}/api/v1/toolkits/{slug}/connect-links",
                headers={**build_openconnector_headers(environ=environ), "Content-Type": "application/json"},
                json=body,
            )
        payload = resp.json() if "json" in (resp.headers.get("content-type") or "").lower() else {}
        if resp.status_code in {200, 201} and isinstance(payload, dict) and payload.get("url"):
            url = str(payload["url"])
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return {"ok": False, "status": "invalid_response", "code": "INVALID_URL", "message": "Open Connector returned an invalid redirect URL.", "fix": None, "url": None}
            return {
                "ok": True,
                "status": "link_created",
                "http_status": resp.status_code,
                "url": url,
                "link_id": str(payload.get("linkId") or ""),
                "connection_id": str(payload.get("connectionId") or ""),
                "expires_at": payload.get("expiresAt"),
                "code": None,
                "message": "Connect link created.",
                "fix": None,
            }
        err_code = str(payload.get("code") or "") if isinstance(payload, dict) else ""
        err_msg = str(payload.get("message") or f"Open Connector returned HTTP {resp.status_code}.") if isinstance(payload, dict) else f"Open Connector returned HTTP {resp.status_code}."
        err_fix = str(payload.get("fix") or "") or None if isinstance(payload, dict) else None
        return {
            "ok": False,
            "status": "auth_config_required" if "AUTH_CONFIG_REQUIRED" in err_code else "http_error",
            "http_status": resp.status_code,
            "code": err_code or "OPENCONNECTOR_ERROR",
            "message": err_msg,
            "fix": err_fix,
            "url": None,
        }
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "unreachable", "code": "UNREACHABLE", "message": f"Open Connector unreachable ({type(exc).__name__}).", "fix": None, "url": None}


def list_github_repos_via_openconnector(
    *,
    connection_id: str,
    per_page: int = 30,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 12.0,
) -> dict[str, Any]:
    """List accessible GitHub repositories via Open Connector proxy (`POST /api/v1/connections/{id}/proxy`)."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"ok": False, "status": cfg.status, "repos": [], "reason": cfg.reason}
    cid = (connection_id or "").strip()
    if not cid or "/" in cid or ".." in cid:
        return {"ok": False, "status": "invalid_request", "repos": [], "reason": "Invalid connection ID."}
    try:
        with _broker_client("list_repositories", transport, timeout_sec) as client:
            resp = client.post(
                f"{cfg.base_url}/api/v1/connections/{cid}/proxy",
                headers={**build_openconnector_headers(environ=environ), "Content-Type": "application/json"},
                json={
                    "method": "GET",
                    "endpoint": "/user/repos",
                    "query": {"sort": "updated", "per_page": str(min(max(int(per_page), 1), 100))},
                },
            )
        if resp.status_code not in {200, 201}:
            return {
                "ok": False,
                "status": "http_error",
                "http_status": resp.status_code,
                "repos": [],
                "reason": f"Open Connector GitHub proxy returned HTTP {resp.status_code}.",
            }
        payload = resp.json() if "json" in (resp.headers.get("content-type") or "").lower() else []
        raw_repos = payload
        if isinstance(payload, dict):
            raw_repos = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("body") if isinstance(payload.get("body"), list) else payload.get("items") or []
        repos: list[dict[str, Any]] = []
        if isinstance(raw_repos, list):
            for r in raw_repos:
                if not isinstance(r, dict) or not r.get("full_name"):
                    continue
                repos.append({
                    "full_name": str(r["full_name"]),
                    "html_url": str(r.get("html_url") or f"https://github.com/{r['full_name']}"),
                    "private": bool(r.get("private")),
                    "default_branch": str(r.get("default_branch") or "main"),
                    "language": str(r.get("language") or "") or None,
                    "description": str(r.get("description") or "")[:200] or None,
                })
        return {"ok": True, "status": "ok", "http_status": resp.status_code, "repos": repos, "reason": f"Found {len(repos)} repository(ies)."}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "unreachable", "repos": [], "reason": f"Open Connector unreachable ({type(exc).__name__})."}


def _priority_for_repo_path(path: str) -> tuple[int, str]:
    """Deterministic priority score (lower = higher priority) for deployment/architecture analysis."""
    pl = path.lower()
    base = pl.rsplit("/", 1)[-1]
    if base.startswith("dockerfile") or base.startswith("docker-compose") or base == "compose.yml" or base == "compose.yaml":
        return (0, pl)
    if pl.startswith(".github/workflows/") and (pl.endswith(".yml") or pl.endswith(".yaml")):
        return (1, pl)
    if base in {"requirements.txt", "pyproject.toml", "package.json", "alembic.ini", "poetry.lock", "uv.lock"} or base.endswith("requirements.txt"):
        return (2, pl)
    if base in {".env.example", "readme.md"} or pl.startswith(("k8s/", "helm/", "terraform/", "deploy/", "infra/")):
        return (3, pl)
    if any(tok in pl for tok in ("/main.py", "/app.py", "/health.py", "/api/", "/agents/", "/settings.py", "/config.py", "/database.py", "/db.py", "/models.py", "vite.config", "tsconfig.json")):
        return (4, pl)
    return (9, pl)


def _is_sensitive_env_path(path: str) -> bool:
    base = path.lower().rsplit("/", 1)[-1]
    if base in {".env.example", ".env.sample", ".env.template"}:
        return False
    return base == ".env" or base.startswith(".env.") or base.endswith((".pem", ".key", ".p12", ".pfx", ".keystore"))


def _openconnector_proxy_get(
    client: Any,
    *,
    base_url: str,
    headers: dict[str, str],
    connection_id: str,
    endpoint: str,
    query: dict[str, str] | None = None,
) -> tuple[int, Any]:
    body: dict[str, Any] = {"method": "GET", "endpoint": endpoint}
    if query:
        body["query"] = query
    resp = client.post(
        f"{base_url}/api/v1/connections/{connection_id}/proxy",
        headers={**headers, "Content-Type": "application/json"},
        json=body,
    )
    if resp.status_code not in {200, 201}:
        return resp.status_code, None
    payload = resp.json() if "json" in (resp.headers.get("content-type") or "").lower() else {}
    if isinstance(payload, dict) and "data" in payload:
        return int(payload.get("status") or resp.status_code), payload["data"]
    return resp.status_code, payload


def fetch_github_repo_snapshot_via_openconnector(
    *,
    connection_id: str,
    full_name: str,
    max_files: int = 16,
    max_chars_per_file: int = 3500,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Fetch a commit-pinned, secret-safe repository snapshot via Open Connector proxy (works for public & private repos)."""
    import base64

    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider != "openconnector" or cfg.status != "configured":
        return {"ok": False, "status": cfg.status, "reason": cfg.reason}
    cid = (connection_id or "").strip()
    slug = (full_name or "").strip().strip("/")
    parts = slug.split("/")
    if not cid or "/" in cid or len(parts) != 2 or not all(parts):
        return {"ok": False, "status": "invalid_request", "reason": "Invalid connection_id or owner/repo."}
    headers = build_openconnector_headers(environ=environ)
    try:
        with _broker_client("repository_snapshot", transport, timeout_sec) as client:
            st, repo_meta = _openconnector_proxy_get(
                client, base_url=cfg.base_url, headers=headers, connection_id=cid, endpoint=f"/repos/{slug}"
            )
            if st != 200 or not isinstance(repo_meta, dict):
                return {"ok": False, "status": "http_error", "http_status": st, "reason": f"Failed to read repo metadata (HTTP {st})."}
            default_branch = str(repo_meta.get("default_branch") or "main")
            st_c, commit_meta = _openconnector_proxy_get(
                client, base_url=cfg.base_url, headers=headers, connection_id=cid, endpoint=f"/repos/{slug}/commits/{default_branch}"
            )
            commit_sha = str(commit_meta.get("sha") or "") if st_c == 200 and isinstance(commit_meta, dict) else ""
            if not commit_sha:
                return {"ok": False, "status": "http_error", "http_status": st_c, "reason": f"Failed to resolve default branch SHA (HTTP {st_c})."}
            st_t, tree_meta = _openconnector_proxy_get(
                client,
                base_url=cfg.base_url,
                headers=headers,
                connection_id=cid,
                endpoint=f"/repos/{slug}/git/trees/{commit_sha}",
                query={"recursive": "1"},
            )
            raw_tree = tree_meta.get("tree") if st_t == 200 and isinstance(tree_meta, dict) else []
            blobs = [
                str(node["path"])
                for node in (raw_tree or [])
                if isinstance(node, dict) and node.get("type") == "blob" and node.get("path")
            ]
            safe_blobs = [p for p in blobs if not _is_sensitive_env_path(p)]
            prioritized = sorted(safe_blobs, key=_priority_for_repo_path)
            selected_paths = prioritized[:max(1, min(int(max_files), 25))]
            excluded_count = max(0, len(safe_blobs) - len(selected_paths))

            files: list[dict[str, Any]] = []
            for path in selected_paths:
                st_f, file_meta = _openconnector_proxy_get(
                    client,
                    base_url=cfg.base_url,
                    headers=headers,
                    connection_id=cid,
                    endpoint=f"/repos/{slug}/contents/{path}",
                    query={"ref": commit_sha},
                )
                if st_f != 200 or not isinstance(file_meta, dict):
                    continue
                content = ""
                if file_meta.get("encoding") == "base64" and isinstance(file_meta.get("content"), str):
                    try:
                        decoded = base64.b64decode(file_meta["content"].encode("ascii"), validate=False).decode("utf-8", errors="replace")
                        content = decoded[:max_chars_per_file]
                    except Exception:
                        content = ""
                files.append({
                    "path": path,
                    "size": int(file_meta.get("size") or 0),
                    "truncated": len(content) >= max_chars_per_file,
                    "content": content,
                })
        return {
            "ok": True,
            "status": "ok",
            "provider": "openconnector",
            "repository": slug,
            "default_branch": default_branch,
            "commit_sha": commit_sha,
            "private": bool(repo_meta.get("private")),
            "total_blobs": len(blobs),
            "selected_files": [f["path"] for f in files],
            "excluded_count": excluded_count,
            "file_tree_sample": sorted(blobs)[:120],
            "has_github_workflows": any(p.lower().startswith(".github/workflows/") for p in blobs),
            "has_dockerfile": any("dockerfile" in p.lower().rsplit("/", 1)[-1] for p in blobs),
            "has_compose": any("docker-compose" in p.lower().rsplit("/", 1)[-1] or p.lower().rsplit("/", 1)[-1] in {"compose.yml", "compose.yaml"} for p in blobs),
            "has_alembic": any("alembic" in p.lower() for p in blobs),
            "has_k8s": any(p.lower().startswith(("k8s/", "kubernetes/", "helm/", "charts/")) for p in blobs),
            "has_terraform": any(p.lower().startswith(("terraform/", "infra/")) or p.lower().endswith(".tf") for p in blobs),
            "files": files,
        }
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "unreachable", "reason": f"Open Connector unreachable ({type(exc).__name__})."}
