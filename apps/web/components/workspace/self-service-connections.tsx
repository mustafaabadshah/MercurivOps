"use client";

import { useCallback, useEffect, useState } from "react";
import { load, loadDirectProviders, post } from "../../lib/workspace-api";
import type { DirectProviderMetadata } from "../../lib/workspace-api";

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
  only,
  hideMcp,
}: {
  base: string;
  projects: Array<{ id: string; name: string }>;
  only?: "mcp";
  hideMcp?: boolean;
}) {
  const [items, setItems] = useState<V31Connection[]>([]);
  const [mcps, setMcps] = useState<CustomMcp[]>([]);
  const [providers, setProviders] = useState<DirectProviderMetadata[]>([]);
  const [providersReady, setProvidersReady] = useState(false);
  const [providerError, setProviderError] = useState("");
  const [provider, setProvider] = useState("github");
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

  const loadProviders = useCallback(async () => {
    try {
      const list = await loadDirectProviders(base);
      setProviders(list);
      setProvidersReady(true);
      setProviderError("");
      setProvider((current) => (list.some((item) => item.provider_id === current) ? current : list[0]?.provider_id ?? ""));
    } catch (e) {
      setProviders([]);
      setProvidersReady(true);
      setProviderError(e instanceof Error ? e.message : "Failed to load provider metadata");
      setProvider("");
    }
  }, [base]);

  useEffect(() => {
    void refresh();
    void loadProviders();
  }, [refresh, loadProviders]);

  const selectedProvider = providers.find((item) => item.provider_id === provider) ?? providers[0];
  const secretRequiredMissing = Boolean(selectedProvider?.fields.secret.required && !secret.trim());
  const resourceRequiredMissing = Boolean(selectedProvider?.fields.resource.required && !resource.trim());

  async function createConnection() {
    if (!displayName.trim() || !selectedProvider || secretRequiredMissing || resourceRequiredMissing) return;
    setBusy(true);
    setErr("");
    try {
      const payload: Record<string, unknown> = {
        provider_id: selectedProvider.provider_id,
        display_name: displayName.trim(),
        ownership_scope: scope,
        project_id: projectId || null,
        route: selectedProvider.route,
        auth_strategy: selectedProvider.canonical_auth_strategy,
      };
      if (selectedProvider.fields.secret.supported) payload.secret = secret || null;
      if (selectedProvider.fields.resource.supported) payload.resources = resource.trim() ? [resource.trim()] : [];
      await post(`${base}/connections/v31`, payload);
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

  const customApp = (
      <div className="stack" id="custom-connector">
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
  );

  if (only === "mcp") return <div className="stack">{err && <p role="alert">{err}</p>}{customApp}</div>;

  return (
    <section aria-label="Self-service provider connections" className="card stack">
      <h2>Self-service connections (v3.1)</h2>
      <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
        <label>
          Provider
          <select value={provider} disabled={!providersReady || providers.length === 0}
            onChange={(e) => { setProvider(e.target.value); setResource(""); setSecret(""); }}>
            {providers.map((item) => (
              <option key={item.provider_id} value={item.provider_id}>
                {item.display_name} ({item.category})
              </option>
            ))}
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
        {selectedProvider?.fields.resource.supported && (
          <label>
            Resource
            <input value={resource} onChange={(e) => setResource(e.target.value)}
              placeholder={selectedProvider.fields.resource.placeholder || "e.g. org/repo or job/CI"} />
          </label>
        )}
        {selectedProvider?.fields.secret.supported && (
          <label>
            Scoped token
            <input type="password" value={secret} onChange={(e) => setSecret(e.target.value)}
              placeholder={selectedProvider.fields.secret.placeholder || "Stored in broker"} />
          </label>
        )}
        <button type="button"
          disabled={busy || !selectedProvider || !displayName.trim() || secretRequiredMissing || resourceRequiredMissing}
          onClick={() => void createConnection()}>
          Connect account
        </button>
      </div>
      {err && <p role="alert">{err}</p>}
      {providerError && <p role="alert">{providerError}</p>}
      {!providersReady && <p role="status">Loading provider options…</p>}
      {selectedProvider && <p className="muted">{selectedProvider.auth_hint}</p>}
      {selectedProvider?.provider_id === "ssh" && (
        <p className="muted" role="note">
          Legacy generic SSH API token only — does not configure a host key or password SSH connection.
          Use SSH remote engineering for private_key_brokered, device_local_key, or password_brokered.
        </p>
      )}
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
      {!hideMcp && customApp}
    </section>
  );
}
