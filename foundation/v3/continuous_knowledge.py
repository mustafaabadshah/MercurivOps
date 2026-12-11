from __future__ import annotations

import hashlib
import random
import time
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from foundation.store import TechKnowledgeSource, TechRefreshJob
from foundation.v3.research_engine import ResearchService
from foundation.v3.safe_fetch import ExtractedDocument, SafeFetchError
from foundation.v3.tech_knowledge import (
    FRESHNESS_TTL_BY_CATEGORY,
    ResearchEvidenceRecord,
    TechnologyKnowledgeStore,
)

TECHNOLOGY_TAXONOMY: dict[str, dict[str, Any]] = {
    "github_actions": {"category": "ci_cd", "kind": "service", "aliases": ["gh_actions", "github workflows", "github-actions"]},
    "jenkins": {"category": "ci_cd", "kind": "oss_project", "aliases": ["jenkins_ci", "jenkins-pipeline"]},
    "gitlab_ci": {"category": "ci_cd", "kind": "product", "aliases": ["gitlab-ci", "gitlab ci/cd"]},
    "tekton": {"category": "ci_cd", "kind": "oss_project", "aliases": ["tektoncd", "tekton pipelines"]},
    "docker": {"category": "containers", "kind": "product", "aliases": ["docker-engine", "docker_cli"]},
    "podman": {"category": "containers", "kind": "oss_project", "aliases": ["podman-cli"]},
    "opentofu": {"category": "iac", "kind": "oss_project", "aliases": ["tofu", "open_tofu"]},
    "terraform": {"category": "iac", "kind": "product", "aliases": ["tf", "hashicorp_terraform"]},
    "kubernetes": {"category": "orchestration", "kind": "oss_project", "aliases": ["k8s", "kube"]},
    "helm": {"category": "kubernetes_pkg", "kind": "cli", "aliases": ["helm3", "helm_charts"]},
    "argocd": {"category": "gitops", "kind": "oss_project", "aliases": ["argo cd", "argo_cd", "argo-cd"]},
    "prometheus": {"category": "observability", "kind": "oss_project", "aliases": ["prom"]},
    "grafana": {"category": "observability", "kind": "product", "aliases": ["grafana_oss"]},
    "opentelemetry": {"category": "observability", "kind": "protocol", "aliases": ["otel"]},
    "postgresql": {"category": "databases", "kind": "oss_project", "aliases": ["postgres", "pg"]},
    "trivy": {"category": "security", "kind": "cli", "aliases": ["aquasec_trivy"]},
    "osv": {"category": "security", "kind": "service", "aliases": ["osv.dev", "osv_api"]},
    "infracost": {"category": "finops", "kind": "cli", "aliases": ["infracost_cli"]},
}

_ALIAS_INDEX: dict[str, str] = {}
for _canon, _meta in TECHNOLOGY_TAXONOMY.items():
    _ALIAS_INDEX[_canon] = _canon
    for _al in _meta["aliases"]:
        _ALIAS_INDEX[_al.lower().replace(" ", "_").replace("-", "_")] = _canon
        _ALIAS_INDEX[_al.lower()] = _canon


def resolve_canonical_technology(name: str) -> dict[str, Any]:
    raw = (name or "").strip().lower()
    norm = raw.replace(" ", "_").replace("-", "_")
    canon = _ALIAS_INDEX.get(raw) or _ALIAS_INDEX.get(norm) or norm
    meta = TECHNOLOGY_TAXONOMY.get(canon, {"category": "discovered", "kind": "product", "aliases": []})
    return {
        "canonical_id": canon,
        "category": meta["category"],
        "kind": meta["kind"],
        "aliases": meta["aliases"],
        "matched_known_taxonomy": canon in TECHNOLOGY_TAXONOMY,
    }


def chunk_document_sections(
    doc: ExtractedDocument,
    *,
    max_chunks: int = 12,
    max_chunk_chars: int = 900,
) -> list[dict[str, Any]]:
    """Split extracted document into bounded section chunks without breaking code blocks."""
    text = (doc.main_text or "").strip()
    if not text and not doc.code_blocks:
        return []
    headings = doc.headings or [doc.title or "Overview"]
    chunks: list[dict[str, Any]] = []
    step = max(200, max_chunk_chars)
    pos = 0
    idx = 0
    while pos < len(text) and len(chunks) < max_chunks - (1 if doc.code_blocks else 0):
        slice_txt = text[pos : pos + step]
        heading = headings[min(idx, len(headings) - 1)]
        chash = hashlib.sha256(slice_txt.encode("utf-8")).hexdigest()[:16]
        chunks.append({
            "chunk_id": f"chk_{idx}_{chash[:8]}",
            "heading": heading,
            "source_url": doc.canonical_url or doc.source_url,
            "source_version": doc.version_indicators[0] if doc.version_indicators else None,
            "content_hash": chash,
            "excerpt": slice_txt,
        })
        pos += step
        idx += 1
    if doc.code_blocks and len(chunks) < max_chunks:
        code_joined = "\n\n".join(doc.code_blocks[:2])[:max_chunk_chars]
        chash = hashlib.sha256(code_joined.encode("utf-8")).hexdigest()[:16]
        chunks.append({
            "chunk_id": f"chk_code_{chash[:8]}",
            "heading": "Code Examples",
            "source_url": doc.canonical_url or doc.source_url,
            "source_version": doc.version_indicators[0] if doc.version_indicators else None,
            "content_hash": chash,
            "excerpt": code_joined,
        })
    return chunks


def evaluate_source_policy(source: TechKnowledgeSource) -> tuple[bool, str]:
    if source.policy_state != "enabled":
        return False, f"Source policy_state={source.policy_state}"
    if source.allowed_scope and not source.canonical_url.startswith(source.allowed_scope):
        return False, "URL outside allowed_scope"
    if source.auth_required:
        return False, "Authenticated crawl not permitted in background worker"
    return True, "allowed"


class KnowledgeRefreshScheduler:
    """Durable database-backed scheduler with deduplication and atomic lease recovery."""

    def __init__(self, session_factory: Any, *, max_queued_jobs: int = 50) -> None:
        self.session_factory = session_factory
        self.max_queued_jobs = max_queued_jobs

    def enqueue_due_jobs(self, *, now_ts: float | None = None, limit: int = 10) -> list[str]:
        now_int = int(now_ts if now_ts is not None else time.time())
        created: list[str] = []
        with self.session_factory() as db:
            active_count = len(
                db.scalars(
                    select(TechRefreshJob.id).where(
                        TechRefreshJob.status.in_(["PENDING", "LEASED", "RUNNING", "RETRY_SCHEDULED"])
                    )
                ).all()
            )
            if active_count >= self.max_queued_jobs:
                return created

            sources = db.scalars(
                select(TechKnowledgeSource).where(TechKnowledgeSource.policy_state == "enabled")
            ).all()
            for src in sources:
                if len(created) >= limit or active_count + len(created) >= self.max_queued_jobs:
                    break
                due = src.last_succeeded_at is None or (now_int - src.last_succeeded_at) >= src.refresh_interval_seconds
                if not due:
                    continue
                existing = db.scalars(
                    select(TechRefreshJob.id).where(
                        TechRefreshJob.source_id == src.id,
                        TechRefreshJob.status.in_(["PENDING", "LEASED", "RUNNING", "RETRY_SCHEDULED"]),
                    )
                ).first()
                if existing:
                    continue
                job_id = f"job_{uuid.uuid4().hex[:12]}"
                db.add(
                    TechRefreshJob(
                        id=job_id,
                        source_id=src.id,
                        technology_id=src.technology_id,
                        status="PENDING",
                        priority=2 if src.source_category == "security_advisory" else 5,
                        attempts=0,
                        max_attempts=3,
                        next_run_at=now_int,
                        created_at=now_int,
                        updated_at=now_int,
                    )
                )
                created.append(job_id)
            db.commit()
        return created

    def claim_next_job(
        self,
        worker_id: str,
        *,
        lease_seconds: int = 60,
        now_ts: float | None = None,
    ) -> TechRefreshJob | None:
        now_int = int(now_ts if now_ts is not None else time.time())
        with self.session_factory() as db:
            # Recover expired leases first
            expired = db.scalars(
                select(TechRefreshJob).where(
                    TechRefreshJob.status.in_(["LEASED", "RUNNING"]),
                    TechRefreshJob.lease_expires_at < now_int,
                )
            ).all()
            for ej in expired:
                ej.status = "RETRY_SCHEDULED" if ej.attempts < ej.max_attempts else "EXPIRED"
                ej.lease_owner = None
                ej.lease_expires_at = None
                ej.updated_at = now_int

            job = db.scalars(
                select(TechRefreshJob)
                .where(
                    TechRefreshJob.status.in_(["PENDING", "RETRY_SCHEDULED"]),
                    TechRefreshJob.next_run_at <= now_int,
                )
                .order_by(TechRefreshJob.priority.asc(), TechRefreshJob.created_at.asc())
            ).first()
            if job is None:
                db.commit()
                return None
            job.status = "LEASED"
            job.lease_owner = worker_id
            job.lease_expires_at = now_int + lease_seconds
            job.attempts += 1
            job.updated_at = now_int
            db.commit()
            db.refresh(job)
            return job

    def cancel_job(self, job_id: str) -> bool:
        with self.session_factory() as db:
            job = db.get(TechRefreshJob, job_id)
            if not job or job.status in {"SUCCEEDED", "CANCELED"}:
                return False
            job.status = "CANCELED"
            job.updated_at = int(time.time())
            db.commit()
            return True

    def queue_status(self) -> dict[str, int]:
        with self.session_factory() as db:
            jobs = db.scalars(select(TechRefreshJob)).all()
        counts: dict[str, int] = {}
        for j in jobs:
            counts[j.status] = counts.get(j.status, 0) + 1
        return counts


class KnowledgeIngestionWorker:
    """Deterministic, LLM-free worker executing durable refresh jobs."""

    def __init__(
        self,
        session_factory: Any,
        research_service: ResearchService,
    ) -> None:
        self.session_factory = session_factory
        self.research_service = research_service
        self.scheduler = KnowledgeRefreshScheduler(session_factory)
        self.llm_calls_made = 0

    def run_once(
        self,
        worker_id: str,
        *,
        kill_switch_fn: Callable[[], str] | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        if kill_switch_fn and kill_switch_fn() == "emergency_halt":
            return {"status": "BLOCKED", "reason": "Emergency halt active.", "llm_calls": 0}

        now_int = int(now_ts if now_ts is not None else time.time())
        job = self.scheduler.claim_next_job(worker_id, now_ts=now_int)
        if job is None:
            return {"status": "IDLE", "llm_calls": 0}

        with self.session_factory() as db:
            src = db.get(TechKnowledgeSource, job.source_id)
            jrow = db.get(TechRefreshJob, job.id)
            if src is None or jrow is None:
                return {"status": "FAILED", "job_id": job.id, "reason": "Missing source record.", "llm_calls": 0}

            allowed, reason = evaluate_source_policy(src)
            if not allowed:
                jrow.status = "BLOCKED"
                jrow.last_error = reason
                jrow.updated_at = now_int
                db.commit()
                return {"status": "BLOCKED", "job_id": job.id, "reason": reason, "llm_calls": 0}

            jrow.status = "RUNNING"
            src.last_attempted_at = now_int
            db.commit()

            try:
                resp = self.research_service.gateway.fetch(
                    src.canonical_url,
                    etag=src.etag,
                    last_modified=src.last_modified,
                )
                if resp.not_modified:
                    src.last_succeeded_at = now_int
                    src.freshness_status = "fresh"
                    src.last_error = None
                    jrow.status = "SUCCEEDED"
                    jrow.lease_owner = None
                    jrow.updated_at = now_int
                    db.commit()
                    return {"status": "SUCCEEDED", "outcome": "304_UNCHANGED", "job_id": job.id, "llm_calls": 0}

                doc = self.research_service.docs_provider.fetch(src.canonical_url) if not resp.body_text else None
                from foundation.v3.safe_fetch import extract_safe_document

                extracted = doc or extract_safe_document(
                    resp.body_text,
                    content_type=resp.content_type,
                    source_url=resp.final_url,
                    last_modified=resp.last_modified,
                )
                chunks = chunk_document_sections(extracted)
                excerpt = extracted.main_text[:1200]
                chash = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]

                if src.current_revision_hash == chash:
                    src.last_succeeded_at = now_int
                    src.etag = resp.etag or src.etag
                    src.last_modified = resp.last_modified or src.last_modified
                    src.freshness_status = "fresh"
                    src.last_error = None
                    jrow.status = "SUCCEEDED"
                    jrow.lease_owner = None
                    jrow.updated_at = now_int
                    db.commit()
                    return {"status": "SUCCEEDED", "outcome": "HASH_UNCHANGED", "job_id": job.id, "llm_calls": 0}

                ev_id = f"ev_{src.technology_id}_{chash[:8]}"
                ev = ResearchEvidenceRecord(
                    evidence_id=ev_id,
                    technology=src.technology_id,
                    source_id=src.id,
                    source_url=src.canonical_url,
                    canonical_url=extracted.canonical_url or src.canonical_url,
                    source_type=src.source_category,
                    trust_classification=src.authority,  # type: ignore[arg-type]
                    source_version=extracted.version_indicators[0] if extracted.version_indicators else None,
                    document_title=extracted.title,
                    relevant_heading=extracted.headings[0] if extracted.headings else "",
                    retrieved_at=float(now_int),
                    last_verified_at=float(now_int),
                    last_modified=resp.last_modified,
                    etag=resp.etag,
                    content_hash=chash,
                    excerpt=excerpt,
                    chunks=chunks,
                    freshness_ttl_seconds=FRESHNESS_TTL_BY_CATEGORY.get(src.source_category, 604800),
                    freshness_status="fresh",
                    provider_used="ingestion_worker",
                    retrieval_outcome="ok",
                    knowledge_state="VERIFIED_AT_RETRIEVAL",
                )
                self.research_service.store.add_evidence(ev)
                src.current_revision_hash = chash
                src.etag = resp.etag or src.etag
                src.last_modified = resp.last_modified or src.last_modified
                src.last_succeeded_at = now_int
                src.freshness_status = "fresh"
                src.last_error = None
                jrow.status = "SUCCEEDED"
                jrow.lease_owner = None
                jrow.updated_at = now_int
                db.commit()
                return {
                    "status": "SUCCEEDED",
                    "outcome": "NEW_REVISION_PERSISTED",
                    "job_id": job.id,
                    "evidence_id": ev_id,
                    "chunks_count": len(chunks),
                    "llm_calls": 0,
                }
            except SafeFetchError as exc:
                src.last_error = f"{exc.code}: {exc}"
                jrow.last_error = src.last_error
                jrow.lease_owner = None
                jrow.updated_at = now_int
                if exc.code == "RATE_LIMITED":
                    jrow.status = "RATE_LIMITED" if jrow.attempts >= jrow.max_attempts else "RETRY_SCHEDULED"
                    jrow.next_run_at = now_int + int(exc.retry_after or 30)
                elif jrow.attempts < jrow.max_attempts:
                    jrow.status = "RETRY_SCHEDULED"
                    jrow.next_run_at = now_int + (10 * jrow.attempts) + random.randint(1, 5)
                else:
                    jrow.status = "FAILED"
                db.commit()
                return {"status": jrow.status, "job_id": job.id, "error_code": exc.code, "llm_calls": 0}


def search_technology_knowledge(
    store: TechnologyKnowledgeStore,
    query: str,
    *,
    workspace_id: str | None = None,
    freshness: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Lexical + canonical taxonomy search over persisted technology evidence and chunks."""
    canon_info = resolve_canonical_technology(query)
    terms = [t for t in query.lower().replace("-", "_").split() if len(t) >= 2]
    scored: list[tuple[int, dict[str, Any]]] = []

    for tech_id in store.list_technologies():
        evs = store.find_evidence(tech_id, workspace_id=workspace_id)
        for ev in evs:
            if freshness and ev.freshness_status != freshness:
                continue
            score = 0
            reasons = []
            if tech_id == canon_info["canonical_id"]:
                score += 6
                reasons.append("canonical_taxonomy")
            blob = f"{tech_id} {ev.document_title} {ev.relevant_heading} {ev.excerpt}".lower()
            for t in terms:
                if t in tech_id:
                    score += 4
                    reasons.append(f"tech:{t}")
                elif t in blob:
                    score += 2
                    reasons.append(f"excerpt:{t}")
            if score > 0:
                scored.append((
                    score,
                    {
                        "technology": tech_id,
                        "evidence_id": ev.evidence_id,
                        "source_url": ev.source_url,
                        "source_version": ev.source_version,
                        "freshness_status": ev.freshness_status,
                        "knowledge_state": ev.knowledge_state,
                        "retrieval_method": "lexical_taxonomy_graph",
                        "score": score,
                        "reasons": sorted(set(reasons)),
                        "excerpt": ev.excerpt[:400],
                    },
                ))
    scored.sort(key=lambda item: (-item[0], item[1]["technology"]))
    return [item[1] for item in scored[:limit]]
