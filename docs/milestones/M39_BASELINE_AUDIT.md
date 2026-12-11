# M39 Baseline Audit (Phase A)

- **Workspace:** `E:\MM Office\MercurivOps` (`master`, `git diff --check` exit `0`)
- **Interpreter:** `.\.venv-agent\Scripts\python.exe` (`Python 3.12.3`, `pip check` clean)
- **Host Memory:** `~7.64 GB` total (`8,008,680 KB`), `~0.59 GB` free (`601,812 KB`) — keep all persistence SQLite-compatible and worker execution lightweight & single-process/bounded.
- **Key M38 Gaps Identified for M39:**
  1. **Knowledge Persistence:** `TechnologyKnowledgeStore` (`foundation/v3/tech_knowledge.py`) currently stores `_records` and `_evidence` in process-local Python dicts only; nothing survives process restart.
  2. **SSRF DNS-Rebinding TOCTOU (`foundation/v3/safe_fetch.py`):** `validate_public_url` resolves DNS before calling `httpx.Client.stream(...)`, which resolves DNS a second time. We must pin/bind the validated destination IP at the transport/socket level while preserving TLS SNI & certificate verification!
  3. **Provider Reliability (`foundation/agent_runtime/reliability.py`):** `execute_with_guard` needs error-class separation (`AUTH_FAILURE`, `QUOTA_EXHAUSTED`, `TRANSIENT_RATE_LIMIT`, `INVALID_REQUEST`), provider cooldowns, and `max_accumulated_retry_seconds` so exhausted quotas return a recoverable checkpoint immediately instead of burning 4+ minutes.
  4. **Continuous Refresh & Worker:** No persistent refresh scheduler, source policy gate, section chunker, or LLM-free ingestion worker exists yet.
