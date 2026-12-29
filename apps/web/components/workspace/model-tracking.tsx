"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ToolRow } from "./tool-row";

type Tracking = {
  state: string; url: string; detail: string;
  runs: { id: string; name: string; experiment: string; status: string; metrics: Record<string, number> }[];
  models: { name: string; version: number }[];
};

const stateText: Record<string, string> = {
  NOT_RUNNING: "Not running", STARTING: "Starting…", RUNNING: "Running", UNAVAILABLE: "Docker is off",
};

/** MLflow: experiments and model versions. The owner approves each change. */
export function ModelTracking({ base, project }: { base: string; project: string }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/model-tracking`;
  const [status, setStatus] = useState<Tracking | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Tracking>(url)), [url]);
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read]);

  async function act(path: string) {
    setWorking(path); setError("");
    try { setStatus(await post<Tracking>(`${url}/${path}`, {})); }
    catch (failure) { setError(failureMessage(failure)); await read().catch(() => { /* the error is shown */ }); }
    finally { setWorking(""); }
  }

  const running = status?.state === "RUNNING";
  const busy = Boolean(working);
  const details = Boolean(status?.detail || error || (running && (status.runs.length || status.models.length)));
  return <ToolRow testId="model-tracking" logo="mlflow" mark="ML" name="MLflow"
    about="Keeps your training runs and model versions. Uses about 500 MB of memory while on."
    state={working === "start" ? "Starting…" : working === "example" ? "Training…"
      : status ? stateText[status.state] ?? status.state : "Checking…"}
    tone={running ? "success" : status?.state === "UNAVAILABLE" ? "warn" : undefined}
    actions={running ? <>
      <a href={status.url} target="_blank" rel="noreferrer">Open MLflow</a>
      <button type="button" className="ghost" disabled={busy}
        onClick={() => void act("example")}>Record an example model</button>
      <button type="button" className="ghost" disabled={busy} onClick={() => void act("stop")}>Stop</button>
    </> : <button type="button" className="primary" disabled={busy}
      onClick={() => void act("start")}>Approve &amp; start</button>}>
    {details && <>
      {status?.detail && <p className="banner warn">{status.detail}</p>}
      {running && status.runs.length > 0 && <ul aria-label="Recent runs">{status.runs.filter((run, index) => status.runs.findIndex(one => one.name === run.name) === index).map(run => <li key={run.id}>
        <strong>{run.name}</strong> in {run.experiment}: {run.status.toLowerCase()}
        {Object.entries(run.metrics).map(([key, value]) => `, ${key} ${value}`)}</li>)}</ul>}
      {running && status.models.length > 0 && <ul aria-label="Model versions">{status.models.map(model =>
        <li key={model.name}><strong>{model.name}</strong> version {model.version}</li>)}</ul>}
      {error && <div className="error" role="alert">{error}</div>}
    </>}
  </ToolRow>;
}
