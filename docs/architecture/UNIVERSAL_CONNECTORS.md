# Universal connectors · M40.3

The existing capability registry describes technologies and maturity. The M40 connector registry separately binds server-owned connector versions to typed operations and their handlers. The catalog exposes input and output JSON Schemas and operation metadata. Registration grants no workspace access.

The first adapter is GitHub snapshot inventory. Its target is an existing workspace repository ID. The API checks workspace membership, repository ownership and revocation, current GitHub grant, workspace control and index freshness. A single index query binds paths to the same commit. The handler returns bounded metadata and the API records its successful invocation in the existing audit log.

In **Connections**, workspace owners can select an existing GitHub repository and enable, revoke or reconnect its inventory connector. Enabling and reconnecting recheck the user's current GitHub App grant for the target installation. Successful inventory reads update the last-verified and last-success timestamps. Connection records store IDs and timestamps. Authentication still uses the existing GitHub App session.

| Path under the workspace API | Method | Purpose |
| --- | --- | --- |
| `/connectors/catalog` | GET | Discover built-in connector definitions and operation contracts |
| `/connectors/instances` | GET | List the caller's workspace connector instances and locally eligible capabilities |
| `/connectors/instances?include_all=true` | GET | List GitHub, Knowledge, and Local Agent instances with a common target and availability schema |
| `/connectors/instances/{connector_id}/{target_id}` | GET | Retrieve a workspace-visible connection in the common schema |
| `/connectors/instances/{connector_id}/{target_id}/{action}` | POST | Owner-only connect or revoke through the existing provider lifecycle |
| `/connectors/github/{repository_id}/connect` | POST | Enable or reauthorize inventory for the selected repository |
| `/connectors/github/{repository_id}/revoke` | POST | Revoke local inventory access and preserve the connection record |
| `/connectors/github/{repository_id}/inventory` | GET | Read inventoried paths for an authorized indexed repository |
| `/connectors/knowledge/connect` | POST | Enable or reconnect the workspace's stored knowledge search |
| `/connectors/knowledge/revoke` | POST | Revoke the workspace's stored knowledge search |
| `/connectors/local-agent/{device_id}/inventory` | GET | Read an enrolled device's inventory |
| `/connectors/local-agent/{device_id}/snapshot` | GET | Read recorded project paths under current directory consent |

The inventory read rechecks authorization on each request. An optimistic revision check blocks a result when its connector was revoked during the provider check. Local revocation leaves the GitHub App installation and other repository operations intact. Pre-M40 API clients can still read a repository with no connector record through the existing authorized route. Once a connector record exists, its revocation also governs that route.

The common view reports the target, version, connection status, local availability, and effective capabilities. GitHub uses the existing installation-backed instance. Knowledge search is enabled by default to preserve earlier workspaces, and owner changes persist as workspace settings. Local Agent instances derive from existing enrollment and directory grants. An expired enrollment requires reconnecting the agent through the existing enrollment flow.

Knowledge revocation covers interactive stored search, direct technology evidence lookup, and legacy agent tools for stored search and evidence graphs. Direct research uses public sources and shared public cache entries. Owner-triggered refresh and background ingestion have their own authorization and continue to preserve stored evidence.

The read path dispatches R0 operations. Deep Agents discovers eligible GitHub and Knowledge reads, and device inventory when the selected project has current consent for exactly one enrolled device. Local GitHub test evidence uses a fixture and the adapter remains T4. See the [gateway contract](CONNECTOR_EXECUTION_GATEWAY.md) for the Local Agent patch and its separate exact approval lifecycle.

## M40.6 reviewed project reads

First-party registration passes a typed project adapter to the existing registry. The adapter supplies its versioned definition, input and output models, configuration schema, supported snapshot check, handler, and verification hook. Its privileges come from workspace membership and the selected project. The supported registration profile is a workspace-session, internal-service read with `project:read`.

Owners provision one project target per connector per workspace using the common instance route. Settings and revocations persist in the existing workspace connector settings table. Reconnecting or changing configuration rotates the invocation identity. Invocation requires a current identity, an eligible indexed snapshot and exact operation schema.

The reviewed Project manifest adapter reads `project.requires-python` from a bounded, indexed `pyproject.toml` and records the file hash and source revision. The only core registration step is the application bootstrap. Deep Agents discovers up to six relevant offers, inspects one input schema on demand, and sends identity and arguments through the existing authorization gateway.

## M40.6.1 credentials, health and patch proposals

Reviewed project adapters can require a platform-managed workspace credential. The broker binds the reference to the workspace, provider, connector, project and read scope. It stores the encrypted value in the existing provider key storage. Rotation invalidates the previous connection identity. Provisioning rechecks the scoped credential and runs the adapter's verification hook.

The common instance health route runs authorized read-only probes and caches the observations with an expiry. GitHub checks a bounded provider grant page. Knowledge checks stored search access. Local Agent uses actual heartbeat freshness. Reviewed project connectors check their current snapshot and any required proof. Health evidence is separate from invocation authorization.

Deep Agents can discover the Local Agent patch as requiring owner approval. The SDK accepts its typed proposal in planning or execution modes and binds the connector identity and schema to the M40.5 digest. The established owner approval action remains the point that queues the patch. Repeating the SDK request returns the original operation or its verified result.

## M41 reviewed MCP reads

The same project connector registry, lifecycle and gateway support the reviewed stdio manifest inspector. The adapter verifies the server and wire schema before invoking it and stores protected conversation-linked receipts in the existing audit records. [MCP integration](MCP_INTEGRATION.md)
