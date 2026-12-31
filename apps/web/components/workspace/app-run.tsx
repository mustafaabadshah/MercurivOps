"use client";

import { useCallback, useEffect, useState } from "react";
import { AppStatus, appText, useAppStatus } from "../../lib/app-status";
import { failureMessage, load, post, WorkspaceApiError } from "../../lib/workspace-api";
import { AppServer } from "./app-server";
import { AppServices } from "./app-services";
import { AppSettings } from "./app-settings";
import { ChangeChatbot } from "./chatbot";
import { Modal } from "./modal";
import { TerraformApp } from "./terraform-app";
import { WebLink } from "./web-link";

type Scan = {
  tools: { name: string; ran: boolean; detail: string }[];
  findings: { tool: string; severity: string; title: string; file: string; line: number }[];
  total: number; files: number;
};
type Preview = { commit: string; branch: string; repository: string; has_dockerfile: boolean; warnings: string[] };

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
export function AppRun({ base, project, branch, server = false, ask = false, terraform = false, quiet = "", nextStep, onState }: {
  base: string; project: string; branch: string; server?: boolean; ask?: boolean; terraform?: boolean; quiet?: string; nextStep?: string; onState?: (state: string, commit: string, byTerraform: boolean) => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run${server ? "-server" : ""}`;
  const { status: run, failure, refresh: read } = useAppStatus(url);
  // No server yet: offer to set one up. A wrong setting is still shown.
  const absent = server && !run && failure instanceof WorkspaceApiError && failure.message === "No server is connected yet.";
  const serverChanged = useCallback(() => { void read(); }, [read]);
  const settings = server && <AppServer base={base} project={project} connected={!absent} onChange={serverChanged} />;
  const [preview, setPreview] = useState<Preview | null>(null);
  const [pressed, setPressed] = useState(false); // the person asked, so the version already running is offered too
  const [working, setWorking] = useState(false);
  const [scan, setScan] = useState<Scan | null>(null);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState("");
  const [keysOpen, setKeysOpen] = useState(false);
  const [missing, setMissing] = useState<string[]>([]);
  const [needs, setNeeds] = useState<{ services: string[]; worker: string }>({ services: [], worker: "" });
  const [chatbot, setChatbot] = useState(false);
  const [botOpen, setBotOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);

  const state = run?.state;
  const commit = run?.commit ?? "";
  const building = run?.state === "BUILDING";
  // One owner per app: what Terraform runs is changed and removed only with Terraform.
  const byTerraform = !server && (terraform || Boolean(run?.terraform));
  const terraformRuns = Boolean(run?.terraform);
  useEffect(() => { if (state) onState?.(state, commit, terraformRuns); }, [state, commit, terraformRuns]); // eslint-disable-line react-hooks/exhaustive-deps
  const started = Boolean(run?.commit) || run?.state === "UNAVAILABLE";

  useEffect(() => {
    if (server || !commit) return;
    load<{ chatbot?: boolean }>(`${base}/projects/${encodeURIComponent(project)}/chatbot`)
      .then(found => setChatbot(Boolean(found.chatbot))).catch(() => { /* an ordinary app */ });
  }, [server, commit, base, project]);

  async function act(action: () => Promise<void>) {
    if (working) return;
    setWorking(true); setError("");
    try { await action(); await read(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }

  const look = () => act(async () => { setScan(null); setPreview(await load<Preview>(`${url}/preview`)); setPressed(true); });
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
  // Offered while running it is the next step, or when the person asks: also the version already answering, because a
  // changed key reaches the app only when it starts again.
  const again = Boolean(preview && run?.state === "HEALTHY" && run.commit === preview.commit);
  const offered = pressed || (ask && !again) ? preview : null;
  // Asked before running: an app that starts without its key only fails later, and less clearly.
  const offeredCommit = !server && offered?.has_dockerfile ? offered.commit : "";
  useEffect(() => {
    if (!offeredCommit) return;
    load<{ missing: string[]; services?: string[]; worker?: string }>(`${base}/projects/${encodeURIComponent(project)}/settings/needed`)
      .then(found => { setMissing(found.missing); setNeeds({ services: found.services ?? [], worker: found.worker ?? "" }); }).catch(() => { /* the settings screen says why */ });
  }, [offeredCommit, base, project]);
  const approve = (create = false) => act(async () => {
    await post(`${url}/run`, { commit: preview!.commit, ...(create ? { create } : {}) });
    setPreview(null); setPressed(false);
  });
  const databases = server ? [] : needs.services;
  const goBack = () => act(async () => { await post(`${url}/go-back`, { commit: run!.commit }); });
  const stop = () => act(async () => { await post(`${url}/stop`, {}); });

  if (absent) return <div className="stack" data-testid="app-run-server"><strong>Put it on your server</strong>{settings}</div>;
  return <div className="stack" data-testid={server ? "app-run-server" : "app-run"} data-next-review tabIndex={-1}>
    <strong>{server ? "Put it on your server" : byTerraform ? "Run it with Terraform" : "Run it on this computer"}</strong>
    <small className="muted">This runs the latest merged code{branch && <> on <code>{branch}</code></>}.</small>
    {/* Terraform says below what it is doing: while it only plans or removes, the app is not "starting". */}
    {run && !(byTerraform && building) && <p role="status">{building && <span className="spinner" aria-hidden="true" />}
      {appText(run)}{run.commit ? ` Version ${run.commit.slice(0, 7)}.` : ""}</p>}
    {run?.detail && run.state !== "UNAVAILABLE" && <p className="banner warn">{run.detail}</p>}
    {offered && !byTerraform && !quiet && <div className="stack">
      <p>Version <code>{offered.commit.slice(0, 7)}</code> of {offered.repository}, branch <code>{offered.branch}</code>.</p>
      {again && <p>This version is already running. Start it again to give it the keys you changed and the newest base system, with its security fixes. The app is away for a few seconds.</p>}
      {offered.has_dockerfile
        ? <p className="muted">Building runs this repository&apos;s own code in Docker{server ? " on your server, and anyone on the internet can open the app" : ""}. It gets only the keys you saved for this project.</p>
        : <p className="banner warn">This version has no Dockerfile. Ask in chat to add one, then merge it.</p>}
      {offered.warnings.map(warning => <p key={warning} className="banner warn">{warning}</p>)}
      {databases.length > 0 && <p>This version needs {databases.join(" and ")}. I make {databases.length > 1 ? "them" : "it"} on this computer, only for this app, and
        keep the password encrypted.{databases.includes("Postgres") && " Postgres is backed up every day."}</p>}
      {!server && needs.worker && <p className="muted">It also runs a background worker: <code>{needs.worker}</code></p>}
      {missing.length > 0 && !server && <div className="banner warn" role="status">This app asks for {missing.join(", ")}. It may not work without {missing.length === 1 ? "it" : "them"}.{" "}
        <button type="button" className="ghost" onClick={() => setKeysOpen(true)}>Type {missing.length === 1 ? "it" : "them"} now</button></div>}
      {scanning && <p role="status">Checking the files. The first check also downloads a list of known holes.</p>}
      {scan && <ScanResult scan={scan} />}
    </div>}
    {(error || (Boolean(failure) && !absent)) && <div className="error" role="alert">{error || failureMessage(failure)}</div>}
    <div className="row">
      {byTerraform || quiet ? null : offered?.has_dockerfile
        ? <button type="button" className="primary" data-next-step={nextStep} data-next-action="Review and run" disabled={working || building} onClick={() => void approve(databases.length > 0)}>{databases.length ? "Create and run" : again ? "Approve & start again" : server ? "Approve & put online" : "Approve & run"}</button>
        : <button type="button" className="ghost" data-next-step={nextStep} data-next-action="Review and run" data-next-press disabled={working || building} onClick={() => void look()}>{run?.url ? "Run the latest version" : "Run this version"}</button>}
      {offered?.has_dockerfile && databases.length > 0 && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working || building}
        onClick={() => void approve()}>Run without {databases.length > 1 ? "them" : "it"}</button>}
      {offered && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working || building} onClick={() => void check()}>
        {scanning ? "Checking…" : "Check for security problems"}</button>}
      {run?.url && <a href={run.url} target="_blank" rel="noreferrer">Open the app</a>}
      {run?.can_go_back && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working} onClick={() => void goBack()}>Go back</button>}
      {run?.url && !building && !byTerraform && !quiet && <button type="button" className="ghost" disabled={working} onClick={() => void stop()}>Stop</button>}
      {!server && !quiet && <button type="button" className="ghost" onClick={() => setKeysOpen(true)}>Settings and keys</button>}
      {!server && run?.state === "HEALTHY" && !quiet && <button type="button" className="ghost" onClick={() => setShareOpen(true)}>Share with teammates</button>}
      {chatbot && !quiet && <button type="button" className="ghost" onClick={() => setBotOpen(true)}>Documents and tests</button>}
    </div>
    {shareOpen && <Modal label="Share with teammates" onClose={() => setShareOpen(false)}>
      <h3>Share with teammates</h3>
      <WebLink base={base} project={project} />
    </Modal>}
    {botOpen && <Modal label="Documents and tests" onClose={() => setBotOpen(false)}>
      <h3>Documents and tests</h3>
      <ChangeChatbot base={base} project={project} />
    </Modal>}
    {keysOpen && <Modal label="Settings and keys" onClose={() => setKeysOpen(false)}>
      <h3>Settings and keys</h3>
      <AppSettings base={base} project={project} onChange={setMissing} />
    </Modal>}
    {quiet && <p className="muted">{quiet}</p>}
    {byTerraform && !quiet && <TerraformApp url={url} busy={building} onChange={() => { setError(""); return read(); }} />}
    {!server && !quiet && <AppServices version={`${state}:${commit}`} base={base} project={project} />}
    {!server && started && <ToolLinks base={base} project={project} />}
    {settings}
  </div>;
}
