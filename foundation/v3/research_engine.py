from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Literal

import httpx
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field

from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.safe_fetch import (
    ExtractedDocument,
    SafeFetchError,
    SafeFetchGateway,
    extract_safe_document,
    redact_url_for_logs,
    validate_public_url,
)
from foundation.v3.tech_knowledge import (
    FRESHNESS_TTL_BY_CATEGORY,
    ResearchEvidenceRecord,
    TechnologyKnowledgeStore,
    TechnologyRecord,
    build_seed_knowledge_store,
)

CompatibilityStatus = Literal[
    "VERIFIED_COMPATIBLE",
    "VERIFIED_INCOMPATIBLE",
    "POTENTIALLY_COMPATIBLE",
    "INSUFFICIENT_EVIDENCE",
    "NOT_APPLICABLE",
]

VersionStatus = Literal[
    "LATEST_AVAILABLE",
    "LATEST_STABLE",
    "CURRENTLY_INSTALLED",
    "DECLARED_BY_PROJECT",
    "RESOLVED_BY_LOCKFILE",
    "COMPATIBLE_WHERE_VERIFIED",
    "RECOMMENDED",
    "UNKNOWN",
]


class ProviderCapabilityDescriptor(BaseModel):
    provider_id: str
    category: Literal[
        "general_web_search",
        "official_documentation",
        "github_releases",
        "package_registry",
        "security_advisories",
        "pricing",
        "mcp_docs",
    ]
    auth_required: bool = False
    configured_available: bool = True
    rate_limit_note: str = "Standard public API rate limits"
    timeout_seconds: float = 10.0
    supported_queries: list[str] = Field(default_factory=list)
    data_sharing_policy: str = "Public technical identifiers only; private code/secrets forbidden."
    cost_model: str = "free_public_api"
    health_status: Literal["healthy", "degraded", "unavailable", "unconfigured"] = "healthy"
    verification_status: str = "contract_implemented"


class SearchRequest(BaseModel):
    objective: str
    query: str
    technology: str = ""
    domain_restrictions: list[str] = Field(default_factory=list)
    requested_version: str | None = None
    max_results: int = 5
    budget_seconds: float = 10.0


class SearchResultItem(BaseModel):
    url: str
    title: str
    snippet: str
    provider: str
    published_at: str | None = None
    retrieved_at: float
    source_category: str = "web_search"
    trust_classification: str = "community"


def sanitize_external_query(raw_query: str) -> str:
    """Strip credentials, tokens, private paths, and emails before external search."""
    q = raw_query or ""
    q = re.sub(r"(ghp_|gsk_|sk-|AKIA)[A-Za-z0-9_-]{8,}", "[REDACTED_SECRET]", q)
    q = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[REDACTED_EMAIL]", q)
    q = re.sub(r"[A-Za-z]:\\[^\s]+", "[LOCAL_PATH]", q)
    q = re.sub(r"/(?:home|Users|var|etc)/[^\s]+", "[LOCAL_PATH]", q)
    return " ".join(q.split())[:300]


class ResearchProvider:
    """Provider-neutral base interface for technology research adapters."""

    def capabilities(self) -> ProviderCapabilityDescriptor:
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        cap = self.capabilities()
        return {"provider_id": cap.provider_id, "health": cap.health_status, "available": cap.configured_available}

    def search(self, request: SearchRequest) -> list[SearchResultItem]:
        raise SafeFetchError("UNSUPPORTED_CAPABILITY", f"{self.capabilities().provider_id} does not support general search.")

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None) -> ExtractedDocument:
        raise SafeFetchError("UNSUPPORTED_CAPABILITY", f"{self.capabilities().provider_id} does not support direct fetch.")


class OfficialDocsProvider(ResearchProvider):
    def __init__(self, gateway: SafeFetchGateway) -> None:
        self.gateway = gateway

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return ProviderCapabilityDescriptor(
            provider_id="official_docs_http",
            category="official_documentation",
            auth_required=False,
            configured_available=True,
            supported_queries=["direct_url", "etag_conditional_refresh"],
            cost_model="free_direct_http",
        )

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None) -> ExtractedDocument:
        resp = self.gateway.fetch(url, etag=etag, last_modified=last_modified)
        if resp.not_modified:
            return ExtractedDocument(
                source_url=resp.final_url,
                canonical_url=resp.final_url,
                content_type=resp.content_type,
                last_modified=resp.last_modified,
                main_text="NOT_MODIFIED_304",
            )
        return extract_safe_document(
            resp.body_text,
            content_type=resp.content_type,
            source_url=resp.final_url,
            last_modified=resp.last_modified,
        )


class GitHubReleaseProvider(ResearchProvider):
    def __init__(self, gateway: SafeFetchGateway) -> None:
        self.gateway = gateway

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return ProviderCapabilityDescriptor(
            provider_id="github_rest_releases",
            category="github_releases",
            auth_required=False,
            configured_available=True,
            rate_limit_note="60 req/hr unauthenticated; higher with GITHUB_TOKEN",
            supported_queries=["owner/repo"],
        )

    def get_latest_release(self, repo_full_name: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo_full_name.strip()):
            raise SafeFetchError("INVALID_REQUEST", f"Invalid GitHub repository identifier: {repo_full_name}")
        url = f"https://api.github.com/repos/{repo_full_name}/releases?per_page=2"
        headers = {"Accept": "application/vnd.github+json"}
        resp = self.gateway.fetch(url, headers=headers, max_bytes_override=1_048_576)
        releases = json.loads(resp.body_text or "[]")
        if not isinstance(releases, list) or not releases:
            return {"repository": repo_full_name, "version_status": "UNKNOWN", "releases": []}
        latest_available = releases[0]
        stable = next((r for r in releases if not r.get("prerelease") and not r.get("draft")), None)
        chosen = stable or latest_available
        return {
            "repository": repo_full_name,
            "version_status": "LATEST_STABLE" if stable else "LATEST_AVAILABLE",
            "tag_name": chosen.get("tag_name"),
            "published_at": chosen.get("published_at"),
            "prerelease": bool(chosen.get("prerelease")),
            "draft": bool(chosen.get("draft")),
            "html_url": chosen.get("html_url"),
            "latest_available_tag": latest_available.get("tag_name"),
            "source_url": url,
            "retrieved_at": time.time(),
        }


class PyPIPackageProvider(ResearchProvider):
    def __init__(self, gateway: SafeFetchGateway) -> None:
        self.gateway = gateway

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return ProviderCapabilityDescriptor(
            provider_id="pypi_json_api",
            category="package_registry",
            auth_required=False,
            configured_available=True,
            supported_queries=["python_package"],
        )

    def get_package(self, package_name: str) -> dict[str, Any]:
        pkg = package_name.strip().lower()
        if not re.fullmatch(r"[a-z0-9_.-]+", pkg):
            raise SafeFetchError("INVALID_REQUEST", f"Invalid PyPI package name: {package_name}")
        url = f"https://pypi.org/pypi/{pkg}/json"
        resp = self.gateway.fetch(url, max_bytes_override=2_097_152)
        data = json.loads(resp.body_text or "{}")
        info = data.get("info", {}) if isinstance(data, dict) else {}
        ver = info.get("version")
        releases = data.get("releases", {}) if isinstance(data, dict) else {}
        ver_files = releases.get(ver, []) if ver else []
        yanked = any(bool(f.get("yanked")) for f in ver_files if isinstance(f, dict))
        return {
            "ecosystem": "PyPI",
            "package": info.get("name") or pkg,
            "latest_version": ver,
            "version_status": "LATEST_STABLE" if (ver and not yanked) else "UNKNOWN",
            "requires_python": info.get("requires_python"),
            "license": info.get("license"),
            "requires_dist": (info.get("requires_dist") or [])[:15],
            "yanked": yanked,
            "project_url": info.get("project_url") or url,
            "source_url": url,
            "retrieved_at": time.time(),
        }


class NpmRegistryProvider(ResearchProvider):
    def __init__(self, gateway: SafeFetchGateway) -> None:
        self.gateway = gateway

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return ProviderCapabilityDescriptor(
            provider_id="npm_registry_api",
            category="package_registry",
            auth_required=False,
            configured_available=True,
            supported_queries=["npm_package"],
        )

    def get_package(self, package_name: str) -> dict[str, Any]:
        pkg = package_name.strip()
        if not re.fullmatch(r"(@[a-z0-9_.-]+/)?[a-z0-9_.-]+", pkg):
            raise SafeFetchError("INVALID_REQUEST", f"Invalid npm package name: {package_name}")
        url = f"https://registry.npmjs.org/{pkg}/latest"
        resp = self.gateway.fetch(url, max_bytes_override=512_000)
        data = json.loads(resp.body_text or "{}")
        latest = data.get("version") if isinstance(data, dict) else None
        return {
            "ecosystem": "npm",
            "package": (data.get("name") if isinstance(data, dict) else None) or pkg,
            "latest_version": latest,
            "dist_tags": {"latest": latest} if latest else {},
            "version_status": "LATEST_STABLE" if latest else "UNKNOWN",
            "engines": (data.get("engines") if isinstance(data, dict) else None) or {},
            "deprecated": data.get("deprecated") if isinstance(data, dict) else None,
            "license": data.get("license") if isinstance(data, dict) else None,
            "source_url": url,
            "retrieved_at": time.time(),
        }


class OSVAdvisoryProvider(ResearchProvider):
    def __init__(self, *, allow_local_test_hosts: set[str] | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.allow_local_test_hosts = allow_local_test_hosts
        self.transport = transport

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return ProviderCapabilityDescriptor(
            provider_id="osv_dev_api",
            category="security_advisories",
            auth_required=False,
            configured_available=True,
            supported_queries=["package+ecosystem+version"],
        )

    def query_advisories(self, package: str, ecosystem: str, version: str | None = None) -> dict[str, Any]:
        url = "https://api.osv.dev/v1/query"
        validate_public_url(url, allow_local_test_hosts=self.allow_local_test_hosts)
        payload: dict[str, Any] = {"package": {"name": package, "ecosystem": ecosystem}}
        if version:
            payload["version"] = version
        try:
            with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False, transport=self.transport) as client:
                resp = client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise SafeFetchError("RETRIEVAL_FAILED", f"OSV request failed: {exc}") from None
        if resp.status_code == 429:
            raise SafeFetchError("RATE_LIMITED", "OSV API rate-limited request.")
        if resp.status_code >= 400:
            raise SafeFetchError("RETRIEVAL_FAILED", f"OSV API HTTP {resp.status_code}")

        raw = resp.json()
        vulns = raw.get("vulns", []) if isinstance(raw, dict) else []
        advisories = []
        for v in vulns[:10]:
            fixed = []
            for aff in v.get("affected", []):
                for rng in aff.get("ranges", []):
                    for ev in rng.get("events", []):
                        if ev.get("fixed"):
                            fixed.append(ev["fixed"])
            advisories.append({
                "id": v.get("id"),
                "summary": (v.get("summary") or "")[:240],
                "published": v.get("published"),
                "modified": v.get("modified"),
                "severity": v.get("severity") or "UNSPECIFIED",
                "fixed_versions": sorted(set(fixed)),
                "references": [r.get("url") for r in v.get("references", [])[:3] if r.get("url")],
                "exposure_status": "dependency_affected_by_advisory",
            })
        return {
            "package": package,
            "ecosystem": ecosystem,
            "queried_version": version,
            "advisory_count": len(vulns),
            "advisories": advisories,
            "limitations": [
                "Advisory match indicates dependency version overlap only; runtime exposure and exploitability are not proven without call-path/environment verification."
            ],
            "source_url": url,
            "retrieved_at": time.time(),
        }


class ConfigurableSearchProvider(ResearchProvider):
    """Optional web search adapter (Tavily / Brave / SearXNG); fails closed if unconfigured."""

    def __init__(self, gateway: SafeFetchGateway) -> None:
        self.gateway = gateway
        self.tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        self.brave_key = os.getenv("BRAVE_SEARCH_API_KEY", "").strip()
        self.searxng_url = os.getenv("SEARXNG_BASE_URL", "").strip()

    def capabilities(self) -> ProviderCapabilityDescriptor:
        configured = bool(self.tavily_key or self.brave_key or self.searxng_url)
        return ProviderCapabilityDescriptor(
            provider_id="configurable_web_search",
            category="general_web_search",
            auth_required=True,
            configured_available=configured,
            cost_model="optional_paid_or_self_hosted",
            health_status="healthy" if configured else "unconfigured",
            supported_queries=["sanitized_web_search"],
        )

    def search(self, request: SearchRequest) -> list[SearchResultItem]:
        sanitized = sanitize_external_query(request.query)
        if self.brave_key:
            url = f"https://api.search.brave.com/res/v1/web/search?q={httpx.QueryParams({'q': sanitized})['q']}&count={min(request.max_results, 5)}"
            resp = self.gateway.fetch(url, headers={"X-Subscription-Token": self.brave_key, "Accept": "application/json"})
            data = json.loads(resp.body_text or "{}")
            results = data.get("web", {}).get("results", [])
            return [
                SearchResultItem(
                    url=r.get("url", ""),
                    title=r.get("title", ""),
                    snippet=(r.get("description") or "")[:300],
                    provider="brave_search",
                    retrieved_at=time.time(),
                )
                for r in results[: request.max_results]
                if r.get("url")
            ]
        if self.searxng_url:
            base = self.searxng_url.rstrip("/")
            url = f"{base}/search?format=json&q={httpx.QueryParams({'q': sanitized})['q']}"
            resp = self.gateway.fetch(url)
            data = json.loads(resp.body_text or "{}")
            return [
                SearchResultItem(
                    url=r.get("url", ""),
                    title=r.get("title", ""),
                    snippet=(r.get("content") or "")[:300],
                    provider="searxng",
                    retrieved_at=time.time(),
                )
                for r in (data.get("results") or [])[: request.max_results]
                if r.get("url")
            ]
        raise SafeFetchError(
            "AUTHENTICATION_REQUIRED",
            "No general web-search provider is configured (TAVILY_API_KEY / BRAVE_SEARCH_API_KEY / SEARXNG_BASE_URL).",
        )


class ResearchBudget(BaseModel):
    max_queries_per_task: int = 4
    max_documents: int = 4
    max_excerpt_chars: int = 1200
    max_duration_seconds: float = 30.0
    queries_used: int = 0
    docs_fetched: int = 0
    started_at: float = Field(default_factory=time.time)


class ResearchService:
    """Orchestrates safe, budgeted, cached technology research integrated with TechnologyKnowledgeStore."""

    def __init__(
        self,
        *,
        store: TechnologyKnowledgeStore | None = None,
        gateway: SafeFetchGateway | None = None,
        transport: httpx.BaseTransport | None = None,
        allow_local_test_hosts: set[str] | None = None,
    ) -> None:
        self.store = store or build_seed_knowledge_store()
        self.gateway = gateway or SafeFetchGateway(
            transport=transport,
            allow_local_test_hosts=allow_local_test_hosts,
        )
        self.docs_provider = OfficialDocsProvider(self.gateway)
        self.github_provider = GitHubReleaseProvider(self.gateway)
        self.pypi_provider = PyPIPackageProvider(self.gateway)
        self.npm_provider = NpmRegistryProvider(self.gateway)
        self.osv_provider = OSVAdvisoryProvider(
            allow_local_test_hosts=allow_local_test_hosts,
            transport=transport,
        )
        self.search_provider = ConfigurableSearchProvider(self.gateway)

    def provider_matrix(self) -> list[dict[str, Any]]:
        providers = [
            self.docs_provider,
            self.github_provider,
            self.pypi_provider,
            self.npm_provider,
            self.osv_provider,
            self.search_provider,
        ]
        return [p.capabilities().model_dump() for p in providers]

    def research_documentation(
        self,
        technology: str,
        *,
        url: str | None = None,
        budget: ResearchBudget | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        tech_key = technology.strip().lower().replace(" ", "_")
        now_ts = time.time()
        cached = self.store.find_evidence(tech_key, source_type="official_documentation", now_ts=now_ts)
        fresh_cached = [e for e in cached if e.freshness_status == "fresh"]
        if fresh_cached and not force_refresh:
            ev = fresh_cached[0]
            return {"cache_status": "HIT_FRESH", "evidence": ev.model_dump(), "stale_fallback": False}

        target_url = url
        if not target_url:
            lookup = self.store.lookup(tech_key, now_ts=now_ts)
            if lookup["records"]:
                target_url = lookup["records"][0]["source_url"]
        if not target_url:
            return {
                "cache_status": "UNAVAILABLE",
                "error_code": "INVALID_REQUEST",
                "reason": f"No official documentation URL known for '{technology}'.",
            }

        if budget and budget.docs_fetched >= budget.max_documents:
            raise SafeFetchError("RATE_LIMITED", "Research document budget exceeded for current task.")

        etag = cached[0].etag if cached else None
        last_mod = cached[0].last_modified if cached else None
        try:
            doc = self.docs_provider.fetch(target_url, etag=etag, last_modified=last_mod)
            if budget:
                budget.docs_fetched += 1
            if doc.main_text == "NOT_MODIFIED_304" and cached:
                updated = cached[0].model_copy(
                    update={"last_verified_at": now_ts, "freshness_status": "fresh", "knowledge_state": "VERIFIED_CURRENT"}
                )
                self.store.add_evidence(updated)
                return {"cache_status": "HIT_304_REVALIDATED", "evidence": updated.model_dump(), "stale_fallback": False}

            excerpt = doc.main_text[: (budget.max_excerpt_chars if budget else 1200)]
            chash = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]
            ev_id = f"ev_{tech_key}_{chash[:8]}"
            ev = ResearchEvidenceRecord(
                evidence_id=ev_id,
                technology=tech_key,
                source_url=target_url,
                canonical_url=doc.canonical_url or target_url,
                source_type="official_documentation",
                trust_classification="official",
                source_version=doc.version_indicators[0] if doc.version_indicators else None,
                document_title=doc.title,
                relevant_heading=doc.headings[0] if doc.headings else "",
                retrieved_at=now_ts,
                last_verified_at=now_ts,
                last_modified=doc.last_modified,
                content_hash=chash,
                excerpt=excerpt,
                freshness_ttl_seconds=FRESHNESS_TTL_BY_CATEGORY["official_documentation"],
                freshness_status="fresh",
                provider_used="official_docs_http",
                retrieval_outcome="ok",
                knowledge_state="VERIFIED_AT_RETRIEVAL",
            )
            self.store.add_evidence(ev)
            return {
                "cache_status": "MISS_FETCHED",
                "evidence": ev.model_dump(),
                "headings": doc.headings[:8],
                "code_blocks": doc.code_blocks[:3],
                "version_indicators": doc.version_indicators,
                "stale_fallback": False,
            }
        except SafeFetchError as exc:
            if cached:
                stale_ev = cached[0].model_copy(update={"freshness_status": "stale", "knowledge_state": "STALE"})
                return {
                    "cache_status": "STALE_FALLBACK",
                    "error_code": exc.code,
                    "reason": str(exc),
                    "evidence": stale_ev.model_dump(),
                    "stale_fallback": True,
                }
            return {
                "cache_status": "FAILED",
                "error_code": exc.code,
                "reason": f"{redact_url_for_logs(target_url)}: {exc}",
                "stale_fallback": False,
            }

    def check_python_compatibility(
        self,
        snapshot: ProjectIntelligenceSnapshot,
        *,
        package_name: str,
        package_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = package_meta or self.pypi_provider.get_package(package_name)
        req_py = meta.get("requires_python")
        observed_py: list[tuple[str, str]] = []
        for path, frec in snapshot.files.items():
            for img in frec.metadata.get("base_images", []):
                m = re.search(r"python:(\d+\.\d+(?:\.\d+)?)", img)
                if m:
                    observed_py.append((path, m.group(1)))
            for pv in frec.metadata.get("python_versions", []):
                observed_py.append((path, pv))

        if not req_py or not observed_py:
            return {
                "package": package_name,
                "requires_python": req_py,
                "observed_project_versions": observed_py,
                "status": "INSUFFICIENT_EVIDENCE",
            }
        try:
            spec = SpecifierSet(req_py)
        except InvalidSpecifier:
            return {"package": package_name, "requires_python": req_py, "status": "INSUFFICIENT_EVIDENCE"}

        mismatches = []
        for src, ver_str in observed_py:
            try:
                if not spec.contains(Version(ver_str), prereleases=True):
                    mismatches.append({"source": src, "version": ver_str})
            except InvalidVersion:
                continue
        return {
            "package": package_name,
            "latest_version": meta.get("latest_version"),
            "requires_python": req_py,
            "observed_project_versions": observed_py,
            "incompatible_sources": mismatches,
            "status": "VERIFIED_INCOMPATIBLE" if mismatches else "VERIFIED_COMPATIBLE",
        }

    def research_pricing(self, technology: str, *, region: str = "global") -> dict[str, Any]:
        """Return verified pricing metadata or explicit UNKNOWN status (never fabricates pricing)."""
        return {
            "provider": technology.lower(),
            "service": technology,
            "region": region,
            "currency": "USD",
            "unit": "unknown",
            "unit_price": None,
            "public_list_price": True,
            "verification_status": "UNKNOWN",
            "retrieved_at": time.time(),
            "note": "No live provider pricing API response available; use deterministic cost engine with explicit unknown_costs.",
        }

    def discover_technology(self, technology: str, *, docs_url: str | None = None) -> dict[str, Any]:
        """Discover an unregistered technology without marking it executable (T0/T1 only)."""
        tech_key = technology.strip().lower().replace(" ", "_")
        existing = self.store.lookup(tech_key)
        if existing["status"] != "unknown" and not docs_url:
            return {"discovered": False, "maturity": "T1", "lookup": existing}
        if docs_url:
            res = self.research_documentation(tech_key, url=docs_url)
            if "evidence" in res:
                self.store.add_record(
                    TechnologyRecord(
                        technology=tech_key,
                        category="discovered",
                        observed_version=res["evidence"].get("source_version"),
                        source_url=docs_url,
                        source_type="official_documentation",
                        retrieved_at=time.time(),
                        last_verified_at=time.time(),
                        content_hash=res["evidence"]["content_hash"],
                        trust_classification="official",
                        source_state="parsed_source",
                    )
                )
            return {
                "discovered": True,
                "technology": tech_key,
                "maturity": "T1",
                "executable": False,
                "research_result": res,
            }
        return {
            "discovered": True,
            "technology": tech_key,
            "maturity": "T0",
            "executable": False,
            "reason": "Registered as provisional T0 known technology; provide an official docs URL or configure web search to verify.",
        }
