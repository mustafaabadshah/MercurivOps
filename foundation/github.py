import base64
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

API = "https://api.github.com"
WEB = "https://github.com"
MAX_FILES = 40
MAX_FILE_BYTES = 20_000
MANIFESTS = {"package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml",
             "pom.xml", "build.gradle", "dockerfile", "compose.yaml", "docker-compose.yml"}
SOURCE_TYPES = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".cs", ".md"}
CREDENTIAL = re.compile(
    r"(?i)(?:\bgithub_pat_[a-z0-9_]+|\bgh[pousr]_[a-z0-9]+|\bsk-(?:[a-z0-9_-]{12,})|"
    r"\bAKIA[A-Z0-9]{16}|-----BEGIN [^-]*PRIVATE KEY-----|\bBearer\s+[A-Za-z0-9._\-]{12,}|"
    r"\b(?:password|api[_-]?key|secret|token)\s*[:=]\s*['\"][^'\"]{5,}['\"])"
)

_PLACEHOLDER_TOKEN_RE = re.compile(
    r"(?i)^(?:<[^>]+>|\[[A-Z0-9_ -]+\]|\{[^}]+\}|your[_-][a-z0-9_<>-]+|example[_-]?[a-z0-9_-]*|"
    r"placeholder[_-]?[a-z0-9_-]*|changeme|access[_-]?token|client[_-]?secret|"
    r"github[_-]?token|api[_-]?key|token[_-]?here|redacted|x{4,}|\.{3,})$"
)


def _is_illustrative_credential_match(match_text: str) -> bool:
    """Return True only when a CREDENTIAL match is an unmistakable documentation placeholder."""
    lower = match_text.lower()
    if lower.startswith(("github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "sk-", "akia", "-----begin ")):
        return False
    if lower.startswith("bearer "):
        token = match_text.split(None, 1)[1].strip()
        return bool(_PLACEHOLDER_TOKEN_RE.fullmatch(token))
    kv = re.split(r"[:=]", match_text, maxsplit=1)
    if len(kv) == 2:
        val = kv[1].strip().strip("'\"")
        return bool(_PLACEHOLDER_TOKEN_RE.fullmatch(val))
    return False


def safe_text(value):
    return not CREDENTIAL.search(value)


def is_safe_model_answer(value: str) -> bool:
    """Shared output-safety check allowing explicit doc placeholders without weakening real secret blocks."""
    if safe_text(value):
        return True
    return all(_is_illustrative_credential_match(m.group(0)) for m in CREDENTIAL.finditer(value))


def setting(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def api(path, token, payload=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2026-03-10"}
    response = httpx.request("POST" if payload is not None else "GET",
                             API + path, headers=headers, json=payload, timeout=15)
    response.raise_for_status()
    return response.json()


def oauth_exchange(code):
    response = httpx.post(WEB + "/login/oauth/access_token", data={
        "client_id": setting("GITHUB_APP_CLIENT_ID"),
        "client_secret": setting("GITHUB_APP_CLIENT_SECRET"),
        "code": code,
        "redirect_uri": setting("MERCURIVOPS_PUBLIC_API").rstrip("/") + "/auth/github/callback",
    }, headers={"Accept": "application/json"}, timeout=15)
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token")
    if not token:
        err = payload.get("error") or "no_access_token"
        raise RuntimeError(f"GitHub OAuth error: {err}")
    return token


def jwt():
    def encode(value):
        return base64.urlsafe_b64encode(value).rstrip(b"=")

    now = int(time.time())
    claims = {"iat": now - 30, "exp": now + 540, "iss": setting("GITHUB_APP_CLIENT_ID")}
    prefix = encode(b'{"alg":"RS256","typ":"JWT"}') + b"." + encode(json.dumps(claims).encode())
    path = Path(setting("GITHUB_APP_PRIVATE_KEY_FILE"))
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    return (prefix + b"." + encode(key.sign(prefix, padding.PKCS1v15(), hashes.SHA256()))).decode()


def installation_token(installation_id, repo_id):
    return api(f"/app/installations/{installation_id}/access_tokens", jwt(), {
        "repository_ids": [repo_id], "permissions": {"contents": "read", "metadata": "read"},
    })["token"]


def write_installation_token(installation_id, repo_id, include_workflows=False):
    permissions = {"contents": "write", "pull_requests": "write", "metadata": "read"}
    if include_workflows:
        permissions["workflows"] = "write"
    return api(f"/app/installations/{installation_id}/access_tokens", jwt(), {
        "repository_ids": [repo_id], "permissions": permissions,
    })["token"]


def paged(path, token, key):
    for page in range(1, 11):
        items = api(f"{path}?per_page=100&page={page}", token)[key]
        yield from items
        if len(items) < 100:
            return


def available_repositories(token):
    for installation in paged("/user/installations", token, "installations"):
        installation_id = installation["id"]
        for repo in paged(f"/user/installations/{installation_id}/repositories", token, "repositories"):
            yield {"installation_id": installation_id, "github_id": repo["id"], "name": repo["full_name"]}


def probe_repository_grant(installation_id, repository_id, token):
    response = httpx.get(
        f"{API}/user/installations/{installation_id}/repositories",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        params={"per_page": 100, "page": 1}, timeout=5,
    )
    if response.status_code == 429 or (response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"):
        return "RATE_LIMITED"
    if response.status_code == 401:
        return "AUTHENTICATION_REQUIRED"
    if response.status_code in {403, 404}:
        return "REVOKED"
    response.raise_for_status()
    repos = response.json()["repositories"]
    if any(repo["id"] == repository_id for repo in repos):
        return "CONNECTED"
    return "UNAVAILABLE" if len(repos) >= 100 else "REVOKED"


def signature_valid(body, supplied, secret):
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


def priority(entry):
    path = PurePosixPath(entry["path"])
    if entry["type"] != "blob" or entry["mode"] not in {"100644", "100755"}:
        return 9
    if entry.get("size", MAX_FILE_BYTES + 1) > MAX_FILE_BYTES or not safe_text(str(path)):
        return 9
    if any(part.lower() in {"vendor", "node_modules", "dist", "build", "secrets"} for part in path.parts):
        return 9
    if str(path).startswith(".github/workflows/") or path.name.lower() in MANIFESTS:
        return 0
    if any(part.startswith(".") for part in path.parts):
        return 9
    if path.name.lower().startswith("readme"):
        return 1
    return 2 if path.suffix.lower() in SOURCE_TYPES else 9


def snapshot(installation_id, repo_id, cached):
    token = installation_token(installation_id, repo_id)
    repo = api(f"/repositories/{repo_id}", token)
    branch = quote(repo["default_branch"], safe="")
    base = f"/repos/{quote(repo['full_name'], safe='/')}"
    head = api(f"{base}/commits/{branch}", token)
    tree = api(f"{base}/git/trees/{head['commit']['tree']['sha']}?recursive=1", token)
    candidates = sorted((entry for entry in tree["tree"] if priority(entry) < 9),
                        key=lambda entry: (priority(entry), entry["path"]))
    documents = []
    partial = tree.get("truncated", False) or len(candidates) > MAX_FILES
    for entry in candidates[:MAX_FILES]:
        path, sha = entry["path"], entry["sha"]
        previous = cached.get(path)
        if previous and previous[0] == sha:
            text = previous[1]
        else:
            blob = api(f"{base}/git/blobs/{sha}", token)
            try:
                text = base64.b64decode(blob["content"]).decode("utf-8")
            except (ValueError, UnicodeError):
                partial = True
                continue
        if len(text.encode()) <= MAX_FILE_BYTES and "\0" not in text and safe_text(text):
            documents.append((path, sha, text))
        else:
            partial = True
    return repo["full_name"], head["sha"], documents, partial


def create_branch_and_pr(installation_id, repo_id, base_commit, branch_name, files, title, body):
    """Create a branch from base_commit, commit files, and open a PR using scoped installation token."""
    from foundation.v3.github_mutation_gateway import require_legacy_github_mutation_grant

    grant = require_legacy_github_mutation_grant()
    grant.validate_and_consume(
        installation_id=installation_id,
        repo_id=repo_id,
        base_commit=base_commit,
        branch_name=branch_name,
        files=files,
        title=title,
        body=body,
    )
    has_workflow = any(path.startswith(".github/workflows/") for path in files)
    token = write_installation_token(installation_id, repo_id, include_workflows=has_workflow)
    repo = api(f"/repositories/{repo_id}", token)
    base_branch = repo["default_branch"]
    repo_path = f"/repos/{quote(repo['full_name'], safe='/')}"

    api(f"{repo_path}/git/refs", token, {"ref": f"refs/heads/{branch_name}", "sha": base_commit})
    for path, content in files.items():
        encoded_path = quote(path, safe="/")
        existing_sha = None
        try:
            existing = api(f"{repo_path}/contents/{encoded_path}?ref={quote(branch_name, safe='')}", token)
            existing_sha = existing.get("sha")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
        payload = {
            "message": f"chore(mercurivops): update {path}",
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": branch_name,
        }
        if existing_sha:
            payload["sha"] = existing_sha
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2026-03-10"}
        resp = httpx.put(f"{API}{repo_path}/contents/{encoded_path}", headers=headers, json=payload, timeout=15)
        resp.raise_for_status()

    pr = api(f"{repo_path}/pulls", token, {
        "title": title,
        "head": branch_name,
        "base": base_branch,
        "body": body,
    })
    return {
        "branch": branch_name,
        "pr_number": pr["number"],
        "pr_url": pr["html_url"],
        "head_sha": pr["head"]["sha"],
    }


def verify_pr_and_runs(installation_id, repo_id, pr_number):
    """Independent read-only verification of PR head SHA and matching GitHub Actions runs."""
    token = installation_token(installation_id, repo_id)
    repo = api(f"/repositories/{repo_id}", token)
    repo_path = f"/repos/{quote(repo['full_name'], safe='/')}"
    pr = api(f"{repo_path}/pulls/{pr_number}", token)
    head_sha = pr["head"]["sha"]
    runs_data = api(f"{repo_path}/actions/runs?head_sha={quote(head_sha, safe='')}&per_page=10", token)
    runs = [
        {
            "id": run["id"],
            "name": run["name"],
            "status": run["status"],
            "conclusion": run.get("conclusion"),
            "html_url": run["html_url"],
        }
        for run in runs_data.get("workflow_runs", [])
    ]
    return {
        "pr_number": pr["number"],
        "pr_state": pr["state"],
        "head_sha": head_sha,
        "runs": runs,
    }
