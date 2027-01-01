"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load } from "../../lib/workspace-api";

type Line = { at: string; text: string };
type Found = { parts: string[]; lines: Line[] };

export const aboutLogs = (lines: string) => `What do these log lines of my app mean, and what should I do?\n\n${lines}`;
const NAMES: Record<string, string> = { app: "The app", worker: "Background worker", db: "Postgres", cache: "Redis" };
const bad = /\b(error|exception|traceback|failed|failure|fatal|critical|panic|timeout|refused)\b|Error:|" 5\d\d\b/i;
const ASKED = 20; // enough for one error with its cause, and small enough for a question
const time = (at: string) => { const day = new Date(at); return Number.isNaN(day.getTime()) ? "" : day.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }); };

/** What the app and its parts printed. Secrets are already hidden, and nothing goes to the AI unless the owner presses the button. */
export function AppLogs({ base, project, copy = false, ask }: { base: string; project: string; copy?: boolean; ask?: (lines: string) => void }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run/${copy ? "test-copy/" : ""}logs`;
  const [part, setPart] = useState("app");
  const [found, setFound] = useState<Found | null>(null);
  const [words, setWords] = useState("");
  const [onlyBad, setOnlyBad] = useState(false);
  const [error, setError] = useState("");

  const read = useCallback((signal?: AbortSignal) => {
    setError("");
    return load<Found>(`${url}?part=${part}`, signal).then(setFound).catch(failure => { if (!signal?.aborted) setError(failureMessage(failure)); });
  }, [url, part]);
  useEffect(() => {
    const controller = new AbortController();
    void read(controller.signal);
    return () => controller.abort();
  }, [read]);

  if (error) return <div className="error" role="alert">{error} <button type="button" className="ghost" onClick={() => void read()}>Try again</button></div>;
  if (!found) return <p role="status">Reading the logs…</p>;
  const shown = found.lines.filter(line => (!onlyBad || bad.test(line.text)) && line.text.toLowerCase().includes(words.trim().toLowerCase()));
  return <div className="stack" data-testid="app-logs">
    <div className="row log-tools">
      {found.parts.length > 1 && <select aria-label="Whose logs" value={part} onChange={event => { setFound(null); setPart(event.target.value); }}>
        {found.parts.map(id => <option key={id} value={id}>{NAMES[id] ?? id}</option>)}
      </select>}
      <input type="search" aria-label="Search the logs" placeholder="Search" value={words} onChange={event => setWords(event.target.value)} />
      <label className="row"><input type="checkbox" checked={onlyBad} onChange={event => setOnlyBad(event.target.checked)} /> Only errors</label>
      <button type="button" className="ghost" onClick={() => void read()}>Read again</button>
    </div>
    {shown.length > 0 ? <ol className="log-lines" tabIndex={0} aria-label="Log lines" ref={list => { if (list) list.scrollTop = list.scrollHeight; }}>
      {shown.map((line, index) => <li key={`${line.at}:${index}`} data-bad={bad.test(line.text) || undefined}><time>{time(line.at)}</time>{line.text}</li>)}
    </ol> : <p className="muted">{found.lines.length === 0 ? "Nothing was printed, or the app is not here any more."
      : onlyBad && !words.trim() ? `No errors in the last ${found.lines.length} lines.` : "No line fits your search."}</p>}
    {ask && shown.length > 0 && <div className="row">
      <button type="button" onClick={() => ask(shown.slice(-ASKED).map(line => line.text).join("\n"))}>Ask what the last {Math.min(ASKED, shown.length)} lines mean</button>
      <small className="muted">Puts them in the message box. They go to your AI provider only when you press Send.</small>
    </div>}
  </div>;
}
