# Web Research Threat Model & Security Validation (M38)

**Status:** Active (`foundation/v3/safe_fetch.py`, `foundation/v3/research_engine.py`)

## 1. Network & SSRF Controls (`SafeFetchGateway`)
- **HTTPS-Only Public Egress:** Rejects `http://`, `file://`, `javascript:`, embedded credentials, `localhost`, `.local`, `metadata.google.internal`, and non-public IPv4/IPv6/IPv4-mapped IPv6 (`::ffff:127.0.0.1`, `169.254.169.254`, `10/8`, `172.16/12`, `192.168/16`).
- **Redirect & Rebinding Protection:** `follow_redirects=False` with manual hop validation (max 3 hops), stripping `Authorization` on cross-origin redirects, and DNS re-resolution before every hop.
- **Bounded Responses & Content Safety:** `max_bytes=512_000`, `timeout=10.0`, `trust_env=False`, strict content-type allowlist, XML `<!DOCTYPE`/`<!ENTITY` XXE rejection, and query-parameter secret redaction.

## 2. Untrusted Content & Prompt-Injection Isolation
- Extracted HTML/text/JSON documents strip `<script>`, `<style>`, `<nav>`, `<footer>`, `<iframe>` and carry `untrusted_external_data=True`.
- External text cannot invoke tools, alter permissions, or install discovered technologies (`discover_technology` assigns `T0`/`T1` only with `executable=False`).
- `sanitize_external_query` scrubs API keys (`gsk_`, `ghp_`, `sk-`, `AKIA`), emails, and local filesystem paths before external search queries.
