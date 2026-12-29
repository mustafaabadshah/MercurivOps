"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ToolRow } from "./tool-row";

type Status = {
  state: "NOT_CONNECTED" | "CONNECTED" | "PROBLEM"; on: boolean; waiting: number;
  last: { text: string; at: number; sent: boolean; detail: string } | null;
};

/** Slack messages when an app run from here breaks, slows down or recovers. */
export function SlackAlerts({ base, project, onState }: { base: string; project: string; onState?: (on: boolean) => void }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/slack`;
  const [status, setStatus] = useState<Status | null>(null);
  const [address, setAddress] = useState("");
  const [working, setWorking] = useState("");
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Status>(url)), [url]);
  const connected = Boolean(status && status.state !== "NOT_CONNECTED");
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read]);
  const on = status?.state === "CONNECTED" && status.on;
  useEffect(() => { onState?.(on); }, [on]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!connected) return;
    const timer = window.setInterval(() => { read().catch(failure => setError(failureMessage(failure))); }, 15000);
    return () => window.clearInterval(timer);
  }, [connected, read]);

  async function act(path: string, body: object = {}) {
    setWorking(path); setError("");
    try { setStatus(await post<Status>(`${url}/${path}`, body)); }
    catch (failure) { setError(failureMessage(failure)); await read().catch(() => { /* the error is shown */ }); }
    // The address works like a password, so it does not stay on the page.
    finally { setWorking(""); setAddress(""); setRemoving(false); }
  }

  const busy = Boolean(working);
  const last = status?.last;
  return <ToolRow testId="slack-alerts" logo="slack" mark="SL" name="Slack alerts"
    about="Sends a message when your app stops, slows down or recovers. Works while MercurivOps is on."
    state={!status ? "Checking…" : !connected ? "Not connected" : status.state === "PROBLEM" ? "Needs attention"
      : status.on ? "On" : "Paused"}
    tone={status?.state === "PROBLEM" ? "warn" : connected && status?.on ? "success" : undefined}
    actions={connected && <>
      <button type="button" className="ghost" disabled={busy} onClick={() => void act("test")}>
        {working === "test" ? "Sending…" : "Send a test message"}</button>
      <button type="button" className="ghost" disabled={busy} onClick={() => void act("alerts", { on: !status!.on })}>
        {status!.on ? "Pause alerts" : "Turn alerts on"}</button>
      {removing
        ? <button type="button" className="ghost" disabled={busy} onClick={() => void act("remove")}>Yes, remove Slack</button>
        : <button type="button" className="ghost" disabled={busy} onClick={() => setRemoving(true)}>Remove</button>}
    </>}>
    {(status && !connected || last || error) && <>
      {status && !connected && <form className="stack" onSubmit={event => { event.preventDefault(); void act("connect", { address }); }}>
        <details><summary>Where do I get the address?</summary>
          <ol>
            <li>Open <a href="https://api.slack.com/apps" target="_blank" rel="noreferrer">Slack apps</a> and create an app for your workspace.</li>
            <li>Open Incoming Webhooks and turn it on.</li>
            <li>Add a webhook for the channel you want, then copy its address.</li>
          </ol>
        </details>
        <label>Slack webhook address
          <input type="password" autoComplete="off" required value={address} placeholder="https://hooks.slack.com/services/…"
            onChange={event => setAddress(event.target.value)} /></label>
        <p className="muted">Paste it only here, never in chat. It is stored encrypted and is not shown again.</p>
        <div className="row"><button type="submit" className="primary" disabled={busy || !address.trim()}>
          {working === "connect" ? "Sending a test message…" : "Connect and send a test message"}</button></div>
      </form>}
      {last && <p role="status" className={last.sent ? "muted" : "banner warn"}>
        {last.sent ? "Last message sent" : "Last message not sent"} {new Date(last.at * 1000).toLocaleTimeString()}: {last.text} {last.detail}</p>}
      {Boolean(status?.waiting) && <p className="muted">{status!.waiting} waiting to be sent.</p>}
      {error && <div className="error" role="alert">{error}</div>}
    </>}
  </ToolRow>;
}
