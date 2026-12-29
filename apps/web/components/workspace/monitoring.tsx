"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ToolRow } from "./tool-row";

type Status = {
  state: string; detail: string; dashboard: string; prometheus: string;
  apps: { name: string; up?: number; seconds?: number; memory?: number }[];
};

const stateText: Record<string, string> = {
  NOT_RUNNING: "Not running", STARTING: "Starting…", RUNNING: "Running", PARTLY: "Partly running",
  UNAVAILABLE: "Docker is off",
};

/** Prometheus and Grafana for the apps run from here. The owner approves start and stop. */
export function Monitoring({ base, project }: { base: string; project: string }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/monitoring`;
  const [status, setStatus] = useState<Status | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Status>(url)), [url]);
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read]);

  const running = status?.state === "RUNNING";
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => { read().catch(failure => setError(failureMessage(failure))); }, 15000);
    return () => window.clearInterval(timer);
  }, [running, read]);

  async function act(path: string) {
    setWorking(path); setError("");
    try { setStatus(await post<Status>(`${url}/${path}`, {})); }
    catch (failure) { setError(failureMessage(failure)); await read().catch(() => { /* the error is shown */ }); }
    finally { setWorking(""); }
  }

  const busy = Boolean(working);
  return <ToolRow testId="monitoring" logo="grafana" mark="PG" name="Prometheus and Grafana"
    about="Shows whether your app answers, how fast, and its memory use. Uses about 350 MB while on."
    state={working === "start" ? "Starting…" : status ? stateText[status.state] ?? status.state : "Checking…"}
    tone={running ? "success" : status?.state === "PARTLY" || status?.state === "UNAVAILABLE" ? "warn" : undefined}
    actions={<>
      {!running && <button type="button" className="primary" disabled={busy}
        onClick={() => void act("start")}>Approve &amp; start</button>}
      {running && <a href={status.dashboard} target="_blank" rel="noreferrer">Open charts (Grafana)</a>}
      {status?.prometheus && <a href={status.prometheus} target="_blank" rel="noreferrer">Open Prometheus</a>}
      {(running || status?.state === "PARTLY") && <button type="button" className="ghost" disabled={busy}
        onClick={() => void act("stop")}>Stop</button>}
    </>}>
    {Boolean(status?.detail || error || running) && <>
      {status?.detail && <p className="banner warn">{status.detail}</p>}
      {running && (status.apps.length === 0
        ? <p className="muted">No measurements yet. Run your app, then wait half a minute.</p>
        : <ul aria-label="Measurements">{status.apps.map(app => <li key={app.name}>
          <strong>{app.name}</strong>: {app.up === 1 ? "answering" : "not running or not answering"}
          {app.up === 1 && app.seconds !== undefined && `, responds in ${Math.round(app.seconds * 1000)} ms`}
          {app.memory !== undefined && `, uses ${Math.round(app.memory / 1048576)} MB`}</li>)}</ul>)}
      {error && <div className="error" role="alert">{error}</div>}
    </>}
  </ToolRow>;
}
