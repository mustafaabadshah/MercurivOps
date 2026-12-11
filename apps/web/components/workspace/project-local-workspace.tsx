"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Grant = {
  id: string; device_id: string; device_name: string; folder: string; expires_at: number; permissions: string[];
};
type Preparation = { id: string; status: string; result: { reason?: string } };

export function ProjectLocalWorkspace({ base, project, onSnapshot }: { base: string; project: string; onSnapshot: () => void }) {
  const [grants, setGrants] = useState<Grant[]>([]);
  const [selected, setSelected] = useState("");
  const [operation, setOperation] = useState<{ id: string; device: string; kind: "create_exec_workspace" | "snapshot" }>();
  const [result, setResult] = useState<Preparation>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    load<Grant[]>(base + "/projects/" + encodeURIComponent(project) + "/directory-grants")
      .then(items => { if (current) setGrants(items); })
      .catch(failure => { if (current) setError(failureMessage(failure)); });
    return () => { current = false; };
  }, [base, project]);

  const selectedGrant = grants.find(item => item.id === selected);
  const awaitingResult = operation && (!result || ["QUEUED", "DISPATCHED"].includes(result.status));

  async function prepare(kind: "create_exec_workspace" | "snapshot") {
    const permission = kind === "snapshot" ? "READ_PROJECT" : "WRITE_EXECUTION_WORKSPACE";
    const grant = selectedGrant?.permissions.includes(permission) ? selectedGrant : undefined;
    if (!grant) return;
    setPending(true);
    setError("");
    setResult(undefined);
    setOperation(undefined);
    try {
      const device = base + "/devices/" + encodeURIComponent(grant.device_id);
      const created = await post<{ operation_id: string }>(device + "/operations", {
        operation_type: kind, grant_id: grant.id, payload: kind === "create_exec_workspace" ? { prefer_worktree: false } : {},
      });
      setOperation({ id: created.operation_id, device, kind });
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setPending(false); }
  }

  async function refresh() {
    if (!operation) return;
    setError("");
    try {
      const observed = await load<Preparation>(operation.device + "/operations/" + encodeURIComponent(operation.id));
      setResult(observed);
      if (operation.kind === "snapshot" && observed.status === "SUCCEEDED") onSnapshot();
    }
    catch (failure) { setError(failureMessage(failure)); }
  }

  return <section className="stack" aria-label="Local workspace preparation">
    <h3>Local Agent</h3>
    {error && <p role="alert">{error}</p>}
    {grants.length === 0 ? <p>No active directory grants for this project.</p> : <>
      <label>Approved directory
        <select value={selected} onChange={event => { setSelected(event.target.value); setOperation(undefined); setResult(undefined); }}>
          <option value="">Select an existing directory grant</option>
          {grants.map(grant => <option value={grant.id} key={grant.id}>
            {grant.folder} · {grant.device_name}
          </option>)}
        </select>
      </label>
      <div className="row">
        <button disabled={!selectedGrant?.permissions.includes("WRITE_EXECUTION_WORKSPACE") || pending || Boolean(awaitingResult)}
          onClick={() => void prepare("create_exec_workspace")}>Prepare disposable copy</button>
        <button disabled={!selectedGrant?.permissions.includes("READ_PROJECT") || pending || Boolean(awaitingResult)}
          onClick={() => void prepare("snapshot")}>Record local snapshot</button>
      </div>
    </>}
    {operation && <>
      <p role="status">{result?.status === "SUCCEEDED" ? operation.kind === "snapshot" ? "Local snapshot recorded" : "Disposable copy ready" :
        result ? "Preparation " + result.status.toLowerCase() : "Preparation queued"}</p>
      <p>Preparation ID <code>{operation.id}</code></p>
      {result?.result.reason && <p>{result.result.reason}</p>}
      {result?.status !== "SUCCEEDED" && <button onClick={() => void refresh()}>Refresh preparation</button>}
    </>}
  </section>;
}
