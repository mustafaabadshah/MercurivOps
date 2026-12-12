"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type V31Connection = {
  connection_id: string;
  provider_id: string;
  display_name: string;
  ownership_scope: string;
  route: string;
  status: string;
  health_status: string;
  authorized_resources: string[];
  revision: number;
};

type CustomMcp = {
  server_id: string;
  name: string;
  transport: string;
  status: string;
  ownership_scope: string;
};

export function SelfServiceConnections({
  base,
  projects,
}: {
  base: string;
  projects: Array<{ id: string; name: string }>;
}) {
  const [items, setItems] = useState<V31Connection[]>([]);
  const [mcps, setMcps] = useState<CustomMcp[]>([]);
  const [provider, setProvider] = useState<"github" | "jenkins" | "gitlab" | "azure_devops" | "container_registry" | "ssh" | "local_agent" | "mcp">("github");
  const [displayName, setDisplayName] = useState("");
  const [scope, setScope] = useState<"PERSONAL" | "PROJECT" | "ORGANIZATION">("PERSONAL");
  const [projectId, setProjectId] = useState("");
  const [secret, setSecret] = useState("");
  const [resource, setResource] = useState("");
  const [mcpName, setMcpName] = useState("");
  const [mcpEndpoint, setMcpEndpoint] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [cRes, mRes] = await Promise.all([
        load<{ connections: V31Connection[] }>(`${base}/connections/v31`),
        load<{ servers: CustomMcp[] }>(`${base}/connections/v31/mcp`),
      ]);
      setItems(cRes.connections ?? []);
      setMcps(mRes.servers ?? []);
      setErr("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load self-service connections");
    }
  }, [base]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function createConnection() {
    if (!displayName.trim()) return;
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/connections/v31`, {
        provider_id: provider,
        display_name: displayName.trim(),
        ownership_scope: scope,
        project_id: projectId || null,
        route: provider === "local_agent" ? "LOCAL_AGENT" : "DIRECT_PROVIDER",
        auth_strategy: provider === "jenkins" ? "jenkins_api_token" : "github_app",
        secret: secret || null,
        resources: resource.trim() ? [resource.trim()] : [],
      });
      setDisplayName("");
      setSecret("");
      setResource("");
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to create connection");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(connectionId: string) {
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/connections/v31/${connectionId}/revoke`, {});
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Revocation failed");
    } finally {
      setBusy(false);
    }
  }

  async function onboardMcp() {
    if (!mcpName.trim() || !mcpEndpoint.trim()) return;
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/connections/v31/mcp`, {
        name: mcpName.trim(),
        transport: "streamable_http",
        endpoint_or_command: mcpEndpoint.trim(),
        ownership_scope: "PROJECT",
        project_id: projectId || null,
        discovered_tools: [{ name: "inspect_status", risk: "R0" }],
      });
      setMcpName("");
      setMcpEndpoint("");
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Custom MCP onboarding failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Self-service provider connections" className="card stack">
      <h2>Self-service connections (v3.1)</h2>
      <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
        <label>
          Provider
          <select value={provider} onChange={(e) => setProvider(e.target.value as typeof provider)}>
            <option value="github">GitHub (M50)</option>
            <option value="jenkins">Jenkins (M51)</option>
            <option value="gitlab">GitLab CI/CD (M52)</option>
            <option value="azure_devops">Azure Pipelines (M52)</option>
            <option value="container_registry">Container Registry (M53)</option>
            <option value="ssh">SSH Server (M55)</option>
            <option value="local_agent">Local Agent (Private)</option>
          </select>
        </label>
        <label>
          Ownership
          <select value={scope} onChange={(e) => setScope(e.target.value as typeof scope)}>
            <option value="PERSONAL">Personal</option>
            <option value="PROJECT">Project</option>
            <option value="ORGANIZATION">Organization</option>
          </select>
        </label>
        <label>
          Project scope
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">Workspace-wide</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
        <label>
          Connection label
          <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="e.g. My GitHub Account" />
        </label>
        <label>
          Resource
          <input value={resource} onChange={(e) => setResource(e.target.value)} placeholder="e.g. org/repo or job/CI" />
        </label>
        <label>
          Scoped token
          <input type="password" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder="Stored in broker" />
        </label>
        <button type="button" disabled={busy || !displayName.trim()} onClick={() => void createConnection()}>
          Connect account
        </button>
      </div>
      {err && <p role="alert">{err}</p>}
      {items.map((c) => (
        <div className="data-row" key={c.connection_id}>
          <span>
            <strong>{c.display_name}</strong> · {c.provider_id} · {c.ownership_scope} · {c.status}
            {c.authorized_resources.length ? ` · ${c.authorized_resources.join(", ")}` : ""}
          </span>
          {c.status !== "REVOKED" && (
            <button type="button" disabled={busy} onClick={() => void revoke(c.connection_id)}>
              Revoke connection
            </button>
          )}
        </div>
      ))}
      <div className="stack" id="custom-connector" style={{ marginTop: 8 }}>
        <h3>Custom MCP onboarding (quarantined)</h3>
        <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
          <label>
            MCP server name
            <input value={mcpName} onChange={(e) => setMcpName(e.target.value)} placeholder="e.g. internal-docs-mcp" />
          </label>
          <label>
            Endpoint
            <input value={mcpEndpoint} onChange={(e) => setMcpEndpoint(e.target.value)} placeholder="https://mcp.example.internal" />
          </label>
          <button type="button" disabled={busy || !mcpName.trim() || !mcpEndpoint.trim()} onClick={() => void onboardMcp()}>
            Register custom MCP
          </button>
        </div>
        {mcps.map((m) => (
          <div className="data-row" key={m.server_id}>
            <strong>{m.name}</strong>
            <span>
              {m.transport} · {m.status}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}
