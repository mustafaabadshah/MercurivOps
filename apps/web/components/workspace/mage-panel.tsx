"use client";

import { type FormEvent, useState } from "react";
import { failureMessage } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";

type Connection = { connection_id: string; display_name: string; status: string; provider_id: string; project_id: string };
type Pipeline = { uuid: string | null; name: string | null };
type Proposal = { proposal_id: string; digest: string; pipeline_uuid: string };
type Receipt = {
  operation_id: string;
  pipeline_uuid: string;
  state: string;
  provider_run_id: string | null;
  verified: boolean;
  observed_state: string | null;
  unreconciled: boolean;
};

export function MagePanel({ base, projectId }: { base: string; projectId: string }) {
  const [connections, setConnections] = useState<Connection[]>([]);
  const [selected, setSelected] = useState("");
  const [pipelines, setPipelines] = useState<Pipeline[]>([]);
  const [pipeline, setPipeline] = useState("");
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [operations, setOperations] = useState<Receipt[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const projectBase = base + "/projects/" + encodeURIComponent(projectId) + "/mage";
  const endpoint = projectBase + "/connections";
  const executions = projectBase + "/executions";
  const connection = connections.find(item => item.connection_id === selected);

  async function refresh() {
    const saved = await webClient.get<{ connections: Connection[] }>(base + "/connections/v31");
    setConnections(saved.connections.filter(item => item.provider_id === "mage" && item.project_id === projectId));
    if (selected) await refreshOperations();
  }

  async function refreshOperations() {
    const res = await webClient.get<{ operations: Receipt[] }>(executions);
    setOperations(res.operations);
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    void run(async () => {
      const saved = await webClient.post<Connection>(endpoint, body);
      await refresh();
      setSelected(saved.connection_id);
    });
  }

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const variablesText = String(data.get("variables") || "").trim();
    void run(async () => {
      const variables = variablesText ? (JSON.parse(variablesText) as Record<string, string>) : {};
      const created = await webClient.post<Proposal>(executions, {
        connection_id: selected,
        pipeline_uuid: pipeline,
        schedule_id: String(data.get("schedule_id") || ""),
        variables,
      });
      setProposal(created);
      setNotice("Reviewed proposal prepared (approval required).");
    });
  }

  return <details className="mv-card stack" onToggle={event => {
    if (event.currentTarget.open) void run(refresh);
  }}>
    <summary>Mage connections</summary>
    <form className="row" onSubmit={save}>
      <label>Mage connection name <input name="display_name" minLength={2} maxLength={80} required /></label>
      <label>Mage API server <input name="api_server" placeholder="https://mage.example.test" required /></label>
      <label>Mage API key <input name="api_key" type="password" autoComplete="off" required /></label>
      <button disabled={busy}>Save Mage connection</button>
    </form>
    {connections.length > 0 && <label>Mage connection
      <select disabled={busy} value={selected} onChange={event => {
        setSelected(event.target.value); setPipelines([]); setPipeline(""); setProposal(null); setNotice(""); setError("");
      }}>
        <option value="">Select a connection</option>
        {connections.map(item => <option key={item.connection_id} value={item.connection_id}>{item.display_name}</option>)}
      </select>
    </label>}
    {connection && <div className="stack">
      <p>{connection.status.replaceAll("_", " ").toLowerCase()}</p>
      <ul>
        <li>mage.pipeline.list</li>
        <li>mage.pipeline.inspect</li>
        <li>mage.pipeline.runs.list</li>
      </ul>
      {connection.status !== "REVOKED" && <div className="row">
        <button disabled={busy} onClick={() => void run(async () => {
          await webClient.post(endpoint + "/" + selected + "/verify");
          const discovered = await webClient.get<{ pipelines: Pipeline[] }>(endpoint + "/" + selected + "/pipelines");
          setPipelines(discovered.pipelines);
          await refresh();
        })}>Verify Mage connection</button>
        <button disabled={busy} onClick={() => void run(async () => {
          await webClient.post(base + "/connections/v31/" + selected + "/revoke");
          await refresh();
        })}>Revoke Mage connection</button>
      </div>}
      {pipelines.length > 0 && <label>Pipeline
        <select disabled={busy} value={pipeline} onChange={event => { setPipeline(event.target.value); setProposal(null); }}>
          <option value="">Select a pipeline</option>
          {pipelines.map(item => <option key={String(item.uuid)} value={String(item.uuid)}>{item.name || item.uuid}</option>)}
        </select>
      </label>}
      {pipeline && <div className="row">
        <button disabled={busy} onClick={() => void run(async () => {
          await webClient.post(endpoint + "/" + selected + "/grants", {
            resource_id: pipeline,
            permitted_operations: ["mage.pipeline.inspect", "mage.pipeline.runs.list"],
          });
          setNotice("Read grant created.");
        })}>Grant inspection</button>
        <button disabled={busy} onClick={() => void run(async () => {
          await webClient.post(endpoint + "/" + selected + "/execution-grants", { pipeline_uuid: pipeline });
          setNotice("Execution grant created.");
        })}>Grant execution</button>
      </div>}
      {pipeline && <form className="row" onSubmit={prepare}>
        <label>Schedule ID <input name="schedule_id" pattern="[0-9]{1,20}" required /></label>
        <label>Variables (JSON, optional) <input name="variables" placeholder='{"window":"daily"}' /></label>
        <button disabled={busy}>Prepare reviewed run</button>
      </form>}
      {proposal && <div className="row">
        <button disabled={busy} onClick={() => void run(async () => {
          await webClient.post(executions + "/" + proposal.proposal_id + "/approve");
          setNotice("Owner approval recorded.");
        })}>Approve proposal</button>
        <form className="row" onSubmit={event => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          void run(async () => {
            const operationId = "op-" + Date.now().toString(36);
            await webClient.post(executions + "/" + proposal.proposal_id + "/enqueue", {
              operation_id: operationId,
              trigger_token: String(data.get("trigger_token") || ""),
            });
            setNotice("Enqueued for the governed worker.");
            await refreshOperations();
          });
        }}>
          <label>Mage trigger token <input name="trigger_token" type="password" autoComplete="off" required /></label>
          <button disabled={busy}>Enqueue operation</button>
        </form>
      </div>}
    </div>}
    {operations.length > 0 && <div className="stack">
      <p>Mage executions</p>
      <ul>
        {operations.map(item => <li key={item.operation_id}>
          {item.operation_id} · {item.pipeline_uuid} · {item.state.replaceAll("_", " ").toLowerCase()}
          {item.provider_run_id ? " · run " + item.provider_run_id : ""}
          {item.verified ? " · verified" : item.unreconciled ? " · reconciliation required" : ""}
        </li>)}
      </ul>
    </div>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
