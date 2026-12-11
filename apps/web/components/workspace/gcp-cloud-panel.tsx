"use client";

import { type FormEvent, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Connection = { connection_id: string; display_name: string; status: string; provider_id: string; project_id: string };
type Grant = { connection_id: string; resource_id: string; permitted_operations: string[]; expires_at?: number | null };
type Inspection = { operation_id: string; evidence: {
  resource_path: string; kind: string; region: string | null; zone: string | null;
  status: string | null; machine_type: string | null; numeric_id: string | null;
  has_local_ssd: boolean; subnet_cidr: string | null;
} };

export function GcpCloudPanel({ base, projectId }: { base: string; projectId: string }) {
  const [connections, setConnections] = useState<Connection[]>([]);
  const [grants, setGrants] = useState<Grant[]>([]);
  const [selected, setSelected] = useState("");
  const [resource, setResource] = useState("");
  const [result, setResult] = useState<Inspection>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const endpoint = base + "/projects/" + encodeURIComponent(projectId) + "/gcp/connections";
  const connection = connections.find(item => item.connection_id === selected);
  const reviewedRegistration = grants.some(grant => grant.connection_id === selected &&
    grant.permitted_operations.includes("gcp.compute.instance.management.register") &&
    grant.resource_id.split(":").at(-1) === resource.trim().toLowerCase() &&
    (!grant.expires_at || grant.expires_at * 1000 > Date.now()));

  async function refresh() {
    const saved = await load<{ connections: Connection[]; grants: Grant[] }>(base + "/connections/v31");
    setConnections(saved.connections.filter(item => item.provider_id === "gcp" && item.project_id === projectId));
    setGrants(saved.grants);
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    setResult(undefined);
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
        setNotice(action === "grant" ? "GCP read granted." : "GCP read grant revoked.");
      }
    });
  }

  return <details className="mv-card stack" onToggle={event => {
    if (event.currentTarget.open) void run(refresh);
  }}>
    <summary>Google Cloud connections</summary>
    <form className="row" onSubmit={save}>
      <label>GCP connection name <input name="display_name" minLength={2} maxLength={80} required /></label>
      <label>Project ID <input name="project_id" required /></label>
      <label>Service account <input name="service_account" required /></label>
      <label>Federation audience <input name="audience" required /></label>
      <button disabled={busy}>Save GCP connection</button>
    </form>
    {connections.length > 0 && <label>Google Cloud connection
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
        })}>Verify GCP project</button>
        <button disabled={busy} onClick={() => void run(async () => {
          await post(base + "/connections/v31/" + selected + "/revoke");
          await refresh();
        })}>Revoke GCP connection</button>
      </div>}
      {connection.status === "CONNECTED" && <div className="row">
        <label>GCP resource path <input value={resource} disabled={busy} onChange={event => {
          setResource(event.target.value);
          setResult(undefined);
          setNotice("");
        }} /></label>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("grant")}>Grant GCP read</button>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("inspect")}>Inspect GCP resource</button>
        <button disabled={busy || !resource.trim()} onClick={() => resourceAction("revoke")}>Revoke GCP read grant</button>
        {reviewedRegistration && <button disabled={busy} onClick={() => void run(async () => {
          await post(endpoint + "/" + selected + "/management-registration", { resource_path: resource.trim() });
          setNotice("Reviewed GCP instance registered for management.");
        })}>Register reviewed instance</button>}
      </div>}
    </div>}
    {result && <dl>
      <dt>Resource</dt><dd>{result.evidence.kind}</dd>
      <dt>Path</dt><dd><code>{result.evidence.resource_path}</code></dd>
      {result.evidence.region && <><dt>Region</dt><dd>{result.evidence.region}</dd></>}
      {result.evidence.zone && <><dt>Zone</dt><dd>{result.evidence.zone}</dd></>}
      {result.evidence.status && <><dt>State</dt><dd>{result.evidence.status}</dd></>}
      {result.evidence.machine_type && <><dt>Machine type</dt><dd>{result.evidence.machine_type}</dd></>}
      {result.evidence.numeric_id && <><dt>Instance ID</dt><dd>{result.evidence.numeric_id}</dd></>}
      {result.evidence.has_local_ssd && <><dt>Local SSD</dt><dd>present</dd></>}
      {result.evidence.subnet_cidr && <><dt>CIDR</dt><dd>{result.evidence.subnet_cidr}</dd></>}
      <dt>Operation</dt><dd><code>{result.operation_id}</code></dd>
    </dl>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
