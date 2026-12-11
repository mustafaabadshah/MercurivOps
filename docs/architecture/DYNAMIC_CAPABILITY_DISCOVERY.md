# Dynamic Capability Discovery (v3.1)

`UniversalCapabilityRegistry` (`foundation/v3/capability_registry.py`):
- `discover_compact`: Returns bounded compact summaries (`capability_id`, `technology`, `mechanism`, `maturity`, `mutates_state`, `risk_level`) filtered by `authorized_capabilities` and `revoked_capabilities`.
- `inspect_schema`: On-demand schema retrieval that rejects revoked or unauthorized capabilities.
- **Scalability:** Tested at 50, 250, and 1,000 synthetic capabilities in `artifacts/m51_1/capability_scalability_results.json`.
