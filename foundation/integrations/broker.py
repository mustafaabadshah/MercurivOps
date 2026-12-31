"""Provider-neutral IntegrationBroker protocol for MercurivOps.

Decouples orchestration, preflight, and routes from vendor-specific adapters
(Open Connector Cloud/self-hosted active default; Composio legacy opt-in).
MercurivOps always retains identity, tenancy, resource grants, approvals,
audit, and verification ownership.
"""
from __future__ import annotations

import base64
import os
import re
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

import httpx

from foundation import github
from foundation.integrations.openconnector_adapter import (
    UnsupportedBrokerCapabilityError,
    create_openconnector_connect_link,
    fetch_github_repo_snapshot_via_openconnector,
    list_github_repos_via_openconnector,
    list_openconnector_auth_configs,
    list_openconnector_connections,
    openconnector_github_proxy,
    probe_openconnector_health,
    require_active_openconnector_github_connection,
    resolve_integration_broker_config,
)
from foundation.integrations.openconnector_github import OpenConnectorGitHubProvider
from foundation.v3.github_engineering import GitHubExecutionEngine

__all__ = [
    "IntegrationBroker",
    "OpenConnectorBroker",
    "UnsupportedBrokerCapabilityError",
    "get_active_integration_broker",
]

PROJECT_FILES = 80  # each is one read from GitHub; most projects here have fewer
_REPOSITORY_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")


@runtime_checkable
class IntegrationBroker(Protocol):
    """Normalized read/connect/snapshot contract owned by MercurivOps."""

    provider: str

    def public_config(self) -> dict[str, Any]: ...
    def probe_health(self) -> dict[str, Any]: ...
    def list_connections(self, *, toolkit: str | None = None, user_id: str | None = None) -> dict[str, Any]: ...
    def list_auth_configs(self, *, toolkit: str | None = None) -> dict[str, Any]: ...
    def create_connect_link(
        self,
        *,
        toolkit: str,
        user_id: str,
        auth_config_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]: ...
    def list_github_repos(self, *, connection_id: str, per_page: int = 30) -> dict[str, Any]: ...
    def fetch_github_repo_snapshot(
        self,
        *,
        connection_id: str,
        full_name: str,
        max_files: int = 16,
        max_chars_per_file: int = 3500,
    ) -> dict[str, Any]: ...


class OpenConnectorBroker:
    """Open Connector (Cloud or self-hosted) implementation of IntegrationBroker."""

    provider = "openconnector"

    def __init__(
        self, *, environ: Mapping[str, str] | None = None, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._environ = environ
        self._transport = transport

    def _github_auth_config_id(self) -> str:
        env = os.environ if self._environ is None else self._environ
        return str(env.get("OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID", "") or "").strip()

    def _github_app_connection_id(self, user_id: str) -> str:
        """The user's newest active connection made with the configured GitHub App auth config.

        Signing in again adds a connection rather than replacing one, so the latest sign-in wins.
        """
        auth_config_id = self._github_auth_config_id()
        if not auth_config_id:
            raise PermissionError("OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID is not configured.")
        listed = list_openconnector_connections(
            toolkit="github", user_id=user_id, environ=self._environ, transport=self._transport
        )
        if not listed["ok"]:
            raise PermissionError(f"Open Connector connections could not be listed: {listed['reason']}")
        matches = [
            c for c in listed["items"] if c["status"] == "active" and c["auth_config_id"] == auth_config_id
        ]
        if not matches:
            raise PermissionError("There is no active GitHub App sign-in for this user.")
        matches.sort(key=lambda c: c["created_at"], reverse=True)
        if len(matches) > 1 and matches[0]["created_at"] == matches[1]["created_at"]:
            raise PermissionError("Several GitHub App sign-ins are active and the newest cannot be told apart.")
        require_active_openconnector_github_connection(
            connection_id=matches[0]["id"], user_id=user_id, auth_config_id=auth_config_id,
            environ=self._environ, transport=self._transport,
        )
        return str(matches[0]["id"])

    def github_engine(
        self, *, user_id: str, repository_id: int, full_name: str, installation_id: int
    ) -> GitHubExecutionEngine:
        """Engine for one authorized repository, using the user's GitHub App connection.

        Branch, commit and pull request writes go through the engine's ``create_branch``,
        ``create_commit`` and ``create_pull``, which require approval and record receipts.
        """
        provider = OpenConnectorGitHubProvider(
            connection_id=self._github_app_connection_id(user_id), user_id=user_id, repository_id=repository_id,
            full_name=full_name, installation_id=installation_id, auth_config_id=self._github_auth_config_id(),
            environ=self._environ, transport=self._transport,
        )
        provider.connection_was_checked()
        return GitHubExecutionEngine(provider)

    def _github_read(self, connection_id: str, user_id: str, endpoint: str, query: dict[str, str] | None = None) -> Any:
        status, data = openconnector_github_proxy(
            connection_id=connection_id, user_id=user_id, method="GET", endpoint=endpoint, query=query,
            environ=self._environ, transport=self._transport,
        )
        if status in {401, 403}:
            raise PermissionError(f"GitHub refused the read through this connection (HTTP {status}).")
        if status != 200:
            raise RuntimeError(f"GitHub read failed (HTTP {status}).")
        return data

    def _github_pages(self, connection_id: str, user_id: str, endpoint: str, key: str) -> Iterator[dict[str, Any]]:
        for page in range(1, 11):
            data = self._github_read(connection_id, user_id, endpoint, {"per_page": "100", "page": str(page)})
            items = data.get(key) if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise RuntimeError("GitHub returned an unrecognised response.")
            yield from items
            if len(items) < 100:
                return

    def _app_repositories(self, connection_id: str, user_id: str) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        for installation in self._github_pages(connection_id, user_id, "/user/installations", "installations"):
            path = f"/user/installations/{int(installation['id'])}/repositories"
            for repo in self._github_pages(connection_id, user_id, path, "repositories"):
                yield installation, repo

    def list_app_repositories(self, *, user_id: str) -> dict[str, Any]:
        """Every repository this user has let the GitHub App reach, and where to allow more."""
        connection_id = self._github_app_connection_id(user_id)
        slug = str((self._environ if self._environ is not None else os.environ)
                   .get("OPEN_CONNECTOR_GITHUB_APP_SLUG", "")).strip()
        repositories = []
        for installation, repo in self._app_repositories(connection_id, user_id):
            slug = slug or str(installation.get("app_slug") or "")
            repositories.append({"github_id": int(repo["id"]), "name": str(repo["full_name"]),
                                 "private": bool(repo.get("private"))})
        if not slug:  # an installation with no repositories left still names the app
            for installation in self._github_pages(connection_id, user_id, "/user/installations", "installations"):
                slug = str(installation.get("app_slug") or "")
                break
        access_url = (f"https://github.com/apps/{slug}/installations/new" if re.fullmatch(r"[A-Za-z0-9-]{1,100}", slug)
                      else "https://github.com/settings/installations")
        return {"repositories": repositories, "access_url": access_url}

    def read_repository_documents(self, *, user_id: str, full_name: str, commit: str,
                                  known: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
        """A bounded text snapshot at one exact commit, with the same file selection as a public import.

        A file of ``known`` that GitHub still has under the same path and content hash is not read again.
        """
        from foundation.v3.url_onboarding import select_repository_tree_items

        if not _REPOSITORY_NAME.fullmatch(full_name or "") or not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
            raise ValueError("A repository name and a full commit are required.")
        cid = self._github_app_connection_id(user_id)
        tree = self._github_read(cid, user_id, f"/repos/{full_name}/git/trees/{commit}", {"recursive": "1"})
        if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
            raise RuntimeError("GitHub returned an unrecognised file list.")
        selected, _ = select_repository_tree_items(tree["tree"], max_files=PROJECT_FILES, max_file_bytes=32_768)

        same = {(item["path"], item["blob"]): item for item in known or [] if item.get("blob")}

        def read(item: dict[str, Any]) -> dict[str, str] | None:
            if kept := same.get((item["path"], str(item.get("sha") or ""))):
                return kept
            data = self._github_read(cid, user_id, f"/repos/{full_name}/contents/{quote(item['path'], safe='/')}", {"ref": commit})
            if not isinstance(data, dict) or data.get("encoding") != "base64":
                return None
            text = base64.b64decode(str(data.get("content") or "")).decode("utf-8", errors="replace")
            if "\x00" in text or "\ufffd" in text or not github.safe_text(text):
                return None
            return {"path": item["path"], "blob": str(item.get("sha") or ""), "text": text}

        with ThreadPoolExecutor(max_workers=8) as pool:
            return [document for document in pool.map(read, selected) if document is not None]

    def repository_now(self, *, user_id: str, full_name: str) -> dict[str, Any]:
        """The newest commit and the newest 100 open pull requests, as GitHub has them now."""
        if not _REPOSITORY_NAME.fullmatch(full_name or ""):
            raise ValueError("Repository must be given as owner/name.")
        cid = self._github_app_connection_id(user_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            newest = pool.submit(self._github_read, cid, user_id, f"/repos/{full_name}/commits/HEAD")
            found = pool.submit(self._github_read, cid, user_id, f"/repos/{full_name}/pulls",
                                {"state": "open", "per_page": "100"}).result()
            commit = str(newest.result().get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise RuntimeError("GitHub did not return a head commit.")
        return {"commit": commit, "pulls": [
            {"number": int(item["number"]), "title": str(item.get("title") or "")[:100],
             "opened": str(item.get("created_at") or "")[:10]} for item in found]}

    def find_github_repository(self, *, user_id: str, full_name: str) -> dict[str, Any] | None:
        """A repository the GitHub App is installed on and this user can reach, with its head commit.

        Returns None when the App installation does not cover the repository.
        """
        if not _REPOSITORY_NAME.fullmatch(full_name or ""):
            raise ValueError("Repository must be given as owner/name.")
        cid = self._github_app_connection_id(user_id)
        for installation, repo in self._app_repositories(cid, user_id):
            if str(repo.get("full_name") or "").lower() == full_name.lower():
                branch = quote(str(repo["default_branch"]), safe="")
                head = self._github_read(cid, user_id, f"/repos/{repo['full_name']}/commits/{branch}")
                commit = str(head.get("sha") or "") if isinstance(head, dict) else ""
                if not re.fullmatch(r"[0-9a-f]{40}", commit):
                    raise RuntimeError("GitHub did not return a head commit.")
                return {
                    "installation_id": int(installation["id"]), "github_id": int(repo["id"]),
                    "name": str(repo["full_name"]), "commit": commit,
                }
        return None

    def read_github_ci_status(
        self, *, user_id: str, repository_id: int, full_name: str, installation_id: int, head_sha: str
    ) -> dict[str, Any]:
        """CI result for the exact ``head_sha`` of an authorized repository."""
        engine = self.github_engine(
            user_id=user_id, repository_id=repository_id, full_name=full_name, installation_id=installation_id
        )
        return engine.provider.ci_status(installation_id, repository_id, head_sha)

    def public_config(self) -> dict[str, Any]:
        return resolve_integration_broker_config(environ=self._environ).public()

    def probe_health(self) -> dict[str, Any]:
        return probe_openconnector_health(environ=self._environ)

    def list_connections(self, *, toolkit: str | None = None, user_id: str | None = None) -> dict[str, Any]:
        return list_openconnector_connections(toolkit=toolkit, user_id=user_id, environ=self._environ)

    def list_auth_configs(self, *, toolkit: str | None = None) -> dict[str, Any]:
        return list_openconnector_auth_configs(toolkit=toolkit, environ=self._environ)

    def create_connect_link(
        self,
        *,
        toolkit: str,
        user_id: str,
        auth_config_id: str | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        return create_openconnector_connect_link(
            toolkit=toolkit,
            user_id=user_id,
            auth_config_id=auth_config_id,
            scopes=scopes,
            environ=self._environ,
        )

    def list_github_repos(self, *, connection_id: str, per_page: int = 30) -> dict[str, Any]:
        return list_github_repos_via_openconnector(connection_id=connection_id, per_page=per_page, environ=self._environ)

    def fetch_github_repo_snapshot(
        self,
        *,
        connection_id: str,
        full_name: str,
        max_files: int = 16,
        max_chars_per_file: int = 3500,
    ) -> dict[str, Any]:
        return fetch_github_repo_snapshot_via_openconnector(
            connection_id=connection_id,
            full_name=full_name,
            max_files=max_files,
            max_chars_per_file=max_chars_per_file,
            environ=self._environ,
        )


def get_active_integration_broker(*, environ: Mapping[str, str] | None = None) -> OpenConnectorBroker | None:
    """Return the active provider-neutral broker when Open Connector is selected, or None for legacy Composio path."""
    cfg = resolve_integration_broker_config(environ=environ)
    if cfg.provider == "openconnector":
        return OpenConnectorBroker(environ=environ)
    return None
