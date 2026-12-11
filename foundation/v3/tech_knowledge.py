from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from foundation.store import (
    TechKnowledgeEdge,
    TechKnowledgeEntry,
    TechKnowledgeEvidence,
    TechKnowledgeSource,
)

TrustClass = Literal["official", "registry", "verified_github", "community"]

KnowledgeState = Literal[
    "VERIFIED_CURRENT",
    "VERIFIED_AT_RETRIEVAL",
    "CACHED_FRESH",
    "STALE",
    "CONFLICTING",
    "UNVERIFIED",
    "UNAVAILABLE",
]

SourceLifecycleState = Literal[
    "known_official_source",
    "reachable_source",
    "retrieved_source",
    "parsed_source",
    "verified_knowledge",
    "stale_knowledge",
    "unavailable_source",
]

FRESHNESS_TTL_BY_CATEGORY: dict[str, int] = {
    "security_advisory": 6 * 3600,
    "release_metadata": 12 * 3600,
    "package_metadata": 12 * 3600,
    "pricing": 24 * 3600,
    "official_documentation": 7 * 86400,
}


class TechnologyRecord(BaseModel):
    technology: str
    category: str
    observed_version: str | None = None
    source_url: str
    source_type: str
    retrieved_at: float
    last_verified_at: float
    freshness_ttl_seconds: int = 86400 * 7
    content_hash: str
    trust_classification: TrustClass = "official"
    source_state: SourceLifecycleState = "known_official_source"
    license_name: str | None = None
    compatible_with: list[str] = Field(default_factory=list)


class ResearchEvidenceRecord(BaseModel):
    evidence_id: str
    technology: str
    source_url: str
    canonical_url: str | None = None
    source_type: str
    trust_classification: TrustClass = "official"
    source_version: str | None = None
    document_title: str = ""
    relevant_heading: str = ""
    retrieved_at: float
    last_verified_at: float
    published_at: str | None = None
    content_hash: str
    etag: str | None = None
    last_modified: str | None = None
    excerpt: str = ""
    chunks: list[dict[str, Any]] = Field(default_factory=list)
    workspace_id: str | None = None
    source_id: str | None = None
    freshness_ttl_seconds: int = 86400 * 7
    freshness_status: Literal["fresh", "stale", "expired"] = "fresh"
    license_or_limitations: str = ""
    provider_used: str = "direct_http"
    retrieval_outcome: str = "ok"
    knowledge_state: KnowledgeState = "VERIFIED_AT_RETRIEVAL"


class TechnologyKnowledgeStore:
    """Source-backed technology knowledge store with optional SQLAlchemy persistence & workspace isolation."""

    def __init__(self, session_factory: Any | None = None) -> None:
        self._session_factory = session_factory
        self._records: dict[str, list[TechnologyRecord]] = {}
        self._evidence: dict[str, ResearchEvidenceRecord] = {}
        self._evidence_by_tech: dict[str, list[str]] = {}
        self._url_revision_hashes: dict[str, list[str]] = {}
        self._edges: list[dict[str, Any]] = []

    def add_record(self, record: TechnologyRecord) -> None:
        key = record.technology.lower()
        self._records.setdefault(key, []).append(record)
        if self._session_factory is not None:
            now_int = int(record.last_verified_at)
            src_id = f"src_{key}_{hashlib.sha256(record.source_url.encode()).hexdigest()[:10]}"
            with self._session_factory() as db:
                if db.get(TechKnowledgeEntry, key) is None:
                    db.add(
                        TechKnowledgeEntry(
                            id=key,
                            canonical_name=record.technology,
                            category=record.category,
                            license_name=record.license_name,
                            maturity="T0",
                            updated_at=now_int,
                        )
                    )
                if db.get(TechKnowledgeSource, src_id) is None:
                    db.add(
                        TechKnowledgeSource(
                            id=src_id,
                            technology_id=key,
                            canonical_url=record.source_url,
                            source_category=record.source_type,
                            authority=record.trust_classification,
                            allowed_scope=record.source_url,
                            refresh_interval_seconds=record.freshness_ttl_seconds,
                            current_revision_hash=record.content_hash,
                            freshness_status="unverified" if record.source_state == "known_official_source" else "fresh",
                        )
                    )
                db.commit()

    def add_evidence(self, evidence: ResearchEvidenceRecord) -> ResearchEvidenceRecord:
        self._evidence[evidence.evidence_id] = evidence
        tech_key = evidence.technology.lower()
        bucket = self._evidence_by_tech.setdefault(tech_key, [])
        if evidence.evidence_id not in bucket:
            bucket.append(evidence.evidence_id)
        revs = self._url_revision_hashes.setdefault(evidence.source_url, [])
        if evidence.content_hash and evidence.content_hash not in revs:
            revs.append(evidence.content_hash)

        if self._session_factory is not None:
            with self._session_factory() as db:
                if db.get(TechKnowledgeEntry, tech_key) is None:
                    db.add(
                        TechKnowledgeEntry(
                            id=tech_key,
                            canonical_name=evidence.technology,
                            category="discovered",
                            maturity="T1",
                            updated_at=int(evidence.last_verified_at),
                        )
                    )
                existing = db.get(TechKnowledgeEvidence, evidence.evidence_id)
                if existing is None:
                    db.add(
                        TechKnowledgeEvidence(
                            id=evidence.evidence_id,
                            technology_id=tech_key,
                            source_id=evidence.source_id,
                            workspace_id=evidence.workspace_id,
                            source_url=evidence.source_url,
                            canonical_url=evidence.canonical_url,
                            source_type=evidence.source_type,
                            trust_classification=evidence.trust_classification,
                            source_version=evidence.source_version,
                            document_title=evidence.document_title,
                            relevant_heading=evidence.relevant_heading,
                            retrieved_at=int(evidence.retrieved_at),
                            last_verified_at=int(evidence.last_verified_at),
                            published_at=evidence.published_at,
                            content_hash=evidence.content_hash,
                            etag=evidence.etag,
                            last_modified=evidence.last_modified,
                            excerpt=evidence.excerpt,
                            chunks_json=json.dumps(evidence.chunks),
                            freshness_ttl_seconds=evidence.freshness_ttl_seconds,
                            freshness_status=evidence.freshness_status,
                            knowledge_state=evidence.knowledge_state,
                            provider_used=evidence.provider_used,
                            retrieval_outcome=evidence.retrieval_outcome,
                        )
                    )
                else:
                    existing.last_verified_at = int(evidence.last_verified_at)
                    existing.freshness_status = evidence.freshness_status
                    existing.knowledge_state = evidence.knowledge_state
                    existing.etag = evidence.etag
                    existing.last_modified = evidence.last_modified
                    existing.chunks_json = json.dumps(evidence.chunks)
                db.commit()
        return evidence

    def _row_to_evidence(self, row: TechKnowledgeEvidence) -> ResearchEvidenceRecord:
        try:
            chunks = json.loads(row.chunks_json or "[]")
        except ValueError:
            chunks = []
        return ResearchEvidenceRecord(
            evidence_id=row.id,
            technology=row.technology_id,
            source_id=row.source_id,
            workspace_id=row.workspace_id,
            source_url=row.source_url,
            canonical_url=row.canonical_url,
            source_type=row.source_type,
            trust_classification=row.trust_classification,  # type: ignore[arg-type]
            source_version=row.source_version,
            document_title=row.document_title,
            relevant_heading=row.relevant_heading,
            retrieved_at=float(row.retrieved_at),
            last_verified_at=float(row.last_verified_at),
            published_at=row.published_at,
            content_hash=row.content_hash,
            etag=row.etag,
            last_modified=row.last_modified,
            excerpt=row.excerpt,
            chunks=chunks,
            freshness_ttl_seconds=row.freshness_ttl_seconds,
            freshness_status=row.freshness_status,  # type: ignore[arg-type]
            provider_used=row.provider_used,
            retrieval_outcome=row.retrieval_outcome,
            knowledge_state=row.knowledge_state,  # type: ignore[arg-type]
        )

    def get_evidence(self, evidence_id: str, *, workspace_id: str | None = None) -> ResearchEvidenceRecord | None:
        ev = self._evidence.get(evidence_id)
        if ev is None and self._session_factory is not None:
            with self._session_factory() as db:
                row = db.get(TechKnowledgeEvidence, evidence_id)
                if row is not None:
                    ev = self._row_to_evidence(row)
        if ev is not None and ev.workspace_id is not None and ev.workspace_id != workspace_id:
            return None
        return ev

    def list_technologies(self) -> list[str]:
        keys = set(self._records.keys()) | set(self._evidence_by_tech.keys())
        if self._session_factory is not None:
            with self._session_factory() as db:
                rows = db.scalars(select(TechKnowledgeEntry.id)).all()
                keys.update(rows)
        return sorted(keys)

    def is_expired(self, record: TechnologyRecord | ResearchEvidenceRecord, *, now_ts: float | None = None) -> bool:
        now = now_ts if now_ts is not None else time.time()
        return (now - record.last_verified_at) > record.freshness_ttl_seconds

    def find_evidence(
        self,
        technology: str,
        *,
        source_type: str | None = None,
        now_ts: float | None = None,
        workspace_id: str | None = None,
    ) -> list[ResearchEvidenceRecord]:
        now = now_ts if now_ts is not None else time.time()
        tech_key = technology.lower()
        items: list[ResearchEvidenceRecord] = []

        if self._session_factory is not None:
            with self._session_factory() as db:
                q = select(TechKnowledgeEvidence).where(TechKnowledgeEvidence.technology_id == tech_key)
                if source_type:
                    q = q.where(TechKnowledgeEvidence.source_type == source_type)
                rows = db.scalars(q).all()
                items = [self._row_to_evidence(r) for r in rows]
        else:
            for eid in self._evidence_by_tech.get(tech_key, []):
                ev = self._evidence[eid]
                if source_type and ev.source_type != source_type:
                    continue
                items.append(ev)

        out: list[ResearchEvidenceRecord] = []
        for ev in items:
            if ev.workspace_id is not None and ev.workspace_id != workspace_id:
                continue
            expired = self.is_expired(ev, now_ts=now)
            if expired and ev.freshness_status == "fresh":
                ev = ev.model_copy(update={"freshness_status": "stale", "knowledge_state": "STALE"})
            elif not expired and ev.knowledge_state == "VERIFIED_AT_RETRIEVAL":
                ev = ev.model_copy(update={"knowledge_state": "CACHED_FRESH"})
            out.append(ev)
        return out

    def add_edge(
        self,
        *,
        source_tech: str,
        relation: str,
        target_tech: str,
        evidence_id: str | None = None,
        provenance: str = "officially_documented",
    ) -> dict[str, Any]:
        edge_id = f"edge_{hashlib.sha256(f'{source_tech}:{relation}:{target_tech}'.encode()).hexdigest()[:12]}"
        now_int = int(time.time())
        edge = {
            "id": edge_id,
            "source_tech": source_tech.lower(),
            "relation": relation,
            "target_tech": target_tech.lower(),
            "evidence_id": evidence_id,
            "provenance": provenance,
            "created_at": now_int,
        }
        self._edges = [e for e in self._edges if e["id"] != edge_id] + [edge]
        if self._session_factory is not None:
            with self._session_factory() as db:
                if db.get(TechKnowledgeEdge, edge_id) is None:
                    db.add(TechKnowledgeEdge(**edge))
                    db.commit()
        return edge

    def query_edges(
        self, *, technology: str | None = None, relation: str | None = None, workspace_id: str | None = None,
    ) -> list[dict[str, Any]]:
        edges = list(self._edges)
        if self._session_factory is not None:
            with self._session_factory() as db:
                rows = db.scalars(select(TechKnowledgeEdge).outerjoin(
                    TechKnowledgeEvidence, TechKnowledgeEvidence.id == TechKnowledgeEdge.evidence_id,
                ).where(or_(
                    TechKnowledgeEdge.evidence_id.is_(None),
                    TechKnowledgeEvidence.id.is_not(None) & or_(
                        TechKnowledgeEvidence.workspace_id.is_(None),
                        TechKnowledgeEvidence.workspace_id == workspace_id,
                    ),
                ))).all()
                edges = [
                    {
                        "id": r.id,
                        "source_tech": r.source_tech,
                        "relation": r.relation,
                        "target_tech": r.target_tech,
                        "evidence_id": r.evidence_id,
                        "provenance": r.provenance,
                        "created_at": r.created_at,
                    }
                    for r in rows
                ]
        else:
            edges = [edge for edge in edges if not edge["evidence_id"] or self.get_evidence(
                edge["evidence_id"], workspace_id=workspace_id,
            ) is not None]
        out = []
        t_low = technology.lower() if technology else None
        for e in edges:
            if relation and e["relation"] != relation:
                continue
            if t_low and e["source_tech"] != t_low and e["target_tech"] != t_low:
                continue
            out.append(e)
        return out

    def resolve_conflicts(self, technology: str, *, workspace_id: str | None = None) -> dict:
        recs = self.find_evidence(technology, workspace_id=workspace_id)
        if not recs:
            return {"technology": technology, "status": "UNVERIFIED", "conflicts": [], "records": []}
        versions = {r.source_version for r in recs if r.source_version}
        trust_rank = {"official": 0, "registry": 1, "verified_github": 2, "community": 3}
        ordered = sorted(recs, key=lambda r: (trust_rank.get(r.trust_classification, 9), -r.retrieved_at))
        conflicts = []
        if len(versions) > 1:
            conflicts.append(f"Multiple source versions observed: {', '.join(sorted(versions))}")
        return {
            "technology": technology,
            "status": "CONFLICTING" if conflicts else ordered[0].knowledge_state,
            "preferred_evidence_id": ordered[0].evidence_id,
            "conflicts": conflicts,
            "records": [r.model_dump() for r in ordered],
        }

    def lookup(self, technology: str, *, now_ts: float | None = None, workspace_id: str | None = None) -> dict:
        tech_key = technology.lower()
        recs = self._records.get(tech_key, [])
        evs = self.find_evidence(tech_key, now_ts=now_ts, workspace_id=workspace_id)
        if not recs and not evs and self._session_factory is not None:
            with self._session_factory() as db:
                srcs = db.scalars(select(TechKnowledgeSource).where(TechKnowledgeSource.technology_id == tech_key)).all()
                for s in srcs:
                    recs.append(
                        TechnologyRecord(
                            technology=tech_key,
                            category="persisted",
                            source_url=s.canonical_url,
                            source_type=s.source_category,
                            retrieved_at=float(s.last_succeeded_at or 0),
                            last_verified_at=float(s.last_succeeded_at or 0),
                            freshness_ttl_seconds=s.refresh_interval_seconds,
                            content_hash=s.current_revision_hash or "",
                            trust_classification=s.authority,  # type: ignore[arg-type]
                        )
                    )
        if not recs and not evs:
            return {"technology": technology, "status": "unknown", "records": [], "evidence": []}
        versions = {r.observed_version for r in recs if r.observed_version} | {
            e.source_version for e in evs if e.source_version
        }
        conflict = len(versions) > 1
        expired_all = bool(recs) and all(self.is_expired(r, now_ts=now_ts) for r in recs) and not any(
            e.freshness_status == "fresh" for e in evs
        )
        return {
            "technology": technology,
            "status": "expired" if expired_all else ("conflict" if conflict else "verified"),
            "versions_observed": sorted(versions),
            "records": [r.model_dump() for r in recs],
            "evidence": [e.model_dump() for e in evs],
        }


def build_seed_knowledge_store(
    *,
    now_ts: float | None = None,
    session_factory: Any | None = None,
) -> TechnologyKnowledgeStore:
    ts = now_ts if now_ts is not None else time.time()
    store = TechnologyKnowledgeStore(session_factory=session_factory)
    seeds = [
        ("git", "source_control", "https://git-scm.com/doc", "official_documentation", "GPL-2.0", ["github", "gitlab"]),
        ("github", "source_control", "https://docs.github.com/en", "official_documentation", "SaaS", ["github_actions"]),
        ("gitlab", "source_control", "https://docs.gitlab.com/", "official_documentation", "MIT/Commercial", ["gitlab_ci"]),
        ("github_actions", "ci_cd", "https://docs.github.com/en/actions", "official_documentation", "MIT/SaaS", ["docker", "opentofu"]),
        ("jenkins", "ci_cd", "https://www.jenkins.io/doc/", "official_documentation", "MIT", ["docker", "ansible", "ssh"]),
        ("gitlab_ci", "ci_cd", "https://docs.gitlab.com/ee/ci/", "official_documentation", "MIT/Commercial", ["docker", "kubernetes"]),
        ("azure_pipelines", "ci_cd", "https://learn.microsoft.com/en-us/azure/devops/pipelines/", "official_documentation", "Commercial", ["docker", "kubernetes"]),
        ("tekton", "ci_cd", "https://tekton.dev/docs/", "official_documentation", "Apache-2.0", ["kubernetes"]),
        ("docker", "containerization", "https://docs.docker.com/", "official_documentation", "Apache-2.0", ["github_actions", "jenkins"]),
        ("podman", "containerization", "https://docs.podman.io/", "official_documentation", "Apache-2.0", ["kubernetes"]),
        ("buildkit", "containerization", "https://docs.docker.com/build/buildkit/", "official_documentation", "Apache-2.0", ["docker"]),
        ("terraform", "iac", "https://developer.hashicorp.com/terraform/docs", "official_documentation", "BSL-1.1", ["aws", "azure", "gcp"]),
        ("opentofu", "iac", "https://opentofu.org/docs/", "official_documentation", "MPL-2.0", ["aws", "azure", "gcp"]),
        ("ansible", "iac", "https://docs.ansible.com/", "official_documentation", "GPL-3.0", ["ssh", "jenkins"]),
        ("pulumi", "iac", "https://www.pulumi.com/docs/", "official_documentation", "Apache-2.0", ["aws", "kubernetes"]),
        ("kubernetes", "orchestration", "https://kubernetes.io/docs/", "official_documentation", "Apache-2.0", ["helm", "argocd"]),
        ("helm", "kubernetes_pkg", "https://helm.sh/docs/", "official_documentation", "Apache-2.0", ["kubernetes"]),
        ("argocd", "gitops", "https://argo-cd.readthedocs.io/", "official_documentation", "Apache-2.0", ["kubernetes"]),
        ("flux", "gitops", "https://fluxcd.io/flux/", "official_documentation", "Apache-2.0", ["kubernetes"]),
        ("prometheus", "monitoring", "https://prometheus.io/docs/", "official_documentation", "Apache-2.0", ["kubernetes", "grafana"]),
        ("grafana", "monitoring", "https://grafana.com/docs/", "official_documentation", "AGPL-3.0", ["prometheus", "opentelemetry"]),
        ("opentelemetry", "monitoring", "https://opentelemetry.io/docs/", "official_documentation", "Apache-2.0", ["prometheus"]),
        ("trivy", "security", "https://aquasecurity.github.io/trivy/", "official_documentation", "Apache-2.0", ["docker", "kubernetes"]),
        ("gitleaks", "security", "https://github.com/gitleaks/gitleaks", "official_documentation", "MIT", ["github_actions"]),
        ("semgrep", "security", "https://semgrep.dev/docs/", "official_documentation", "LGPL-2.1", ["github_actions"]),
        ("osv", "security", "https://google.github.io/osv.dev/api/", "official_documentation", "Apache-2.0", ["pypi", "npm"]),
        ("infracost", "cost", "https://www.infracost.io/docs/", "official_documentation", "Apache-2.0", ["terraform", "opentofu"]),
        ("opencost", "cost", "https://www.opencost.io/docs/", "official_documentation", "Apache-2.0", ["kubernetes", "prometheus"]),
    ]
    for tech, cat, url, stype, lic, compat in seeds:
        store.add_record(
            TechnologyRecord(
                technology=tech,
                category=cat,
                observed_version=None,
                source_url=url,
                source_type=stype,
                retrieved_at=ts,
                last_verified_at=ts,
                content_hash=hashlib.sha256(url.encode()).hexdigest()[:16],
                trust_classification="official",
                source_state="known_official_source",
                license_name=lic,
                compatible_with=compat,
            )
        )
    return store
