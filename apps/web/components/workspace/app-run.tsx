"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post, WorkspaceApiError } from "../../lib/workspace-api";
import { AppServer } from "./app-server";
import { TerraformApp } from "./terraform-app";

type RunState = { state: string; detail: string; commit?: string; url?: string; can_go_back?: boolean; terraform?: boolean };
type Scan = {
  tools: { name: string; ran: boolean; detail: string }[];
  findings: { tool: string; severity: string; title: string; file: string; line: number }[];
  total: number; files: number;
};
type Preview = { commit: string; branch: string; repository: string; has_dockerfile: boolean; warnings: string[] };

const stateText: Record<string, string> = {
  NOT_RUNNING: "Not running here yet.",
  BUILDING: "Building and starting. The first build can take several minutes.",
  HEALTHY: "Running and answering its health check.",
  UNHEALTHY: "Started, but not answering its health check.",
  STOPPED: "The app has stopped.",
  ROLLED_BACK: "The new version failed. The previous one is running again.",
  FAILED: "Could not run this version.",
  UNAVAILABLE: "Docker is not available. Start Docker Desktop; this updates by itself.",
};

/** What the checks found. A tool that did not run is said so, never counted as clean. */
function ScanResult({ scan }: { scan: Scan }) {
  const ran = scan.tools.filter(tool => tool.ran).map(tool => tool.name).join(" and ");
  return <div className="stack" data-testid="security-check">
    {scan.tools.filter(tool => !tool.ran).map(tool =>
      <p key={tool.name} className="banner warn">{tool.name} did not run. {tool.detail}</p>)}
    {ran && <p role="status">{ran} checked {scan.files} files: {scan.total === 0 ? "nothing found."
      : `${scan.total} problem${scan.total === 1 ? "" : "s"} found.`}</p>}
    {scan.findings.length > 0 && <details open={scan.findings.length <= 5}>
      <summary>Show the problems</summary>
      <ul>{scan.findings.map((item, index) => <li key={index}>
        <strong>{item.severity}</strong> {item.title} <code>{item.file}{item.line ? `:${item.line}` : ""}</code></li>)}</ul>
    </details>}
    {scan.total > scan.findings.length && <p className="muted">The {scan.findings.length} most serious are shown.</p>}
  </div>;
}

/** Links to the charts and model records, shown only for the tools that are running now. */
function ToolLinks({ base, project }: { base: string; project: string }) {
  const [links, setLinks] = useState<{ label: string; href: string }[]>([]);
  const [recording, setRecording] = useState(false);
  const [recorded, setRecorded] = useState("");
  async function record() {
    setRecording(true); setRecorded("");
    try {
      const done = await post<{ name: string; version: number; accuracy: number; already: boolean }>(
        `${base}/projects/${encodeURIComponent(project)}/model-tracking/record`, {});
      setRecorded(`${done.already ? "Already recorded" : "Recorded"}: ${done.name} version ${done.version}, accuracy ${done.accuracy}.`);
    } catch (failure) { setRecorded(failureMessage(failure)); }
    finally { setRecording(false); }
  }
  useEffect(() => {
    let live = true;
    const root = `${base}/projects/${encodeURIComponent(project)}`;
    const read = async () => {
      const [watch, records] = await Promise.all([
        load<{ state: string; dashboard: string; prometheus: string }>(`${root}/monitoring`).catch(() => null),
        load<{ state: string; url: string }>(`${root}/model-tracking`).catch(() => null),
      ]);
      if (!live) return;
      setLinks([
        ...(watch?.state === "RUNNING" ? [{ label: "Charts (Grafana)", href: watch.dashboard },
          { label: "Prometheus", href: watch.prometheus }] : []),
        ...(records?.state === "RUNNING" ? [{ label: "Model records (MLflow)", href: records.url }] : []),
      ]);
    };
    void read();
    const timer = window.setInterval(() => void read(), 30000);
    return () => { live = false; window.clearInterval(timer); };
  }, [base, project]);
  if (!links.length) return null;
  return <>
    <p className="row" aria-label="Watch this app">Watch it: {links.map(link =>
      <a key={link.href} href={link.href} target="_blank" rel="noreferrer">{link.label}</a>)}
      {links.some(link => link.label.includes("MLflow")) && <button type="button" className="ghost"
        disabled={recording} onClick={() => void record()}>{recording ? "Recording…" : "Approve & record model"}</button>}</p>
    {recorded && <p role="status">{recorded}</p>}
  </>;
}

/** Runs the latest merged version here or on the owner's server, after they approve that exact commit. */
export function AppRun({ base, project, branch, server = false, ask = false, terraform = false, quiet = "", onState }: {
  base: string; project: string; branch: string; server?: boolean; ask?: boolean; terraform?: boolean; quiet?: string; onState?: (state: string, commit: string, byTerraform: boolean) => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run${server ? "-server" : ""}`;
  const [absent, setAbsent] = useState(false);
  const [changes, setChanges] = useState(0);
  const serverChanged = useCallback(() => { setAbsent(false); setRun(null); setChanges(count => count + 1); }, []);
  const settings = server && <AppServer base={base} project={project} connected={!absent} onChange={serverChanged} />;
  const [run, setRun] = useState<RunState | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [working, setWorking] = useState(false);
  const [scan, setScan] = useState<Scan | null>(null);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState("");

  const read = useCallback(async () => setRun(await load<RunState>(url)), [url]);
  useEffect(() => {
    read().catch(failure => {
      // No server yet: offer to set one up. A wrong setting is still shown.
      if (server && failure instanceof WorkspaceApiError && failure.message === "No server is connected yet.") setAbsent(true);
      else setError(failureMessage(failure));
    });
  }, [read, server, changes]);

  const state = run?.state;
  const commit = run?.commit ?? "";
  const building = run?.state === "BUILDING";
  // One owner per app: what Terraform runs is changed and removed only with Terraform.
  const byTerraform = !server && (terraform || Boolean(run?.terraform));
  const terraformRuns = Boolean(run?.terraform);
  useEffect(() => { if (state) onState?.(state, commit, terraformRuns); }, [state, commit, terraformRuns]); // eslint-disable-line react-hooks/exhaustive-deps
  // Followed always: the app may be started from another box, or recover, without this one being told.
  const started = Boolean(run?.commit) || run?.state === "UNAVAILABLE";
  useEffect(() => {
    const timer = window.setInterval(() => { read().catch(failure => setError(failureMessage(failure))); },
      building ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [building, read]);

  async function act(action: () => Promise<void>) {
    if (working) return;
    setWorking(true); setError("");
    try { await action(); await read(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }

  const look = () => act(async () => { setScan(null); setPreview(await load<Preview>(`${url}/preview`)); });
  const check = () => act(async () => {
    setScanning(true); setScan(null);
    try { setScan(await post<Scan>(`${url}/scan`, { commit: preview!.commit })); }
    finally { setScanning(false); }
  });
  // Asked for in chat: show the version waiting for approval straight away.
  useEffect(() => {
    if (!ask) return;
    load<Preview>(`${url}/preview`).then(setPreview).catch(failure => setError(failureMessage(failure)));
  }, [ask, url]);
  // Nothing to approve when the version on offer is the one already answering.
  const offered = preview && !(run?.state === "HEALTHY" && run.commit === preview.commit) ? preview : null;
  const approve = () => act(async () => {
    await post(`${url}/run`, { commit: preview!.commit });
    setPreview(null);
  });
  const goBack = () => act(async () => { await post(`${url}/go-back`, { commit: run!.commit }); });
  const stop = () => act(async () => { await post(`${url}/stop`, {}); });

  if (absent) return <div className="stack" data-testid="app-run-server"><strong>Put it on your server</strong>{settings}</div>;
  return <div className="stack" data-testid={server ? "app-run-server" : "app-run"}>
    <strong>{server ? "Put it on your server" : byTerraform ? "Run it with Terraform" : "Run it on this computer"}</strong>
    <small className="muted">This runs the latest merged code{branch && <> on <code>{branch}</code></>}.</small>
    {run && <p role="status">{building && <span className="spinner" aria-hidden="true" />}
      {stateText[run.state] ?? run.state}{run.commit ? ` Version ${run.commit.slice(0, 7)}.` : ""}</p>}
    {run?.detail && run.state !== "UNAVAILABLE" && <p className="banner warn">{run.detail}</p>}
    {offered && !byTerraform && !quiet && <div className="stack">
      <p>Version <code>{offered.commit.slice(0, 7)}</code> of {offered.repository}, branch <code>{offered.branch}</code>.</p>
      {offered.has_dockerfile
        ? <p className="muted">Building runs this repository&apos;s own code in Docker{server ? " on your server, and anyone on the internet can open the app" : ""}. It gets none of your keys.</p>
        : <p className="banner warn">This version has no Dockerfile. Ask in chat to add one, then merge it.</p>}
      {offered.warnings.map(warning => <p key={warning} className="banner warn">{warning}</p>)}
      {scanning && <p role="status">Checking the files. The first check also downloads a list of known holes.</p>}
      {scan && <ScanResult scan={scan} />}
    </div>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {byTerraform || quiet ? null : offered?.has_dockerfile
        ? <button type="button" className="primary" disabled={working || building} onClick={() => void approve()}>{server ? "Approve & put online" : "Approve & run"}</button>
        : <button type="button" className="ghost" disabled={working || building} onClick={() => void look()}>{run?.url ? "Run the latest version" : "Run this version"}</button>}
      {offered && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working || building} onClick={() => void check()}>
        {scanning ? "Checking…" : "Check for security problems"}</button>}
      {run?.url && <a href={run.url} target="_blank" rel="noreferrer">Open the app</a>}
      {run?.can_go_back && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working} onClick={() => void goBack()}>Go back</button>}
      {run?.url && !building && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working} onClick={() => void stop()}>Stop</button>}
    </div>
    {quiet && <p className="muted">{quiet}</p>}
    {byTerraform && !quiet && <TerraformApp url={url} busy={building} onChange={() => { setError(""); return read(); }} />}
    {!server && started && <ToolLinks base={base} project={project} />}
    {settings}
  </div>;
}
