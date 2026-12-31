"use client";

import { FormEvent, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { relativeTime } from "./chat-summary";

type Incident = { id: string; project: string; title: string; severity: string; status: string; remediation_plan: string; created_at: number };
type OwnWork = { on: boolean; looks: Record<string, number> };
type Answer = { good: boolean; text: string };

/** What really runs without a click. Each job says when it was last done, so nothing here is only a promise. */
const JOBS = [
  { id: "apps", name: "Watch your apps", what: "Every 15 seconds: does the app answer, is its database there, is it slow or nearly out of memory? You get one message in chat and on Slack when it breaks, and one when it recovers." },
  { id: "security", name: "Check for security holes", what: "Once a day, and after each new version, Trivy reads the running version. New serious holes that have a fix come to Slack." },
  { id: "apps", name: "Back up the databases", what: "Once a day and before each new version, for each app with Postgres. The newest 7 copies are kept." },
  { id: "data", name: "Compare new data with the training data", what: "For models that save what people send. You get a message when it looks different." },
  { id: "answers", name: "Record the chatbot's answers", what: "Into MLflow, while MLflow runs: the time, the length and the tokens of each answer." },
];

export function AutomationsView({ base }: { base: string }) {
  const [work, setWork] = useState<OwnWork | null>(null);
  const [incidents, setIncidents] = useState<Incident[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const failed = (failure: unknown) => { if (!controller.signal.aborted) setError(failureMessage(failure)); };
    load<OwnWork>(`${base}/own-work`, controller.signal).then(setWork).catch(failed);
    load<Incident[]>(`${base}/incidents`, controller.signal).then(setIncidents).catch(failed);
    return () => controller.abort();
  }, [base]);
  const open = incidents?.filter(item => item.status === "open") ?? [];
  const closed = incidents?.filter(item => item.status !== "open") ?? [];
  const problems = (items: Incident[]) => <ul className="tool-list timeline">{items.map(item => <li key={item.id}>
    <div className="row"><strong>{item.project ? item.project.split("/").at(-1) : item.title}</strong>
      <span className={`pill ${item.status === "open" ? "danger" : ""}`}>{item.status === "open" ? "Open" : "Closed"}</span>
      <small className="muted">{relativeTime(item.created_at)}</small></div>
    <p className="muted">{item.project && `${item.title}. `}{item.remediation_plan}</p></li>)}</ul>;

  return <div className="workspace-sections">
    {error && <div className="banner error" role="alert">{error}</div>}
    <section aria-label="What runs by itself" data-testid="own-work">
      <h2>What runs by itself</h2>
      <p className="muted">While MercurivOps is open on this computer. It looks and tells you; it never changes, stops or merges anything without you.</p>
      <ul className="tool-list timeline">{JOBS.map(job => {
        const at = work?.looks[job.id];
        return <li key={job.name}><div className="row"><strong>{job.name}</strong>
          <span className={`pill ${at ? "success" : ""}`}>{!work ? "Checking…" : !work.on ? "Off here" : at ? "On" : "Starts soon"}</span>
          {at && <small className="muted">Last look {relativeTime(at)}</small>}</div>
          <p className="muted">{job.what}</p></li>;
      })}</ul>
    </section>
    <section aria-label="Problems" data-testid="problems">
      <h2>Problems</h2>
      {incidents && open.length === 0 && <p className="muted">No open problem.</p>}
      {problems(open)}
      {closed.length > 0 && <details><summary>{closed.length} closed problem{closed.length === 1 ? "" : "s"}</summary>{problems(closed)}</details>}
    </section>
    <details className="card stack"><summary>Check something by hand</summary>
      <HandCheck label="Does an address answer?" field="Address" start="http://127.0.0.1:8100/health" button="Check the address"
        run={async url => { const said = await post<{ status_code: number; latency_ms: number; verdict: string; error?: string }>(`${base}/operate/smoke-check`, { url });
          return { good: said.verdict === "PASS", text: said.status_code ? `Answer ${said.status_code} in ${said.latency_ms} ms` : said.error || "No answer" }; }} />
      <HandCheck label="What is wrong in these log lines? They are searched here for well-known errors, without AI." field="Log lines" start="" button="Search the lines" long
        run={async logs => { const said = await post<{ error_count: number; root_cause: string }>(`${base}/operate/analyze-logs`, { logs, create_incident: false });
          return { good: said.error_count === 0, text: `${said.error_count} error${said.error_count === 1 ? "" : "s"}. ${said.root_cause}` }; }} />
      <HandCheck label="Can MercurivOps' own database be backed up and read back?" button="Test a backup"
        run={async () => { const said = await post<{ verdict: string; detail: string }>(`${base}/database/verify-backup`, {}); return { good: said.verdict === "PASS", text: said.detail }; }} />
    </details>
  </div>;
}

function HandCheck({ label, field, start = "", button, long = false, run }: { label: string; field?: string; start?: string; button: string; long?: boolean;
  run: (value: string) => Promise<Answer> }) {
  const [value, setValue] = useState(start);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setAnswer(null);
    try { setAnswer(await run(value.trim())); } catch (failure) { setAnswer({ good: false, text: failureMessage(failure) }); } finally { setBusy(false); }
  }
  return <form className="stack" onSubmit={submit}><p>{label}</p>
    {field && (long ? <textarea aria-label={field} rows={3} required value={value} onChange={event => setValue(event.target.value)} />
      : <input aria-label={field} required value={value} onChange={event => setValue(event.target.value)} />)}
    <div className="row"><button disabled={busy}>{busy ? "Working…" : button}</button>
      {answer && <span role="status"><span className={`pill ${answer.good ? "success" : "warn"}`}>{answer.good ? "Good" : "Look here"}</span> {answer.text}</span>}</div>
  </form>;
}
