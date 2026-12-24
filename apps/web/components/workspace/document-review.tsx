"use client";

import { FormEvent, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Review = {
  id: string; status: string; verdict: string | null;
  checks: { kind: string; expected: string | number }[];
  results: { kind: string; expected: string | number; passed: boolean; observed: number | null }[];
};

export function DocumentReview({ base, conversation, run, plan }: {
  base: string; conversation: string; run: string; plan: string;
}) {
  const path = `${base}/conversations/${encodeURIComponent(conversation)}/runs/${encodeURIComponent(run)}/document-review`;
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [newReview, setNewReview] = useState(false);
  const [opened, setOpened] = useState(false);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    if (!opened) return;
    let current = true;
    setLoaded(false);
    load<Review | null>(`${path}?plan_id=${encodeURIComponent(plan)}`).then(result => {
      if (current) { setReview(result); setError(""); setLoaded(true); }
    }).catch(failure => { if (current) setError(failureMessage(failure)); });
    return () => { current = false; };
  }, [path, plan, revision, opened]);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const phrases = String(data.get("phrases") || "").split(/\r?\n/).map(value => value.trim()).filter(Boolean);
    const words = String(data.get("words") || "").trim();
    setBusy(true); setError("");
    try {
      const result = await post<Review>(path, { plan_id: plan, document: String(data.get("document") || ""),
        required_phrases: phrases, minimum_words: words ? Number(words) : null });
      setReview(result); setNewReview(false); form.reset();
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  async function resume() {
    if (!review || busy) return;
    setBusy(true); setError("");
    try { setReview(await post<Review>(`${path}/${encodeURIComponent(review.id)}/continue`, {})); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  return <details className="stack document-review" onToggle={event => setOpened(event.currentTarget.open)}>
    <summary>Review a document</summary>
    <p className="muted">Checks supplied text against your explicit phrases and word count. Results are saved with this plan.</p>
    {error && <div role="alert" className="row"><span>{error}</span>
      <button type="button" className="ghost" onClick={() => setRevision(value => value + 1)}>Reload review</button></div>}
    {opened && !loaded && !error && <p role="status">Loading saved review…</p>}
    {loaded && review && !newReview && <div className="stack" role="status">
      <strong>Document review · {review.status}{review.verdict ? ` · ${review.verdict}` : ""}</strong>
      <p>{review.results.length} of {review.checks.length} checks recorded.</p>
      <ul>{review.results.map((result, index) => <li key={index}>
        {result.passed ? "Passed" : "Failed"} · {result.kind === "contains" ? `Contains “${result.expected}”` :
          `Minimum ${result.expected} words (${result.observed} observed)`}
      </li>)}</ul>
      {review.status === "INTERRUPTED" && <button type="button" disabled={busy} onClick={() => void resume()}>Continue review</button>}
      <button type="button" className="ghost" disabled={busy} onClick={() => setNewReview(true)}>Review another document</button>
    </div>}
    {loaded && (!review || newReview) && <form className="stack" onSubmit={event => void start(event)}>
      <label>Document text<textarea name="document" required maxLength={100000} rows={6} /></label>
      <label>Required phrases, one per line<textarea name="phrases" rows={3} /></label>
      <label>Minimum words (optional)<input name="words" type="number" min={1} max={50000} /></label>
      <button className="primary" disabled={busy}>{busy ? "Saving review…" : "Start document review"}</button>
      {newReview && <button type="button" className="ghost" onClick={() => setNewReview(false)}>Cancel</button>}
    </form>}
  </details>;
}
