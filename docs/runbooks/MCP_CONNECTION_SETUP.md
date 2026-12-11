# Connect the reviewed MCP manifest server

Use the MercurivOps agent environment with the pinned dependencies from `requirements-agent.txt`. In the rebuilt workspace, open **Connections** and select **Reviewed MCP project manifest**. Choose an indexed project containing a supported `pyproject.toml`. Open **Review MCP server and tool schema** to inspect the approved contract, then select **Connect project** and **Check health**.

Open that project's chat and request its declared Python runtime through the reviewed MCP connector. A successful read attaches a **Verified MCP read** receipt to the saved conversation. The receipt shows the actual source revision, manifest hash, protocol version, tool schema digest and audited operation ID.

Use **Revoke access** to remove the connection's current authorization. **Reconnect** repeats the reviewed server check and obtains a fresh connection identity. The historical MCP endpoint records under Settings serve as reference entries. Executable reviewed connectors are managed in Connections.
