"use client";

import { FormEvent, useEffect, useState } from "react";

type Evidence = {
  evidence_id: string;
  technology: string;
  source_url: string;
  freshness_status: string;
  knowledge_state: string;
  excerpt: string;
  source_version?: string;
};
type RefreshSource = { id: string; technology: string; freshness: string; last_refresh_at: number | null };

function sourceLink(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

export default function KnowledgePanel({ base, load, refreshEvidence }: {
  base: string;
  load: <T>(path: string) => Promise<T>;
  refreshEvidence?: () => Promise<{ queue_status: Record<string, number>; enqueued_jobs: string[];
    worker_result: { status: string; outcome?: string; job_id?: string; evidence_id?: string } }>;
}) {
  const [matches, setMatches] = useState<Evidence[] | null>(null);
  const [busy, setBusy] = useState<"search" | "refresh" | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [queue, setQueue] = useState<Record<string, number>>();
  const [refreshStatus, setRefreshStatus] = useState("");
  const [sources, setSources] = useState<RefreshSource[]>([]);
  const [sourceState, setSourceState] = useState<"idle" | "loading" | "loaded" | "error">("idle");

  useEffect(() => {
    if (!query) return;
    let current = true;
    const verify = () => {
      load<{ matches: Evidence[] }>(base + "/knowledge/catalogue?q=" + encodeURIComponent(query))
        .then(result => { if (current) setMatches(result.matches); })
        .catch(failure => {
          if (current) {
            setMatches(null);
            setError(failure instanceof Error ? failure.message : "Stored evidence unavailable.");
          }
        });
    };
    window.addEventListener("focus", verify);
    return () => { current = false; window.removeEventListener("focus", verify); };
  }, [base, load, query]);

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const question = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    if (question.length < 2) return;
    setBusy("search");
    setMatches(null);
    setQuery("");
    setError("");
    try {
      const result = await load<{ matches: Evidence[]; queue_status: Record<string, number> }>(
        base + "/knowledge/catalogue?q=" + encodeURIComponent(question));
      setMatches(result.matches);
      setQuery(question);
      setQueue(result.queue_status);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to search stored evidence.");
    } finally {
      setBusy(null);
    }
  }

  async function refresh() {
    if (!refreshEvidence || busy) return;
    setBusy("refresh");
    setError("");
    setRefreshStatus("");
    setMatches(null);
    setQuery("");
    try {
      const result = await refreshEvidence();
      setQueue(result.queue_status);
      const worker = result.worker_result;
      const workerState = worker.status === "IDLE" ? "Nothing needed a refresh now" : worker.status;
      setRefreshStatus(`${result.enqueued_jobs.length} queued · ${workerState}${worker.outcome ? " · " + worker.outcome : ""}`);
      await readSources();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Refresh failed.");
    } finally { setBusy(null); }
  }

  async function readSources() {
    setSourceState("loading");
    try {
      const result = await load<{ refresh_sources: RefreshSource[]; queue_status: Record<string, number> }>(
        base + "/knowledge/catalogue");
      setSources(result.refresh_sources);
      setQueue(result.queue_status);
      setSourceState("loaded");
    } catch (failure) {
      setSourceState("error");
      setError(failure instanceof Error ? failure.message : "Refresh status unavailable.");
    }
  }

  return <section className="stack" aria-label="Saved facts">
    <form className="card stack" onSubmit={search}>
      <label htmlFor="knowledge-query">Search the saved facts, for example “PostgreSQL”</label>
      <div className="row">
        <input id="knowledge-query" name="q" type="search" minLength={2} maxLength={160} required />
        <button type="submit" className="primary" disabled={Boolean(busy)}>{busy === "search" ? "Searching…" : "Search"}</button>
      </div>
    </form>
    {(refreshEvidence || queue) && <details className="card" onToggle={event => {
      if (event.currentTarget.open && refreshEvidence) void readSources();
    }}>
      <summary>How fresh the facts are</summary>
      {sourceState === "loading" && <p role="status">Loading queue status…</p>}
      {sourceState === "error" && <button type="button" className="ghost" onClick={() => { setError(""); void readSources(); }}>Try again</button>}
      {queue && <p>{Object.entries(queue).map(([state, count]) => state.toLowerCase() + " " + count).join(" · ") || "Nothing waits to be refreshed."}</p>}
      {sourceState === "loaded" && sources.length === 0 && <p className="muted">No refresh sources are recorded.</p>}
      {refreshEvidence && <button disabled={Boolean(busy)} onClick={() => void refresh()}>{busy === "refresh" ? "Refreshing…" : "Refresh the next fact"}</button>}
      {refreshStatus && <p role="status">{refreshStatus}</p>}
      {sources.length > 0 && <ul>{sources.map(source => <li key={source.id}>
        {source.technology} · {source.freshness} · {source.last_refresh_at
          ? `Last refreshed ${new Date(source.last_refresh_at * 1000).toLocaleString()}` : "not refreshed yet"}
      </li>)}</ul>}
    </details>}
    {error && <p role="alert">{error}</p>}
    {matches?.length === 0 && <p role="status">No saved fact fits this search.</p>}
    {matches?.map(match => <article className="card stack" key={match.evidence_id}>
      <div className="row"><strong>{match.technology}</strong>
        <span className="pill">{match.freshness_status}</span>
        <span className="muted">{match.knowledge_state.replaceAll("_", " ").toLowerCase()}</span>
      </div>
      <p>{match.excerpt}</p>
      <small>{match.evidence_id}{match.source_version && " · " + match.source_version}</small>
      {sourceLink(match.source_url) && <a href={sourceLink(match.source_url)!} target="_blank" rel="noreferrer">Open evidence source</a>}
    </article>)}
  </section>;
}
