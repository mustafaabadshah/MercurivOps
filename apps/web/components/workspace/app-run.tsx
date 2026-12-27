"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post, WorkspaceApiError } from "../../lib/workspace-api";
import { AppServer } from "./app-server";

type RunState = { state: string; detail: string; commit?: string; url?: string; can_go_back?: boolean };
type Preview = { commit: string; branch: string; repository: string; has_dockerfile: boolean; warnings: string[] };

const stateText: Record<string, string> = {
  NOT_RUNNING: "Not running here yet.",
  BUILDING: "Building and starting. The first build can take several minutes.",
  HEALTHY: "Running and answering its health check.",
  UNHEALTHY: "Started, but not answering its health check.",
  STOPPED: "The app has stopped.",
  ROLLED_BACK: "The new version failed. The previous one is running again.",
  FAILED: "Could not run this version.",
  UNAVAILABLE: "Docker is not available.",
};

/** Runs the latest merged version here or on the owner's server, after they approve that exact commit. */
export function AppRun({ base, project, branch, server = false }: {
  base: string; project: string; branch: string; server?: boolean;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run${server ? "-server" : ""}`;
  const [absent, setAbsent] = useState(false);
  const [changes, setChanges] = useState(0);
  const serverChanged = useCallback(() => { setAbsent(false); setRun(null); setChanges(count => count + 1); }, []);
  const settings = server && <AppServer base={base} project={project} connected={!absent} onChange={serverChanged} />;
  const [run, setRun] = useState<RunState | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");

  const read = useCallback(async () => setRun(await load<RunState>(url)), [url]);
  useEffect(() => {
    read().catch(failure => {
      // No server yet: offer to set one up. A wrong setting is still shown.
      if (server && failure instanceof WorkspaceApiError && failure.message === "No server is connected yet.") setAbsent(true);
      else setError(failureMessage(failure));
    });
  }, [read, server, changes]);

  const building = run?.state === "BUILDING";
  // Followed while a version exists here, even when it is down, so a recovery shows without a reload.
  const started = Boolean(run?.commit);
  useEffect(() => {
    if (!building && !started) return;
    const timer = window.setInterval(() => { read().catch(failure => setError(failureMessage(failure))); },
      building ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [building, started, read]);

  async function act(action: () => Promise<void>) {
    if (working) return;
    setWorking(true); setError("");
    try { await action(); await read(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }

  const look = () => act(async () => setPreview(await load<Preview>(`${url}/preview`)));
  const approve = () => act(async () => {
    await post(`${url}/run`, { commit: preview!.commit });
    setPreview(null);
  });
  const goBack = () => act(async () => { await post(`${url}/go-back`, { commit: run!.commit }); });
  const stop = () => act(async () => { await post(`${url}/stop`, {}); });

  if (absent) return <div className="stack" data-testid="app-run-server"><strong>Put it on your server</strong>{settings}</div>;
  return <div className="stack" data-testid={server ? "app-run-server" : "app-run"}>
    <strong>{server ? "Put it on your server" : "Run it on this computer"}</strong>
    <small className="muted">Merge the pull request on GitHub first. This runs the latest <code>{branch}</code>.</small>
    {run && <p role="status">{stateText[run.state] ?? run.state}{run.commit ? ` Version ${run.commit.slice(0, 7)}.` : ""}</p>}
    {run?.detail && <p className="banner warn">{run.detail}</p>}
    {preview && <div className="stack">
      <p>Version <code>{preview.commit.slice(0, 7)}</code> of {preview.repository}, branch <code>{preview.branch}</code>.</p>
      {preview.has_dockerfile
        ? <p className="muted">Building runs this repository&apos;s own code in Docker{server ? " on your server, and anyone on the internet can open the app" : ""}. It gets none of your keys.</p>
        : <p className="banner warn">This version has no Dockerfile. Ask in chat to add one, then merge it.</p>}
      {preview.warnings.map(warning => <p key={warning} className="banner warn">{warning}</p>)}
    </div>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {preview?.has_dockerfile
        ? <button type="button" className="primary" disabled={working || building} onClick={() => void approve()}>{server ? "Approve & put online" : "Approve & run"}</button>
        : <button type="button" className="ghost" disabled={working || building} onClick={() => void look()}>Run this version</button>}
      {run?.url && <a href={run.url} target="_blank" rel="noreferrer">Open the app</a>}
      {run?.can_go_back && <button type="button" className="ghost" disabled={working} onClick={() => void goBack()}>Go back</button>}
      {run?.url && !building && <button type="button" className="ghost" disabled={working} onClick={() => void stop()}>Stop</button>}
    </div>
    {settings}
  </div>;
}
