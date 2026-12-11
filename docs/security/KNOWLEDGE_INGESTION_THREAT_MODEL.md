# Knowledge Ingestion Threat Model & Security Validation (M39)

**Status:** Active (`foundation/v3/safe_fetch.py`, `foundation/v3/continuous_knowledge.py`, `foundation/agent_runtime/reliability.py`)

## 1. Transport-Level SSRF & DNS-Rebinding Closure
`SafeFetchGateway` eliminates the M38 DNS-rebinding TOCTOU window via `_PinnedDNSNetworkBackend(httpcore.SyncBackend)`:
- `validate_public_url` validates scheme (`https` only), rejects embedded credentials, blocks local/metadata hostnames, and resolves public IPv4/IPv6/IPv4-mapped IPv6 addresses.
- `_PinnedDNSNetworkBackend.connect_tcp` connects directly to the already-validated public IP (`pinned_ips[host]`), while TLS SNI and X.509 hostname verification (`verify=True`) remain bound to the original hostname.
- Redirects are handled manually (`follow_redirects=False`, max `3` hops), re-validating every destination and stripping `Authorization` across origins.

## 2. Automated Worker & Data Isolation Controls
- **Source Policy Gate:** Disabled or quarantined sources (`policy_state != "enabled"`) and out-of-scope URLs are blocked before network I/O.
- **Emergency Halt:** `KnowledgeIngestionWorker.run_once` halts immediately when `kill_switch_fn() == "emergency_halt"`.
- **Workspace Isolation:** Private workspace evidence cannot be queried from other workspaces.
- **Interactive Revocation:** The workspace connection governs search, direct evidence lookup, and both legacy agent tools for stored evidence. Public-document research uses shared public sources. Administrative refresh and ingestion retain separate permissions.
- **Provider Reliability:** `ProviderReliabilityController` separates `QUOTA_EXHAUSTED`, `AUTH_FAILURE`, `INVALID_REQUEST`, and `TRANSIENT_RATE_LIMIT`, applying cooldowns (`120s` quota / `30s` transient) and capping accumulated retry wait at `15.0s`.
