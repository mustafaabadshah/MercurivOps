"use client";

import { useCallback, useEffect, useState } from "react";
import type { AppStatus } from "../../lib/app-status";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Found = {
  services: { id: string; name: string; running: boolean; memory: number | null }[];
  backups: { name: string; at: number; size: number }[]; folder: string; busy: boolean; project: string;
};

const size = (bytes: number) => bytes < 1024 ** 2 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${Math.round(bytes / 1024 ** 2)} MB`;
const when = (seconds: number) => new Date(seconds * 1000)
  .toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

/** The app's own Postgres, Redis and worker: what runs, backups, restore and removal. ``alone`` is its own box, not a line in the Run box.
 * A new ``version`` reads it again, and keeps what this box says about work that is not finished. */
export function AppServices({ base, project, alone = false, version = "" }: { base: string; project: string; alone?: boolean; version?: string }) {
  const root = `${base}/projects/${encodeURIComponent(project)}`;
  const url = `${root}/app-services`;
  const [found, setFound] = useState<Found | null>(null);
  const [open, setOpen] = useState<"" | "restore" | "delete">("");
  const [chosen, setChosen] = useState("");
  const [typed, setTyped] = useState("");
  const [working, setWorking] = useState("");
  const [after, setAfter] = useState(""); // what to say when the work that goes on in the background is done
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  const read = useCallback(() => load<Found>(url).then(setFound).catch(failure => { if (alone) setError(failureMessage(failure)); }), [url, alone]);
  useEffect(() => { void read(); }, [read, version]);
  const busy = Boolean(found?.busy);
  const some = Boolean(found?.services.length);
  useEffect(() => {
    if (!some && !busy && !after) return;
    const timer = window.setInterval(() => void read(), busy || after ? 2000 : 15000);
    return () => window.clearInterval(timer);
  }, [some, busy, after, read]);
  useEffect(() => {
    if (!after || busy) return;
    load<AppStatus>(`${root}/app-run`).then(run => { setNote(run.detail || after); setAfter(""); }).catch(() => undefined);
  }, [after, busy, root, found]);

  async function act(what: string, path: string, body: object, done: string, later = false) {
    setWorking(what); setError(""); setNote("");
    try {
      const answer = await post<Found>(url + path, body);
      setOpen(""); setTyped("");
      if (later) { setFound(current => current && { ...current, busy: true }); setAfter(done); }
      else { setFound(answer); setNote(done); }
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(""); }
  }

  if (!found) return alone ? error ? <div className="error" role="alert">{error}</div> : <p role="status">Looking for a database…</p> : null;
  const postgres = found.services.some(item => item.id === "db");
  const data = found.services.some(item => item.id !== "worker");
  const newest = found.backups[0];
  if (!some) return !alone ? null : <div className="stack" data-testid="app-services">
    <p>This app has no database. Ask for one here in chat, for example: “Save the chats in Postgres, and keep the daily limit in Redis.”</p>
    <p className="muted">They run in Docker on this computer, only for this app, and cost nothing.</p>
    {note && <p role="status">{note}</p>}
    {newest && <p className="muted">Backups of an earlier database are kept in <code>{found.folder}</code>.</p>}
  </div>;

  const off = working !== "" || busy;
  const body = <div className="stack" data-testid="app-services">
    <ul className="tool-list" aria-label="What runs beside the app">
      {found.services.map(item => <li key={item.id} className="row">
        <strong>{item.name}</strong> <span className={`pill ${item.running ? "success" : "warn"}`}>{item.running ? "Running" : "Stopped"}</span>
        {item.running && item.memory !== null && <small className="muted">{size(item.memory)} of memory</small>}
      </li>)}
    </ul>
    {found.services.some(item => !item.running) && <div className="row">
      <button type="button" className="primary" disabled={off} onClick={() => void act("start", "/start", {}, "Everything runs again.", true)}>Start again</button></div>}
    {postgres && <p className="muted">{newest ? `Newest backup: ${when(newest.at)}, ${size(newest.size)}.` : "No backup yet."} One is made every day while
      MercurivOps runs, and before each new version. The newest 7 are kept in <code>{found.folder}</code>. They help against mistakes, not against a broken disk.</p>}
    {found.services.some(item => item.id === "cache") && <p className="muted">Redis keeps its data after a restart, but has no backups.</p>}
    {data && open === "" && <div className="row">
      {postgres && <button type="button" className="ghost" disabled={off} onClick={() => void act("backup", "/backup", {}, "The backup is made, and Postgres could read all of it back.")}>
        {working === "backup" ? "Backing up…" : "Back up now"}</button>}
      {postgres && newest && <button type="button" className="ghost" disabled={off} onClick={() => { setChosen(newest.name); setOpen("restore"); }}>Restore</button>}
      <button type="button" className="ghost" disabled={off} onClick={() => setOpen("delete")}>Delete</button>
    </div>}
    {open === "restore" && <form className="stack" onSubmit={event => {
      event.preventDefault();
      void act("restore", "/restore", { backup: chosen }, "The backup is restored and the app runs again.", true);
    }}>
      <label>Which backup?
        <select value={chosen} onChange={event => setChosen(event.target.value)}>
          {found.backups.map(item => <option key={item.name} value={item.name}>{when(item.at)}, {size(item.size)}</option>)}</select></label>
      <p>What the app saved after this backup goes away. I make a backup of today&apos;s data first. The app is away for about a minute.</p>
      <div className="row"><button type="submit" className="primary" disabled={off}>Restore this backup</button>
        <button type="button" className="ghost" onClick={() => setOpen("")}>Cancel</button></div>
    </form>}
    {open === "delete" && <form className="stack" onSubmit={event => {
      event.preventDefault();
      void act("delete", "/delete", { project_name: typed }, "The database is deleted and the app is stopped. The backups are still there.");
    }}>
      <p className="banner warn">This deletes everything in {found.services.filter(item => item.id !== "worker").map(item => item.name).join(" and ")} and stops the app.
        {postgres && " I make a last backup of Postgres first."}</p>
      <label>Type the project&apos;s name, <code>{found.project}</code>
        <input required value={typed} autoComplete="off" spellCheck={false} onChange={event => setTyped(event.target.value)} /></label>
      <div className="row"><button type="submit" className="primary" disabled={off || typed.trim() !== found.project}>{working === "delete" ? "Deleting…" : "Delete the data"}</button>
        <button type="button" className="ghost" onClick={() => setOpen("")}>Cancel</button></div>
    </form>}
    {busy && <p role="status"><span className="spinner" aria-hidden="true" />Working on it. The app may be away for a moment.</p>}
    {note && <p role="status">{note}</p>}
    {error && <div className="error" role="alert">{error}</div>}
  </div>;
  return alone ? body : <details><summary>{postgres || data ? "Database" : "Background worker"}: {found.services
    .map(item => `${item.name}${item.running ? "" : " (stopped)"}`).join(", ")}</summary>{body}</details>;
}
