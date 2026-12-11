# Research Evidence, Caching & Rate-Limit Strategy (M38)

**Status:** Implemented (`foundation/v3/tech_knowledge.py`, `foundation/v3/research_engine.py`, `foundation/agent_runtime/reliability.py`)

## 1. Versioned Evidence & Citations
Each retrieved artifact is stored as a `ResearchEvidenceRecord` with `evidence_id`, `source_url`, `canonical_url`, `trust_classification`, `source_version`, `retrieved_at`, `last_verified_at`, `content_hash`, `etag`, `last_modified`, `excerpt`, and `knowledge_state` (`VERIFIED_CURRENT`, `VERIFIED_AT_RETRIEVAL`, `CACHED_FRESH`, `STALE`, `CONFLICTING`, `UNVERIFIED`, `UNAVAILABLE`).

## 2. Category Freshness TTLs & Conditional Caching
- `security_advisory`: 6 hours
- `release_metadata` / `package_metadata`: 12 hours
- `pricing`: 24 hours
- `official_documentation`: 7 days
- Supports `HIT_FRESH`, `HIT_304_REVALIDATED` (`If-None-Match` / `If-Modified-Since`), `MISS_FETCHED`, and `STALE_FALLBACK` (explicitly flagged when live refresh fails).

## 3. Token Budgeting & Provider Rate-Limit Strategy
- `ResearchBudget` bounds `max_queries_per_task=4`, `max_documents=4`, `max_excerpt_chars=1200`, `max_duration_seconds=30.0`.
- Tool outputs sent to Deep Agents are compact JSON summaries (`<=600` char excerpts) rather than full web pages.
- `ProviderReliabilityController` enforces per-provider concurrency (`groq: 1`), `Retry-After` handling, bounded retries, and checkpoint pause on quota exhaustion.
