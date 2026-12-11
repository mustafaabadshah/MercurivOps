# Pricing Source Policy

1. Authoritative pricing observations require reviewed `PricingSource` definitions with explicit `source_url`, `source_hash`, `freshness_state` (`FRESH` | `STALE` | `FIXTURE`), `tax_treatment`, and `evidence_classification`.
2. Live retrieval routes exclusively through `SafeFetchGateway` (`fetch_official_pricing_status`). When offline or unconfigured, retrieval returns `NOT RUN` without fabricating prices.
3. Stale prices (`freshness_state == "STALE"`) are excluded from verified totals unless explicitly requested and are never silently presented as current quotes.
4. Mixed currencies without a verified FX rate (`convert_currency`) raise `ValueError`.
5. No M47 tool or endpoint authorizes cloud provisioning, subscription changes, or financial spending.
