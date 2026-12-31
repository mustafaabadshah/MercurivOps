"""Deterministic repository intent detection, URL continuity, capability preflight, and retrieval semantics.

This module enforces the MercurivOps orchestration invariants:
- Recognize software-engineering and repository-deployment intent without relying on exact keywords.
- Distinguish non-repository GitHub support inquiries from repository engineering tasks.
- Extract and validate canonical GitHub repository URLs safely (no SSRF or arbitrary URL fetches).
- Carry repository context forward across follow-up turns within the same conversation.
- Emit structured, machine-readable AUTH_REQUIRED and capability-preflight payloads.
- Classify retrieval outcomes distinctly (ok, empty_matches, missing_index, disconnected, inaccessible).
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

SUPPORTED_PROVIDERS = {"github.com": "github"}
NON_ROOT_SEGMENTS = frozenset({
    "issues", "pull", "pulls", "actions", "settings", "wiki", "releases", "commit", "commits",
})
RESERVED_OWNERS = frozenset({
    "features", "login", "orgs", "settings", "marketplace", "explore", "topics",
    "about", "pricing", "enterprise", "apps", "sponsors", "notifications",
    "security", "site", "customer-stories",
})
_REPO_URL_RE = re.compile(
    r"(?:https?://)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?(?:/[^\s<>'\"`]*)?",
    re.IGNORECASE,
)
_BARE_REPO_RE = re.compile(
    r"(?<![A-Za-z0-9_./:\\-])([A-Za-z0-9][A-Za-z0-9_.-]{2,38})/([A-Za-z0-9][A-Za-z0-9_.-]{2,99})(?![A-Za-z0-9_./-])"
)
_RESERVED_BARE_OWNERS = RESERVED_OWNERS | frozenset({
    "api", "app", "apps", "web", "src", "docs", "test", "tests", "foundation",
    "services", "components", "scripts", "config", "docker", "helm", "k8s",
    "terraform", "ansible", "http", "https", "read", "write", "and", "build",
    "dev", "prod", "staging", "public", "private", "github", "gitlab", "bitbucket",
    "var", "etc", "usr", "opt", "tmp", "home", "workspaces", "managed-integrations",
    "integrations", "openconnector", "composio", "backend", "frontend", "server",
    "client", "local", "remote", "cloud", "aws", "gcp", "azure", "node", "python",
})
_FILE_EXT_SUFFIX_RE = re.compile(
    r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|json|yml|yaml|md|env|toml|txt|sh|ps1|css|html|sql|rs|go|java)$",
    re.IGNORECASE,
)
_LOCAL_DIR_RE = re.compile(
    r"(?:^|[\s'\"])([A-Za-z]:\\[^'\"<>|]+?(?=\s+(?:and|to|for|with|in|plan|analyze|inspect|review|deploy|build|check|audit|then|please)\b|[.,;!?)]*$)|~/[^\s'\"]+|/(?:Users|home|opt|srv|workspace|workspaces|var/www|projects)/[^\s'\"]+)",
    re.IGNORECASE,
)


def extract_local_directory_path(text: str) -> str | None:
    """Extract a candidate local directory path without accessing the filesystem."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = _LOCAL_DIR_RE.search(raw)
    if not m:
        return None
    path = m.group(1).strip().strip("'\"").rstrip(".,;:!?")
    return path or None

_SUPPORT_SIGNALS = (
    "contact github support",
    "github support",
    "billing",
    "account locked",
    "two-factor",
    "2fa recovery",
    "forgot password",
    "refund",
)
_EDUCATION_SIGNALS = (
    "explain how ",
    "what is github oauth",
    "how does github oauth work",
    "how does oauth work",
    "what is oauth",
    "tutorial on ",
    "teach me about ",
)
_PLATFORM_STATUS_SIGNALS = (
    "platform status",
    "runtime status",
    "what can you access",
    "which tools can you access",
    "what tools do you have",
    "available tools",
    "available capabilities",
    "what capabilities",
    "show my capabilities",
    "why cant you access",
    "why can't you access",
)
_INTEGRATION_DISCOVERY_SIGNALS = (
    "what integrations",
    "which integrations",
    "available integrations",
    "list integrations",
    "show integrations",
    "discover integrations",
    "supported integrations",
    "available connectors",
)
_INTEGRATION_STATUS_SIGNALS = (
    "is composio",
    "composio connected",
    "composio configured",
    "composio status",
    "is open connector",
    "is openconnector",
    "open connector connected",
    "openconnector connected",
    "open connector status",
    "openconnector status",
    "is github connected",
    "is my github connected",
    "github connected",
    "github connection status",
    "connected integrations",
    "show my connected",
    "my connections",
    "active connections",
    "is my account connected",
    "are you connected",
    "connection status",
    "check connection",
)
_INTEGRATION_CONNECT_SIGNALS = (
    "connect github",
    "connect my github",
    "connct github",
    "connct githb",
    "connect githb",
    "github as signin",
    "github as sign in",
    "githb as signin",
    "sign in with github",
    "signin with github",
    "authorize github",
    "link github",
    "link my github",
    "disconnect github",
    "connect composio",
    "connect my repo",
    "connect repository",
)
_DEPLOY_SIGNALS = (
    "deploy", "deployment", "docker", "dockerfile", "compose", "kubernetes", "k8s",
    "helm", "terraform", "opentofu", "cloud", "production", "hosting", "container",
)
_CI_SIGNALS = (
    "ci/cd", "ci ", "workflow", "github actions", "pipeline", "build fail", "failing build",
    "test fail", "audit ci",
)
_DEP_SIGNALS = ("dependency", "dependencies", "package.json", "requirements.txt", "pyproject", "lockfile")
_REPO_SIGNALS = (
    "repo", "repository", "codebase", "source code", "project", "inspect", "analyze", "analyse",
    "review my", "access my", "continue analyzing", "read the code", "structure", "architecture",
    "entry point", "entrypoint", "health endpoint", "env var", "environment variable", "secret",
)


def _normalize_platform_typos(text: str) -> str:
    """Normalize common natural-language misspellings for deterministic intent matching."""
    out = (text or "").lower()
    replacements = (
        ("connct", "connect"),
        ("conncected", "connected"),
        ("conected", "connected"),
        ("githb", "github"),
        ("guthub", "github"),
        ("compoiso", "composio"),
        ("composo", "composio"),
        ("sign-in", "sign in"),
        ("signin", "sign in"),
        ("integratons", "integrations"),
        ("can't", "cant"),
    )
    for src, dst in replacements:
        out = out.replace(src, dst)
    return " ".join(out.split())


@dataclass(frozen=True)
class RepositoryIntentResult:
    is_repository_task: bool
    intent: str
    provider: str | None = None
    owner: str | None = None
    repo: str | None = None
    full_name: str | None = None
    normalized_url: str | None = None
    recommended_specialist: str | None = None
    from_prior_turn: bool = False
    reason: str = ""
    is_platform_task: bool = False
    target_provider: str | None = None
    local_directory_path: str | None = None

    @property
    def should_run_preflight(self) -> bool:
        return bool(self.is_repository_task or self.is_platform_task)

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_repository_task": self.is_repository_task,
            "is_platform_task": self.is_platform_task,
            "intent": self.intent,
            "provider": self.provider,
            "target_provider": self.target_provider,
            "local_directory_path": self.local_directory_path,
            "owner": self.owner,
            "repo": self.repo,
            "full_name": self.full_name,
            "normalized_url": self.normalized_url,
            "recommended_specialist": self.recommended_specialist,
            "from_prior_turn": self.from_prior_turn,
            "reason": self.reason,
        }


def parse_github_repo_ref(raw_url: str) -> dict[str, str] | None:
    """Validate and normalize a GitHub repository root URL without performing network/DNS calls."""
    text = (raw_url or "").strip().rstrip(".,;:)!?/")
    if not text:
        return None
    if not text.lower().startswith(("https://", "http://")):
        text = f"https://{text}"
    parsed = urlsplit(text)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").lower()
    if host not in SUPPORTED_PROVIDERS:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    if len(parts) > 2 and parts[2].lower() in NON_ROOT_SEGMENTS:
        return None
    owner = parts[0]
    if owner.lower() in RESERVED_OWNERS:
        return None
    repo = parts[1].removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return None
    full_name = f"{owner}/{repo}"
    return {
        "provider": "github",
        "host": host,
        "owner": owner,
        "repo": repo,
        "full_name": full_name,
        "normalized_url": f"https://github.com/{full_name}",
    }


def extract_github_repo_refs(text: str) -> list[dict[str, str]]:
    """Extract unique normalized GitHub repository references (full URLs or bare `owner/repo`) from text."""
    seen: set[str] = set()
    refs: list[dict[str, str]] = []
    raw = text or ""
    for match in _REPO_URL_RE.findall(raw):
        ref = parse_github_repo_ref(match)
        if ref and ref["full_name"].lower() not in seen:
            seen.add(ref["full_name"].lower())
            refs.append(ref)
    for owner, repo in _BARE_REPO_RE.findall(raw):
        if owner.lower() in _RESERVED_BARE_OWNERS:
            continue
        if _FILE_EXT_SUFFIX_RE.search(repo):
            continue
        # Require a clear repo-like signal (hyphen/underscore/mixed-case/digit) to avoid matching ordinary English pairs.
        if not (any(ch in "-_0123456789" for ch in (owner + repo)) or any(ch.isupper() for ch in (owner + repo))):
            continue
        ref = parse_github_repo_ref(f"https://github.com/{owner}/{repo}")
        if ref and ref["full_name"].lower() not in seen:
            seen.add(ref["full_name"].lower())
            refs.append(ref)
    return refs


def classify_repository_intent(
    question: str,
    *,
    prior_messages: Iterable[str] = (),
    conversation_repo_name: str | None = None,
    has_attached_repo: bool = False,
) -> RepositoryIntentResult:
    """Classify engineering/repository intent and carry repository identity across turns."""
    q = (question or "").strip()
    ql = q.lower()

    direct_refs = extract_github_repo_refs(q)
    chosen_ref = direct_refs[0] if direct_refs else None
    from_prior = False

    if chosen_ref is None and conversation_repo_name and "/" in conversation_repo_name:
        chosen_ref = parse_github_repo_ref(f"https://github.com/{conversation_repo_name.strip()}")
        from_prior = chosen_ref is not None

    if chosen_ref is None:
        for prior in reversed(list(prior_messages)):
            refs = extract_github_repo_refs(prior)
            if refs:
                chosen_ref = refs[0]
                from_prior = True
                break

    if not direct_refs and any(sig in ql for sig in _SUPPORT_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            intent="github_support",
            recommended_specialist=None,
            reason="Non-repository GitHub support/account inquiry detected.",
        )

    qn = _normalize_platform_typos(q)
    target_provider = (
        "openconnector" if ("open connector" in qn or "openconnector" in qn)
        else "composio" if "composio" in qn
        else "github" if "github" in qn
        else None
    )
    if not direct_refs and any(sig in qn for sig in _EDUCATION_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=False,
            intent="general_knowledge",
            reason="General educational question detected; integration preflight not required.",
        )

    if not direct_refs and any(sig in qn for sig in _INTEGRATION_CONNECT_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=True,
            intent="integration_connection",
            target_provider=target_provider or "github",
            reason="User requested to connect, sign in with, or disconnect a MercurivOps integration.",
        )

    if not direct_refs and any(sig in qn for sig in _INTEGRATION_STATUS_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=True,
            intent="integration_status",
            target_provider=target_provider,
            reason="User asked for live MercurivOps integration/connection status.",
        )

    if not direct_refs and any(sig in qn for sig in _INTEGRATION_DISCOVERY_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=True,
            intent="integration_discovery",
            target_provider=target_provider,
            reason="User asked which integrations are available on MercurivOps.",
        )

    if not direct_refs and any(sig in qn for sig in _PLATFORM_STATUS_SIGNALS):
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=True,
            intent="platform_status",
            target_provider=target_provider,
            reason="User asked about MercurivOps runtime/capability/access status.",
        )

    local_dir_path = extract_local_directory_path(q) if (not direct_refs and not has_attached_repo) else None
    if local_dir_path:
        return RepositoryIntentResult(
            is_repository_task=False,
            is_platform_task=True,
            intent="local_directory_task",
            recommended_specialist="repository_intelligence",
            local_directory_path=local_dir_path,
            reason="Local directory path detected; requires an explicit workspace LocalDirectoryGrant before inspection or planning.",
        )

    is_deploy = any(sig in ql for sig in _DEPLOY_SIGNALS)
    is_ci = any(sig in ql for sig in _CI_SIGNALS)
    is_dep = any(sig in ql for sig in _DEP_SIGNALS)
    is_repo = any(sig in ql for sig in _REPO_SIGNALS)

    if chosen_ref or is_deploy or is_ci or is_dep or is_repo or (has_attached_repo and "?" in q):
        if is_ci:
            intent = "cicd_audit"
            specialist = "cicd_engineer"
        elif is_deploy:
            intent = "deployment_analysis"
            specialist = "repository_intelligence"
        elif is_dep:
            intent = "dependency_review"
            specialist = "repository_intelligence"
        else:
            intent = "repository_investigation"
            specialist = "repository_intelligence"
        reason = (
            "Repository URL supplied in current turn."
            if (chosen_ref and not from_prior)
            else "Repository URL carried forward from prior conversation context."
            if (chosen_ref and from_prior)
            else "Repository/engineering intent detected from request semantics."
        )
        return RepositoryIntentResult(
            is_repository_task=True,
            intent=intent,
            provider=chosen_ref["provider"] if chosen_ref else None,
            owner=chosen_ref["owner"] if chosen_ref else None,
            repo=chosen_ref["repo"] if chosen_ref else None,
            full_name=chosen_ref["full_name"] if chosen_ref else None,
            normalized_url=chosen_ref["normalized_url"] if chosen_ref else None,
            recommended_specialist=specialist,
            from_prior_turn=from_prior,
            reason=reason,
        )

    return RepositoryIntentResult(
        is_repository_task=False,
        intent="general",
        reason="No repository engineering intent or URL detected.",
    )


def build_github_auth_required_payload(
    *,
    repository_full_name: str,
    normalized_url: str,
    workspace_id: str,
    connection_state: str = "disconnected",
    required_capability: str = "mercurivops.repository.read",
    http_status: int | None = None,
    run_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Structured machine-readable AUTH_REQUIRED payload using MercurivOps conventions."""
    return {
        "status": "AUTH_REQUIRED",
        "code": "AUTH_REQUIRED",
        "requirement": "AUTH_REQUIRED",
        "provider": "github",
        "provider_id": "github",
        "toolkit": "github",
        "required_capability": required_capability,
        "repository": repository_full_name,
        "repository_name": repository_full_name,
        "normalized_url": normalized_url,
        "connection_state": connection_state,
        "missing_requirement": reason or (
            "Authenticated read-only GitHub access is required to inspect this repository."
        ),
        "message": reason or (
            f"GitHub access is required to inspect {repository_full_name}. "
            "Connect GitHub through the managed integration flow to continue this analysis."
        ),
        "next_action": "connect_github_managed",
        "connection_route": f"/workspaces/{workspace_id}/managed-integrations/github/connect-link",
        "read_only": True,
        "http_status": http_status,
        "run_id": run_id,
    }


def classify_repository_retrieval_outcome(
    *,
    repository_name: str | None,
    commit_sha: str | None,
    has_documents: bool,
    match_count: int,
    repo_revoked: bool = False,
    needs_index: bool = False,
) -> tuple[str, str]:
    """Return ``(outcome, reason)`` distinguishing the 4 failure states from success.

    Outcomes:
      - ``inaccessible``: access revoked/denied for the known repository.
      - ``disconnected``: no repository or integration connection is attached.
      - ``missing_index``: repository is known, but indexed documents are absent/stale.
      - ``empty_matches``: repository was accessed and searched, returning zero matches.
      - ``ok``: evidence matches were retrieved.
    """
    if repo_revoked:
        return ("inaccessible", "Access to this repository is revoked or denied for the current authorization scope.")
    if not repository_name and not has_documents:
        return (
            "disconnected",
            "No repository or GitHub connection is attached to this conversation. "
            "Run discover_capabilities to check available GitHub access paths or connect GitHub.",
        )
    if (needs_index and not has_documents) or (repository_name and not has_documents):
        return (
            "missing_index",
            f"Repository {repository_name or 'unknown'} is identified, but no indexed files are available for search.",
        )
    if match_count == 0:
        return (
            "empty_matches",
            f"Repository {repository_name or 'unknown'} (revision {commit_sha or 'unpinned'}) was searched, "
            "and zero documents matched this query.",
        )
    return ("ok", f"Retrieved {match_count} evidence match(es) from {repository_name or 'repository'}.")


def build_capability_preflight(
    *,
    intent: RepositoryIntentResult,
    has_github_connection: bool,
    has_attached_repo: bool,
    has_documents: bool,
    public_read_status: str | None = None,
) -> dict[str, Any]:
    """Deterministic preflight decision before repository investigation runs."""
    if not intent.is_repository_task:
        return {
            "required": False,
            "decision": "not_required",
            "access_mode": None,
            "recommended_specialist": intent.recommended_specialist,
        }
    if has_documents:
        return {
            "required": True,
            "decision": "ready",
            "access_mode": "public_read" if public_read_status == "ok" else "scoped_index",
            "recommended_specialist": intent.recommended_specialist or "repository_intelligence",
            "repository": intent.full_name,
        }
    if public_read_status == "authorization_required" and not has_github_connection:
        return {
            "required": True,
            "decision": "auth_required",
            "access_mode": "authenticated_required",
            "connection_state": "disconnected",
            "recommended_specialist": intent.recommended_specialist or "repository_intelligence",
            "repository": intent.full_name,
        }
    if has_attached_repo and not has_documents:
        return {
            "required": True,
            "decision": "missing_index",
            "access_mode": "authenticated_read" if has_github_connection else "index_required",
            "connection_state": "connected" if has_github_connection else "disconnected",
            "recommended_specialist": intent.recommended_specialist or "repository_intelligence",
            "repository": intent.full_name,
        }
    return {
        "required": True,
        "decision": "disconnected" if not has_github_connection else "ready",
        "access_mode": "public_read_available" if not has_github_connection else "authenticated_read",
        "connection_state": "connected" if has_github_connection else "disconnected",
        "recommended_specialist": intent.recommended_specialist or "repository_intelligence",
        "repository": intent.full_name,
    }


def resolve_integration_state(
    *,
    provider: str,
    process_key_configured: bool,
    dotenv_key_present: bool = False,
    connection_records: Iterable[dict[str, Any]] = (),
    capability_entries: Iterable[dict[str, Any]] = (),
    lookup_error: str | None = None,
    execution_mode: str | None = None,
    kill_switch_state: str = "normal",
) -> dict[str, Any]:
    """Resolve explicit 4-layer integration state without conflating config with connection.

    States: not_configured, configured, connection_required, pending, connected,
    disconnected, expired, error, unsupported, unknown.
    """
    prov = (provider or "composio").strip().lower()
    records = [r for r in connection_records if isinstance(r, dict)]
    caps = [c for c in capability_entries if isinstance(c, dict)]

    # 1. Provider configuration layer
    if lookup_error:
        provider_state = "error"
    elif process_key_configured:
        provider_state = "configured"
    else:
        provider_state = "not_configured"

    # 2. User connection layer (never inferred from API key presence!)
    if lookup_error:
        user_conn_state = "unknown"
        conn_summary: list[dict[str, Any]] = []
    else:
        conn_summary = []
        statuses: set[str] = set()
        for rec in records:
            raw_status = str(rec.get("status") or "").strip().upper()
            mapped = {
                "CONNECTED": "connected",
                "ACTIVE": "connected",
                "PENDING": "pending",
                "INITIATED": "pending",
                "EXPIRED": "expired",
                "REVOKED": "revoked",
                "DISCONNECTED": "disconnected",
                "FAILED": "error",
                "ERROR": "error",
            }.get(raw_status, "unknown")
            statuses.add(mapped)
            entry: dict[str, Any] = {
                "provider": str(rec.get("provider_id") or rec.get("toolkit") or prov).lower(),
                "status": mapped,
            }
            if rec.get("connection_id"):
                entry["connection_id"] = str(rec["connection_id"])
            if rec.get("account_label"):
                entry["account_label"] = str(rec["account_label"])
            conn_summary.append(entry)

        if "connected" in statuses:
            user_conn_state = "connected"
        elif "pending" in statuses:
            user_conn_state = "pending"
        elif "expired" in statuses:
            user_conn_state = "expired"
        elif "revoked" in statuses:
            user_conn_state = "revoked"
        elif "error" in statuses:
            user_conn_state = "error"
        elif not process_key_configured and prov == "composio":
            user_conn_state = "not_configured"
        elif records:
            user_conn_state = "disconnected"
        else:
            user_conn_state = "connection_required" if prov == "github" and process_key_configured else "disconnected"

    # 3. Capability availability layer
    available_caps = [
        str(c.get("capability_id") or c.get("id"))
        for c in caps
        if c.get("availability") not in {"UNAVAILABLE", "DISABLED"}
    ]

    # 4. Authorization layer
    blocked_by_kill_switch = kill_switch_state == "emergency_halt"
    return {
        "provider": prov,
        "provider_configuration": {
            "state": provider_state,
            "process_env_configured": bool(process_key_configured),
            "dotenv_key_present_unloaded": bool(dotenv_key_present and not process_key_configured),
            "opt_in_requires_managed_mode": bool(dotenv_key_present and not process_key_configured and (execution_mode or "").lower() != "session"),
            "execution_mode": execution_mode or "unknown",
        },
        "user_connection": {
            "state": user_conn_state,
            "active_connection_count": sum(1 for c in conn_summary if c["status"] == "connected"),
            "connections": conn_summary[:10],
        },
        "capability_availability": {
            "catalog_entries": len(caps),
            "sample_capabilities": available_caps[:8],
        },
        "authorization": {
            "kill_switch_state": kill_switch_state,
            "blocked": blocked_by_kill_switch,
            "writes_enabled": False,
        },
        "lookup_error": lookup_error,
    }


_MANUAL_CRED_FALLBACK_RE = re.compile(
    r"(?i)\b(?:personal access token|github_token|ssh-keygen|gh auth login|fine-grained pat|classic pat|paste(?:d| it)? .{0,20}\bpat\b)\b"
)
_FABRICATED_BROKER_URL_RE = re.compile(
    r"https?://(?:api\.)?openconnector\.dev/workspaces/\S+|https?://[^\s)]+/managed-integrations/\S+",
    re.IGNORECASE,
)


_PROGRESS_BAR_LINE_RE = re.compile(r"^[^\n]*[█▓▒░]{8,}[^\n]*$", re.MULTILINE)


def strip_ascii_progress_bars(text: str) -> str:
    """Remove decorative block progress-bar lines that waste tokens and cause output truncation."""
    if not text:
        return text
    cleaned = _PROGRESS_BAR_LINE_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


_FLASK_ROUTE_RE = re.compile(r"^@\w+\.(?:route|post|put|delete)\(\s*['\"]([^'\"]+)['\"]([^\n]*)\)", re.MULTILINE)
_AUTH_HINT_RE = re.compile(r"auth|login|token|require|jwt|api_?key|permission", re.IGNORECASE)


def deployment_risks(documents: list[Any] | None) -> list[str]:
    """Exposure facts read straight from the evidence, so they do not depend on the model noticing."""
    risks: list[str] = []
    for doc in documents or []:
        path, text = str(getattr(doc, "path", "") or ""), str(getattr(doc, "text", "") or "")
        if not path.endswith(".py"):
            continue
        if re.search(r"\.run\([^)\n]*\bdebug\s*=\s*True", text):
            risks.append(f"`{path}` starts the server with `debug=True`; the debugger can allow remote code execution.")
        lines = text.splitlines()
        for match in _FLASK_ROUTE_RE.finditer(text):
            route, options = match.group(1), match.group(2)
            if "methods" in options and not re.search(r"POST|PUT|DELETE", options):
                continue
            start = text.count("\n", 0, match.start())
            decorators = []
            for line in lines[start + 1:start + 6]:
                if not line.startswith("@"):
                    break
                decorators.append(line)
            if not _AUTH_HINT_RE.search("\n".join(decorators)):
                risks.append(f"`{path}` route `{route}` changes state or does work with no sign-in decorator; check who can call it.")
    return risks[:8]


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def typed_plan_call(answer: str) -> tuple[dict[str, str], str] | None:
    """Find a plan-tool call a model typed into its reply instead of calling the tool.

    Returns the draft arguments and the reply with that block removed, or None.
    """
    for match in _JSON_BLOCK_RE.finditer(answer or ""):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue
        objective, steps = data.get("objective"), data.get("steps_summary")
        if not (isinstance(objective, str) and objective.strip() and isinstance(steps, str) and steps.strip()):
            continue
        risk = data.get("risk_level")
        arguments = {
            "objective": objective[:500], "steps_summary": re.sub(r"\s+(?=\d+\.\s)", "\n", steps)[:2000],
            "risk_level": risk if risk in {"R0", "R1", "R2", "R3"} else "R2",
        }
        remaining = answer[:match.start()] + "_Saved as a draft plan below. Nothing runs until you approve it._" + answer[match.end():]
        return arguments, remaining
    return None


_STEPS_HEADER_RE = re.compile(r"^[#*\s]*(?:plan\b|(?:plan |execution )?steps\b)", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+(.+)$")


def written_plan_call(answer: str, question: str) -> dict[str, str] | None:
    """The numbered steps of a plan the model only wrote in its reply, as draft arguments, or None."""
    steps: list[str] = []
    title, headed = "", False
    for line in (answer or "").splitlines():
        found = _NUMBERED_RE.match(line)
        if headed and found:
            steps.append(found.group(1).replace("**", "").replace("`", "").strip())
        elif _STEPS_HEADER_RE.match(line):
            headed = True
            title = title or line.strip(" #*").partition(":")[2].strip(" *")
        elif steps and line.strip() and not line.startswith((" ", "\t", "-")):
            break
    if not steps:
        return None
    return {"objective": (title or question.strip())[:500], "steps_summary": "\n".join(steps[:8])[:2000],
            "risk_level": "R2"}


_PLAN_HEADER_RE = re.compile(r"^[#*\s]*(?:[\w-]+ ){0,3}plan\b", re.IGNORECASE | re.MULTILINE)
_PRICE_RE = re.compile(r"[$€£₹]\s?\d|\b(?:USD|EUR|Rs\.?|PKR)\s?\d|\d\s?(?:USD|EUR|PKR|dollars?|rupees)\b", re.IGNORECASE)
_CLAIMS_STATUS_RE = re.compile(r"\bstatus\W{0,6}[A-Z_]*(?:VERIFIED|APPROVED|EXECUTED|DEPLOYED)\b", re.IGNORECASE)
_ASKS_RISK_RE = re.compile(r"\b(?:safe|safety|secur\w+|risks?|danger\w*|review|audit|problems?|public|production)\b", re.IGNORECASE)
_ASKS_DATA_RE = re.compile(r"\b(?:keys?|passwords?|tokens?|chats?|data|link)\b", re.IGNORECASE)  # "is my key safe?"
_ASKS_DEPLOY_RE = re.compile(r"\b(?:deploy\w*|go live|host|publish|release)\b", re.IGNORECASE)
_ASKS_EXPLAIN_RE = re.compile(
    r"\b(?:what|which|why|how|explain|describe|tell me)\b.*\b(?:used?|did|done|works?|happen\w*|mean\w*|is|are|was)\b",
    re.IGNORECASE | re.DOTALL)


def annotate_planning_evidence_status(
    answer: str,
    *,
    intent: str,
    has_snapshot_evidence: bool,
    has_tool_receipts: bool,
    has_drafted_plan: bool,
    documents: list[Any] | None = None,
    partial_index: bool = False,
    changes_saved: bool = False,
    plan_awaiting_changes: bool = False,
    question: str = "",
) -> str:
    """Deterministically prepend an evidence-derived status badge (never trusts LLM self-claims)."""
    if not answer or intent not in {"deployment_analysis", "cicd_audit", "repository_investigation"}:
        return answer
    reviewed = bool(has_snapshot_evidence or has_tool_receipts)
    if changes_saved:
        badge = "> **Status:** `Changes saved for your review` — nothing has been written to GitHub."
    elif plan_awaiting_changes:
        badge = "> **Status:** `Plan approved, changes not saved yet` — nothing has been written to GitHub."
    elif reviewed and has_drafted_plan:
        badge = "> **Status:** `Plan registered (repository reviewed)` — repository evidence was obtained and the plan is stored for approval. Execution and independent verification have not run."
    elif has_drafted_plan:
        badge = "> **Status:** `Plan registered (unverified draft)` — plan is stored, but no live repository read receipt was recorded for this turn."
    elif reviewed:
        badge = "> **Status:** `Repository reviewed` — advisory analysis grounded in repository evidence. No plan has been registered or executed yet."
    else:
        badge = "> **Status:** `Draft (unverified)` — no live repository read receipt or stored plan was recorded for this turn."
    notes = []
    if partial_index:
        notes.append(f"> **Coverage:** partial. {len(documents or [])} file(s) were indexed; this is not a complete repository analysis.")
    if intent == "deployment_analysis":
        if not has_drafted_plan and _PLAN_HEADER_RE.search(answer):
            notes.append("> **Plan:** not saved. Any plan below is chat text and cannot be approved or tracked.")
        if _PRICE_RE.search(answer):
            notes.append("> **Prices:** model estimates, not checked against a provider price page.")
    # Someone who asks how it was done, or what a word means, is not about to deploy.
    risks = deployment_risks(documents) if not question or (
        _ASKS_RISK_RE.search(question) and not _ASKS_DATA_RE.search(question)) or (
        _ASKS_DEPLOY_RE.search(question) and not _ASKS_EXPLAIN_RE.search(question)) else []
    if risks:
        notes.append("> **Check before deploying:**\n" + "\n".join(f"> - {risk}" for risk in risks))
    # A plain question needs no word about plans. The badge stays when something was saved, or when the answer reads like
    # a plan or claims a status of its own.
    if question and not (notes or changes_saved or plan_awaiting_changes or has_drafted_plan
                         or _PLAN_HEADER_RE.search(answer) or _CLAIMS_STATUS_RE.search(answer)):
        return answer
    header = "\n>\n".join([badge, *notes])
    return f"{header}\n\n{answer}"


def enforce_managed_connection_response(
    answer: str,
    *,
    intent: str,
    integration_state: dict[str, Any] | None,
    connection_flow_route: str,
) -> str:
    """Deterministically prevent PAT/SSH fallback and fabricated broker 404 URLs on connection requests (WP-1)."""
    if intent not in {"integration_connection", "integration_status", "platform_status"} or not isinstance(integration_state, dict):
        return answer
    text = answer or ""
    has_manual_fallback = bool(_MANUAL_CRED_FALLBACK_RE.search(text))
    has_fabricated_url = bool(_FABRICATED_BROKER_URL_RE.search(text))
    if not has_manual_fallback and not has_fabricated_url:
        return answer
    if has_fabricated_url and not has_manual_fallback:
        return _FABRICATED_BROKER_URL_RE.sub(
            "the **Connect GitHub** button directly below this message",
            text,
        )
    prov = str(integration_state.get("provider") or "github")
    prov_cfg = integration_state.get("provider_configuration") or {}
    user_conn = integration_state.get("user_connection") or {}
    prov_state = prov_cfg.get("state", "unknown")
    conn_state = user_conn.get("state", "unknown")
    exec_mode = str(prov_cfg.get("execution_mode") or "")
    is_openconnector = "openconnector" in exec_mode or bool(prov_cfg.get("base_url") and "openconnector" in str(prov_cfg.get("base_url")).lower())
    dotenv_unloaded = bool(prov_cfg.get("dotenv_key_present_unloaded"))
    if is_openconnector:
        label = "Open Connector (Self-Hosted)" if prov_cfg.get("self_hosted") else "Open Connector Cloud"
        lines = [
            f"MercurivOps uses **{label}** for **{prov}** sign-in (manual PAT, SSH, or `GITHUB_TOKEN` setup is not used here).",
            "",
            f"- **Provider configuration (`openconnector`):** `{prov_state}`.",
            f"- **User connection (`{prov}` in this workspace):** `{conn_state}` (`active_connection_count`: `{user_conn.get('active_connection_count', 0)}`).",
            "- **How to connect:** Click the **Connect GitHub** button directly below this message to sign in via popup (do not navigate to a raw API URL).",
        ]
    else:
        lines = [
            f"MercurivOps uses its managed integration flow for **{prov}** (manual PAT, SSH, or `GITHUB_TOKEN` setup is not used here).",
            "",
            f"- **Provider configuration (`composio`):** `{prov_state}`"
            + (
                " (`COMPOSIO_API_KEY` is present in `.env` and intentionally kept opt-in until `COMPOSIO_EXECUTION_MODE=session` is explicitly set—restarting alone will not load it)."
                if dotenv_unloaded
                else "."
            ),
            f"- **User connection (`{prov}` in this workspace):** `{conn_state}` (`active_connection_count`: `{user_conn.get('active_connection_count', 0)}`).",
            f"- **Managed connection flow:** `{connection_flow_route}` (available once the backend process is configured with Composio credentials and an authorized execution mode).",
        ]
    if conn_state == "revoked":
        lines.append("- **Note:** Your prior connection in this workspace is `revoked` and must be re-authorized through the managed flow before it can be used.")
    return "\n".join(lines)
