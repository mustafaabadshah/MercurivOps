"use client";

import { useEffect, useState } from "react";

type Repository = { id: string; name: string; commit: string | null; needs_index: boolean };
type Definition = { connector_id: string; name: string; description: string; operations: { name: string }[] };
type Inventory = { commit: string; indexed_files: number; coverage_partial: boolean; paths: string[] };
type Instance = {
  id: string;
  repository_id: string;
  repository_name: string;
  status: "active" | "revoked" | "reconnect_required";
  last_verified_at: number;
};

type Props = {
  base: string;
  repositories: Repository[];
  owner: boolean;
  load: <T>(path: string) => Promise<T>;
  post: <T>(path: string, body: object) => Promise<T>;
};

export default function ConnectorConnections({ base, repositories, owner, load, post }: Props) {
  const [catalog, setCatalog] = useState<Definition[]>([]);
  const [instances, setInstances] = useState<Instance[]>([]);
  const [selected, setSelected] = useState("");
  const [result, setResult] = useState<Inventory | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [operationError, setOperationError] = useState("");
  const [busy, setBusy] = useState(false);
  const repository = repositories.find(item => item.id === selected);
  const instance = instances.find(item => item.repository_id === selected);
  const targets = new Map(repositories.map(item => [item.id, item.name]));
  for (const item of instances) {
    if (!targets.has(item.repository_id)) targets.set(item.repository_id, item.repository_name);
  }
  const github = catalog.find(item => item.connector_id === "github");
  const visibleResult = instance?.status === "active" && result?.commit === repository?.commit
    && !repository?.needs_index ? result : null;
  const githubPath = base + "/connectors/github/" + encodeURIComponent(selected);
  const instancesPath = base + "/connectors/instances";

  useEffect(() => {
    let active = true;
    Promise.all([
      load<Definition[]>(base + "/connectors/catalog"),
      load<Instance[]>(instancesPath),
    ]).then(([rows, saved]) => {
      if (active) {
        setCatalog(rows);
        setInstances(saved);
      }
    }).catch(error => {
      if (active) setCatalogError(error instanceof Error ? error.message : "Connector catalog unavailable.");
    });
    return () => { active = false; };
  }, [base, instancesPath, load]);

  async function changeConnection(action: "connect" | "revoke") {
    if (!selected || busy) return;
    setBusy(true);
    setResult(null);
    setOperationError("");
    try {
      const saved = await post<Instance>(githubPath + "/" + action, {});
      setInstances(items => [...items.filter(item => item.id !== saved.id), saved]);
    } catch (error) {
      setOperationError(error instanceof Error ? error.message : "Connection update failed.");
    } finally {
      setBusy(false);
    }
  }

  async function readInventory() {
    if (instance?.status !== "active" || !repository || busy) return;
    setBusy(true);
    setResult(null);
    setOperationError("");
    try {
      setResult(await load<Inventory>(githubPath + "/inventory"));
      setInstances(await load<Instance[]>(instancesPath));
    } catch (error) {
      setOperationError(error instanceof Error ? error.message : "Inventory read failed.");
    } finally {
      setBusy(false);
    }
  }

  return <section className="card stack" aria-labelledby="connector-heading">
    <h2 id="connector-heading">Repository connections</h2>
    {catalogError && <p role="alert">{catalogError}</p>}
    {!catalogError && !github && <p role="status">Loading connector catalog…</p>}
    {github && <>
      <h3>{github.name}</h3>
      <p className="muted">{github.description}</p>
      {targets.size === 0 ? <p>Connect and index a repository from Projects &amp; Repositories to read its inventory.</p> :
        <>
          <label htmlFor="connector-repository">Repository</label>
          <select id="connector-repository" value={selected} disabled={busy} onChange={event => {
            setSelected(event.target.value);
            setResult(null);
            setOperationError("");
          }}>
            <option value="">Select a repository</option>
            {[...targets].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>
          {selected && <p role="status">{
            instance?.status === "active" ? `Access last verified ${new Date(instance.last_verified_at * 1000).toLocaleString()}`
              : instance?.status === "revoked" ? "Inventory connector revoked"
                : instance?.status === "reconnect_required" ? "Repository grant changed. Reconnect to continue."
                  : "Inventory connector inactive"
          }</p>}
          {instance?.status === "active" && repository && (repository.needs_index || !repository.commit)
            && <p>Refresh this repository’s index first.</p>}
          <div className="row">
            {owner && repository && instance?.status !== "active" && <button type="button" disabled={busy}
              onClick={() => void changeConnection("connect")}>{instance ? "Reconnect inventory" : "Enable inventory"}</button>}
            {instance?.status === "active" && <button type="button" disabled={busy || !repository?.commit || repository.needs_index}
              onClick={() => void readInventory()}>{github.operations[0]?.name ?? "Read inventory"}</button>}
            {owner && instance && instance.status !== "revoked" && <button type="button" disabled={busy}
              onClick={() => void changeConnection("revoke")}>Revoke inventory access</button>}
          </div>
        </>}
      {operationError && <p role="alert">{operationError}</p>}
      {visibleResult && <div role="status">
        <p>{visibleResult.indexed_files} indexed files at <code>{visibleResult.commit.slice(0, 12)}</code>
          {visibleResult.coverage_partial && " · Partial snapshot"}</p>
        {visibleResult.paths.length > 0 && <ul>{visibleResult.paths.map(path => <li key={path}><code>{path}</code></li>)}</ul>}
      </div>}
    </>}
  </section>;
}
