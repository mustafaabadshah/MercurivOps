"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { AppLogs } from "./app-logs";
import { Modal } from "./modal";

type Offer = { proposal: string; title: string; pull: number };
type Copy = { state: "NONE" | "BUILDING" | "RUNNING" | "NOT_ANSWERING" | "STOPPED" | "FAILED"; detail: string; url: string; proposal: string;
  title: string; pull: number | null; commit: string; ends_at: number | null; offer: Offer | null };

const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** Try an open pull request beside the live app. With `proposal` it stands on that change; `alone` is its own card, for the newest one.
 * With neither it only shows a copy that is there. */
export function TestCopy({ base, project, proposal = "", alone = false }: { base: string; project: string; proposal?: string; alone?: boolean }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run/test-copy`;
  const [copy, setCopy] = useState<Copy | null>(null);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const [logs, setLogs] = useState(false);
  const read = useCallback(() => load<Copy>(url).then(setCopy), [url]);
  // Apps may not run here at all. Then there is nothing to offer, and only the card the person asked for says why.
  useEffect(() => { read().catch(failure => { if (alone) setError(failureMessage(failure)); }); }, [read, alone]);
  const waits = copy?.state === "BUILDING";
  const there = Boolean(copy && copy.state !== "NONE");
  useEffect(() => {
    if (!there) return;
    const timer = window.setInterval(() => void read().catch(() => undefined), waits ? 3000 : 30000);
    return () => window.clearInterval(timer);
  }, [there, waits, read]);

  async function act(path: string, body: object) {
    setWorking(true); setError("");
    try { await post(url + path, body); await read(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }

  const other = Boolean(there && proposal && copy?.proposal !== proposal);
  const wanted = proposal || (alone ? copy?.offer?.proposal ?? "" : "");
  const shown = there && !(other && copy?.state === "FAILED");
  const start = wanted && !waits && !(copy?.state === "RUNNING" && copy.proposal === wanted);
  if (!copy && !error) return alone ? <p role="status">Looking…</p> : null;
  if (!shown && !start && !error && !alone) return null;
  return <div className="stack" data-testid="test-copy">
    {shown && copy && <p role="status">
      {waits && <><span className="spinner" aria-hidden="true" />Starting a test copy of pull request {copy.pull}, with a copy of your live data. This takes one to three minutes. Your live app keeps running.</>}
      {copy.state === "RUNNING" && <><span className="pill success">Test copy</span> Pull request {copy.pull} runs beside your live app, until {clock(copy.ends_at!)}. What you do in it does not change your live data.</>}
      {copy.state === "NOT_ANSWERING" && <><span className="pill warn">Test copy</span> Pull request {copy.pull} runs but does not answer. Look at its logs.</>}
      {copy.state === "STOPPED" && <><span className="pill warn">Test copy</span> Pull request {copy.pull} stopped by itself. Look at its logs. Your live app is not touched.</>}
      {copy.state === "FAILED" && <><span className="pill warn">Test copy</span> Pull request {copy.pull} did not start. Your live app is not touched.</>}
    </p>}
    {shown && copy?.detail && <pre className="change-diff" tabIndex={0} aria-label="Why it did not start">{copy.detail}</pre>}
    {alone && copy && !shown && (copy.offer ? <p>Pull request {copy.offer.pull}, “{copy.offer.title}”, is not merged yet.</p>
      : <p className="muted">There is no open pull request from MercurivOps in this project. Ask for a change first.</p>)}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {copy?.url && !other && <a href={copy.url} target="_blank" rel="noreferrer">Open the test copy</a>}
      {start && <button type="button" className="ghost" disabled={working} onClick={() => void act("", { proposal: wanted })}>
        {working ? "Starting…" : other && shown ? "Try this one instead" : copy?.proposal === wanted && there ? "Try it again" : "Try it first"}</button>}
      {shown && !waits && copy?.state !== "FAILED" && <>
        <button type="button" className="ghost" onClick={() => setLogs(true)}>Logs</button>
        <button type="button" className="ghost" disabled={working} onClick={() => void act("/remove", {})}>Remove</button></>}
    </div>
    {start && !shown && <small className="muted">Runs this version beside your live app, with a copy of your data. It uses your saved keys, so its AI questions cost the same.</small>}
    {copy?.state === "RUNNING" && !other && <small className="muted">After the merge the app is built again from the main branch. Other work merged in between is then in it too.</small>}
    {logs && <Modal label="Logs of the test copy" onClose={() => setLogs(false)}>
      <h3>Logs of the test copy</h3><AppLogs base={base} project={project} copy /></Modal>}
  </div>;
}
