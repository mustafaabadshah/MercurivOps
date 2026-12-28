"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Tracking = {
  state: string; url: string; detail: string;
  runs: { id: string; name: string; experiment: string; status: string; metrics: Record<string, number> }[];
  models: { name: string; version: number }[];
};

const stateText: Record<string, string> = {
  NOT_RUNNING: "Not running.", STARTING: "Starting…", RUNNING: "Running on this computer.",
  UNAVAILABLE: "Docker is not available.",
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
  return <div className="stack" data-testid="model-tracking">
    <p className="muted">MLflow keeps a record of training runs and model versions. It uses about half a gigabyte of memory.</p>
    <p role="status">{working === "start" ? "Starting MLflow. This can take a minute."
      : working === "example" ? "Training a small example model…"
        : status ? stateText[status.state] ?? status.state : "Checking…"}</p>
    {status?.detail && <p className="banner warn">{status.detail}</p>}
    {running && status.runs.length > 0 && <ul aria-label="Recent runs">{status.runs.map(run => <li key={run.id}>
      <strong>{run.name}</strong> in {run.experiment}: {run.status.toLowerCase()}
      {Object.entries(run.metrics).map(([key, value]) => `, ${key} ${value}`)}</li>)}</ul>}
    {running && status.models.length > 0 && <ul aria-label="Model versions">{status.models.map(model =>
      <li key={model.name}><strong>{model.name}</strong> version {model.version}</li>)}</ul>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {!running && <button type="button" className="primary" disabled={Boolean(working)}
        onClick={() => void act("start")}>Approve &amp; start</button>}
      {running && <>
        <a href={status.url} target="_blank" rel="noreferrer">Open MLflow</a>
        <button type="button" className="ghost" disabled={Boolean(working)}
          onClick={() => void act("example")}>Record an example model</button>
        <button type="button" className="ghost" disabled={Boolean(working)} onClick={() => void act("stop")}>Stop</button>
      </>}
    </div>
  </div>;
}
