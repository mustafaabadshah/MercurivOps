from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from types import SimpleNamespace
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
                                visibility="private",
                            ),
                        )
                    ],
                ),
                [],
                {"status": "authorization_required", "provider": "github", "repository": parsed.full_name, "http_status": meta_resp.status_code},
            )
        meta_resp.raise_for_status()
        repo_meta = meta_resp.json()
        default_branch = repo_meta.get("default_branch") or "main"

        branch_resp = client.get(f"https://api.github.com/repos/{parsed.full_name}/branches/{default_branch}")
        branch_resp.raise_for_status()
        commit_sha = branch_resp.json()["commit"]["sha"]

        tree_resp = client.get(f"https://api.github.com/repos/{parsed.full_name}/git/trees/{commit_sha}?recursive=1")
        tree_resp.raise_for_status()
        tree = tree_resp.json().get("tree", [])

        docs: list[SimpleNamespace] = []
        evidence: list[EvidenceReference] = []
        selected = [
            item
            for item in tree
            if item.get("type") == "blob"
            and int(item.get("size") or 0) <= max_file_bytes
            and not item["path"].lower().endswith(SKIP_EXTENSIONS)
            and not any(item["path"].lower().endswith(s) for s in SECRET_FILENAMES)
        ][:max_files]

        for item in selected:
            path = item["path"]
            raw_resp = client.get(f"https://raw.githubusercontent.com/{parsed.full_name}/{commit_sha}/{path}")
            if raw_resp.status_code != 200:
                continue
            text = raw_resp.text[:max_file_bytes]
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
    return ctx, docs, {"status": "onboarded", "provider": "github", "repository": parsed.full_name, "commit_sha": commit_sha, "files_fetched": len(docs)}
