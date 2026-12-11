# Governed MCP integration

M41 adds a first-party stdio adapter to the universal connector SDK. A workspace owner selects the reviewed definition and an eligible indexed project in Connections. Provisioning performs a real MCP initialization and tool discovery. The existing connector settings store the workspace, project, connector version, active state and revision. Reconnect rotates the identity after revocation.

Deep Agents discovers the reviewed capability through its existing project connector offers. The shared gateway checks workspace and project scope, workspace control, connection identity, the typed request and the current indexed snapshot. The adapter sends the bounded manifest to the reviewed local server. The host verifies the returned requirement and hash independently, then rechecks current authorization before releasing the receipt.

The selected SDK is the compatible v1 maintenance release, pinned at 1.30.0 in the agent environment. The reviewed adapter accepts protocol revision 2025-11-25. The Streamable HTTP experiment exercises a fixed loopback fixture and the same review and verification path. Remote endpoint provisioning, MCP OAuth, stateless 2026 protocol behavior, external server installation and mutation dispatch remain unavailable. [Published specification](https://modelcontextprotocol.io/specification/2026-07-28) · [Python SDK maintenance documentation](https://py.sdk.modelcontextprotocol.io/v1/)

MCP receipts use the existing audit table, with an additive protected receipt field and conversation association. Ordinary audit views expose the receipt fingerprint. The conversation endpoint requires a matching current connector revision and snapshot before releasing the protected receipt. Chat and Executions render the receipt as plain data.

See the [reviewed connector contract](MCP_CONNECTOR_CONTRACT.md), [threat model](../security/MCP_THREAT_MODEL.md), and [connection runbook](../runbooks/MCP_CONNECTION_SETUP.md).
