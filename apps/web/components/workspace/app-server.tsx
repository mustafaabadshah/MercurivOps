"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Status = {
  state: string; detail: string; stack: string; account: string; region: string; url: string;
  estimate?: string; template?: string; can_install?: boolean; steps: { label: string; done: boolean }[];
};

const regions = [["us-east-1", "United States (Virginia)"], ["eu-central-1", "Europe (Frankfurt)"],
  ["ap-south-1", "India (Mumbai)"], ["ap-southeast-1", "Singapore"]];
const working = new Set(["INSTALLING", "CREATING", "REMOVING"]);

/** MercurivOps creates, connects and removes the owner's AWS server. The owner signs in and approves. */
export function AppServer({ base, project, connected, onChange }: {
  base: string; project: string; connected: boolean; onChange: () => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-server`;
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [region, setRegion] = useState(regions[0][0]);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const read = useCallback(async () => {
    const found = await load<Status>(url);
    setStatus(found);
    if (["CONNECTED", "BY_HAND"].includes(found.state) !== connected && !working.has(found.state)) onChange();
  }, [url, connected, onChange]);

  const follow = open && Boolean(status) && (working.has(status!.state) || status!.state === "SIGNED_OUT");
  useEffect(() => {
    if (!follow) return;
    const timer = window.setInterval(() => { read().catch(failure => setError(failureMessage(failure))); }, 5000);
    return () => window.clearInterval(timer);
  }, [follow, read]);

  async function act(work: () => Promise<unknown>, done = "") {
    setBusy(true); setError(""); setNote("");
    try { await work(); await read(); setNote(done); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }
  const send = (path: string, body: object, done = "") => void act(() => post(`${url}/${path}`, body), done);

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    send("create", { account: status!.account, template: status!.template, region,
      alert_email: String(fields.get("email")).trim(), monthly_limit_usd: Number(fields.get("limit")) });
  }

  const choose = <label>Where the server runs <select value={region} disabled={busy} onChange={event => setRegion(event.target.value)}>
    {regions.map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select></label>;
  const state = status?.state;
  const stack = { stack: status?.stack };

  return <details className="stack" data-testid="app-server" onToggle={event => {
    const now = event.currentTarget.open;
    setOpen(now);
    if (now) void act(async () => undefined);
  }}>
    <summary>{connected ? "Server settings" : "Set up my AWS server"}</summary>
    <div className="stack">
      {!status && !error && <p role="status">Checking…</p>}
      {status?.detail && <p className="banner warn" role="alert">{status.detail}</p>}
      {state === "NO_TOOL" && <>
        <p>MercurivOps uses AWS&apos;s own tool, so it never sees your AWS keys. It has to be installed once on this computer.</p>
        {status!.can_install
          ? <p className="muted">Installing also accepts Amazon&apos;s licence for the tool. Windows may ask for permission.</p>
          : <><p>Install it in PowerShell, then check again:</p><pre>winget install Amazon.AWSCLI</pre></>}
        <div className="row">
          {status!.can_install && <button type="button" className="primary" disabled={busy}
            onClick={() => send("install-tool", { stack: status!.stack })}>Approve &amp; install</button>}
          <button type="button" className="ghost" disabled={busy} onClick={() => void act(async () => undefined)}>Check again</button>
        </div>
      </>}
      {state === "INSTALLING" && <p role="status">Installing AWS&apos;s tool. This takes a few minutes. Answer Windows if it asks for permission.</p>}
      {state === "SIGNED_OUT" && <>
        <p>Sign in on AWS&apos;s own page. No AWS account yet? <a href="https://aws.amazon.com/free/" target="_blank" rel="noreferrer">Create one on AWS</a> first.</p>
        {choose}
        <div className="row"><button type="button" className="primary" disabled={busy}
          onClick={() => send("sign-in", { region }, "Finish signing in in the browser window that opened.")}>Sign in to AWS</button></div>
      </>}
      {state === "READY" && <form className="stack" onSubmit={create}>
        <p>In AWS account <strong>{status!.account}</strong>, MercurivOps will create one small server, a fixed address, a firewall and a cost warning.</p>
        <p className="banner warn">{status!.estimate} The warning is an email. It does not stop the server.</p>
        <p className="muted">On this computer it makes a key for this server and adds one entry to your SSH settings. Only this computer&apos;s internet address can manage the server.</p>
        {choose}
        <label>Email for cost warnings <input name="email" type="email" maxLength={254} required /></label>
        <label>Warn me at (US dollars a month) <input name="limit" type="number" min={1} max={1000} defaultValue={25} required /></label>
        <div className="row"><button className="primary" disabled={busy}>Approve &amp; create server</button></div>
      </form>}
      {state === "CREATING" && <>
        <p role="status">Setting up your server. This takes about 5 to 10 minutes.</p>
        <ul aria-label="Server setup" style={{ listStyle: "none", margin: 0, padding: 0 }}>{status!.steps.map((step, index, all) =>
          <li key={step.label} className={step.done ? undefined : "muted"}>
            {step.done ? "✓" : index === all.findIndex(item => !item.done) ? "…" : "○"} {step.label}</li>)}</ul>
      </>}
      {state === "REMOVING" && <p role="status">Removing the server from AWS. This takes a few minutes.</p>}
      {state === "UNFINISHED" && <>
        <p>The server setup did not finish. It may already cost money.</p>
        <div className="row"><button type="button" className="primary" disabled={busy} onClick={() => send("finish", stack)}>Check again</button></div>
      </>}
      {state === "CONNECTED" && <p>Connected: AWS account {status!.account}, {status!.region}.</p>}
      {state === "BY_HAND" && <p>This server was set up by hand in the settings file.</p>}
      {(state === "CONNECTED" || state === "UNFINISHED") && <div className="row">
        <button type="button" className="ghost" disabled={busy} title="Use this if your internet address changed"
          onClick={() => send("allow-address", stack, "This computer can manage the server.")}>Allow this computer&apos;s address</button>
        <button type="button" className="ghost" disabled={busy} onClick={() => setRemoving(true)}>Remove server</button>
        <button type="button" className="ghost" disabled={busy}
          onClick={() => send("sign-in", { region: status!.region }, "Finish signing in in the browser window that opened.")}>Sign in to AWS again</button>
      </div>}
      {removing && (state === "CONNECTED" || state === "UNFINISHED") && <div className="stack">
        <p className="banner warn">This deletes the server, its address and the app on it for good. The cost stops.</p>
        <div className="row">
          <button type="button" className="danger" disabled={busy} onClick={() => { setRemoving(false); send("remove", stack); }}>Yes, delete the server</button>
          <button type="button" className="ghost" onClick={() => setRemoving(false)}>Keep it</button>
        </div>
      </div>}
      {note && <p role="status">{note}</p>}
      {error && <div className="error" role="alert">{error}</div>}
    </div>
  </details>;
}
