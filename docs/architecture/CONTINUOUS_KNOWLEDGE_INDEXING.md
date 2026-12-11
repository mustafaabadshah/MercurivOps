# Continuous Knowledge Indexing & Persistence (M39)

**Status:** Implemented (`foundation/store.py`, `foundation/v3/tech_knowledge.py`, `foundation/v3/continuous_knowledge.py`)

## 1. Persistent Architecture
M39 upgrades `TechnologyKnowledgeStore` to back directly onto SQLAlchemy (`TechKnowledgeEntry`, `TechKnowledgeSource`, `TechKnowledgeEvidence`, `TechKnowledgeEdge`, `TechRefreshJob`) in SQLite (local dev) and PostgreSQL (production). All seeded sources, retrieved evidence, section chunks, capability edges, and refresh jobs survive process restarts.

## 2. LLM-Free Ingestion & Conditional Revision Tracking
`KnowledgeRefreshScheduler` and `KnowledgeIngestionWorker` operate deterministically with **0 LLM calls**:
- Deduplicates active refresh jobs per `source_id` and recovers expired worker leases (`LEASED`/`RUNNING` with `lease_expires_at < now`).
- Enforces `evaluate_source_policy` (`policy_state == "enabled"`, `allowed_scope`, `auth_required=False`) and global `emergency_halt`.
- Sends `If-None-Match` (`ETag`) and `If-Modified-Since` headers via `SafeFetchGateway`; `304` or identical `content_hash` updates freshness without duplicating revisions.
- Splits changed content into section chunks (`chunk_document_sections`) without breaking code blocks and preserves historical evidence revisions.

## 3. Public vs Private Boundary
`TechKnowledgeEvidence.workspace_id` isolates workspace-private evidence (`workspace_id IS NOT NULL`) from public knowledge (`workspace_id IS NULL`) across all `find_evidence`, `get_evidence`, and `search_technology_knowledge` calls.
