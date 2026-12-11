# Reviewed MCP connector contract

| Property | Reviewed project manifest |
| --- | --- |
| Connector identity | `mcp-reviewed-manifest` v1.0.0 |
| Protocol server | `mercurivops-reviewed-manifest` v1.0.0 |
| Operation | `mcp-reviewed-manifest.python.inspect` |
| Target | One eligible indexed GitHub project per workspace and connector |
| Permission | `project:read` |
| Policy | R0, L0, read-only |
| Project SDK input | Empty object. The host supplies only the project manifest for the reviewed wire request. |
| Wire schemas | Fixed object schemas with bounded fields. Exact discovery match is required for input and output. |
| Evidence | Verified Python requirement, manifest hash, source revision, server identity, protocol revision and schema digest |
| Authentication | MercurivOps workspace session. The local MCP server receives no workspace or provider token. |
| Maturity | T4 for the reviewed manifest adapter. |

The owner provisions the specific reviewed tool with the connector. A single-tool catalogue is required. An unexpected tool, page, protocol, server identity, server version or schema fails discovery. Unknown tool effects have no registered operation.

The existing M40 gateway continues to authorize and reconcile Local Agent patches. An MCP mutation requires its own reviewed intent mapping and effect verifier within that shared lifecycle. The M41 implementation currently exposes only the reviewed read. [Existing execution gateway](CONNECTOR_EXECUTION_GATEWAY.md)
