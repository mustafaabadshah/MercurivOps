"use client";

import { FormEvent, useEffect, useState } from "react";

type ApiTokenItem = {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  revoked: boolean;
  created_at: number;
};

type McpItem = {
  id: string;
  name: string;
  endpoint: string;
  allowed_capabilities: string[];
  enabled: boolean;
};

type AdapterItem = {
  id: string;
  name: string;
  category: string;
  milestone: string;
  auth_strategy: string;
  operations: string[];
  status: string;
};

type Props = {
  workspaceId: string;
  base: string;
  owner: boolean;
  load: <T>(path: string) => Promise<T>;
  post: <T>(path: string, body: object) => Promise<T>;
};

export default function EcosystemPanel({ workspaceId, base, owner, load, post }: Props) {
  const [tokens, setTokens] = useState<ApiTokenItem[]>([]);
  const [newTokenSecret, setNewTokenSecret] = useState("");
  const [tokenName, setTokenName] = useState("");
  const [mcpList, setMcpList] = useState<McpItem[]>([]);
  const [mcpName, setMcpName] = useState("");
  const [mcpEndpoint, setMcpEndpoint] = useState("");
  const [adapters, setAdapters] = useState<AdapterItem[]>([]);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([
      owner ? load<ApiTokenItem[]>(`${base}/tokens`) : Promise.resolve([]),
      load<McpItem[]>(`${base}/mcp`),
      load<{ adapters: AdapterItem[] }>("/ecosystem/adapters"),
    ])
      .then(([t, m, a]) => {
        if (!active) return;
        setTokens(t);
        setMcpList(m);
        setAdapters(a.adapters);
      })
      .catch(err => {
        if (active) setNotice(err instanceof Error ? err.message : "Failed to load ecosystem data.");
      });
    return () => { active = false; };
  }, [base, owner, load]);

  async function createToken(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    setNewTokenSecret("");
    try {
      const created = await post<ApiTokenItem & { token: string }>(`${base}/tokens`, {
        name: tokenName.trim(),
        scopes: ["read", "chat", "evals"],
      });
      setNewTokenSecret(created.token);
      setTokens(prev => [created, ...prev]);
      setTokenName("");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to create API token.");
    } finally {
      setBusy(false);
    }
  }

  async function revokeToken(id: string) {
    setBusy(true);
    setNotice("");
    try {
      await post(`${base}/tokens/${id}/revoke`, {});
      setTokens(prev => prev.map(t => (t.id === id ? { ...t, revoked: true } : t)));
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to revoke token.");
    } finally {
      setBusy(false);
    }
  }

  async function addMcp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      const created = await post<McpItem>(`${base}/mcp`, {
        name: mcpName.trim(),
        endpoint: mcpEndpoint.trim(),
        capabilities: ["repository.read", "security.scan"],
      });
      setMcpList(prev => [created, ...prev]);
      setMcpName("");
      setMcpEndpoint("");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to register MCP integration.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      {notice && <div className="banner error">{notice}</div>}

      <div className="grid-2">
        <div className="card">
          <h2>Scoped API Tokens · CLI &amp; SDK (M32)</h2>
          <p className="muted">Issue workspace-scoped Bearer tokens for the MercurivOps CLI, Python SDK, and CI pipelines.</p>
          {owner && (
            <form onSubmit={createToken} className="stack" style={{ marginTop: 12 }}>
              <input required value={tokenName} onChange={e => setTokenName(e.target.value)} placeholder="ci-runner-token" />
              <button className="primary" disabled={busy}>Generate API Token</button>
            </form>
          )}
          {newTokenSecret && (
            <div className="banner" style={{ marginTop: 12 }}>
              <strong>Copy your token now (shown once):</strong>
              <div style={{ marginTop: 6 }}><code>{newTokenSecret}</code></div>
              <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>
                CLI example: <code>python cli/mercurivops.py --token {newTokenSecret} evals {workspaceId}</code>
              </div>
            </div>
          )}
          <div className="stack" style={{ marginTop: 12 }}>
            {tokens.map(t => (
              <div key={t.id} className="step-item">
                <span><strong>{t.name}</strong> · <code>{t.prefix}…</code></span>
                <div className="row">
                  <span className={`pill ${t.revoked ? "danger" : "success"}`}>
                    {t.revoked ? "revoked" : "active"}
                  </span>
                  {owner && !t.revoked && (
                    <button className="danger" disabled={busy} onClick={() => void revokeToken(t.id)}>Revoke</button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="card">
          <h2>MCP endpoint records</h2>
          <p className="muted">Saved endpoints are reference records. Set up reviewed MCP connectors in Connections.</p>
          {owner && (
            <form onSubmit={addMcp} className="stack" style={{ marginTop: 12 }}>
              <input required value={mcpName} onChange={e => setMcpName(e.target.value)} placeholder="internal-docs-mcp" />
              <input required value={mcpEndpoint} onChange={e => setMcpEndpoint(e.target.value)} placeholder="https://mcp.internal.example/sse" />
              <button className="primary" disabled={busy}>Save endpoint record</button>
            </form>
          )}
          <div className="stack" style={{ marginTop: 12 }}>
            {mcpList.map(m => (
              <div key={m.id} className="step-item">
                <div>
                  <strong>{m.name}</strong>
                  <div className="muted" style={{ fontSize: 12 }}>{m.endpoint}</div>
                </div>
                <span className="pill">{m.allowed_capabilities.join(", ")}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="card">
        <h2>Provider Extension SDK &amp; Ecosystem Adapters (M33, M35–M38)</h2>
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table>
            <thead>
              <tr>
                <th>Adapter</th>
                <th>Category</th>
                <th>Milestone</th>
                <th>Auth Strategy</th>
                <th>Operations</th>
              </tr>
            </thead>
            <tbody>
              {adapters.map(a => (
                <tr key={a.id}>
                  <td><strong>{a.name}</strong></td>
                  <td>{a.category}</td>
                  <td><span className="pill accent">{a.milestone}</span></td>
                  <td className="muted">{a.auth_strategy}</td>
                  <td><code>{a.operations.join(", ")}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
