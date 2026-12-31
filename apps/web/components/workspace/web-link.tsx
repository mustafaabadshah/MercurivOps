"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Link = { state: "CLOSED" | "OPENING" | "OPEN"; url: string; until: number; people: number; detail: string };

/** A temporary web link to the running app. Only the typed email addresses can open it. */
export function WebLink({ base, project }: { base: string; project: string }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/web-link`;
  const [link, setLink] = useState<Link | null>(null);
  const [emails, setEmails] = useState("");
  const [hours, setHours] = useState(4);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const read = useCallback(() => load<Link>(url).then(setLink).catch(failure => setError(failureMessage(failure))), [url]);
  useEffect(() => { void read(); }, [read]);
  const state = link?.state;
  useEffect(() => {
    if (state !== "OPENING" && state !== "OPEN") return;
    const timer = window.setInterval(() => void read(), state === "OPENING" ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [state, read]);
  async function act(path: string, body: object) {
    setWorking(true); setError("");
    try { setLink(await post<Link>(url + path, body)); if (!path) setEmails(""); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  if (!link) return error ? <div className="error" role="alert">{error}</div> : <p role="status">Looking for an open link…</p>;
  const close = <div className="row"><button type="button" className="ghost" disabled={working} onClick={() => void act("/close", {})}>Close the link</button></div>;
  return <div className="stack" data-testid="web-link">
    {state === "OPENING" && <><p role="status"><span className="spinner" aria-hidden="true" />Opening the link and checking that a stranger cannot see the app. This takes about a minute.</p>{close}</>}
    {state === "OPEN" && <>
      <p role="status">Open for {link.people} {link.people === 1 ? "person" : "people"} until {new Date(link.until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}. I checked: without signing in, nobody sees the app.</p>
      <p><a href={link.url} target="_blank" rel="noreferrer">{link.url}</a></p>
      <p className="muted">Send them this address. They type their email and get a code from Cloudflare.</p>{close}</>}
    {state === "CLOSED" && <form className="stack" onSubmit={event => { event.preventDefault(); void act("", { hours, emails: emails.split(/[\s,;]+/).filter(Boolean) }); }}>
      {link.detail && <p className="banner warn">{link.detail}</p>}
      <label>Who may open it? Email addresses, comma between them
        <textarea required rows={2} value={emails} autoComplete="off" onChange={event => setEmails(event.target.value)} /></label>
      <label>How long?
        <select value={hours} onChange={event => setHours(Number(event.target.value))}>
          {[1, 4, 8].map(count => <option key={count} value={count}>{count} hour{count === 1 ? "" : "s"}</option>)}</select></label>
      <ul className="muted">
        <li>The addresses and everything people do in the app go through Cloudflare, a company outside this computer.</li>
        <li>Your computer must stay on. The address is new each time.</li>
        <li>Cloudflare offers this free link for testing, not for customers.</li>
      </ul>
      <div className="row"><button type="submit" className="primary" disabled={working || !emails.trim()}>{working ? "Starting…" : "Approve & open the link"}</button></div>
    </form>}
    {error && <div className="error" role="alert">{error}</div>}
  </div>;
}
