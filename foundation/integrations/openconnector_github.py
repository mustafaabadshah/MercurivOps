"""GitHub provider that reads and writes only through Open Connector.

Reuses the REST calls of ``LiveGitHubClient`` and replaces its transport with the
Open Connector connection proxy, so no GitHub token ever reaches MercurivOps.
Writes run only for the exact mutation ``GitHubExecutionEngine`` has just authorized.
"""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, quote

import httpx

from foundation.integrations.openconnector_adapter import (
    UnsupportedBrokerCapabilityError,
    openconnector_github_proxy,
    require_active_openconnector_github_connection,
)
from foundation.v3.github_engineering import LiveGitHubClient
from foundation.v3.github_mutation_gateway import is_github_approval_revoked, verify_proposal_integrity

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_FAILED_CONCLUSIONS = frozenset({"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"})
_PASSED_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


class OpenConnectorGitHubProvider(LiveGitHubClient):
    """``GitHubProviderProtocol`` bound to one connection, one user and one repository."""

    def __init__(
        self,
        *,
        connection_id: str,
        user_id: str,
        repository_id: int,
        full_name: str,
        installation_id: int,
        auth_config_id: str,
        environ: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        super().__init__(transport=transport)
        self.connection_id = connection_id
        self.user_id = user_id
        self.repository_id = repository_id
        self.full_name = full_name
        self.installation_id = installation_id
        self.auth_config_id = auth_config_id
        self.environ = environ
        self._authorized: tuple[str, Any, Any] | None = None

    # -- transport -----------------------------------------------------------

    def verify_connection(self) -> None:
        if not self.auth_config_id:
            raise PermissionError("OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID is not configured.")
        require_active_openconnector_github_connection(
            connection_id=self.connection_id, user_id=self.user_id, auth_config_id=self.auth_config_id,
            environ=self.environ, transport=self.transport,
        )

    def _token(self, installation_id: int, repo_id: int, **_: Any) -> str:
        return ""  # Open Connector injects the credential server-side.

    def _request(self, method: str, path: str, token: str, payload: dict[str, Any] | None = None) -> Any:
        if method != "GET":
            self.verify_connection()
        endpoint, _, query = path.partition("?")
        status, data = openconnector_github_proxy(
            connection_id=self.connection_id, user_id=self.user_id, method=method, endpoint=endpoint,
            query=dict(parse_qsl(query)) or None, body=payload, environ=self.environ, transport=self.transport,
        )
        if status == 429:
            raise RuntimeError("GitHub API rate limit exceeded (429).")
        if status in {401, 403}:
            raise PermissionError(f"GitHub API authorization failed ({status}).")
        if method != "GET" and status >= 500:
            raise TimeoutError(f"GitHub write outcome unknown (HTTP {status}).")
        if not 200 <= status < 300:
            if method != "GET":
                raise RuntimeError(f"GitHub rejected the write (HTTP {status}).")
            request = httpx.Request(method, f"{self.api_base}{endpoint}")
            raise httpx.HTTPStatusError(
                f"GitHub returned HTTP {status}.", request=request, response=httpx.Response(status, request=request)
            )
        return data

    def _repo_path(self, installation_id: int, repo_id: int, **kwargs: Any) -> tuple[str, str, dict[str, Any]]:
        if installation_id != self.installation_id or repo_id != self.repository_id:
            raise PermissionError("Repository is outside this Open Connector grant.")
        self.verify_connection()
        token, repo_path, repo = super()._repo_path(installation_id, repo_id, **kwargs)
        if (
            not isinstance(repo, dict)
            or repo.get("id") != self.repository_id
            or str(repo.get("full_name") or "").lower() != self.full_name.lower()
        ):
            raise PermissionError("Open Connector resolved a different repository than the authorized one.")
        return token, repo_path, repo

    # -- approved writes -----------------------------------------------------

    def bind_authorized_mutation(self, operation_type: str, proposal: Any, approval: Any) -> None:
        """Called by ``GitHubExecutionEngine`` after it has consumed a gateway lease."""
        verify_proposal_integrity(proposal)
        self._authorized = (operation_type, proposal, approval)

    def _consume_authorization(self, operation_type: str, installation_id: int, repo_id: int, branch_name: str) -> Any:
        authorized, self._authorized = self._authorized, None
        if authorized is None or authorized[0] != operation_type:
            raise PermissionError(f"No approved proposal authorizes {operation_type}.")
        _, proposal, approval = authorized
        if (
            proposal.repository_id != repo_id
            or proposal.installation_id != installation_id
            or proposal.repository_name.lower() != self.full_name.lower()
            or proposal.target_branch != branch_name
        ):
            raise PermissionError("Write does not match the approved repository and branch.")
        if is_github_approval_revoked(approval) or time.time() >= min(approval.expires_at, proposal.expires_at):
            raise PermissionError("Approval has been revoked or has expired.")
        return proposal

    def _require_current_base(self, proposal: Any) -> None:
        _, repo_path, _ = self._repo_path(proposal.installation_id, proposal.repository_id)
        ref = self._request("GET", f"{repo_path}/git/ref/heads/{quote(proposal.base_branch, safe='/')}", "")
        head = ((ref or {}).get("object") or {}).get("sha") if isinstance(ref, dict) else None
        if head != proposal.base_commit:
            raise ValueError(f"Base commit changed: approved {proposal.base_commit}, actual {head}.")

    def create_branch(self, installation_id: int, repo_id: int, branch_name: str, base_commit: str) -> dict[str, Any]:
        proposal = self._consume_authorization("github.branch.create", installation_id, repo_id, branch_name)
        if base_commit != proposal.base_commit:
            raise PermissionError("Write does not match the approved base commit.")
        self._require_current_base(proposal)
        return super().create_branch(installation_id, repo_id, branch_name, base_commit)

    def create_commit(
        self, installation_id: int, repo_id: int, branch_name: str, expected_base_commit: str,
        files: dict[str, str], message: str,
    ) -> dict[str, Any]:
        proposal = self._consume_authorization("github.commit.create", installation_id, repo_id, branch_name)
        if expected_base_commit != proposal.base_commit or files != {f.path: f.content for f in proposal.files}:
            raise PermissionError("Write does not match the approved base commit and files.")
        self._require_current_base(proposal)
        return super().create_commit(installation_id, repo_id, branch_name, expected_base_commit, files, message)

    def create_pull(
        self, installation_id: int, repo_id: int, branch_name: str, base_branch: str, title: str, body: str,
        draft: bool = False,
    ) -> dict[str, Any]:
        proposal = self._consume_authorization("github.pull.create", installation_id, repo_id, branch_name)
        if base_branch != proposal.base_branch:
            raise PermissionError("Write does not match the approved base branch.")
        self._require_current_base(proposal)
        return super().create_pull(installation_id, repo_id, branch_name, base_branch, title, body, draft)

    # -- CI ------------------------------------------------------------------

    def ci_status(self, installation_id: int, repo_id: int, head_sha: str) -> dict[str, Any]:
        """CI result for one exact commit, from check runs and commit statuses.

        ``success`` requires at least one result, every result passing and nothing
        left unread. No results is ``none``, never a pass.
        """
        if not _FULL_SHA.fullmatch(head_sha or ""):
            raise ValueError("CI status requires the full 40-character head SHA.")
        _, repo_path, _ = self._repo_path(installation_id, repo_id)
        runs = self._request("GET", f"{repo_path}/commits/{head_sha}/check-runs?per_page=100", "")
        combined = self._request("GET", f"{repo_path}/commits/{head_sha}/status?per_page=100", "")
        if not isinstance(runs, dict) or not isinstance(combined, dict) or combined.get("sha") != head_sha:
            raise RuntimeError("GitHub returned an unrecognised CI response.")
        check_runs = runs.get("check_runs")
        statuses = combined.get("statuses")
        if not isinstance(check_runs, list) or not isinstance(statuses, list):
            raise RuntimeError("GitHub returned an unrecognised CI response.")
        checks: list[dict[str, Any]] = []
        for run in check_runs:
            if run.get("head_sha") != head_sha:
                raise RuntimeError("GitHub returned a check run for a different commit.")
            conclusion = run.get("conclusion") if run.get("status") == "completed" else None
            checks.append({"name": run.get("name"), "source": "check_run", "conclusion": conclusion})
        for item in statuses:
            state = item.get("state")
            conclusion = "success" if state == "success" else "failure" if state in {"failure", "error"} else None
            checks.append({"name": item.get("context"), "source": "status", "conclusion": conclusion})
        truncated = (
            int(runs.get("total_count") or 0) > len(check_runs)
            or int(combined.get("total_count") or 0) > len(statuses)
        )
        if any(c["conclusion"] in _FAILED_CONCLUSIONS for c in checks):
            state = "failure"
        elif not checks:
            state = "none"
        elif truncated or any(c["conclusion"] not in _PASSED_CONCLUSIONS for c in checks):
            state = "pending"
        else:
            state = "success"
        return {"head_sha": head_sha, "state": state, "checks": checks, "truncated": truncated}

    # -- not available through this path -------------------------------------

    def read_logs(self, installation_id: int, repo_id: int, run_id: int, job_id: int | None = None) -> str:
        raise UnsupportedBrokerCapabilityError("Actions log download is not supported through Open Connector.")

    def dispatch_workflow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise UnsupportedBrokerCapabilityError("Workflow dispatch is not supported through Open Connector.")

    def rerun_workflow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise UnsupportedBrokerCapabilityError("Workflow rerun is not supported through Open Connector.")

    def cancel_workflow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise UnsupportedBrokerCapabilityError("Workflow cancel is not supported through Open Connector.")
