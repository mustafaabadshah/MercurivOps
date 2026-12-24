from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx

from foundation.v3.project_context import (
    EvidenceReference,
    ProjectContext,
    ProjectSource,
    RepositoryRevision,
)

URL_PATTERN = re.compile(r"(?:https?://)?(?:github\.com|gitlab\.com|bitbucket\.org)/[^\s<>'\"`]+|https?://[^\s<>'\"`]+", re.IGNORECASE)
NON_ROOT_SEGMENTS = {"issues", "pull", "pulls", "actions", "settings", "wiki", "releases", "commit", "commits"}
SUPPORTED_GIT_HOSTS = {
    "github.com": "github",
    "gitlab.com": "gitlab",
    "bitbucket.org": "bitbucket",
}
SKIP_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".zip", ".tar", ".gz", ".exe", ".dll")
SECRET_FILENAMES = (".env", ".pem", ".key", "id_rsa", "id_ed25519", "credentials.json")


def rank_repository_tree_path(path: str) -> tuple[int, str, str]:
    """Deterministic deployment-aware priority key for repository tree selection (D-03).

    Tiers:
      0 — Containerization (Dockerfile, Containerfile, docker-compose*, compose.yml/yaml)
      1 — Dependency/package manifests (requirements*.txt, pyproject.toml, package.json, go.mod, Cargo.toml, etc.)
      2 — CI/CD & IaC (.github/workflows/*, k8s/*, helm/*, terraform/*, *.tf)
      3 — Documentation & env templates (README*, .env.example)
      4 — Common application entry points & health routes
      5 — Remaining eligible files
    """
    norm = (path or "").replace("\\", "/")
    lower = norm.lower()
    name = lower.rsplit("/", 1)[-1]
    if (
        name == "dockerfile"
        or name.startswith("dockerfile.")
        or name == "containerfile"
        or name.startswith("docker-compose.")
        or name in {"compose.yml", "compose.yaml"}
    ):
        return (0, lower, norm)
    if (
        (name.startswith("requirements") and name.endswith(".txt"))
        or name in {
            "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
            "package.json", "go.mod", "cargo.toml", "pom.xml",
            "build.gradle", "build.gradle.kts", "gemfile", "makefile",
        }
    ):
        return (1, lower, norm)
    if (
        (lower.startswith(".github/workflows/") and lower.endswith((".yml", ".yaml")))
        or lower.startswith(("k8s/", "kubernetes/", "helm/", "charts/", "terraform/", "infra/", "deploy/"))
        or lower.endswith((".tf", ".tfvars.example"))
    ):
        return (2, lower, norm)
    if name.startswith("readme") or name.endswith(".env.example") or name == ".env.example":
        return (3, lower, norm)
    if name in {
        "main.py", "app.py", "server.py", "wsgi.py", "asgi.py", "health.py",
        "index.ts", "index.js", "server.ts", "server.js", "next.config.mjs", "next.config.js", "next.config.ts",
    }:
        return (4, lower, norm)
    return (5, lower, norm)


def classify_github_http_error(status_code: int, headers: dict[str, str] | Any) -> dict[str, Any]:
    """Classify GitHub HTTP error responses without conflating 401/403/404 (D-01)."""
    hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if status_code == 401:
        return {
            "status": "authorization_required",
            "reason": "authentication_required",
            "http_status": 401,
        }
    if status_code == 403:
        if hdrs.get("x-ratelimit-remaining") == "0":
            return {
                "status": "rate_limited",
                "reason": "github_rate_limit_exceeded",
                "http_status": 403,
                "rate_limit_reset": hdrs.get("x-ratelimit-reset"),
            }
        return {
            "status": "inaccessible",
            "reason": "permission_denied",
            "http_status": 403,
        }
    if status_code == 404:
        return {
            "status": "not_found_or_inaccessible",
            "reason": "repository_not_found_or_inaccessible",
            "http_status": 404,
        }
    return {
        "status": "inaccessible",
        "reason": f"github_http_{status_code}",
        "http_status": status_code,
    }


def select_repository_tree_items(
    tree: list[dict[str, Any]],
    *,
    max_files: int,
    max_file_bytes: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Filter, prioritize, and deterministically truncate repository blobs with selection metadata."""
    eligible = [
        item
        for item in tree
        if item.get("type") == "blob"
        and int(item.get("size") or 0) <= max_file_bytes
        and not item["path"].lower().endswith(SKIP_EXTENSIONS)
        and not any(item["path"].lower().endswith(s) for s in SECRET_FILENAMES)
    ]
    ranked = sorted(eligible, key=lambda item: rank_repository_tree_path(item["path"]))
    selected = ranked[:max_files]
    excluded = ranked[max_files:]
    selection_meta = {
        "total_eligible_files": len(eligible),
        "selected_count": len(selected),
        "selected_files": [item["path"] for item in selected],
        "excluded_count": len(excluded),
        "excluded_sample": [item["path"] for item in excluded[:15]],
        "truncated": bool(excluded),
    }
    return selected, selection_meta


@dataclass(frozen=True)
class ParsedRepoUrl:
    provider: str
    host: str
    owner: str
    repo: str
    full_name: str
    normalized_url: str


def extract_urls(text: str) -> list[str]:
    out = []
    for raw in URL_PATTERN.findall(text or ""):
        cleaned = raw.rstrip(".,;:)!?/")
        if not cleaned.lower().startswith(("http://", "https://")):
            cleaned = f"https://{cleaned}"
        out.append(cleaned)
    return out


def _validate_public_https_host(raw_url: str) -> str:
    parsed = urlsplit(raw_url.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Repository URL must use HTTPS without embedded credentials.")
    host = parsed.hostname.lower()
    if host not in SUPPORTED_GIT_HOSTS:
        raise ValueError(f"Unsupported or unrecognized repository host: {host}")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError(f"Could not resolve repository host: {host}") from None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        candidates = [addr] + ([addr.ipv4_mapped] if getattr(addr, "ipv4_mapped", None) else [])
        for ip in candidates:
            if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local:
                raise ValueError("Repository host resolved to a non-global or private address.")
    return host


def parse_repository_url(raw_url: str) -> ParsedRepoUrl:
    host = _validate_public_https_host(raw_url)
    parsed = urlsplit(raw_url.strip())
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError("Repository URL must include owner and repository name.")
    owner = parts[0]
    repo = parts[1].removesuffix(".git")
    if len(parts) > 2 and parts[2].lower() in NON_ROOT_SEGMENTS:
        raise ValueError(f"URL points to a {parts[2]} page rather than a repository root.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        raise ValueError("Repository owner or name contains invalid characters.")
    provider = SUPPORTED_GIT_HOSTS[host]
    full_name = f"{owner}/{repo}"
    return ParsedRepoUrl(
        provider=provider,
        host=host,
        owner=owner,
        repo=repo,
        full_name=full_name,
        normalized_url=f"https://{host}/{full_name}",
    )


def onboard_repository_from_url(
    raw_url: str,
    *,
    workspace_id: str,
    max_files: int = 25,
    max_file_bytes: int = 32768,
) -> tuple[ProjectContext, list[SimpleNamespace], dict]:
    """Safely onboard a public GitHub repository URL into a ProjectContext + bounded file snapshot."""
    parsed = parse_repository_url(raw_url)
    if parsed.provider != "github":
        ctx = ProjectContext(
            project_id=f"proj_{parsed.provider}_{parsed.owner}_{parsed.repo}",
            workspace_id=workspace_id,
            name=parsed.full_name,
            sources=[
                ProjectSource(
                    source_id=f"src_{parsed.provider}_{parsed.repo}",
                    source_type="git_repository",
                    label=parsed.full_name,
                    provider=parsed.provider,
                    maturity="T1",
                    metadata={"status": "connector_required", "url": parsed.normalized_url},
                )
            ],
        )
        return ctx, [], {"status": "connector_required", "provider": parsed.provider, "repository": parsed.full_name}

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "MercurivOps-v3"}
    with httpx.Client(timeout=8.0, follow_redirects=False, headers=headers) as client:
        meta_resp = client.get(f"https://api.github.com/repos/{parsed.full_name}")
        if meta_resp.status_code in {401, 403, 404}:
            error_info = classify_github_http_error(meta_resp.status_code, meta_resp.headers)
            return (
                ProjectContext(
                    project_id=f"proj_github_{parsed.owner}_{parsed.repo}",
                    workspace_id=workspace_id,
                    name=parsed.full_name,
                    sources=[
                        ProjectSource(
                            source_id=f"src_github_{parsed.repo}",
                            source_type="git_repository",
                            label=parsed.full_name,
                            provider="github",
                            maturity="T2",
                            revision=RepositoryRevision(
                                provider="github",
                                full_name=parsed.full_name,
                                commit_sha="UNKNOWN",
                                visibility="unknown" if meta_resp.status_code == 404 else "private",
                            ),
                        )
                    ],
                ),
                [],
                {
                    **error_info,
                    "provider": "github",
                    "repository": parsed.full_name,
                },
            )
        meta_resp.raise_for_status()
        repo_meta = meta_resp.json()
        default_branch = repo_meta.get("default_branch") or "main"

        branch_resp = client.get(f"https://api.github.com/repos/{parsed.full_name}/branches/{default_branch}")
        if branch_resp.status_code != 200:
            error_info = classify_github_http_error(branch_resp, stage="branch_lookup")
            return (
                ProjectContext(
                    project_id=f"proj_github_{parsed.owner}_{parsed.repo}",
                    workspace_id=workspace_id,
                    name=parsed.full_name,
                    sources=[
                        ProjectSource(
                            source_id=f"src_github_{parsed.repo}",
                            source_type="git_repository",
                            label=parsed.full_name,
                            provider="github",
                            maturity="T0",
                        )
                    ],
                ),
                [],
                {**error_info, "provider": "github", "repository": parsed.full_name},
            )
        commit_sha = branch_resp.json()["commit"]["sha"]

        tree_resp = client.get(f"https://api.github.com/repos/{parsed.full_name}/git/trees/{commit_sha}?recursive=1")
        if tree_resp.status_code != 200:
            error_info = classify_github_http_error(tree_resp, stage="tree_lookup")
            return (
                ProjectContext(
                    project_id=f"proj_github_{parsed.owner}_{parsed.repo}",
                    workspace_id=workspace_id,
                    name=parsed.full_name,
                    sources=[
                        ProjectSource(
                            source_id=f"src_github_{parsed.repo}",
                            source_type="git_repository",
                            label=parsed.full_name,
                            provider="github",
                            maturity="T0",
                        )
                    ],
                ),
                [],
                {**error_info, "provider": "github", "repository": parsed.full_name},
            )
        tree = tree_resp.json().get("tree", [])

        docs: list[SimpleNamespace] = []
        evidence: list[EvidenceReference] = []
        selected, selection_meta = select_repository_tree_items(
            tree,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
        )

        fetch_errors: list[dict[str, Any]] = []
        for item in selected:
            path = item["path"]
            raw_resp = client.get(f"https://raw.githubusercontent.com/{parsed.full_name}/{commit_sha}/{path}")
            if raw_resp.status_code != 200:
                fetch_errors.append({"path": path, "http_status": raw_resp.status_code})
                continue
            text = raw_resp.content[:max_file_bytes].decode("utf-8", errors="ignore")
            docs.append(SimpleNamespace(path=path, text=text, blob=item.get("sha", "")))
            evidence.append(
                EvidenceReference(
                    source_id=f"src_github_{parsed.repo}",
                    path=path,
                    revision=commit_sha,
                    content_hash=item.get("sha"),
                    analysis_method="github_public_api",
                )
            )
        if fetch_errors:
            selection_meta["fetch_errors_count"] = len(fetch_errors)
            selection_meta["fetch_errors_sample"] = fetch_errors[:5]

    ctx = ProjectContext(
        project_id=f"proj_github_{parsed.owner}_{parsed.repo}",
        workspace_id=workspace_id,
        name=parsed.full_name,
        sources=[
            ProjectSource(
                source_id=f"src_github_{parsed.repo}",
                source_type="git_repository",
                label=parsed.full_name,
                provider="github",
                maturity="T3",
                revision=RepositoryRevision(
                    provider="github",
                    full_name=parsed.full_name,
                    commit_sha=commit_sha,
                    branch=default_branch,
                    visibility="private" if repo_meta.get("private") else "public",
                ),
            )
        ],
        evidence=evidence,
    )
    return ctx, docs, {
        "status": "onboarded",
        "provider": "github",
        "repository": parsed.full_name,
        "commit_sha": commit_sha,
        "files_fetched": len(docs),
        "selection": selection_meta,
    }
