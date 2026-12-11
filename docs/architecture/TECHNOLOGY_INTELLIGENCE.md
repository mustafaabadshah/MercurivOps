# Technology Intelligence & Live Research (M38)

**Status:** Implemented (`foundation/v3/research_engine.py`, `foundation/v3/tech_knowledge.py`, `foundation/v3/safe_fetch.py`)

## 1. Purpose
M38 equips MercurivOps with live, source-backed engineering research integrated directly into `MercurivOpsAgentRuntime` and `TechnologyKnowledgeStore`, so recommendations rely on verified official documentation, release metadata, package constraints, and advisories rather than stale model pretraining alone.

## 2. Knowledge Distinctions
- **Model Knowledge:** Pretrained LLM knowledge (not treated as authoritative for current versions/pricing).
- **Cached Verified Knowledge:** `CACHED_FRESH` or `VERIFIED_CURRENT` entries in `TechnologyKnowledgeStore` within category TTLs.
- **Newly Retrieved Information:** `VERIFIED_AT_RETRIEVAL` records captured via `SafeFetchGateway` with SHA-256 content hashes and timestamps.
- **Stale / Conflicting / Unavailable:** Disclosed explicitly (`STALE_FALLBACK`, `CONFLICTING`, `UNKNOWN`) without fabricating certainty.

## 3. Research & Browser Separation
M38 executes read-only HTTP/API retrieval via `SafeFetchGateway` + stdlib HTML/JSON/XML extraction without headless browsers or JavaScript execution. Interactive authenticated browser workflows remain isolated to future browser milestones (M67/M68).
