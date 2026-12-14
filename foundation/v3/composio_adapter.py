"""Controlled Composio Sessions API adapter with MercurivOps identity, allowlist, and grant governance (P3.1)."""
from __future__ import annotations

import hashlib
import os
import secrets
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from foundation.v3.github_engineering import redact_ci_logs

COMPOSIO_API_BASE = "https://backend.composio.dev/api/v3"

ALLOWED_MANAGED_TOOLKITS = frozenset({"github"})

EXCLUDED_META_TOOLS = frozenset({
    "COMPOSIO_MANAGE_CONNECTIONS",
    "COMPOSIO_SEARCH_TOOLS",
    "COMPOSIO_MULTI_EXECUTE_TOOL",
    "COMPOSIO_REMOTE_WORKBENCH",
    "COMPOSIO_RAW_HTTP",
})

ALLOWED_GITHUB_READ_TOOLS = frozenset({
    "GITHUB_GET_A_REPOSITORY",
    "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    "GITHUB_GET_A_COMMIT",
    "GITHUB_GET_REPOSITORY_CONTENT",
    "GITHUB_LIST_PULL_REQUESTS",
})

RequirementKind = Literal[
    "AUTH_REQUIRED",
    "REAUTH_REQUIRED",
    "ACCOUNT_SELECTION_REQUIRED",
    "RESOURCE_GRANT_REQUIRED",
    "ACTION_APPROVAL_REQUIRED",
]


class ComposioUnavailable(RuntimeError):
    """Raised when managed integration credentials or vendor transport are unavailable."""


class ComposioDenied(PermissionError):
    """Raised when MercurivOps governance or vendor verification rejects an operation."""


class ManagedAuthRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: RequirementKind
    provider_id: str = "github"
    toolkit: str = "github"
    purpose: str
    authorize_url: str | None = None
    attempt_id: str | None = None
    expires_at: int | None = None
    workspace_id: str
    user_id: str
    run_id: str | None = None
    thread_id: str | None = None
    message: str


class ManagedConnectedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connected_account_id: str
    composio_user_id: str
    toolkit: str
    external_account_id: str
    display_name: str
    status: Literal["ACTIVE", "INACTIVE", "EXPIRED", "REVOKED"]


def composio_user_id(workspace_id: str, user_id: str) -> str:
    """Derive an immutable server-side vendor entity ID; never accept client-supplied user IDs."""
    digest = hashlib.sha256(f"mercurivops:{workspace_id}:{user_id}".encode()).hexdigest()[:24]
    return f"mvo_{digest}"


def sanitize_vendor_error(exc: Exception) -> str:
    text = str(exc)
    redacted, _, _ = redact_ci_logs(text, max_bytes=300)
    return redacted or "Managed integration request failed."


class ComposioSessionAdapter:
    """Minimal HTTP boundary to Composio Sessions API with strict allowlists and no raw token custody."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = COMPOSIO_API_BASE,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        allowed_toolkits: frozenset[str] | None = None,
        allowed_tools_by_toolkit: dict[str, frozenset[str]] | None = None,
    ):
        self._api_key = (api_key if api_key is not None else os.getenv("COMPOSIO_API_KEY", "")).strip()
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self._allowed_toolkits = allowed_toolkits if allowed_toolkits is not None else ALLOWED_MANAGED_TOOLKITS
        self._allowed_tools_by_toolkit = (
            allowed_tools_by_toolkit
            if allowed_tools_by_toolkit is not None
            else {"github": ALLOWED_GITHUB_READ_TOOLS}
        )

    def _require_configured(self) -> str:
        if self._transport is not None and not self._api_key:
            return "controlled-vendor-key"
        if not self._api_key:
            raise ComposioUnavailable("COMPOSIO_API_KEY is not configured; live managed integration is unavailable.")
        return self._api_key

    def _client(self) -> httpx.Client:
        key = self._require_configured()
        return httpx.Client(
            base_url=self._base_url,
            headers={"x-api-key": key, "Accept": "application/json"},
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
        )

    def create_session(
        self,
        *,
        workspace_id: str,
        user_id: str,
        toolkits: list[str] | None = None,
        tools_allowlist: list[str] | None = None,
    ) -> dict[str, Any]:
        selected_toolkits = toolkits or ["github"]
        for tk in selected_toolkits:
            if tk not in self._allowed_toolkits:
                raise ComposioDenied(f"Toolkit '{tk}' is not in the authorized managed integration allowlist.")
        allowed_union = frozenset().union(*(self._allowed_tools_by_toolkit.get(tk, frozenset()) for tk in selected_toolkits))
        allowlist = tools_allowlist or sorted(allowed_union)
        for tool in allowlist:
            if tool in EXCLUDED_META_TOOLS or tool not in allowed_union:
                raise ComposioDenied(f"Tool '{tool}' is excluded from governed managed execution.")
        entity_id = composio_user_id(workspace_id, user_id)
        try:
            with self._client() as client:
                resp = client.post(
                    "/tool_router/session",
                    json={
                        "user_id": entity_id,
                        "toolkits": selected_toolkits,
                        "tools": allowlist,
                        "manage_connections": False,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        return {
            "session_id": str(data.get("session_id") or ""),
            "composio_user_id": entity_id,
            "toolkits": selected_toolkits,
            "tools": allowlist,
        }

    def create_connect_link(
        self,
        *,
        workspace_id: str,
        user_id: str,
        toolkit: str = "github",
        callback_url: str,
        auth_config_id: str | None = None,
    ) -> dict[str, str]:
        if toolkit not in self._allowed_toolkits:
            raise ComposioDenied(f"Toolkit '{toolkit}' is not authorized.")
        entity_id = composio_user_id(workspace_id, user_id)
        payload: dict[str, Any] = {
            "user_id": entity_id,
            "toolkit": toolkit,
            "callback_url": callback_url,
        }
        if auth_config_id:
            payload["auth_config_id"] = auth_config_id
        try:
            with self._client() as client:
                resp = client.post("/connected_accounts/link", json=payload)
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        redirect_url = str(data.get("redirect_url") or "")
        link_id = str(data.get("connected_account_id") or data.get("id") or "")
        if not redirect_url.startswith("https://") or not link_id:
            raise ComposioUnavailable("Vendor did not return a valid HTTPS authorization link.")
        return {
            "authorize_url": redirect_url,
            "pending_account_id": link_id,
            "composio_user_id": entity_id,
        }

    def verify_connected_account(
        self,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        toolkit: str = "github",
    ) -> ManagedConnectedAccount:
        if toolkit not in self._allowed_toolkits:
            raise ComposioDenied(f"Toolkit '{toolkit}' is not authorized.")
        expected_entity = composio_user_id(workspace_id, user_id)
        try:
            with self._client() as client:
                resp = client.get(f"/connected_accounts/{connected_account_id}")
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        if str(data.get("user_id") or "") != expected_entity:
            raise ComposioDenied("Connected account does not belong to the current workspace user.")
        raw_tk = data.get("toolkit")
        tk_slug = raw_tk.get("slug") if isinstance(raw_tk, dict) else (raw_tk or toolkit)
        if str(tk_slug or "") != toolkit:
            raise ComposioDenied("Connected account toolkit mismatch.")
        status = str(data.get("status") or "").upper()
        if status != "ACTIVE":
            raise ComposioDenied(f"Connected account is not active (status={status or 'UNKNOWN'}).")
        nested_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        ext_id = str(
            data.get("external_account_id")
            or nested_data.get("displayName")
            or data.get("word_id")
            or data.get("id")
            or connected_account_id
        )
        display_name = str(
            data.get("display_name")
            or nested_data.get("displayName")
            or data.get("alias")
            or ext_id
        )
        if not ext_id:
            raise ComposioDenied("Vendor did not establish an immutable external account identity.")
        return ManagedConnectedAccount(
            connected_account_id=connected_account_id,
            composio_user_id=expected_entity,
            toolkit=toolkit,
            external_account_id=ext_id,
            display_name=display_name,
            status="ACTIVE",
        )

    def disconnect_account(self, *, workspace_id: str, user_id: str, connected_account_id: str) -> dict[str, Any]:
        """Attempt upstream Composio revocation and deletion; never blocks local denial."""
        expected_entity = composio_user_id(workspace_id, user_id)
        upstream_revoked = False
        status = "revoked"
        try:
            with self._client() as client:
                rev = client.post(f"/connected_accounts/{connected_account_id}/revoke")
                if rev.status_code in (200, 204):
                    upstream_revoked = True
                elif rev.status_code == 400:
                    status = "unsupported"
                elif rev.status_code not in (404, 409):
                    rev.raise_for_status()
                resp = client.delete(
                    f"/connected_accounts/{connected_account_id}",
                    params={"user_id": expected_entity, "revoke_on_delete": "true"},
                )
                if resp.status_code in (200, 204):
                    upstream_revoked = upstream_revoked or status != "unsupported"
                elif resp.status_code != 404:
                    resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        return {"upstream_revoked": upstream_revoked, "status": status}

    def execute_governed_tool(
        self,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        tool_slug: str,
        arguments: dict[str, Any],
        authorized_repository_full_name: str,
    ) -> dict[str, Any]:
        """Execute a single allowlisted read-only tool bound to an authorized repository."""
        allowed_all = frozenset().union(*self._allowed_tools_by_toolkit.values()) if self._allowed_tools_by_toolkit else frozenset()
        if tool_slug in EXCLUDED_META_TOOLS or tool_slug not in allowed_all:
            raise ComposioDenied(f"Tool '{tool_slug}' is blocked by MercurivOps governance.")
        expected_entity = composio_user_id(workspace_id, user_id)
        # Enforce immutable repository target inside arguments
        req_owner_repo = ""
        if "owner" in arguments and "repo" in arguments:
            req_owner_repo = f"{arguments['owner']}/{arguments['repo']}"
        elif "repository" in arguments:
            req_owner_repo = str(arguments["repository"])
        if req_owner_repo and req_owner_repo != authorized_repository_full_name:
            raise ComposioDenied(
                f"Repository '{req_owner_repo}' does not match authorized grant '{authorized_repository_full_name}'."
            )
        try:
            with self._client() as client:
                resp = client.post(
                    f"/tools/execute/{tool_slug}",
                    json={
                        "user_id": expected_entity,
                        "connected_account_id": connected_account_id,
                        "arguments": arguments,
                    },
                )
                resp.raise_for_status()
                raw = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None

        data_str, redacted_count, truncated = redact_ci_logs(str(raw.get("data", raw)), max_bytes=16384)
        return {
            "tool": tool_slug,
            "connected_account_id": connected_account_id,
            "repository": authorized_repository_full_name,
            "untrusted_content": True,
            "redacted_secrets": redacted_count,
            "truncated": truncated,
            "data": raw.get("data", data_str),
        }


def build_managed_auth_attempt_id() -> str:
    return f"mauth_{secrets.token_hex(10)}"


def build_stateful_composio_harness(
    *,
    external_account_id: str = "gh_composio_101",
    display_name: str = "composio-engineer",
    repo_full_name: str = "fixture/repository",
    failing_run_id: int = 842,
) -> tuple[httpx.MockTransport, dict[str, Any]]:
    """Explicitly injected controlled Composio HTTP transport for deterministic verification."""
    state: dict[str, Any] = {
        "accounts": {},
        "tool_calls": [],
        "revoked_accounts": set(),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/tool_router/session"):
            body = request.read().decode("utf-8")
            return httpx.Response(200, json={"session_id": "csess_controlled_1", "echo": len(body)})
        if request.method == "POST" and path.endswith("/connected_accounts/link"):
            import json as _json
            body = _json.loads(request.read().decode("utf-8"))
            acc_id = f"ca_ctrl_{len(state['accounts']) + 1}"
            state["accounts"][acc_id] = {
                "connected_account_id": acc_id,
                "user_id": body["user_id"],
                "toolkit": body["toolkit"],
                "external_account_id": external_account_id,
                "display_name": display_name,
                "status": "ACTIVE",
            }
            cb = body["callback_url"]
            return httpx.Response(200, json={
                "connected_account_id": acc_id,
                "redirect_url": f"https://backend.composio.dev/connect/{acc_id}?callback={cb}",
            })
        if request.method == "GET" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            acc = state["accounts"].get(acc_id)
            if not acc:
                return httpx.Response(404, json={"detail": "Not found"})
            if acc_id in state["revoked_accounts"]:
                return httpx.Response(200, json={**acc, "status": "REVOKED"})
            return httpx.Response(200, json=acc)
        if request.method == "POST" and path.endswith("/revoke") and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 2)[-2]
            state["revoked_accounts"].add(acc_id)
            return httpx.Response(200, json={"status": "REVOKED", "connected_account_id": acc_id})
        if request.method == "DELETE" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            state["revoked_accounts"].add(acc_id)
            return httpx.Response(204)
        if request.method == "POST" and "/tools/execute/" in path:
            import json as _json
            slug = path.rsplit("/", 1)[-1]
            body = _json.loads(request.read().decode("utf-8"))
            acc_id = body.get("connected_account_id", "")
            if acc_id in state["revoked_accounts"] or acc_id not in state["accounts"]:
                return httpx.Response(403, json={"detail": "Connected account revoked or missing"})
            state["tool_calls"].append({"slug": slug, "arguments": body.get("arguments", {})})
            if slug == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY":
                return httpx.Response(200, json={"data": {
                    "workflow_runs": [{"id": failing_run_id, "head_sha": "b" * 40, "conclusion": "failure", "name": "CI"}]
                }})
            if slug == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN":
                return httpx.Response(200, json={"data": {
                    "jobs": [{"id": 901, "name": "pytest", "conclusion": "failure", "steps": [{"name": "Run tests", "conclusion": "failure"}]}]
                }})
            return httpx.Response(200, json={"data": {"full_name": repo_full_name, "default_branch": "main"}})
        return httpx.Response(404, json={"detail": f"Unhandled path {path}"})

    return httpx.MockTransport(handler), state
