"use client";

import { FormEvent, useEffect, useState } from "react";

type CloudTarget = {
  id: string;
  label: string;
  managed_container_service: string;
  federated_auth: string;
  default_region: string;
  identity_hint: string;
};

type CloudConnection = {
  id: string;
  provider: string;
  name: string;
  auth_mode: string;
  identity_ref: string;
  region: string;
};

type Deployment = {
  id: string;
  environment: string;
  provider: string;
  target_service: string;
  artifact_ref: string;
  status: string;
  iac_preview: string;
};

type Props = {
  base: string;
  owner: boolean;
  repositoryId: string;
  load: <T>(path: string) => Promise<T>;
  post: <T>(path: string, body: object) => Promise<T>;
};

export function CloudPanel({ base, owner, repositoryId, load, post }: Props) {
  const [targets, setTargets] = useState<CloudTarget[]>([]);
  const [connections, setConnections] = useState<CloudConnection[]>([]);
  const [deployments, setDeployments] = useState<Deployment[]>([]);
  const [provider, setProvider] = useState("aws");
  const [name, setName] = useState("");
  const [identityRef, setIdentityRef] = useState("");
  const [region, setRegion] = useState("");
  const [connId, setConnId] = useState("");
  const [serviceName, setServiceName] = useState("api-service");
  const [artifactRef, setArtifactRef] = useState("ghcr.io/org/app:v1.0.0");
  const [environment, setEnvironment] = useState<"staging" | "production">("staging");
  const [notice, setNotice] = useState("");
  const [isError, setIsError] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([
      load<{ targets: CloudTarget[]; connections: CloudConnection[] }>(`${base}/cloud/connections`),
      load<Deployment[]>(`${base}/deployments`),
    ])
      .then(([cData, dData]) => {
        if (!active) return;
        setTargets(cData.targets);
        setConnections(cData.connections);
        setConnId(prev => prev || cData.connections[0]?.id || "");
        setDeployments(dData);
      })
      .catch(err => {
        if (active) {
          setIsError(true);
          setNotice(err instanceof Error ? err.message : "Failed to load cloud state.");
        }
      });
    return () => { active = false; };
  }, [base, load]);

  const selectedTarget = targets.find(t => t.id === provider);

  async function addConnection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    setIsError(false);
    try {
      const created = await post<CloudConnection>(`${base}/cloud/connections`, {
        provider,
        name: name.trim(),
        identity_ref: identityRef.trim(),
        region: region.trim(),
      });
      setConnections(prev => [created, ...prev]);
      setConnId(created.id);
      setName("");
      setIdentityRef("");
      setNotice(`Connected ${created.name} via ${created.auth_mode}.`);
    } catch (err) {
      setIsError(true);
      setNotice(err instanceof Error ? err.message : "Failed to connect cloud identity.");
    } finally {
      setBusy(false);
    }
  }

  async function planDeployment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!connId) return;
    setBusy(true);
    setNotice("");
    setIsError(false);
    try {
      const dep = await post<Deployment>(`${base}/deployments`, {
        cloud_connection_id: connId,
        repository_id: repositoryId || null,
        environment,
        service_name: serviceName.trim(),
        artifact_ref: artifactRef.trim(),
      });
      setDeployments(prev => [dep, ...prev]);
      setNotice(`OpenTofu plan staged for ${dep.target_service} (${dep.environment}).`);
    } catch (err) {
      setIsError(true);
      setNotice(err instanceof Error ? err.message : "Failed to create deployment plan.");
    } finally {
      setBusy(false);
    }
  }

  async function transition(id: string, action: "approve" | "cancel") {
    setBusy(true);
    setNotice("");
    setIsError(false);
    try {
      const res = await post<{ id: string; status: string }>(`${base}/deployments/${id}/${action}`, {});
      setDeployments(prev => prev.map(d => (d.id === id ? { ...d, status: res.status } : d)));
    } catch (err) {
      setIsError(true);
      setNotice(err instanceof Error ? err.message : "Deployment action failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      {notice && <div className={`banner ${isError ? "error" : ""}`} role="status">{notice}</div>}

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <div>
              <h2>Federated Cloud Connections (M14)</h2>
              <p className="muted">Connect AWS ECS/Fargate, Azure Container Apps, or GCP Cloud Run using short-lived federated identity.</p>
            </div>
          </div>
          {owner && (
            <form onSubmit={addConnection} className="stack">
              <div className="field">
                <label htmlFor="cloud-provider">Cloud Provider</label>
                <select id="cloud-provider" value={provider} onChange={e => setProvider(e.target.value)}>
                  {targets.map(t => (
                    <option key={t.id} value={t.id}>{t.label} · {t.managed_container_service}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="cloud-name">Connection Name</label>
                <input id="cloud-name" required value={name} onChange={e => setName(e.target.value)} placeholder="aws-staging-ecs" />
              </div>
              <div className="field">
                <label htmlFor="cloud-id">Federated Identity Ref ({selectedTarget?.federated_auth || "OIDC"})</label>
                <input
                  id="cloud-id"
                  required
                  value={identityRef}
                  onChange={e => setIdentityRef(e.target.value)}
                  placeholder={selectedTarget?.identity_hint || "Role ARN or Workload Identity ref"}
                />
              </div>
              <div className="field">
                <label htmlFor="cloud-region">Region</label>
                <input id="cloud-region" value={region} onChange={e => setRegion(e.target.value)} placeholder={selectedTarget?.default_region || "us-east-1"} />
              </div>
              <button className="primary" disabled={busy}>Connect federated cloud</button>
            </form>
          )}
        </div>

        <div className="card">
          <div className="card-header">
            <div>
              <h2>OpenTofu &amp; Managed-Container Deployment (M15–M19)</h2>
              <p className="muted">Generate OpenTofu previews and review deployment plans.</p>
            </div>
          </div>
          {connections.length === 0 ? (
            <p className="muted">Connect a federated cloud target on the left to stage an OpenTofu deployment.</p>
          ) : owner && (
            <form onSubmit={planDeployment} className="stack">
              <div className="field">
                <label htmlFor="dep-conn">Target Cloud Connection</label>
                <select id="dep-conn" value={connId} onChange={e => setConnId(e.target.value)}>
                  {connections.map(c => (
                    <option key={c.id} value={c.id}>{c.name} ({c.provider.toUpperCase()} · {c.region})</option>
                  ))}
                </select>
              </div>
              <div className="grid-2">
                <div className="field">
                  <label htmlFor="dep-env">Environment</label>
                  <select id="dep-env" value={environment} onChange={e => setEnvironment(e.target.value as "staging" | "production")}>
                    <option value="staging">Staging (R3)</option>
                    <option value="production">Production (R4 Gate)</option>
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="dep-svc">Service Name</label>
                  <input id="dep-svc" required value={serviceName} onChange={e => setServiceName(e.target.value)} />
                </div>
              </div>
              <div className="field">
                <label htmlFor="dep-img">Immutable Container Artifact</label>
                <input id="dep-img" required value={artifactRef} onChange={e => setArtifactRef(e.target.value)} />
              </div>
              <button className="primary" disabled={busy}>Generate OpenTofu Plan</button>
            </form>
          )}
        </div>
      </div>

      {deployments.length > 0 && (
        <div className="card">
          <h2>Staged &amp; Historical Deployments</h2>
          <div className="stack" style={{ marginTop: 12 }}>
            {deployments.map(dep => (
              <div key={dep.id} className="card" style={{ background: "var(--surface)", padding: 14 }}>
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                  <div>
                    <strong>{dep.target_service}</strong> · <span className="muted">{dep.environment}</span>
                    <div className="muted" style={{ fontSize: 12 }}>Artifact: <code>{dep.artifact_ref}</code></div>
                  </div>
                  <div className="row">
                    <span className={`pill ${dep.status === "rollback_unverified" ? "warn" : "accent"}`}>
                      {dep.status === "approved" ? "Plan approved" :
                        dep.status === "rollback_unverified" ? "Legacy rollback unverified" : dep.status.replaceAll("_", " ")}
                    </span>
                    {owner && dep.status === "awaiting_approval" && (
                      <button className="primary" disabled={busy} onClick={() => void transition(dep.id, "approve")}>
                        Approve
                      </button>
                    )}
                    {owner && ["awaiting_approval", "approved"].includes(dep.status) && (
                      <button disabled={busy} onClick={() => void transition(dep.id, "cancel")}>
                        Cancel plan
                      </button>
                    )}
                  </div>
                </div>
                <details>
                  <summary className="muted" style={{ cursor: "pointer", fontSize: 12.5 }}>OpenTofu HCL Preview</summary>
                  <pre style={{ marginTop: 8, padding: 10, borderRadius: 8, background: "var(--bg)", border: "1px solid var(--border)", overflowX: "auto" }}>
                    {dep.iac_preview}
                  </pre>
                </details>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
