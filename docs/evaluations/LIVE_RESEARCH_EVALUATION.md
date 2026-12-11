# Live Research Evaluation (M38)

**Test Suite:** `tests/test_m38_web_research.py` (`7 passed`)  
**Live Probe Artifacts:** `artifacts/m38/live_source_retrieval_results.json`, `release_metadata_results.json`, `package_metadata_results.json`, `security_advisory_results.json`, `compatibility_results.json`, `live_agent_research_results.json`

## 1. Deterministic Fixture & Security Evaluation (`7 / 7` Passed)
- M37 completeness disclosure & `lexical_ast_graph_hybrid` labeling
- SSRF URL/DNS-rebinding/IPv4-mapped IPv6/redirect/query-redaction protections
- Gateway redirect-to-private-IP, redirect loop, 1KB size truncation, disallowed binary content-type, XML XXE rejection
- Safe HTML extraction (`<script>`/`<nav>` stripped, `untrusted_external_data=True`, prompt-injection isolation)
- Cache lifecycle (`MISS_FETCHED`, `HIT_FRESH`, `HIT_304_REVALIDATED`, `STALE_FALLBACK`) and conflict resolution (`official` preferred, both preserved)
- GitHub `LATEST_STABLE` vs prerelease, PyPI/npm metadata, OSV advisory limitations, `packaging` Python compatibility check, `UNKNOWN` pricing preservation, `T0/T1` non-executable discovery, `sanitize_external_query`, fail-closed unconfigured search
- Deep Agents tools + emergency halt + `GET /workspaces/{ws}/research/providers`

## 2. Live External Endpoint Results
| Source | Target | Outcome | Observed Evidence |
| :--- | :--- | :--- | :--- |
| Official Docs | `github_actions` (`docs.github.com/en/actions`) | `PASS` | `MISS_FETCHED`, title `GitHub Actions documentation - GitHub Docs` |
| Official Docs | `jenkins` (`www.jenkins.io/doc/`) | `PASS` | `MISS_FETCHED` |
| GitHub REST API | `opentofu/opentofu` | `PASS` | `LATEST_STABLE` tag `v1.13.11` |
| PyPI JSON API | `fastapi` | `PASS` | `latest_version: 0.165.2`, `VERIFIED_COMPATIBLE` with `python:3.12-slim` |
| npm Registry API | `next` (`/latest`) | `PASS` | `latest_version: 16.5.0` |
| OSV API | `fastapi` (`PyPI`, `0.100.0`) | `PASS` | `1` advisory (`PYSEC-2024-38`, fixed `0.109.1`) |
| General Web Search | `configurable_web_search` | `NOT RUN` | No `TAVILY_API_KEY` / `BRAVE_SEARCH_API_KEY` / `SEARXNG_BASE_URL` configured; fails closed |
| Live Groq Scenario | `groq` / `openai/gpt-oss-120b` | `PARTIAL` | Hit `OpenAIRateLimitError` (`rate_limited: true`); checkpoint saved |
