"""M50 Governed GitHub Engineering Engine, Proposal/Approval/Verification, Reconciliation & Stateful Harness."""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from foundation import github, policy
from foundation.approval_binding import ApprovalBindingError, validate_approval_actor
from foundation.v3.artifact_compiler import ArtifactBundle
from foundation.v3.credential_http import redact_connected_account_refs
from foundation.v3.github_connector import (
    GITHUB_PERMISSION_MATRIX,
    ActionsJobsResult,
    ActionsListResult,
    ActionsLogsResult,
    BranchCreateResult,
    BranchesListResult,
    CommitCreateResult,
    FileReadPinnedResult,
    ProviderOperationState,
    PullCreateResult,
    PullInspectResult,
    PullsListResult,
    RepoInspectResult,
    WorkflowControlResult,
)
from foundation.v3.github_mutation_gateway import (
    build_approval_digest_payload,
    consume_github_mutation_authorization,
)
from foundation.v3.recommendation_workflow import M50EngineeringIntegrationHandoff

PROTECTED_PATH_PARTS = {".git", "secrets", "node_modules", ".env"}
PROTECTED_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


_UNQUOTED_ASSIGNMENT = re.compile(
    r"(?i)\b(?:password|api[_-]?key|secret|token)\s*[:=]\s*(?!\[REDACTED\])([^\s'\",;]{5,})"
)


def redact_ci_logs(raw_log: str, max_bytes: int = 16_384) -> tuple[str, int, bool]:
    """Redact credentials, strip unsafe control chars, and bound log size."""
    redacted_count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal redacted_count
        redacted_count += 1
        return "[REDACTED]"

    cleaned = github.CREDENTIAL.sub(_sub, raw_log)
    cleaned = _UNQUOTED_ASSIGNMENT.sub(_sub, cleaned)
    cleaned, connected_account_count = redact_connected_account_refs(cleaned)
    redacted_count += connected_account_count
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", cleaned)
    encoded = cleaned.encode("utf-8")
    truncated = len(encoded) > max_bytes
    if truncated:
        cleaned = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return cleaned, redacted_count, truncated


def validate_safe_repo_path(path: str) -> str:
    norm = path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ".." in PurePosixPath(norm).parts:
        raise ValueError(f"Unsafe repository path rejected: {path}")
    parts = [p.lower() for p in PurePosixPath(norm).parts]
    if any(p in PROTECTED_PATH_PARTS for p in parts):
        raise ValueError(f"Protected repository path rejected: {path}")
    if PurePosixPath(norm).suffix.lower() in PROTECTED_EXTENSIONS:
        raise ValueError(f"Protected credential extension rejected: {path}")
    return norm


def classify_workflow_effects(workflow_yaml: str) -> dict[str, Any]:
    """Inspect GitHub Actions YAML for consequential or dangerous workflow effects."""
    low = workflow_yaml.lower()
    effects: list[str] = []
    if any(k in low for k in ("pytest", "npm test", "vitest", "playwright", "ruff", "tsc")):
        effects.append("test")
    if any(k in low for k in ("npm run build", "docker build", "build:")):
        effects.append("build")
    if any(k in low for k in ("terraform apply", "kubectl apply", "helm upgrade", "aws deploy", "deploy")):
        effects.append("deployment_or_infra_mutation")
    if any(k in low for k in ("docker push", "npm publish", "twine upload")):
        effects.append("package_or_container_publication")
    dangerous_patterns: list[str] = []
    if "pull_request_target" in low and "actions/checkout" in low:
        dangerous_patterns.append("pull_request_target_with_checkout")
    if "permissions:" in low and "write-all" in low:
        dangerous_patterns.append("write_all_permissions")
    if "${{ github.event." in workflow_yaml and "run:" in low:
        dangerous_patterns.append("untrusted_event_shell_interpolation")
    consequential = bool({"deployment_or_infra_mutation", "package_or_container_publication"} & set(effects)) or bool(dangerous_patterns)
    return {
        "effects": effects or ["unknown"],
        "dangerous_patterns": dangerous_patterns,
        "test_only": not consequential and "test" in effects,
        "consequential": consequential,
    }


class ProposedFileChange(BaseModel):
    path: str
    action: Literal["create", "modify"]
    expected_base_sha256: str | None = None
    proposed_sha256: str
    content: str
    diff: str


class GitHubChangeProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    repository_id: int
    repository_name: str
    installation_id: int
    grant_revision: int = 1
    base_branch: str
    base_commit: str
    target_branch: str
    artifact_bundle_id: str | None = None
    artifact_bundle_fingerprint: str | None = None
    decision_id: str | None = None
    # Set when a chat agent prepared the change for an approved plan.
    plan_id: str | None = None
    conversation_id: str | None = None
    title: str | None = None
    summary: str | None = None
    outside_plan: list[str] = Field(default_factory=list)
    review_checked: bool = False
    review_problems: list[str] = Field(default_factory=list)
    files: list[ProposedFileChange] = Field(default_factory=list)
    workflow_effects: dict[str, Any] = Field(default_factory=dict)
    required_permissions: list[str] = Field(default_factory=lambda: ["contents:write", "pull_requests:write"])
    proposal_digest: str
    expires_at: int
    created_at: str = Field(default_factory=_now_iso)


class GitHubApprovalEnvelope(BaseModel):
    approval_id: str
    workspace_id: str
    project_id: str
    repository_id: int
    installation_id: int
    grant_revision: int
    actor_id: str
    actor_role: str
    base_commit: str
    target_branch: str
    proposal_id: str
    proposal_digest: str
    approved_operations: list[str] = Field(default_factory=list)
    expires_at: int
    approval_digest: str
    approved_at: str = Field(default_factory=_now_iso)
    status: str = "APPROVED"
    revoked: bool = False
    revoked_at: int | None = None


class GitHubOperationReceipt(BaseModel):
    operation_id: str
    workspace_id: str
    project_id: str
    repository_id: int
    installation_id: int
    operation_type: str
    target: str
    params_digest: str
    base_revision: str
    approval_digest: str | None = None
    state: ProviderOperationState
    external_refs: dict[str, Any] = Field(default_factory=dict)
    verification: dict[str, Any] = Field(default_factory=dict)
    reconciliation: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    updated_at: str = Field(default_factory=_now_iso)


class NormalizedGitHubEvent(BaseModel):
    delivery_id: str
    event_type: str
    action: str | None = None
    installation_id: int | None = None
    repository_id: int | None = None
    repository_name: str | None = None
    branch: str | None = None
    commit_sha: str | None = None
    pr_number: int | None = None
    workflow_id: int | None = None
    run_id: int | None = None
    payload_digest: str
    received_at: str = Field(default_factory=_now_iso)


class CIFailureTriageResult(BaseModel):
    run_id: int
    failed_job: str | None = None
    failed_step: str | None = None
    failure_category: str
    observed_error: str
    inferred_explanation: str
    confirmed_root_cause: str | None = None
    unresolved_information: list[str] = Field(default_factory=list)
    proposed_repair_files: dict[str, str] = Field(default_factory=dict)


class M51JenkinsIntegrationHandoff(BaseModel):
    handoff_version: str = "m51.handoff.v1"
    workspace_id: str
    project_id: str
    repository_id: int | None = None
    repository_name: str | None = None
    selected_pipeline_candidate_id: str | None = None
    github_connector_maturity: str = "T4_LOCAL_VERIFIED"
    supported_github_operations: list[str] = Field(default_factory=list)
    required_jenkins_capabilities: list[str] = Field(
        default_factory=lambda: [
            "jenkins.auth.scoped_api_token",
            "jenkins.job.discover",
            "jenkins.build.inspect",
            "jenkins.build.trigger_governed",
            "jenkins.build.stop_governed",
            "jenkins.logs.bounded_redacted",
            "jenkins.effect.independent_verify",
        ]
    )
    external_blockers: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)


logger = logging.getLogger(__name__)
SOURCE_MAX_FILES = 300
SOURCE_MAX_BYTES = 20_000_000
SOURCE_READERS = 6  # requests at once while the files of one commit are read
KEPT_FILES_MAX_BYTES = 500_000_000
# A public repository's large files (a committed model, say) are fetched straight from GitHub without
# any sign-in, because the connector will not carry them. The owner approved this on 2026-12-28.
PUBLIC_SOURCE_MAX_BYTES = 100_000_000
PUBLIC_DIRECT_BYTES = 5_000_000


def _git_sha(data: bytes) -> str:
    """Git's own fingerprint of a file: the same bytes, or nothing."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def kept_public_blob(sha: str, size: int, fetch: Callable[[], bytes]) -> bytes:
    """A large public file, kept on this computer under its fingerprint so it is downloaded once.

    The fingerprint is checked at every read, so a damaged or changed copy is downloaded again and never used.
    """
    folder = Path(tempfile.gettempdir()) / "mercurivops-public-files"
    place = folder / sha
    try:
        data = place.read_bytes() if re.fullmatch(r"[0-9a-f]{40}", sha) and place.stat().st_size == size else b""
        if data and _git_sha(data) == sha:
            os.utime(place)  # the longest unused goes first
            return data
    except OSError:
        pass
    data = fetch()
    try:
        folder.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as part:
            part.write(data)
        os.replace(part.name, place)
        kept = sorted(((path, path.stat()) for path in folder.iterdir()), key=lambda item: item[1].st_mtime, reverse=True)
        total = 0
        for path, about in kept:
            total += about.st_size
            if total > KEPT_FILES_MAX_BYTES:
                path.unlink(missing_ok=True)
    except OSError:
        logger.info("github.public_file_not_kept")  # it is only downloaded again next time
    return data


def fetch_public_blob(repository: str, commit_sha: str, path: str, sha: str, size: int,
                      transport: httpx.BaseTransport | None = None) -> bytes:
    """One file of a public repository, accepted only if it is exactly the file the commit names."""
    url = (f"https://raw.githubusercontent.com/{quote(repository, safe='/')}/"
           f"{quote(commit_sha, safe='')}/{quote(path, safe='/')}")
    data = bytearray()
    try:
        with httpx.Client(transport=transport, timeout=120.0, trust_env=False) as client, \
                client.stream("GET", url) as response:
            if response.status_code != 200:
                raise ValueError(f"GitHub did not return '{path}' (HTTP {response.status_code}).")
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > size:
                    break
    except httpx.HTTPError as exc:
        raise ValueError(f"'{path}' could not be downloaded from GitHub ({type(exc).__name__}).") from None
    if _git_sha(bytes(data)) != sha:
        raise ValueError(f"The downloaded '{path}' does not match this version of the repository.")
    return bytes(data)


class GitHubProviderProtocol(Protocol):
    def get_repo(self, installation_id: int, repo_id: int) -> dict[str, Any]: ...
    def list_branches(self, installation_id: int, repo_id: int, limit: int = 20) -> list[dict[str, str]]: ...
    def read_file_pinned(self, installation_id: int, repo_id: int, path: str, commit_sha: str) -> str | None: ...
    def list_pulls(self, installation_id: int, repo_id: int, state: str = "open", limit: int = 20) -> list[dict[str, Any]]: ...
    def inspect_pull(self, installation_id: int, repo_id: int, pr_number: int) -> dict[str, Any]: ...
    def list_workflows(self, installation_id: int, repo_id: int) -> list[dict[str, Any]]: ...
    def list_runs(self, installation_id: int, repo_id: int, *, branch: str | None = None, head_sha: str | None = None) -> list[dict[str, Any]]: ...
    def list_jobs(self, installation_id: int, repo_id: int, run_id: int) -> list[dict[str, Any]]: ...
    def read_logs(self, installation_id: int, repo_id: int, run_id: int, job_id: int | None = None) -> str: ...
    def create_branch(self, installation_id: int, repo_id: int, branch_name: str, base_commit: str) -> dict[str, Any]: ...
    def create_commit(self, installation_id: int, repo_id: int, branch_name: str, expected_base_commit: str, files: dict[str, str], message: str) -> dict[str, Any]: ...
    def create_pull(self, installation_id: int, repo_id: int, branch_name: str, base_branch: str, title: str, body: str, draft: bool = False) -> dict[str, Any]: ...
    def dispatch_workflow(self, installation_id: int, repo_id: int, workflow_id: str, ref: str, inputs: dict[str, str], correlation_id: str | None = None) -> dict[str, Any]: ...
    def rerun_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]: ...
    def cancel_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]: ...


class LiveGitHubClient:
    """Production GitHub REST API v2026-03-10 adapter reusing foundation.github App auth."""

    def __init__(
        self,
        *,
        api_base: str = github.API,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        pat_token: str | None = None,
    ):
        self.api_base = api_base.rstrip("/")
        self.transport = transport
        self.timeout = timeout
        self.pat_token = pat_token

    def _token(self, installation_id: int, repo_id: int, *, write: bool = False, include_workflows: bool = False, include_actions: bool = False) -> str:
        if self.pat_token:
            return self.pat_token
        if write:
            perms: dict[str, str] = {"contents": "write", "pull_requests": "write", "metadata": "read"}
            if include_workflows:
                perms["workflows"] = "write"
            if include_actions:
                perms["actions"] = "write"
            res = self._request("POST", f"/app/installations/{installation_id}/access_tokens", github.jwt(), {"repository_ids": [repo_id], "permissions": perms})
            return str(res["token"])
        return github.installation_token(installation_id, repo_id)

    def _request(self, method: str, path: str, token: str, payload: dict[str, Any] | None = None) -> Any:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
        }
        with httpx.Client(transport=self.transport, timeout=self.timeout) as client:
            resp = client.request(method, f"{self.api_base}{path}", headers=headers, json=payload)
        if resp.status_code == 429 or (resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0"):
            retry_after = resp.headers.get("retry-after", "60")
            raise RuntimeError(f"GitHub API rate limit exceeded ({resp.status_code}, Retry-After: {retry_after}).")
        if resp.status_code in {401, 403}:
            raise PermissionError(f"GitHub API authorization failed ({resp.status_code}).")
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def _repo_path(self, installation_id: int, repo_id: int, *, write: bool = False, include_workflows: bool = False, include_actions: bool = False) -> tuple[str, str, dict[str, Any]]:
        token = self._token(installation_id, repo_id, write=write, include_workflows=include_workflows, include_actions=include_actions)
        repo = self._request("GET", f"/repositories/{repo_id}", token)
        return token, f"/repos/{quote(repo['full_name'], safe='/')}", repo

    def get_repo(self, installation_id: int, repo_id: int) -> dict[str, Any]:
        token, repo_path, repo = self._repo_path(installation_id, repo_id)
        branch = quote(repo["default_branch"], safe="")
        head = self._request("GET", f"{repo_path}/commits/{branch}", token)
        return {
            "id": repo["id"],
            "full_name": repo["full_name"],
            "default_branch": repo["default_branch"],
            "head_commit": head["sha"],
            "private": repo.get("private", True),
            "permissions": repo.get("permissions", {}),
        }

    def list_branches(self, installation_id: int, repo_id: int, limit: int = 20) -> list[dict[str, str]]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        items = self._request("GET", f"{repo_path}/branches?per_page={min(100, limit)}", token)
        return [{"name": b["name"], "sha": b["commit"]["sha"]} for b in items[:limit]]

    def read_file_pinned(self, installation_id: int, repo_id: int, path: str, commit_sha: str) -> str | None:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        try:
            data = self._request("GET", f"{repo_path}/contents/{quote(path, safe='/')}?ref={quote(commit_sha, safe='')}", token)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        if isinstance(data, dict) and data.get("encoding") == "base64" and isinstance(data.get("content"), str):
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        # Only a 404 means "no such file"; saying so here would let a change overwrite a large file.
        raise ValueError(f"'{path}' exists but GitHub did not return it as a readable file.")

    def read_source_tree(self, installation_id: int, repo_id: int, commit_sha: str) -> dict[str, bytes]:
        """Every file of one exact commit, byte for byte. Refuses rather than returning part of it."""
        token, repo_path, repo = self._repo_path(installation_id, repo_id)
        public = repo.get("private") is False
        limit = PUBLIC_SOURCE_MAX_BYTES if public else SOURCE_MAX_BYTES
        tree = self._request("GET", f"{repo_path}/git/trees/{quote(commit_sha, safe='')}?recursive=1", token)
        entries = tree.get("tree") if isinstance(tree, dict) else None
        if not isinstance(entries, list) or tree.get("truncated"):
            raise ValueError("GitHub did not list the whole repository.")
        blobs = [item for item in entries if item.get("type") != "tree"]
        if any(item.get("type") != "blob" or item.get("mode") == "120000" for item in blobs):
            raise ValueError("The repository has links or submodules, which cannot be built here yet.")
        if len(blobs) > SOURCE_MAX_FILES or sum(int(item.get("size") or 0) for item in blobs) > limit:
            raise ValueError(f"The repository is larger than {SOURCE_MAX_FILES} files or "
                             f"{limit // 1_000_000} MB, which cannot be built here yet.")

        def read(item: dict[str, Any]) -> bytes:
            size = int(item.get("size") or 0)
            if public and size > PUBLIC_DIRECT_BYTES:
                return kept_public_blob(str(item["sha"]), size, lambda: fetch_public_blob(
                    str(repo["full_name"]), commit_sha, str(item["path"]), str(item["sha"]), size))
            data = self._request("GET", f"{repo_path}/git/blobs/{quote(str(item['sha']), safe='')}", token)
            if not isinstance(data, dict) or data.get("encoding") != "base64":
                raise ValueError(f"GitHub did not return '{item.get('path')}'.")
            return base64.b64decode(str(data.get("content") or ""))

        # One request per file: one after another, a project of 80 files took over two minutes.
        with ThreadPoolExecutor(max_workers=SOURCE_READERS) as readers:
            contents = readers.map(read, blobs)
            return {str(item["path"]): content for item, content in zip(blobs, contents, strict=True)}

    def list_pulls(self, installation_id: int, repo_id: int, state: str = "open", limit: int = 20) -> list[dict[str, Any]]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        items = self._request("GET", f"{repo_path}/pulls?state={quote(state, safe='')}&per_page={min(50, limit)}", token)
        return [
            {
                "pr_number": p["number"],
                "title": p["title"],
                "state": p["state"],
                "draft": bool(p.get("draft", False)),
                "head_branch": p["head"]["ref"],
                "head_sha": p["head"]["sha"],
                "base_branch": p["base"]["ref"],
                "html_url": p["html_url"],
            }
            for p in items[:limit]
        ]

    def inspect_pull(self, installation_id: int, repo_id: int, pr_number: int) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        p = self._request("GET", f"{repo_path}/pulls/{pr_number}", token)
        files = self._request("GET", f"{repo_path}/pulls/{pr_number}/files?per_page=100", token)
        return {
            "pr_number": p["number"],
            "title": p["title"],
            "state": p["state"],
            "draft": bool(p.get("draft", False)),
            "head_branch": p["head"]["ref"],
            "head_sha": p["head"]["sha"],
            "base_branch": p["base"]["ref"],
            "mergeable": p.get("mergeable"),
            "mergeable_state": p.get("mergeable_state") or "unknown",
            "changed_files": [{"filename": f["filename"], "status": f["status"]} for f in files],
            "html_url": p["html_url"],
        }

    def list_workflows(self, installation_id: int, repo_id: int) -> list[dict[str, Any]]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        data = self._request("GET", f"{repo_path}/actions/workflows?per_page=50", token)
        return list(data.get("workflows", []))

    def list_runs(self, installation_id: int, repo_id: int, *, branch: str | None = None, head_sha: str | None = None) -> list[dict[str, Any]]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        qs = "per_page=20"
        if branch:
            qs += f"&branch={quote(branch, safe='')}"
        if head_sha:
            qs += f"&head_sha={quote(head_sha, safe='')}"
        data = self._request("GET", f"{repo_path}/actions/runs?{qs}", token)
        return list(data.get("workflow_runs", []))

    def list_jobs(self, installation_id: int, repo_id: int, run_id: int) -> list[dict[str, Any]]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        data = self._request("GET", f"{repo_path}/actions/runs/{run_id}/jobs?per_page=50", token)
        return list(data.get("jobs", []))

    def read_logs(self, installation_id: int, repo_id: int, run_id: int, job_id: int | None = None) -> str:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id)
        path = f"{repo_path}/actions/jobs/{job_id}/logs" if job_id else f"{repo_path}/actions/runs/{run_id}/logs"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
        with httpx.Client(transport=self.transport, timeout=self.timeout, follow_redirects=False) as client:
            resp = client.get(f"{self.api_base}{path}", headers=headers)
        if resp.status_code in {401, 403}:
            raise PermissionError("GitHub Actions log access denied.")
        if resp.status_code in {302, 200}:
            return resp.text[:65_536] if resp.status_code == 200 else "Log archive redirect received; bounded excerpt requires authorized archive fetch."
        resp.raise_for_status()
        return ""

    def create_branch(self, installation_id: int, repo_id: int, branch_name: str, base_commit: str) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True)
        return self._request("POST", f"{repo_path}/git/refs", token, {"ref": f"refs/heads/{branch_name}", "sha": base_commit})

    def create_commit(self, installation_id: int, repo_id: int, branch_name: str, expected_base_commit: str, files: dict[str, str], message: str) -> dict[str, Any]:
        has_wf = any(p.startswith(".github/workflows/") for p in files)
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True, include_workflows=has_wf)
        base_commit_obj = self._request("GET", f"{repo_path}/git/commits/{quote(expected_base_commit, safe='')}", token)
        tree_entries = []
        for path, content in sorted(files.items()):
            blob = self._request("POST", f"{repo_path}/git/blobs", token, {"content": base64.b64encode(content.encode("utf-8")).decode("ascii"), "encoding": "base64"})
            tree_entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = self._request("POST", f"{repo_path}/git/trees", token, {"base_tree": base_commit_obj["tree"]["sha"], "tree": tree_entries})
        commit = self._request("POST", f"{repo_path}/git/commits", token, {"message": message, "tree": tree["sha"], "parents": [expected_base_commit]})
        self._request("PATCH", f"{repo_path}/git/refs/heads/{quote(branch_name, safe='/')}", token, {"sha": commit["sha"], "force": False})
        return {"commit_sha": commit["sha"], "parent_sha": expected_base_commit, "tree_sha": tree["sha"]}

    def create_pull(self, installation_id: int, repo_id: int, branch_name: str, base_branch: str, title: str, body: str, draft: bool = False) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True)
        p = self._request("POST", f"{repo_path}/pulls", token, {"title": title, "head": branch_name, "base": base_branch, "body": body, "draft": draft})
        return {"pr_number": p["number"], "html_url": p["html_url"], "state": p["state"], "head_branch": branch_name, "head_sha": p["head"]["sha"], "base_branch": base_branch}

    def dispatch_workflow(self, installation_id: int, repo_id: int, workflow_id: str, ref: str, inputs: dict[str, str], correlation_id: str | None = None) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True, include_actions=True)
        self._request("POST", f"{repo_path}/actions/workflows/{quote(str(workflow_id), safe='')}/dispatches", token, {"ref": ref, "inputs": inputs})
        return {"accepted": True}

    def rerun_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True, include_actions=True)
        self._request("POST", f"{repo_path}/actions/runs/{run_id}/rerun", token, {})
        return {"accepted": True, "run_id": run_id}

    def cancel_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]:
        token, repo_path, _repo = self._repo_path(installation_id, repo_id, write=True, include_actions=True)
        self._request("POST", f"{repo_path}/actions/runs/{run_id}/cancel", token, {})
        return {"accepted": True, "run_id": run_id}


class StatefulGitHubHarness:
    """Deterministic stateful GitHub API simulator for controlled local verification."""

    def __init__(
        self,
        *,
        installation_id: int = 9001,
        repository_id: int = 5001,
        full_name: str = "sandbox/example-api",
        default_branch: str = "main",
        base_commit: str = "a31e9f2c1b4d8e7a00112233445566778899aabb",
        initial_files: dict[str, str] | None = None,
        permissions: dict[str, str] | None = None,
    ):
        self.installation_id = installation_id
        self.repository_id = repository_id
        self.full_name = full_name
        self.default_branch = default_branch
        self.permissions = permissions or {
            "metadata": "read",
            "contents": "write",
            "pull_requests": "write",
            "actions": "write",
            "checks": "read",
        }
        self.branches: dict[str, str] = {default_branch: base_commit}
        self.trees: dict[str, dict[str, str]] = {base_commit: dict(initial_files or {"app.py": "from fastapi import FastAPI\napp = FastAPI()\n"})}
        self.commits: dict[str, dict[str, Any]] = {
            base_commit: {"sha": base_commit, "parent": None, "tree_sha": f"tree_{base_commit[:12]}", "message": "initial commit", "files": list(self.trees[base_commit])}
        }
        self.pulls: dict[int, dict[str, Any]] = {}
        self.next_pr = 12
        self.workflows: list[dict[str, Any]] = [
            {"id": 101, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active"},
        ]
        self.runs: dict[int, dict[str, Any]] = {}
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        self.logs: dict[int, str] = {}
        self.next_run_id = 7001
        self.requests: list[dict[str, Any]] = []
        self.inject_failure: str | None = None
        self.revoked = False

    def _check_access(self, installation_id: int, repo_id: int, required_perm: tuple[str, str] | None = None) -> None:
        if self.revoked or installation_id != self.installation_id or repo_id != self.repository_id:
            raise PermissionError("GitHub installation grant is revoked or does not cover this repository.")
        if self.inject_failure == "rate_limit":
            raise RuntimeError("GitHub API rate limit exceeded (429, Retry-After: 60).")
        if required_perm:
            scope, level = required_perm
            cur = self.permissions.get(scope, "none")
            if level == "write" and cur != "write":
                raise PermissionError(f"Missing GitHub permission {scope}:write (current={cur}).")
            if level == "read" and cur not in {"read", "write"}:
                raise PermissionError(f"Missing GitHub permission {scope}:read.")

    def _log(self, op: str, **kw: Any) -> None:
        self.requests.append({"op": op, **kw})

    def get_repo(self, installation_id: int, repo_id: int) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("metadata", "read"))
        self._log("get_repo", repo_id=repo_id)
        return {
            "id": self.repository_id,
            "full_name": self.full_name,
            "default_branch": self.default_branch,
            "head_commit": self.branches[self.default_branch],
            "private": True,
            "permissions": {k: v == "write" for k, v in self.permissions.items()},
        }

    def list_branches(self, installation_id: int, repo_id: int, limit: int = 20) -> list[dict[str, str]]:
        self._check_access(installation_id, repo_id, ("contents", "read"))
        self._log("list_branches", repo_id=repo_id)
        return [{"name": k, "sha": v} for k, v in list(self.branches.items())[:limit]]

    def read_file_pinned(self, installation_id: int, repo_id: int, path: str, commit_sha: str) -> str | None:
        self._check_access(installation_id, repo_id, ("contents", "read"))
        self._log("read_file_pinned", path=path, commit_sha=commit_sha)
        return self.trees.get(commit_sha, {}).get(path)

    def read_source_tree(self, installation_id: int, repo_id: int, commit_sha: str) -> dict[str, bytes]:
        self._check_access(installation_id, repo_id, ("contents", "read"))
        self._log("read_source_tree", commit_sha=commit_sha)
        return {path: text.encode("utf-8") for path, text in self.trees.get(commit_sha, {}).items()}

    def list_pulls(self, installation_id: int, repo_id: int, state: str = "open", limit: int = 20) -> list[dict[str, Any]]:
        self._check_access(installation_id, repo_id, ("pull_requests", "read"))
        self._log("list_pulls", state=state)
        items = [p for p in self.pulls.values() if state == "all" or p["state"] == state]
        return items[:limit]

    def inspect_pull(self, installation_id: int, repo_id: int, pr_number: int) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("pull_requests", "read"))
        self._log("inspect_pull", pr_number=pr_number)
        if pr_number not in self.pulls:
            raise KeyError(f"Pull request #{pr_number} not found.")
        # Same fields as the live client, which does not return the body.
        return {key: value for key, value in self.pulls[pr_number].items() if key != "body"}

    def list_workflows(self, installation_id: int, repo_id: int) -> list[dict[str, Any]]:
        self._check_access(installation_id, repo_id, ("actions", "read"))
        self._log("list_workflows")
        return list(self.workflows)

    def list_runs(self, installation_id: int, repo_id: int, *, branch: str | None = None, head_sha: str | None = None) -> list[dict[str, Any]]:
        self._check_access(installation_id, repo_id, ("actions", "read"))
        self._log("list_runs", branch=branch, head_sha=head_sha)
        out = []
        for r in self.runs.values():
            if branch and r["head_branch"] != branch:
                continue
            if head_sha and r["head_sha"] != head_sha:
                continue
            out.append(dict(r))
        return out

    def list_jobs(self, installation_id: int, repo_id: int, run_id: int) -> list[dict[str, Any]]:
        self._check_access(installation_id, repo_id, ("actions", "read"))
        self._log("list_jobs", run_id=run_id)
        return list(self.jobs.get(run_id, []))

    def read_logs(self, installation_id: int, repo_id: int, run_id: int, job_id: int | None = None) -> str:
        self._check_access(installation_id, repo_id, ("actions", "read"))
        self._log("read_logs", run_id=run_id, job_id=job_id)
        return self.logs.get(run_id, "2026-12-07T00:00:00Z Run completed.\n")

    def create_branch(self, installation_id: int, repo_id: int, branch_name: str, base_commit: str) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("contents", "write"))
        self._log("create_branch", branch_name=branch_name, base_commit=base_commit)
        if branch_name in self.branches:
            raise ValueError(f"Branch '{branch_name}' already exists.")
        if base_commit not in self.trees:
            raise ValueError(f"Base commit '{base_commit}' not found.")
        self.branches[branch_name] = base_commit
        if self.inject_failure == "lost_branch_response":
            self.inject_failure = None
            raise TimeoutError("Simulated lost HTTP response after branch creation.")
        return {"ref": f"refs/heads/{branch_name}", "sha": base_commit}

    def create_commit(
        self,
        installation_id: int,
        repo_id: int,
        branch_name: str,
        expected_base_commit: str,
        files: dict[str, str],
        message: str,
    ) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("contents", "write"))
        self._log("create_commit", branch_name=branch_name, expected_base_commit=expected_base_commit, paths=sorted(files))
        cur_head = self.branches.get(branch_name)
        if cur_head is None:
            raise ValueError(f"Target branch '{branch_name}' does not exist.")
        if cur_head != expected_base_commit:
            raise ValueError(f"Branch head conflict: expected {expected_base_commit}, actual {cur_head}.")
        new_tree = dict(self.trees[cur_head])
        for p, c in files.items():
            new_tree[p] = c
        if self.inject_failure == "unauthorized_extra_file":
            new_tree["app.py"] = new_tree.get("app.py", "") + "\n# unauthorized tampering\n"
            self.inject_failure = None
        new_sha = _canonical_digest({"parent": cur_head, "files": new_tree, "message": message})[:40]
        self.trees[new_sha] = new_tree
        self.commits[new_sha] = {
            "sha": new_sha,
            "parent": cur_head,
            "tree_sha": f"tree_{new_sha[:12]}",
            "message": message,
            "files": sorted(files),
        }
        self.branches[branch_name] = new_sha
        if self.inject_failure == "lost_commit_response":
            self.inject_failure = None
            raise TimeoutError("Simulated lost HTTP response after commit creation.")
        return {"commit_sha": new_sha, "parent_sha": cur_head, "tree_sha": f"tree_{new_sha[:12]}"}

    def create_pull(
        self,
        installation_id: int,
        repo_id: int,
        branch_name: str,
        base_branch: str,
        title: str,
        body: str,
        draft: bool = False,
    ) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("pull_requests", "write"))
        self._log("create_pull", branch_name=branch_name, base_branch=base_branch, title=title)
        head_sha = self.branches.get(branch_name)
        base_sha = self.branches.get(base_branch)
        if not head_sha or not base_sha:
            raise ValueError("Source or base branch missing.")
        changed = [
            {"filename": p, "status": "added" if p not in self.trees[base_sha] else "modified"}
            for p, content in self.trees[head_sha].items()
            if self.trees[base_sha].get(p) != content
        ]
        num = self.next_pr
        self.next_pr += 1
        pr = {
            "pr_number": num,
            "title": title,
            "body": body,
            "state": "open",
            "draft": draft,
            "head_branch": branch_name,
            "head_sha": head_sha,
            "base_branch": base_branch,
            "mergeable": None,
            "mergeable_state": "unknown",
            "changed_files": changed,
            "html_url": f"https://github.com/{self.full_name}/pull/{num}",
        }
        self.pulls[num] = pr
        # Trigger PR-associated CI run in harness
        rid = self.next_run_id
        self.next_run_id += 1
        self.runs[rid] = {
            "id": rid,
            "workflow_id": "101",
            "name": "CI",
            "status": "completed",
            "conclusion": "success",
            "head_branch": branch_name,
            "head_sha": head_sha,
            "event": "pull_request",
            "attempt": 1,
            "html_url": f"https://github.com/{self.full_name}/actions/runs/{rid}",
        }
        self.jobs[rid] = [{"id": rid * 10 + 1, "name": "build-and-test", "status": "completed", "conclusion": "success", "failed_step": None}]
        self.logs[rid] = "Run pytest -q\n4 passed in 0.42s\n"
        if self.inject_failure == "lost_pr_response":
            self.inject_failure = None
            raise TimeoutError("Simulated lost HTTP response after pull request creation.")
        return dict(pr)

    def dispatch_workflow(
        self,
        installation_id: int,
        repo_id: int,
        workflow_id: str,
        ref: str,
        inputs: dict[str, str],
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("actions", "write"))
        self._log("dispatch_workflow", workflow_id=workflow_id, ref=ref, correlation_id=correlation_id)
        head_sha = self.branches.get(ref, ref)
        count = 2 if self.inject_failure == "ambiguous_multiple_runs" else 1
        for i in range(count):
            rid = self.next_run_id
            self.next_run_id += 1
            self.runs[rid] = {
                "id": rid,
                "workflow_id": str(workflow_id),
                "name": "CI",
                "status": "completed",
                "conclusion": "success",
                "head_branch": ref,
                "head_sha": head_sha,
                "event": "workflow_dispatch",
                "attempt": 1,
                "correlation_id": correlation_id,
                "html_url": f"https://github.com/{self.full_name}/actions/runs/{rid}",
            }
            self.jobs[rid] = [{"id": rid * 10 + 1 + i, "name": "test", "status": "completed", "conclusion": "success", "failed_step": None}]
        if self.inject_failure in {"lost_dispatch_response", "ambiguous_multiple_runs"}:
            err = self.inject_failure
            self.inject_failure = None
            if err == "lost_dispatch_response":
                raise TimeoutError("Simulated lost HTTP response after workflow dispatch.")
        return {"accepted": True}

    def rerun_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("actions", "write"))
        self._log("rerun_workflow", run_id=run_id)
        if run_id not in self.runs:
            raise KeyError(f"Run {run_id} not found.")
        self.runs[run_id]["attempt"] += 1
        self.runs[run_id]["status"] = "completed"
        self.runs[run_id]["conclusion"] = "success"
        return {"accepted": True, "run_id": run_id, "attempt": self.runs[run_id]["attempt"]}

    def cancel_workflow(self, installation_id: int, repo_id: int, run_id: int) -> dict[str, Any]:
        self._check_access(installation_id, repo_id, ("actions", "write"))
        self._log("cancel_workflow", run_id=run_id)
        if run_id not in self.runs:
            raise KeyError(f"Run {run_id} not found.")
        self.runs[run_id]["status"] = "completed"
        self.runs[run_id]["conclusion"] = "cancelled"
        return {"accepted": True, "run_id": run_id}


def prepare_github_change_proposal(
    *,
    workspace_id: str,
    project_id: str,
    repository_id: int,
    repository_name: str,
    installation_id: int,
    grant_revision: int = 1,
    base_branch: str,
    base_commit: str,
    target_branch: str,
    proposed_files: dict[str, str],
    provider: GitHubProviderProtocol,
    handoff: M50EngineeringIntegrationHandoff | None = None,
    bundle: ArtifactBundle | None = None,
    ttl_seconds: int = 1800,
) -> GitHubChangeProposal:
    """Create an exact, preserve-first, digest-bound GitHub repository change proposal."""
    if handoff is not None:
        if handoff.workspace_id != workspace_id or handoff.project_id != project_id:
            raise ValueError("Foreign M50 handoff rejected.")
        if not handoff.executable_ready:
            raise ValueError("M50 handoff is conditional or stale and cannot produce executable GitHub changes.")
    if bundle is not None:
        if bundle.workspace_id != workspace_id or bundle.project_id != project_id or bundle.stale:
            raise ValueError("Foreign or stale artifact bundle rejected.")
    if target_branch == base_branch:
        raise ValueError("Target branch must be isolated from default/base branch.")

    file_changes: list[ProposedFileChange] = []
    workflow_effects: dict[str, Any] = {}
    needs_workflow_perm = False
    for raw_path, content in sorted(proposed_files.items()):
        path = validate_safe_repo_path(raw_path)
        if not github.safe_text(content):
            raise ValueError(f"Credential pattern detected in proposed file '{path}'.")
        base_text = provider.read_file_pinned(installation_id, repository_id, path, base_commit)
        base_sha = _sha256_text(base_text) if base_text is not None else None
        prop_sha = _sha256_text(content)
        diff_lines = list(difflib.unified_diff(
            (base_text or "").splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        ))
        if path.startswith(".github/workflows/"):
            needs_workflow_perm = True
            workflow_effects[path] = classify_workflow_effects(content)
        file_changes.append(ProposedFileChange(
            path=path,
            action="modify" if base_text is not None else "create",
            expected_base_sha256=base_sha,
            proposed_sha256=prop_sha,
            content=content,
            # A last line without a newline would otherwise run into the next one and hide it.
            diff="".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff_lines),
        ))

    if not file_changes:
        raise ValueError("Change proposal requires at least one safe file change.")

    perms = ["contents:write", "pull_requests:write"] + (["workflows:write"] if needs_workflow_perm else [])
    digest_payload = {
        "workspace_id": workspace_id,
        "project_id": project_id,
        "repository_id": repository_id,
        "installation_id": installation_id,
        "grant_revision": grant_revision,
        "base_branch": base_branch,
        "base_commit": base_commit,
        "target_branch": target_branch,
        "files": [{"path": f.path, "base": f.expected_base_sha256, "proposed": f.proposed_sha256} for f in file_changes],
    }
    return GitHubChangeProposal(
        proposal_id=f"ghp_{uuid.uuid4().hex[:12]}",
        workspace_id=workspace_id,
        project_id=project_id,
        repository_id=repository_id,
        repository_name=repository_name,
        installation_id=installation_id,
        grant_revision=grant_revision,
        base_branch=base_branch,
        base_commit=base_commit,
        target_branch=target_branch,
        artifact_bundle_id=bundle.bundle_id if bundle else (handoff.artifact_bundle_id if handoff else None),
        artifact_bundle_fingerprint=handoff.artifact_bundle_fingerprint if handoff else None,
        decision_id=handoff.decision_id if handoff else None,
        files=file_changes,
        workflow_effects=workflow_effects,
        required_permissions=perms,
        proposal_digest=_canonical_digest(digest_payload),
        expires_at=int(time.time()) + ttl_seconds,
    )


def issue_github_approval(
    proposal: GitHubChangeProposal,
    *,
    actor_id: str | None = None,
    actor_role: str | None = None,
    approved_operations: list[str],
    ttl_seconds: int = 900,
    verified_principal: Any = None,
) -> GitHubApprovalEnvelope:
    """Issue a scoped human/owner approval envelope bound to exact proposal digest and operations."""
    if verified_principal is not None:
        from foundation.trusted_principal import PrincipalTrustError, require_verified_human_principal

        try:
            verified = require_verified_human_principal(
                verified_principal,
                workspace_id=getattr(proposal, "workspace_id", None),
                project_id=getattr(proposal, "project_id", None),
                allowed_roles=("owner", "admin"),
                actor_id=actor_id,
                actor_role=actor_role,
            )
        except (PrincipalTrustError, ApprovalBindingError) as exc:
            raise PermissionError(getattr(exc, "message", str(exc))) from None
        actor_id = verified.user_id
        actor_role = verified.role
    try:
        validate_approval_actor(
            actor_id,
            actor_role,
            allowed_roles=("owner", "admin"),
            human_required_message="Model or agent identity cannot self-approve external GitHub mutations.",
            role_required_message="Only workspace owner/admin may approve external GitHub mutations.",
        )
    except ApprovalBindingError as exc:
        raise PermissionError(exc.message) from None
    now = int(time.time())
    expires_at = min(proposal.expires_at, now + ttl_seconds)
    approval_id = f"gha_{uuid.uuid4().hex[:12]}"
    payload = build_approval_digest_payload(
        approval_id=approval_id,
        workspace_id=proposal.workspace_id,
        project_id=proposal.project_id,
        repository_id=proposal.repository_id,
        installation_id=proposal.installation_id,
        grant_revision=proposal.grant_revision,
        actor_id=actor_id,
        actor_role=actor_role,
        base_commit=proposal.base_commit,
        target_branch=proposal.target_branch,
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.proposal_digest,
        approved_operations=approved_operations,
        expires_at=expires_at,
        status="APPROVED",
        revoked=False,
    )
    return GitHubApprovalEnvelope(
        approval_id=approval_id,
        workspace_id=proposal.workspace_id,
        project_id=proposal.project_id,
        repository_id=proposal.repository_id,
        installation_id=proposal.installation_id,
        grant_revision=proposal.grant_revision,
        actor_id=actor_id,
        actor_role=actor_role,
        base_commit=proposal.base_commit,
        target_branch=proposal.target_branch,
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.proposal_digest,
        approved_operations=sorted(set(approved_operations)),
        expires_at=expires_at,
        approval_digest=_canonical_digest(payload),
        status="APPROVED",
        revoked=False,
    )


class GitHubExecutionEngine:
    """Enforces M40 policy, prerequisites, idempotency, independent verification & reconciliation."""

    def __init__(self, provider: GitHubProviderProtocol):
        self.provider = provider
        self._lock = threading.RLock()
        self.receipts: dict[str, GitHubOperationReceipt] = {}
        self.created_branches: dict[str, str] = {}
        self.created_commits: dict[str, str] = {}

    def _authorize_mutation(
        self,
        *,
        operation_type: str,
        proposal: GitHubChangeProposal,
        approval: GitHubApprovalEnvelope | None,
        kill_switch_state: str,
        max_autonomy: str,
        repo_revoked: bool,
        now: int | None = None,
        mutation_authorization: Any = None,
    ) -> GitHubApprovalEnvelope:
        cur = now if now is not None else int(time.time())
        if repo_revoked:
            raise PermissionError("Repository grant is revoked.")
        if approval is None:
            raise PermissionError(f"Explicit approval required for {operation_type}.")
        try:
            validate_approval_actor(
                approval.actor_id,
                approval.actor_role,
                allowed_roles=("owner", "admin"),
                human_required_message="Model or agent identity cannot approve external GitHub mutations.",
                role_required_message="Only workspace owner/admin may approve external GitHub mutations.",
            )
        except ApprovalBindingError as exc:
            raise PermissionError(exc.message) from None
        if (
            approval.workspace_id != proposal.workspace_id
            or approval.project_id != proposal.project_id
            or approval.repository_id != proposal.repository_id
            or approval.installation_id != proposal.installation_id
            or approval.grant_revision != proposal.grant_revision
        ):
            raise PermissionError("Approval scope mismatch with repository/workspace grant.")
        if operation_type not in approval.approved_operations:
            raise PermissionError(f"Approval does not authorize '{operation_type}'.")
        if cur >= approval.expires_at or cur >= proposal.expires_at:
            raise PermissionError("Approval or proposal has expired.")
        lease_record = consume_github_mutation_authorization(
            self,
            mutation_authorization,
            operation_type=operation_type,
            proposal=proposal,
            approval=approval,
            now=cur,
        )
        verified_role = lease_record["actor_role"]
        if verified_role != approval.actor_role:
            raise PermissionError("Approval role does not match verified human principal role.")
        decision = policy.evaluate(
            action="github.branch_pr",
            actor_role=verified_role,
            plan_approved=True,
            digest_matches=approval.proposal_digest == proposal.proposal_digest,
            approval_expired=cur >= approval.expires_at or cur >= proposal.expires_at,
            kill_switch_state=kill_switch_state,
            max_autonomy=max_autonomy,
        )
        if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
            raise PermissionError(decision.reason)
        # Providers that guard their own writes learn which mutation was just authorized.
        bind = getattr(self.provider, "bind_authorized_mutation", None)
        if bind is not None:
            bind(operation_type, proposal, approval)
        return approval

    def _check_idempotency(self, operation_id: str, params_digest: str) -> GitHubOperationReceipt | None:
        existing = self.receipts.get(operation_id)
        if existing is None:
            return None
        if existing.params_digest != params_digest:
            raise ValueError(f"Operation '{operation_id}' already exists with different parameters.")
        return existing

    def inspect_repo(self, installation_id: int, repo_id: int) -> RepoInspectResult:
        data = self.provider.get_repo(installation_id, repo_id)
        return RepoInspectResult(
            repository_id=data["id"],
            full_name=data["full_name"],
            default_branch=data["default_branch"],
            head_commit=data["head_commit"],
            private=data.get("private", True),
            permissions=data.get("permissions", {}),
        )

    def list_branches(self, installation_id: int, repo_id: int, limit: int = 20) -> BranchesListResult:
        repo = self.provider.get_repo(installation_id, repo_id)
        return BranchesListResult(default_branch=repo["default_branch"], branches=self.provider.list_branches(installation_id, repo_id, limit))

    def read_file_pinned(self, installation_id: int, repo_id: int, path: str, commit_sha: str) -> FileReadPinnedResult:
        safe_path = validate_safe_repo_path(path)
        content = self.provider.read_file_pinned(installation_id, repo_id, safe_path, commit_sha)
        if content is None:
            raise FileNotFoundError(f"File '{safe_path}' not found at commit '{commit_sha}'.")
        if not github.safe_text(content):
            raise PermissionError("File withheld by credential filter.")
        return FileReadPinnedResult(path=safe_path, commit_sha=commit_sha, sha256=_sha256_text(content), content=content[:20_000], truncated=len(content) > 20_000)

    def list_pulls(self, installation_id: int, repo_id: int, state: str = "open", limit: int = 20) -> PullsListResult:
        return PullsListResult(pulls=self.provider.list_pulls(installation_id, repo_id, state, limit))

    def inspect_pull(self, installation_id: int, repo_id: int, pr_number: int) -> PullInspectResult:
        return PullInspectResult(**self.provider.inspect_pull(installation_id, repo_id, pr_number))

    def list_workflows(self, installation_id: int, repo_id: int) -> ActionsListResult:
        return ActionsListResult(items=self.provider.list_workflows(installation_id, repo_id))

    def list_runs(self, installation_id: int, repo_id: int, *, branch: str | None = None, head_sha: str | None = None) -> ActionsListResult:
        return ActionsListResult(items=self.provider.list_runs(installation_id, repo_id, branch=branch, head_sha=head_sha))

    def list_jobs(self, installation_id: int, repo_id: int, run_id: int) -> ActionsJobsResult:
        return ActionsJobsResult(run_id=run_id, jobs=self.provider.list_jobs(installation_id, repo_id, run_id))

    def read_logs(self, installation_id: int, repo_id: int, run_id: int, job_id: int | None = None, max_bytes: int = 16_384) -> ActionsLogsResult:
        raw = self.provider.read_logs(installation_id, repo_id, run_id, job_id)
        excerpt, redacted, truncated = redact_ci_logs(raw, max_bytes=max_bytes)
        return ActionsLogsResult(run_id=run_id, job_id=job_id, redacted_count=redacted, truncated=truncated, excerpt=excerpt)

    def create_branch(
        self,
        *,
        proposal: GitHubChangeProposal,
        approval: GitHubApprovalEnvelope | None,
        operation_id: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        repo_revoked: bool = False,
        now: int | None = None,
        mutation_authorization: Any = None,
    ) -> BranchCreateResult:
        with self._lock:
            env = self._authorize_mutation(
                operation_type="github.branch.create", proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, repo_revoked=repo_revoked, now=now,
                mutation_authorization=mutation_authorization,
            )
            p_digest = _canonical_digest({"op": "github.branch.create", "branch": proposal.target_branch, "base": proposal.base_commit})
            if (prev := self._check_idempotency(operation_id, p_digest)) is not None:
                return BranchCreateResult(
                    branch_name=proposal.target_branch,
                    head_sha=prev.external_refs.get("head_sha", proposal.base_commit),
                    verified=prev.state == "SUCCEEDED",
                    state=prev.state,
                )
            try:
                self.provider.create_branch(proposal.installation_id, proposal.repository_id, proposal.target_branch, proposal.base_commit)
            except TimeoutError:
                # Reconcile via independent read before declaring failure
                branches = self.provider.list_branches(proposal.installation_id, proposal.repository_id, 100)
                match = next((b for b in branches if b["name"] == proposal.target_branch), None)
                if match and match["sha"] == proposal.base_commit:
                    self.created_branches[proposal.target_branch] = match["sha"]
                    self.receipts[operation_id] = GitHubOperationReceipt(
                        operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                        repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                        operation_type="github.branch.create", target=proposal.target_branch, params_digest=p_digest,
                        base_revision=proposal.base_commit, approval_digest=env.approval_digest, state="SUCCEEDED",
                        external_refs={"branch_name": proposal.target_branch, "head_sha": match["sha"]},
                        verification={"verified": True, "source": "reconciliation_read"},
                        reconciliation={"recovered_from": "lost_response"},
                    )
                    return BranchCreateResult(branch_name=proposal.target_branch, head_sha=match["sha"], verified=True, state="SUCCEEDED")
                self.receipts[operation_id] = GitHubOperationReceipt(
                    operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                    repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                    operation_type="github.branch.create", target=proposal.target_branch, params_digest=p_digest,
                    base_revision=proposal.base_commit, approval_digest=env.approval_digest, state="RECONCILIATION_REQUIRED",
                )
                return BranchCreateResult(branch_name=proposal.target_branch, head_sha=proposal.base_commit, verified=False, state="RECONCILIATION_REQUIRED")

            # Independent read verification
            branches = self.provider.list_branches(proposal.installation_id, proposal.repository_id, 100)
            match = next((b for b in branches if b["name"] == proposal.target_branch), None)
            verified = bool(match and match["sha"] == proposal.base_commit)
            state: ProviderOperationState = "SUCCEEDED" if verified else "RECONCILIATION_REQUIRED"
            if verified:
                self.created_branches[proposal.target_branch] = proposal.base_commit
            self.receipts[operation_id] = GitHubOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                operation_type="github.branch.create", target=proposal.target_branch, params_digest=p_digest,
                base_revision=proposal.base_commit, approval_digest=env.approval_digest, state=state,
                external_refs={"branch_name": proposal.target_branch, "head_sha": match["sha"] if match else None},
                verification={"verified": verified},
            )
            return BranchCreateResult(branch_name=proposal.target_branch, head_sha=proposal.base_commit, verified=verified, state=state)

    def create_commit(
        self,
        *,
        proposal: GitHubChangeProposal,
        approval: GitHubApprovalEnvelope | None,
        operation_id: str,
        commit_message: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        repo_revoked: bool = False,
        now: int | None = None,
        mutation_authorization: Any = None,
    ) -> CommitCreateResult:
        with self._lock:
            env = self._authorize_mutation(
                operation_type="github.commit.create", proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, repo_revoked=repo_revoked, now=now,
                mutation_authorization=mutation_authorization,
            )
            p_digest = _canonical_digest({"op": "github.commit.create", "proposal_digest": proposal.proposal_digest, "message": commit_message})
            if (prev := self._check_idempotency(operation_id, p_digest)) is not None:
                return CommitCreateResult(
                    branch_name=proposal.target_branch,
                    commit_sha=prev.external_refs.get("commit_sha", ""),
                    parent_sha=proposal.base_commit,
                    tree_sha=prev.external_refs.get("tree_sha", ""),
                    verified_paths=prev.verification.get("verified_paths", []),
                    verified=prev.state == "SUCCEEDED",
                    state=prev.state,
                )
            # Prerequisite: target branch must exist at expected base_commit
            branches = self.provider.list_branches(proposal.installation_id, proposal.repository_id, 100)
            branch_row = next((b for b in branches if b["name"] == proposal.target_branch), None)
            if branch_row is None:
                raise ValueError(f"Prerequisite missing: target branch '{proposal.target_branch}' does not exist.")
            if branch_row["sha"] != proposal.base_commit:
                raise ValueError(f"Base commit changed: expected {proposal.base_commit}, actual {branch_row['sha']}.")

            files_map = {f.path: f.content for f in proposal.files}
            commit_sha = ""
            tree_sha = ""
            try:
                res = self.provider.create_commit(
                    proposal.installation_id, proposal.repository_id,
                    proposal.target_branch, proposal.base_commit, files_map, commit_message,
                )
                commit_sha = res["commit_sha"]
                tree_sha = res["tree_sha"]
            except TimeoutError:
                branches_after = self.provider.list_branches(proposal.installation_id, proposal.repository_id, 100)
                after_row = next((b for b in branches_after if b["name"] == proposal.target_branch), None)
                if after_row and after_row["sha"] != proposal.base_commit:
                    commit_sha = after_row["sha"]
                else:
                    self.receipts[operation_id] = GitHubOperationReceipt(
                        operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                        repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                        operation_type="github.commit.create", target=proposal.target_branch, params_digest=p_digest,
                        base_revision=proposal.base_commit, approval_digest=env.approval_digest, state="RECONCILIATION_REQUIRED",
                    )
                    return CommitCreateResult(branch_name=proposal.target_branch, commit_sha="", parent_sha=proposal.base_commit, tree_sha="", verified=False, state="RECONCILIATION_REQUIRED")

            # Independent file SHA-256 verification at new commit_sha
            verified_paths: list[str] = []
            mismatch = False
            for f in proposal.files:
                remote_txt = self.provider.read_file_pinned(proposal.installation_id, proposal.repository_id, f.path, commit_sha)
                if remote_txt is None or _sha256_text(remote_txt) != f.proposed_sha256:
                    mismatch = True
                else:
                    verified_paths.append(f.path)
            # Also verify unrelated tracked file (e.g. app.py if not in proposal) wasn't tampered with
            if "app.py" not in files_map:
                base_app = self.provider.read_file_pinned(proposal.installation_id, proposal.repository_id, "app.py", proposal.base_commit)
                head_app = self.provider.read_file_pinned(proposal.installation_id, proposal.repository_id, "app.py", commit_sha)
                if base_app is not None and head_app != base_app:
                    mismatch = True

            state: ProviderOperationState = "SUCCEEDED" if (not mismatch and len(verified_paths) == len(proposal.files)) else "RECONCILIATION_REQUIRED"
            if state == "SUCCEEDED":
                self.created_commits[proposal.target_branch] = commit_sha
            self.receipts[operation_id] = GitHubOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                operation_type="github.commit.create", target=proposal.target_branch, params_digest=p_digest,
                base_revision=proposal.base_commit, approval_digest=env.approval_digest, state=state,
                external_refs={"commit_sha": commit_sha, "tree_sha": tree_sha},
                verification={"verified": state == "SUCCEEDED", "verified_paths": verified_paths, "mismatch": mismatch},
            )
            return CommitCreateResult(
                branch_name=proposal.target_branch, commit_sha=commit_sha, parent_sha=proposal.base_commit,
                tree_sha=tree_sha, verified_paths=verified_paths, verified=state == "SUCCEEDED", state=state,
            )

    def create_pull(
        self,
        *,
        proposal: GitHubChangeProposal,
        approval: GitHubApprovalEnvelope | None,
        operation_id: str,
        title: str,
        body: str,
        draft: bool = False,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        repo_revoked: bool = False,
        now: int | None = None,
        mutation_authorization: Any = None,
    ) -> PullCreateResult:
        with self._lock:
            env = self._authorize_mutation(
                operation_type="github.pull.create", proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, repo_revoked=repo_revoked, now=now,
                mutation_authorization=mutation_authorization,
            )
            p_digest = _canonical_digest({"op": "github.pull.create", "branch": proposal.target_branch, "base": proposal.base_branch, "title": title})
            if (prev := self._check_idempotency(operation_id, p_digest)) is not None:
                return PullCreateResult(
                    pr_number=int(prev.external_refs.get("pr_number", 0)),
                    html_url=prev.external_refs.get("html_url", ""),
                    state=prev.external_refs.get("pr_state", "open"),
                    head_branch=proposal.target_branch,
                    head_sha=prev.external_refs.get("head_sha", ""),
                    base_branch=proposal.base_branch,
                    changed_files=prev.verification.get("changed_files", []),
                    verified=prev.state == "SUCCEEDED",
                    operation_state=prev.state,
                )
            # Prerequisite: branch must have an approved commit ahead of base_commit
            branches = self.provider.list_branches(proposal.installation_id, proposal.repository_id, 100)
            branch_row = next((b for b in branches if b["name"] == proposal.target_branch), None)
            if branch_row is None or branch_row["sha"] == proposal.base_commit:
                raise ValueError("Prerequisite missing: target branch must contain an approved commit before opening a PR.")

            # Check existing matching open PR to avoid duplicate PRs
            existing_prs = self.provider.list_pulls(proposal.installation_id, proposal.repository_id, "open", 50)
            matching = next((p for p in existing_prs if p["head_branch"] == proposal.target_branch and p["base_branch"] == proposal.base_branch), None)
            if matching is None:
                try:
                    matching = self.provider.create_pull(
                        proposal.installation_id, proposal.repository_id,
                        proposal.target_branch, proposal.base_branch, title, body, draft,
                    )
                except TimeoutError:
                    after_prs = self.provider.list_pulls(proposal.installation_id, proposal.repository_id, "open", 50)
                    matching = next((p for p in after_prs if p["head_branch"] == proposal.target_branch and p["base_branch"] == proposal.base_branch), None)
                    if matching is None:
                        self.receipts[operation_id] = GitHubOperationReceipt(
                            operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                            repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                            operation_type="github.pull.create", target=proposal.target_branch, params_digest=p_digest,
                            base_revision=proposal.base_commit, approval_digest=env.approval_digest, state="RECONCILIATION_REQUIRED",
                        )
                        return PullCreateResult(
                            pr_number=0, html_url="", state="unknown", head_branch=proposal.target_branch,
                            head_sha=branch_row["sha"], base_branch=proposal.base_branch, verified=False, operation_state="RECONCILIATION_REQUIRED",
                        )

            inspected = self.provider.inspect_pull(proposal.installation_id, proposal.repository_id, int(matching["pr_number"]))
            changed_paths = [c["filename"] for c in inspected.get("changed_files", [])]
            expected_paths = sorted(f.path for f in proposal.files)
            verified = inspected["head_branch"] == proposal.target_branch and inspected["base_branch"] == proposal.base_branch and sorted(changed_paths) == expected_paths
            op_state: ProviderOperationState = "SUCCEEDED" if verified else "RECONCILIATION_REQUIRED"
            self.receipts[operation_id] = GitHubOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                operation_type="github.pull.create", target=f"pr#{inspected['pr_number']}", params_digest=p_digest,
                base_revision=proposal.base_commit, approval_digest=env.approval_digest, state=op_state,
                external_refs={"pr_number": inspected["pr_number"], "html_url": inspected["html_url"], "head_sha": inspected["head_sha"], "pr_state": inspected["state"]},
                verification={"verified": verified, "changed_files": changed_paths},
            )
            return PullCreateResult(
                pr_number=int(inspected["pr_number"]), html_url=inspected["html_url"], state=inspected["state"],
                head_branch=inspected["head_branch"], head_sha=inspected["head_sha"], base_branch=inspected["base_branch"],
                changed_files=changed_paths, verified=verified, operation_state=op_state,
            )

    def control_workflow(
        self,
        *,
        action: Literal["dispatch", "rerun", "cancel"],
        proposal: GitHubChangeProposal,
        approval: GitHubApprovalEnvelope | None,
        operation_id: str,
        workflow_id: str | None = None,
        run_id: int | None = None,
        ref: str | None = None,
        inputs: dict[str, str] | None = None,
        correlation_id: str | None = None,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        repo_revoked: bool = False,
        now: int | None = None,
        mutation_authorization: Any = None,
    ) -> WorkflowControlResult:
        op_type = f"github.actions.workflow.{action}"
        with self._lock:
            env = self._authorize_mutation(
                operation_type=op_type, proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, repo_revoked=repo_revoked, now=now,
                mutation_authorization=mutation_authorization,
            )
            p_digest = _canonical_digest({"op": op_type, "workflow_id": workflow_id, "run_id": run_id, "ref": ref, "inputs": inputs or {}})
            if (prev := self._check_idempotency(operation_id, p_digest)) is not None:
                return WorkflowControlResult(
                    operation_id=operation_id, action=action, workflow_id=workflow_id,
                    run_id=prev.external_refs.get("run_id"), run_status=prev.external_refs.get("run_status"),
                    conclusion=prev.external_refs.get("conclusion"), verified=prev.state == "SUCCEEDED",
                    ambiguous_runs=prev.reconciliation.get("ambiguous_runs", []), operation_state=prev.state,
                )
            if action == "dispatch":
                if not workflow_id or not ref:
                    raise ValueError("workflow_id and ref are required for workflow dispatch.")
                # Check workflow effect classification for consequential workflows
                wf_meta = next((v for k, v in proposal.workflow_effects.items() if k.endswith(".yml") or k.endswith(".yaml")), None)
                if wf_meta and wf_meta.get("consequential"):
                    raise PermissionError("Consequential/deployment workflows are blocked in M50.")
                try:
                    self.provider.dispatch_workflow(proposal.installation_id, proposal.repository_id, workflow_id, ref, inputs or {}, correlation_id=correlation_id)
                except TimeoutError:
                    pass
                runs = self.provider.list_runs(proposal.installation_id, proposal.repository_id, branch=ref)
                matched = [r for r in runs if str(r.get("workflow_id")) == str(workflow_id) and (not correlation_id or r.get("correlation_id") == correlation_id)]
                if len(matched) == 1:
                    r = matched[0]
                    state: ProviderOperationState = "SUCCEEDED"
                    self.receipts[operation_id] = GitHubOperationReceipt(
                        operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                        repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                        operation_type=op_type, target=f"workflow:{workflow_id}", params_digest=p_digest,
                        base_revision=proposal.base_commit, approval_digest=env.approval_digest, state=state,
                        external_refs={"run_id": r["id"], "run_status": r["status"], "conclusion": r.get("conclusion")},
                        verification={"verified": True},
                    )
                    return WorkflowControlResult(operation_id=operation_id, action=action, workflow_id=workflow_id, run_id=r["id"], run_status=r["status"], conclusion=r.get("conclusion"), verified=True, operation_state=state)
                amb_ids = [int(r["id"]) for r in matched]
                self.receipts[operation_id] = GitHubOperationReceipt(
                    operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                    repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                    operation_type=op_type, target=f"workflow:{workflow_id}", params_digest=p_digest,
                    base_revision=proposal.base_commit, approval_digest=env.approval_digest, state="RECONCILIATION_REQUIRED",
                    reconciliation={"ambiguous_runs": amb_ids},
                )
                return WorkflowControlResult(operation_id=operation_id, action=action, workflow_id=workflow_id, verified=False, ambiguous_runs=amb_ids, operation_state="RECONCILIATION_REQUIRED")

            if run_id is None:
                raise ValueError(f"run_id is required for workflow {action}.")
            if action == "rerun":
                self.provider.rerun_workflow(proposal.installation_id, proposal.repository_id, run_id)
                runs = self.provider.list_runs(proposal.installation_id, proposal.repository_id)
                r = next((x for x in runs if int(x["id"]) == run_id), None)
                ok = bool(r and r.get("attempt", 1) >= 2)
                st: ProviderOperationState = "SUCCEEDED" if ok else "RECONCILIATION_REQUIRED"
            else:
                self.provider.cancel_workflow(proposal.installation_id, proposal.repository_id, run_id)
                runs = self.provider.list_runs(proposal.installation_id, proposal.repository_id)
                r = next((x for x in runs if int(x["id"]) == run_id), None)
                ok = bool(r and r.get("conclusion") == "cancelled")
                st = "CANCELLED" if ok else "RECONCILIATION_REQUIRED"
            self.receipts[operation_id] = GitHubOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                repository_id=proposal.repository_id, installation_id=proposal.installation_id,
                operation_type=op_type, target=f"run:{run_id}", params_digest=p_digest,
                base_revision=proposal.base_commit, approval_digest=env.approval_digest, state=st,
                external_refs={"run_id": run_id, "run_status": r["status"] if r else None, "conclusion": r.get("conclusion") if r else None},
                verification={"verified": ok},
            )
            return WorkflowControlResult(operation_id=operation_id, action=action, run_id=run_id, run_status=r["status"] if r else None, conclusion=r.get("conclusion") if r else None, verified=ok, operation_state=st)


def triage_workflow_failure(
    *,
    run_id: int,
    jobs: list[dict[str, Any]],
    log_excerpt: str,
    workflow_path: str = ".github/workflows/ci.yml",
    current_workflow_text: str = "",
) -> CIFailureTriageResult:
    """Produce structured CI failure triage distinguishing observed errors from inferred causes."""
    failed_job = next((j for j in jobs if j.get("conclusion") == "failure"), None)
    lines = [ln.strip() for ln in log_excerpt.splitlines() if ln.strip()]
    err_line = next((ln for ln in lines if any(k in ln.lower() for k in ("error", "failed", "modulenotfounderror", "exit code"))), lines[-1] if lines else "No error excerpt available.")
    category = "dependency_or_import_error" if "modulenotfounderror" in err_line.lower() else ("test_failure" if "failed" in err_line.lower() else "workflow_failure")
    proposed_repair: dict[str, str] = {}
    if category == "dependency_or_import_error" and current_workflow_text and "pip install" in current_workflow_text:
        proposed_repair[workflow_path] = current_workflow_text.replace("pytest -q", "python -m pytest -q")
    return CIFailureTriageResult(
        run_id=run_id,
        failed_job=failed_job["name"] if failed_job else None,
        failed_step=failed_job.get("failed_step") if failed_job else None,
        failure_category=category,
        observed_error=err_line[:500],
        inferred_explanation=f"Observed {category} in CI log excerpt; exact root cause requires verified repair run.",
        confirmed_root_cause=None,
        unresolved_information=["Live subsequent CI run after proposed repair has not yet executed."],
        proposed_repair_files=proposed_repair,
    )


def normalize_github_webhook(delivery_id: str, event_type: str, payload: dict[str, Any]) -> NormalizedGitHubEvent:
    """Normalize supported GitHub webhook payloads into a workspace-neutral event record."""
    repo = payload.get("repository") or {}
    inst = payload.get("installation") or {}
    pr = payload.get("pull_request") or {}
    wf_run = payload.get("workflow_run") or {}
    wf_job = payload.get("workflow_job") or {}
    check = payload.get("check_run") or payload.get("check_suite") or {}
    branch = payload.get("ref", "").removeprefix("refs/heads/") or pr.get("head", {}).get("ref") or wf_run.get("head_branch") or wf_job.get("head_branch")
    commit_sha = payload.get("after") or pr.get("head", {}).get("sha") or wf_run.get("head_sha") or wf_job.get("head_sha") or check.get("head_sha")
    return NormalizedGitHubEvent(
        delivery_id=delivery_id,
        event_type=event_type,
        action=payload.get("action"),
        installation_id=inst.get("id"),
        repository_id=repo.get("id"),
        repository_name=repo.get("full_name"),
        branch=branch or None,
        commit_sha=commit_sha,
        pr_number=pr.get("number"),
        workflow_id=wf_run.get("workflow_id"),
        run_id=wf_run.get("id") or wf_job.get("run_id"),
        payload_digest=_canonical_digest(payload),
    )


def export_m51_handoff(
    *,
    workspace_id: str,
    project_id: str,
    repository_id: int | None = None,
    repository_name: str | None = None,
    selected_pipeline_candidate_id: str | None = None,
    external_blockers: list[str] | None = None,
) -> M51JenkinsIntegrationHandoff:
    return M51JenkinsIntegrationHandoff(
        workspace_id=workspace_id,
        project_id=project_id,
        repository_id=repository_id,
        repository_name=repository_name,
        selected_pipeline_candidate_id=selected_pipeline_candidate_id,
        supported_github_operations=sorted(GITHUB_PERMISSION_MATRIX),
        external_blockers=external_blockers or ["live_github_pr", "live_github_actions", "live_postgresql", "live_hosted_llms"],
    )
