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

type AutomationRule = {
  id: string;
  name: string;
  trigger_type: string;
  action: string;
  cooldown_seconds: number;
  max_attempts: number;
  enabled: boolean;
};

type Incident = {
  id: string;
  title: string;
  severity: string;
  source: string;
  status: string;
  remediation_plan: string;
  attempts: number;
};

type UsageData = {
  totals: Record<string, number>;
  events: { category: string; units: number; detail: string; recorded_at: number }[];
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

type LogAnalysis = {
  total_lines: number;
  error_count: number;
  warning_count: number;
  severity: string;
  root_cause: string;
  suggested_runbook: string;
  sample_errors: string[];
};

type SmokeResult = {
  url: string;
  status_code: number;
  latency_ms: number;
  verdict: string;
  error?: string;
};

type FinOpsReport = {
  total_usage_units: number;
  idle_staging_count: number;
  recommendations: string[];
};

type BackupVerify = {
  dialect: string;
  verdict: string;
  detail: string;
};

export function OperationsPanel({ base, owner, load, post }: Omit<Props, "repositoryId">) {
  const [automations, setAutomations] = useState<AutomationRule[]>([]);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [ruleName, setRuleName] = useState("");
  const [trigger, setTrigger] = useState("workflow_failed");
  const [action, setAction] = useState("ci_review");
  const [incTitle, setIncTitle] = useState("");
  const [incSeverity, setIncSeverity] = useState("MEDIUM");
  const [logInput, setLogInput] = useState("");
  const [logAnalysis, setLogAnalysis] = useState<LogAnalysis | null>(null);
  const [smokeUrl, setSmokeUrl] = useState("http://127.0.0.1:8100/api/v1/health");
  const [smokeResult, setSmokeResult] = useState<SmokeResult | null>(null);
  const [finops, setFinops] = useState<FinOpsReport | null>(null);
  const [backupResult, setBackupResult] = useState<BackupVerify | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([
      load<AutomationRule[]>(`${base}/automations`),
      load<Incident[]>(`${base}/incidents`),
      load<UsageData>(`${base}/usage`),
      load<FinOpsReport>(`${base}/finops/analyze`),
    ])
      .then(([a, i, u, f]) => {
        if (!active) return;
        setAutomations(a);
        setIncidents(i);
        setUsage(u);
        setFinops(f);
      })
      .catch(err => {
        if (active) setNotice(err instanceof Error ? err.message : "Failed to load operations.");
      });
    return () => { active = false; };
  }, [base, load]);

  async function addRule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      const created = await post<AutomationRule>(`${base}/automations`, {
        name: ruleName.trim(),
        trigger_type: trigger,
        action,
        cooldown_seconds: 900,
        max_attempts: 3,
      });
      setAutomations(prev => [created, ...prev]);
      setRuleName("");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to create automation.");
    } finally {
      setBusy(false);
    }
  }

  async function addIncident(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      const created = await post<Incident>(`${base}/incidents`, {
        title: incTitle.trim(),
        severity: incSeverity,
        source: "deployment_health",
      });
      setIncidents(prev => [created, ...prev]);
      setIncTitle("");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to record incident.");
    } finally {
      setBusy(false);
    }
  }

  async function runLogAnalysis(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!logInput.trim()) return;
    setBusy(true);
    setNotice("");
    try {
      const res = await post<LogAnalysis & { incident?: Incident | null }>(`${base}/operate/analyze-logs`, {
        logs: logInput,
        create_incident: true,
      });
      setLogAnalysis(res);
      if (res.incident) {
        setIncidents(await load<Incident[]>(`${base}/incidents`));
      }
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Log analysis failed.");
    } finally {
      setBusy(false);
    }
  }

  async function triggerRunbook(incidentId: string, runbook: string) {
    setBusy(true);
    setNotice("");
    try {
      const res = await post<{ status: string; attempts: number; summary: string }>(
        `${base}/incidents/${incidentId}/runbook`,
        { runbook },
      );
      setIncidents(prev =>
        prev.map(i => (i.id === incidentId ? { ...i, status: res.status, attempts: res.attempts, remediation_plan: res.summary } : i)),
      );
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Runbook execution failed.");
    } finally {
      setBusy(false);
    }
  }

  async function checkSmoke(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      setSmokeResult(await post<SmokeResult>(`${base}/operate/smoke-check`, { url: smokeUrl.trim() }));
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Smoke check failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      {notice && <div className="banner error">{notice}</div>}

      <div className="grid-2">
        <div className="card">
          <h2>Automation rules</h2>
          <p className="muted">Saved rule definitions with cooldown and retry limits.</p>
          {owner && (
            <form onSubmit={addRule} className="stack" style={{ marginTop: 12 }}>
              <input aria-label="Automation name" required value={ruleName} onChange={e => setRuleName(e.target.value)} placeholder="Nightly security audit" />
              <div className="grid-2">
                <select aria-label="Automation trigger" value={trigger} onChange={e => setTrigger(e.target.value)}>
                  <option value="schedule">Scheduled</option>
                  <option value="workflow_failed">Workflow failed</option>
                  <option value="deployment_failed">Deployment failed</option>
                  <option value="security_alert">Security alert</option>
                </select>
                <select aria-label="Automation action" value={action} onChange={e => setAction(e.target.value)}>
                  <option value="ci_review">CI Review</option>
                  <option value="security_audit">Security Audit</option>
                  <option value="readiness_audit">Readiness Audit</option>
                  <option value="health_check">Health Check</option>
                </select>
              </div>
              <button className="primary" disabled={busy}>Create automation</button>
            </form>
          )}
          <div className="stack" style={{ marginTop: 12 }}>
            {automations.map(a => (
              <div key={a.id} className="step-item">
                <span><strong>{a.name}</strong> · {a.trigger_type} → {a.action}</span>
                <span className="pill">{a.enabled ? "Enabled" : "Disabled"} · max {a.max_attempts} · {a.cooldown_seconds}s cooldown</span>
              </div>
            ))}
          </div>
        </div>

        <div className="card">
          <h2>Incidents &amp; Self-Healing Proposals (M22)</h2>
          <p className="muted">Policy-bounded remediation recommendations; destructive actions remain blocked.</p>
          <form onSubmit={addIncident} className="stack" style={{ marginTop: 12 }}>
            <input required value={incTitle} onChange={e => setIncTitle(e.target.value)} placeholder="Staging health check returning 503" />
            <select value={incSeverity} onChange={e => setIncSeverity(e.target.value)}>
              <option value="LOW">LOW</option>
              <option value="MEDIUM">MEDIUM</option>
              <option value="HIGH">HIGH</option>
              <option value="CRITICAL">CRITICAL</option>
            </select>
            <button className="primary" disabled={busy}>Record incident</button>
          </form>
          <div className="stack" style={{ marginTop: 12 }}>
            {incidents.map(inc => (
              <div key={inc.id} className="card" style={{ background: "var(--surface)", padding: 12 }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong>{inc.title}</strong>
                  <span className={`pill ${inc.severity === "CRITICAL" || inc.severity === "HIGH" ? "danger" : "warn"}`}>
                    {inc.severity}
                  </span>
                </div>
                <p className="muted" style={{ marginTop: 6 }}>{inc.remediation_plan}</p>
                {owner && (
                  <div className="row" style={{ marginTop: 8, justifyContent: "space-between" }}>
                    <span className="muted" style={{ fontSize: 12 }}>Status: {inc.status} · Attempts: {inc.attempts}/3</span>
                    <div className="row">
                      <button disabled={busy || inc.attempts >= 3} onClick={() => void triggerRunbook(inc.id, "collect_diagnostics")}>
                        Diagnostics
                      </button>
                      <button disabled={busy || inc.attempts >= 3} onClick={() => void triggerRunbook(inc.id, "rollback_to_previous")}>
                        Rollback
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <h2>Log Anomaly Analyzer &amp; Root Cause (OBS-02 / INC-02)</h2>
          <p className="muted">Paste service or CI logs to summarize errors, find the root cause, and auto-create an incident if needed.</p>
          <form onSubmit={runLogAnalysis} className="stack" style={{ marginTop: 12 }}>
            <textarea
              rows={3}
              required
              value={logInput}
              onChange={e => setLogInput(e.target.value)}
              placeholder="Paste logs here (e.g. ERROR: OOMKilled in worker pod)"
            />
            <button className="primary" disabled={busy}>Analyze Logs</button>
          </form>
          {logAnalysis && (
            <div className="card" style={{ background: "var(--surface)", padding: 12, marginTop: 12 }}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>Root Cause</strong>
                <span className={`pill ${logAnalysis.severity === "HIGH" ? "danger" : logAnalysis.severity === "MEDIUM" ? "warn" : "success"}`}>
                  {logAnalysis.error_count} errors · {logAnalysis.severity}
                </span>
              </div>
              <p style={{ marginTop: 6 }}>{logAnalysis.root_cause}</p>
              <span className="muted" style={{ fontSize: 12 }}>Suggested runbook: <code>{logAnalysis.suggested_runbook}</code></span>
            </div>
          )}
        </div>

        <div className="card">
          <h2>Post-Deploy Smoke Check (QA-02)</h2>
          <p className="muted">Verify a running endpoint returns HTTP 2xx/3xx and measure response latency.</p>
          <form onSubmit={checkSmoke} className="stack" style={{ marginTop: 12 }}>
            <input required value={smokeUrl} onChange={e => setSmokeUrl(e.target.value)} placeholder="http://127.0.0.1:8100/api/v1/health" />
            <button className="primary" disabled={busy}>Run Smoke Check</button>
          </form>
          {smokeResult && (
            <div className="step-item" style={{ marginTop: 12 }}>
              <span>HTTP {smokeResult.status_code} · {smokeResult.latency_ms} ms</span>
              <span className={`pill ${smokeResult.verdict === "PASS" ? "success" : "danger"}`}>{smokeResult.verdict}</span>
            </div>
          )}
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <div>
              <h2>FinOps &amp; Resource Optimization (FIN-01 / FIN-02)</h2>
              <p className="muted">Detect idle staging deployments, high replica counts, and token usage spikes.</p>
            </div>
            {finops && <span className="pill">{finops.idle_staging_count} idle staging</span>}
          </div>
          {finops ? (
            <ul className="step-list">
              {finops.recommendations.map((rec, idx) => (
                <li key={idx} className="step-item"><span>{rec}</span></li>
              ))}
            </ul>
          ) : (
            <p className="muted">Loading FinOps analysis…</p>
          )}
        </div>

        <div className="card">
          <div className="card-header">
            <div>
              <h2>Database Backup Verification (DB-01)</h2>
              <p className="muted">Snapshot and verify database restore integrity non-destructively.</p>
            </div>
            {owner && (
              <button
                className="primary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setNotice("");
                  try {
                    setBackupResult(await post<BackupVerify>(`${base}/database/verify-backup`, {}));
                  } catch (err) {
                    setNotice(err instanceof Error ? err.message : "Backup check failed.");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Verify Backup
              </button>
            )}
          </div>
          {backupResult ? (
            <div className="step-item">
              <span>{backupResult.detail}</span>
              <span className={`pill ${backupResult.verdict === "PASS" ? "success" : "warn"}`}>{backupResult.verdict}</span>
            </div>
          ) : (
            <p className="muted">Run a non-destructive backup &amp; integrity check.</p>
          )}
        </div>
      </div>

      <div className="card">
        <h2>Usage Metering (M24)</h2>
        {usage ? (
          <div className="grid-3" style={{ marginTop: 12 }}>
            {Object.entries(usage.totals).length === 0 ? (
              <p className="muted">No metered usage recorded in this workspace yet.</p>
            ) : (
              Object.entries(usage.totals).map(([cat, total]) => (
                <div key={cat} className="card" style={{ background: "var(--surface)" }}>
                  <span className="muted">{cat}</span>
                  <div className="stat-value">{total}</div>
                </div>
              ))
            )}
          </div>
        ) : (
          <p className="muted">Loading usage metrics…</p>
        )}
      </div>
    </div>
  );
}
