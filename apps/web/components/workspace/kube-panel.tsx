"use client";

import { type FormEvent, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Connection = { connection_id: string; display_name: string; status: string; provider_id: string; project_id: string };
type Grant = { connection_id: string; resource_id: string; permitted_operations: string[]; expires_at?: number | null };
type Inspection = { operation_id: string; evidence: {
  resource_path: string; kind: string; namespace: string; name: string; uid: string | null;
  resource_version: string | null; generation: number | null; observed_generation: number | null;
  replicas: number | null; ready_replicas: number | null; available_replicas: number | null;
  conditions: string[]; phase: string | null; restart_count: number | null; container_statuses: string[];
} };
type Diagnosis = { resource_path: string; uid: string | null; observed_evidence: string[];
  probable_cause: string | null; confidence: string; missing_evidence: string[];
  recommended_checks: string[]; corrective_action: string | null };

export function KubePanel({ base, projectId }: { base: string; projectId: string }) {
  const [connections, setConnections] = useState<Connection[]>([]);
  const [grants, setGrants] = useState<Grant[]>([]);
  const [selected, setSelected] = useState("");
  const [resource, setResource] = useState("");
  const [result, setResult] = useState<Inspection>();
  const [diagnosis, setDiagnosis] = useState<Diagnosis>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const endpoint = base + "/projects/" + encodeURIComponent(projectId) + "/kube/connections";
  const connection = connections.find(item => item.connection_id === selected);
  const reviewedRegistration = grants.some(grant => grant.connection_id === selected &&
    grant.permitted_operations.includes("kubernetes.workload.deployment.management.register") &&
    grant.resource_id.split(":").at(-1) === resource.trim().toLowerCase() &&
    (!grant.expires_at || grant.expires_at * 1000 > Date.now()));

  async function refresh() {
    const saved = await load<{ connections: Connection[]; grants: Grant[] }>(base + "/connections/v31");
    setConnections(saved.connections.filter(item => item.provider_id === "kubernetes" && item.project_id === projectId));
    setGrants(saved.grants);
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    setResult(undefined);
    setDiagnosis(undefined);
    try { await action(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    void run(async () => {
      const saved = await post<Connection>(endpoint, body);
      await refresh();
      setSelected(saved.connection_id);
    });
  }

  function resourceAction(action: "grant" | "inspect" | "revoke") {
    void run(async () => {
      const path = endpoint + "/" + selected + "/resources/" + action;
      const body = { resource_path: resource.trim() };
      if (action === "inspect") setResult(await post<Inspection>(path, body));
      else {
        await post(path, body);
        setNotice(action === "grant" ? "Kubernetes read granted." : "Kubernetes read grant revoked.");
      }
    });
  }

  return <details className="mv-card stack" onToggle={event => {
    if (event.currentTarget.open) void run(refresh);
  }}>
    <summary>Kubernetes connections</summary>
    <form className="row" onSubmit={save}>
      <label>Kubernetes connection name <input name="display_name" minLength={2} maxLength={80} required /></label>
      <label>Cluster ID <input name="cluster_id" required /></label>
      <label>API server <input name="api_server" placeholder="https://cluster.example.test" required /></label>
      <label>Namespace <input name="namespace" required /></label>
      <label>Credential reference <input name="credential_ref" required /></label>
      <button disabled={busy}>Save Kubernetes connection</button>
    </form>
    {connections.length > 0 && <label>Kubernetes connection
      <select disabled={busy} value={selected} onChange={event => {
        setSelected(event.target.value);
        setResource("");
        setResult(undefined);
        setNotice("");
        setError("");
      }}>
        <option value="">Select a connection</option>
        {connections.map(item => <option key={item.connection_id} value={item.connection_id}>{item.display_name}</option>)}
      </select>
    </label>}
    {connection && <div className="stack">
      <p>{connection.status.replaceAll("_", " ").toLowerCase()}</p>
      {connection.status !== "REVOKED" && <div className="row">
        <button disabled={busy} onClick={() => void run(async () => {
          await post(endpoint + "/" + selected + "/verify");
          await refresh();
        })}>Verify Kubernetes namespace</button>
        <button disabled={busy} onClick={() => void run(async () => {
          await post(base + "/connections/v31/" + selected + "/revoke");
          await refresh();
        })}>Revoke Kubernetes connection</button>
      </div>}
      {connection.status === "CONNECTED" && <div className="row">
        <label>Resource path <input value={resource} disabled={busy} onChange={event => {
          setResource(event.target.value);
          setResult(undefined);
          setNotice("");
        }} /></label>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("grant")}>Grant Kubernetes read</button>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("inspect")}>Inspect Kubernetes resource</button>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("revoke")}>Revoke Kubernetes read grant</button>
        <button disabled={busy || !resource.trim()} onClick={() => void run(async () => {
          const saved = await post<{ diagnosis: Diagnosis }>(endpoint + "/" + selected + "/diagnose", { resource_path: resource.trim() });
          setDiagnosis(saved.diagnosis);
        })}>Diagnose workload</button>
        {reviewedRegistration && <button disabled={busy} onClick={() => void run(async () => {
          await post(endpoint + "/" + selected + "/management-registration", { resource_path: resource.trim() });
          setNotice("Reviewed Kubernetes Deployment registered for management.");
        })}>Register reviewed Deployment</button>}
      </div>}
    </div>}
    {result && <dl>
      <dt>Resource</dt><dd>{result.evidence.kind}</dd>
      <dt>Namespace</dt><dd>{result.evidence.namespace}</dd>
      <dt>Name</dt><dd>{result.evidence.name}</dd>
      {result.evidence.uid && <><dt>UID</dt><dd><code>{result.evidence.uid}</code></dd></>}
      {result.evidence.generation !== null && <><dt>Generation</dt><dd>{result.evidence.generation} (observed {result.evidence.observed_generation})</dd></>}
      {result.evidence.replicas !== null && <><dt>Replicas</dt><dd>{result.evidence.ready_replicas}/{result.evidence.replicas} ready · {result.evidence.available_replicas} available</dd></>}
      {result.evidence.phase && <><dt>Phase</dt><dd>{result.evidence.phase}</dd></>}
      {result.evidence.restart_count !== null && <><dt>Restart count</dt><dd>{result.evidence.restart_count}</dd></>}
      {result.evidence.container_statuses.length > 0 && <><dt>Containers</dt><dd>{result.evidence.container_statuses.join(", ")}</dd></>}
      {result.evidence.conditions.length > 0 && <><dt>Conditions</dt><dd>{result.evidence.conditions.join(", ")}</dd></>}
      <dt>Operation</dt><dd><code>{result.operation_id}</code></dd>
    </dl>}
    {diagnosis && <dl>
      <dt>Diagnosis</dt><dd>{diagnosis.probable_cause ?? "No established cause"} ({diagnosis.confidence} confidence)</dd>
      {diagnosis.observed_evidence.length > 0 && <><dt>Observed evidence</dt><dd>{diagnosis.observed_evidence.join(" · ")}</dd></>}
      {diagnosis.missing_evidence.length > 0 && <><dt>Missing evidence</dt><dd>{diagnosis.missing_evidence.join(" · ")}</dd></>}
      {diagnosis.recommended_checks.length > 0 && <><dt>Recommended checks</dt><dd>{diagnosis.recommended_checks.join(" · ")}</dd></>}
      {diagnosis.corrective_action && <><dt>Corrective action</dt><dd>{diagnosis.corrective_action}</dd></>}
    </dl>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
