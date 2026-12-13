"""Read-only GitHub App user authority, separate from platform login/signing keys."""
import base64
import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import httpx

from foundation.github import safe_text
from foundation.v3.credential_http import credential_http
from foundation.v3.safe_fetch import SafeFetchError, SafeFetchGateway

API = "https://api.github.com"
REQUIRED_PERMISSIONS = {"metadata", "contents", "pull_requests", "actions"}
MAX_RESPONSE_BYTES = 512_000


class GitHubAccountDenied(PermissionError):
    """Public-safe provider failure; never includes token, headers or response body."""


class GitHubReadUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class RepositoryIdentity:
    installation_id: int
    repository_id: int
    full_name: str
    default_branch: str


@dataclass
class GitHubReadClient:
    token: str = field(repr=False)
    external_user_id: str
    app_id: int
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    remaining_requests: int = 24
    admit: Callable[[], None] = field(default=lambda: None, repr=False)

    def __post_init__(self):
        if (not isinstance(self.token, str) or not 1 <= len(self.token) <= 8192
                or type(self.app_id) is not int or self.app_id <= 0
                or not isinstance(self.external_user_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", self.external_user_id)):
            raise GitHubAccountDenied("Verified GitHub account and application identity are required.")

    def _json(self, path, *, params=None):
        self.admit()
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise GitHubAccountDenied("Unsupported GitHub resource path.")
        if self.remaining_requests <= 0:
            raise GitHubAccountDenied("GitHub read limit reached; narrow the resource selection.")
        self.remaining_requests -= 1
        try:
            with credential_http(), httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False, timeout=8) as client:
                with client.stream("GET", API + path, params=params, headers={
                    "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2026-03-10",
                }) as response:
                    if response.status_code >= 500 or response.status_code == 429 or (
                        response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
                    ):
                        raise GitHubReadUnavailable("GitHub is temporarily unavailable or rate limited.")
                    if response.status_code != 200:
                        raise GitHubAccountDenied("GitHub access is unavailable; reconnect or review the current grant.")
                    chunks, length = [], 0
                    for chunk in response.iter_bytes():
                        self.admit()
                        length += len(chunk)
                        if length > MAX_RESPONSE_BYTES:
                            raise GitHubAccountDenied("GitHub response exceeded the bounded read size.")
                        chunks.append(chunk)
            self.admit()
            return json.loads(b"".join(chunks))
        except httpx.HTTPError:
            raise GitHubReadUnavailable("GitHub could not complete this read.") from None
        except ValueError:
            raise GitHubAccountDenied("GitHub returned invalid read evidence.") from None

    def verify_identity(self):
        identity = self._json("/user")
        if not isinstance(identity, dict) or type(identity.get("id")) is not int or str(identity["id"]) != self.external_user_id:
            raise GitHubAccountDenied("GitHub account identity changed; reconnect the account.")

    def installations(self):
        self.verify_identity()
        result = []
        for page in range(1, 5):
            data = self._json("/user/installations", params={"per_page": 50, "page": page})
            items = data.get("installations") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise GitHubAccountDenied("GitHub installation evidence is invalid.")
            for item in items:
                if not isinstance(item, dict) or item.get("app_id") != self.app_id:
                    continue
                permissions = item.get("permissions")
                account = item.get("account")
                if (type(item.get("id")) is not int or item["id"] <= 0 or item.get("suspended_at")
                        or not isinstance(permissions, dict)
                        or any(permissions.get(name) != "read" for name in REQUIRED_PERMISSIONS)
                        or any(level not in ("read", "none") for level in permissions.values())
                        or not isinstance(account, dict) or not isinstance(account.get("login"), str)
                        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", account["login"])):
                    continue
                result.append({"installation_id": item["id"], "account": account["login"]})
            if len(items) < 50:
                return {"installations": result, "truncated": False}
        return {"installations": result, "truncated": True}

    def _installation(self, installation_id):
        if type(installation_id) is not int or installation_id <= 0:
            raise GitHubAccountDenied("Invalid GitHub installation.")
        self.verify_identity()
        for page in range(1, 5):
            data = self._json("/user/installations", params={"per_page": 50, "page": page})
            items = data.get("installations") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise GitHubAccountDenied("GitHub installation evidence is invalid.")
            for item in items:
                if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] != installation_id:
                    continue
                permissions = item.get("permissions")
                if (type(item.get("app_id")) is not int or item["app_id"] != self.app_id or item.get("suspended_at")
                        or not isinstance(permissions, dict)
                        or any(permissions.get(name) != "read" for name in REQUIRED_PERMISSIONS)
                        or any(level not in ("read", "none") for level in permissions.values())):
                    raise GitHubAccountDenied("A current read-only GitHub App installation is required.")
                return
            if len(items) < 50:
                break
        raise GitHubAccountDenied("This GitHub installation is unavailable to the connected user.")

    def repositories(self, installation_id, *, page=1):
        if type(page) is not int or not 1 <= page <= 10:
            raise GitHubAccountDenied("Invalid repository page.")
        self._installation(installation_id)
        return self._repository_page(installation_id, page)

    def _repository_page(self, installation_id, page):
        data = self._json(f"/user/installations/{installation_id}/repositories", params={"per_page": 30, "page": page})
        items = data.get("repositories") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise GitHubAccountDenied("GitHub repository evidence is invalid.")
        result = []
        for item in items:
            if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                    or not isinstance(item.get("full_name"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", item["full_name"])
                    or any(part in {".", ".."} for part in item["full_name"].split("/"))
                    or not isinstance(item.get("default_branch"), str) or not 1 <= len(item["default_branch"]) <= 255):
                raise GitHubAccountDenied("GitHub repository identity is invalid.")
            result.append(RepositoryIdentity(installation_id, item["id"], item["full_name"], item["default_branch"]))
        return {"repositories": result, "next_page": page + 1 if len(items) == 30 and page < 10 else None}

    def repository(self, installation_id, repository_id):
        if type(repository_id) is not int or repository_id <= 0:
            raise GitHubAccountDenied("Invalid repository identity.")
        self._installation(installation_id)
        for page in range(1, 11):
            data = self._repository_page(installation_id, page)
            for repository in data["repositories"]:
                if repository.repository_id == repository_id:
                    return repository
            if data["next_page"] is None:
                break
        raise GitHubAccountDenied("The selected repository is no longer authorized.")

    def file(self, installation_id, repository_id, *, path, commit):
        if not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit):
            raise GitHubAccountDenied("A pinned commit is required.")
        if (not isinstance(path, str) or len(path) > 512 or path.startswith(("/", "\\"))
                or any(part.lower() in {"", ".", "..", ".git", ".env", "secrets"} for part in path.split("/"))
                or any(part.lower().startswith(".env.") or part.lower() in {".npmrc", ".pypirc", "credentials"}
                       for part in path.split("/"))
                or path.lower().endswith((".pem", ".key", ".p12", ".pfx")) or "\\" in path):
            raise GitHubAccountDenied("Invalid repository file path.")
        repository = self.repository(installation_id, repository_id)
        result = self._json("/repos/" + repository.full_name + "/contents/" + quote(path, safe="/"), params={"ref": commit})
        if (not isinstance(result, dict) or result.get("type") != "file" or result.get("path") != path
                or result.get("encoding") != "base64" or type(result.get("size")) is not int
                or not 0 <= result["size"] <= 64_000):
            raise GitHubAccountDenied("GitHub did not return the bounded requested file.")
        try:
            content = base64.b64decode(result["content"].replace("\n", ""), validate=True)
            if len(content) != result["size"]:
                raise ValueError("Invalid content length")
            text = content.decode("utf-8")
            blob_sha = hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            if result.get("sha") != blob_sha:
                raise ValueError("Content identity mismatch")
        except (ValueError, KeyError, AttributeError, UnicodeError):
            raise GitHubAccountDenied("GitHub file evidence is invalid.") from None
        return {"repository_id": repository_id, "installation_id": installation_id, "commit": commit, "path": path,
                "blob_sha": blob_sha, "content_sha256": hashlib.sha256(content).hexdigest(), "source": "GITHUB_APP_USER_READ",
                "untrusted_content": True, "redacted": not safe_text(text),
                "text": text if safe_text(text) else "[Sensitive repository content withheld]"}

    def engineering(self, installation_id, repository_id, *, kind, commit=None, page=1, run_id=None):
        """Fixed read routes and allowlisted output fields; provider bodies/URLs never escape."""
        if type(page) is not int or not 1 <= page <= 10:
            raise GitHubAccountDenied("Invalid engineering read page.")
        routes = {
            "metadata": ("", None, ("id", "full_name", "default_branch", "private", "archived")),
            "branches": ("/branches", None, ("name", "protected")),
            "commits": ("/commits", None, ("sha",)),
            "pull_requests": ("/pulls", None, ("number", "state", "title", "draft", "merge_commit_sha")),
            "workflows": ("/actions/workflows", "workflows", ("id", "name", "path", "state")),
            "runs": ("/actions/runs", "workflow_runs", ("id", "workflow_id", "head_sha", "head_branch", "status", "conclusion", "run_attempt", "event", "path")),
            "checks": (f"/commits/{commit}/check-runs", "check_runs", ("id", "name", "head_sha", "status", "conclusion")),
            "jobs": (f"/actions/runs/{run_id}/jobs", "jobs", ("id", "run_id", "head_sha", "name", "status", "conclusion")),
        }
        if kind not in routes or (kind == "checks" and (not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit))):
            raise GitHubAccountDenied("Unsupported engineering read or missing pinned commit.")
        if kind == "jobs" and (type(run_id) is not int or run_id <= 0 or not isinstance(commit, str)
                               or not re.fullmatch(r"[a-f0-9]{40}", commit)):
            raise GitHubAccountDenied("Pinned run identity required.")
        repository = self.repository(installation_id, repository_id)
        suffix, key, fields = routes[kind]
        value = self._json("/repos/" + repository.full_name + suffix, params={"per_page": 20, "page": page})
        if kind == "metadata":
            if not isinstance(value, dict) or value.get("id") != repository_id:
                raise GitHubAccountDenied("Repository metadata identity changed.")
            items = [value]
        else:
            items = value.get(key) if key and isinstance(value, dict) else value
        if not isinstance(items, list) or len(items) > 20 or any(not isinstance(item, dict) for item in items):
            raise GitHubAccountDenied("Invalid engineering read evidence.")
        result = []
        for item in items:
            selected = {name: item[name] for name in fields if name in item}
            if kind == "branches":
                selected["sha"] = item.get("commit", {}).get("sha") if isinstance(item.get("commit"), dict) else None
            if kind == "checks" and item.get("head_sha") != commit:
                raise GitHubAccountDenied("Check evidence does not match the pinned commit.")
            if kind == "jobs" and (item.get("head_sha") != commit or item.get("run_id") != run_id):
                raise GitHubAccountDenied("Job evidence does not match the pinned run.")
            for name, val in selected.items():
                if not isinstance(val, (str, int, bool, type(None))) or (isinstance(val, str) and len(val) > 1024):
                    raise GitHubAccountDenied("Invalid engineering evidence field.")
                if isinstance(val, str) and not safe_text(val):
                    selected[name] = "[Sensitive content withheld]"
            result.append(selected)
        return {"repository_id": repository_id, "installation_id": installation_id, "kind": kind,
                "items": result, "commit": commit, "page": page,
                "next_page": page + 1 if kind != "metadata" and len(items) == 20 and page < 10 else None,
                "source": "GITHUB_APP_USER_READ", "untrusted_content": True}

    def job_log(self, installation_id, repository_id, *, run_id, job_id, commit):
        if (type(run_id) is not int or run_id <= 0 or type(job_id) is not int or job_id <= 0
                or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit)):
            raise GitHubAccountDenied("Pinned run and job identity are required.")
        repository = self.repository(installation_id, repository_id)
        prefix = "/repos/" + repository.full_name
        run = self._json(f"{prefix}/actions/runs/{run_id}")
        if (not isinstance(run, dict) or run.get("id") != run_id or run.get("head_sha") != commit
                or not isinstance(run.get("repository"), dict) or run["repository"].get("id") != repository_id):
            raise GitHubAccountDenied("Workflow run identity does not match this repository and commit.")
        job = self._json(f"{prefix}/actions/jobs/{job_id}")
        if not isinstance(job, dict) or job.get("id") != job_id or job.get("run_id") != run_id or job.get("head_sha") != commit:
            raise GitHubAccountDenied("Workflow job does not match the selected run and commit.")
        self.admit()
        if self.remaining_requests <= 0:
            raise GitHubAccountDenied("GitHub request limit reached.")
        self.remaining_requests -= 1
        try:
            with credential_http(), httpx.Client(transport=self.transport, timeout=8, trust_env=False, follow_redirects=False) as client:
                with client.stream("GET", API + f"{prefix}/actions/jobs/{job_id}/logs", headers={
                    "Authorization": "Bearer " + self.token, "X-GitHub-Api-Version": "2026-03-10",
                }) as response:
                    self.admit()
                    if response.status_code >= 500 or response.status_code == 429 or (
                        response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
                    ):
                        raise GitHubReadUnavailable("GitHub is temporarily unavailable or rate limited.")
                    if response.status_code != 302:
                        raise GitHubAccountDenied("GitHub did not return an authorized log download.")
                    location = response.headers.get("location", "")
            target = urlsplit(location)
            if (target.scheme != "https" or target.username or target.password or target.fragment
                    or target.port not in {None, 443} or len(location) > 8192
                    or not ((target.hostname or "").endswith(".actions.githubusercontent.com")
                        or re.fullmatch(r"productionresultssa[0-9]+\.blob\.core\.windows\.net", target.hostname or ""))):
                raise GitHubAccountDenied("Unqualified GitHub log download destination.")
            # Dedicated public-DNS-pinned downloader: no provider Authorization header and no additional redirect.
            if self.remaining_requests <= 0:
                raise GitHubAccountDenied("GitHub request limit reached.")
            self.remaining_requests -= 1
            with credential_http():
                downloaded = SafeFetchGateway(timeout_seconds=8, max_bytes=64_000, max_redirects=0).fetch(
                    location, allowed_content_types=("text/plain", "application/octet-stream"), admit=self.admit, allow_compression=False)
            self.admit()
            text = downloaded.body_text
        except (httpx.HTTPError, SafeFetchError, ValueError):
            raise GitHubReadUnavailable("GitHub log download could not be safely completed.") from None
        return {"repository_id": repository_id, "installation_id": installation_id, "run_id": run_id, "job_id": job_id,
            "commit": commit, "content_sha256": downloaded.sha256, "truncated": downloaded.truncated,
            "text": text if safe_text(text) else "[Sensitive CI log content withheld]", "redacted": not safe_text(text),
            "source": "GITHUB_APP_USER_READ", "untrusted_content": True}
