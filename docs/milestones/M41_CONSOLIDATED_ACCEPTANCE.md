# M41 Consolidated Acceptance (M41 + M41.1)

**Final Local M41 Verdict:** `M41_1_GOVERNED_LOCAL_MCP_INTEGRATION_VERIFIED`  
**M42 Gate:** `M42_READY_FOR_CONVERSATIONAL_REQUIREMENTS_AND_CONSTRAINTS`

- **M41 Read-Only Foundation (Codex):** Official `mcp==1.30.0`, protocol `2025-11-25`, reviewed stdio & controlled loopback HTTP reads, Deep Agents discovery, persistent receipts, and revocation (`PASS`).
- **M41.1 Governed Mutation Completion (Antigravity):** Reviewed bounded `apply_reviewed_manifest_change`, approval-required discovery (`REQUIRES_APPROVAL`), exact canonical approval digest, `ConnectorGateway.authorize_mcp_mutation`, `ConnectorOperation` durable journal, independent host-side disk/TOML verification, replay & conflict protection, lost-result & partial-effect reconciliation, and Edge Playwright UI acceptance (`PASS`, `132 passed, 1 skipped`, `11/11` Edge tests).
- **External Scope Boundaries Preserved:** General remote MCP, MCP OAuth, arbitrary third-party server launch, production sandbox isolation, hosted-model runs, and PostgreSQL remain explicitly unverified/restricted.
