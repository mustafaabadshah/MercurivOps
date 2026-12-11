# MercurivOps M41 execution report

**M41_PARTIAL_MCP_FOUNDATION** · **M42 remains gated**

## M40 entry gate

The starting baseline was 125 backend passes, one PostgreSQL skip and nine Edge passes. Sixteen focused M40 tests reconfirmed connector scope, credential rotation and revocation, command evidence, mutation approval and recovery. The historical MCP settings screen now labels its saved endpoints as reference records. The reviewed executable connector uses Connections. [M40 entry evidence](../../artifacts/m41/m40_residual_closure.json)

## Reviewed MCP read

The agent profile pins the official MCP Python SDK at 1.30.0. The approved protocol revision is 2025-11-25. The existing registry, project connection settings and read gateway handle authorization, provisioning, health and revision checks. The bundled subprocess is first-party code. Its source hash, server identity, version and exact tool schemas are checked before invocation. The host independently verifies the returned manifest hash and Python requirement against the authorized snapshot.

Actual stdio traffic and scripted Deep Agents exercised initialization, tool listing, schema inspection and invocation. Cross-workspace access and arbitrary arguments were rejected. Revocation withheld an in-flight result and persisted after application recreation. The real Edge workflow provisioned the connection, checked health, invoked the read in project chat and recovered the audited receipt after reload. [Stdio and runtime evidence](../../artifacts/m41/mcp_stdio_results.json) · [Browser evidence](../../artifacts/m41/mcp_browser_results.json) · [Saved receipt](../../artifacts/m41/ui/mcp-saved-receipt.png)

The controlled Streamable HTTP test uses a real loopback listener, the SDK session transport and the same reviewed operation and gateway. The fixture pins its destination, rejects missing authorization and shuts down the listener in the test. External connection policy and MCP OAuth remain open. [Controlled HTTP evidence](../../artifacts/m41/mcp_http_results.json) · [Compatibility](../../artifacts/m41/mcp_compatibility.json)

## Acceptance and remaining scope

The configured backend suite collected 130 tests. It passed 129 and skipped PostgreSQL because its test URL was unavailable. Edge passed four fixture tests and six FastAPI-integrated tests with one worker. Ruff, dependency checks, legacy syntax, TypeScript and the production build passed. The stdio and HTTP evidence files record measured read duration. Host memory measurement was unavailable.

The existing M40 Local Agent mutation approval and reconciliation paths remain covered by regression. M41 still requires a reviewed MCP mutation mapped to the shared exact approval and reconciliation lifecycle, plus independent effect verification and a controlled replay test. General remote MCP, arbitrary local server launch and production isolation remain unavailable or unverified as recorded in the blocker matrix.

The checkout remains on unborn master with no valid HEAD. The test scope uses disposable SQLite databases and trusted fixtures. The commercial roadmap and original internship requirements retain their acceptance criteria.

## Changed surfaces

- The [reviewed connector](../../foundation/v3/mcp_manifest_connector.py) and [bundled server](../../services/mcp_reviewed_manifest.py) extend the existing connector contracts and pinned agent dependencies.
- The [control plane](../../foundation/app.py) and [schema migration](../../foundation/store.py) retain verified reads through the existing audit records.
- The workspace Connections and Settings panels, [receipt view](../../apps/web/components/workspace/connector-receipts.tsx), and existing Edge harness expose and verify the reviewed workflow.

[Gate matrix](../../artifacts/m41/final_execution_summary.json) · [Regression](../../artifacts/m41/regression_results.json) · [External blockers](../../artifacts/m41/external_blockers.json)
