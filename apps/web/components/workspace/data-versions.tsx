"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { DataDrift } from "./data-drift";

type Version = { md5: string; rows: number; accuracy: number; at: number };
type Status = { file: string; has_data: boolean; versions: Version[]; detail?: string; drift?: string[] | null; proposed?: boolean; proposal_id?: string | null };

/** Versions of the project's data on this computer, and training on the current one. */
export function DataVersions({ base, project, conversation, onProposed, onTrained, autoStart = false, onAutoStarted }: {
  base: string; project: string; conversation: string; onProposed: () => void;
  onTrained?: (proposal: string) => void; autoStart?: boolean; onAutoStarted?: () => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/data`;
  const [status, setStatus] = useState<Status | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Status>(url)), [url]);
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read]);

  async function act(path: string, body: object) {
    setWorking(path); setError("");
    try {
      const next = await post<Status>(`${url}/${path}`, body);
      setStatus(next);
      if (next.proposed) onProposed();
      if (path === "train") onTrained?.(next.proposal_id ?? "");
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(""); }
  }

  // Training changes nothing outside this computer, so a new request starts it without another press.
  const ready = Boolean(autoStart && conversation && status?.has_data);
  const started = useRef(false);
  useEffect(() => {
    if (!ready || started.current) return;
    started.current = true;
    onAutoStarted?.();
    void act("train", { conversation_id: conversation });
  }, [ready]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!status) return error ? <div className="error" role="alert">{error}</div> : <p className="muted">Looking at your data…</p>;
  const latest = status.versions[0];
  return <div className="stack" data-testid="data-versions">
    <p>{status.has_data ? "Your data file is here:" : "Put your data (a CSV file, answer in the last column) here:"} <code>{status.file}</code></p>
    {latest && <p className="muted">Last trained: data {latest.md5.slice(0, 8)}, {latest.rows} rows, accuracy {latest.accuracy}.</p>}
    {status.drift && !working && (status.drift.length
      ? <div className="banner warn"><p>The data now looks different from the data you last trained on. Train again to check the score.</p>
        <ul>{status.drift.map(note => <li key={note}>{note}</li>)}</ul></div>
      : <p className="muted">The data looks like the data you last trained on.</p>)}
    {working === "train" && <p role="status"><span className="spinner" aria-hidden="true" />Saving the data version and training. This can take a few minutes.</p>}
    {status.detail && !working && <p role="status">{status.detail}</p>}
    {error && <div className="error" role="alert">{error}</div>}
    {!conversation && <p className="banner warn">Ask one question in this chat first, so the change has a place to appear.</p>}
    <div className="row">
      <button type="button" className="primary" disabled={Boolean(working) || !conversation}
        onClick={() => void act("train", { conversation_id: conversation })}>
        {latest ? "Train again on the current data" : "Track data and train"}</button>
      <button type="button" className="ghost" disabled={Boolean(working)} onClick={() => void read()}>Look again</button>
    </div>
    {status.versions.length > 1 && <details><summary>Earlier data versions</summary>
      <ul>{status.versions.map(item => <li key={item.md5}>
        <code>{item.md5.slice(0, 8)}</code> {item.rows} rows, accuracy {item.accuracy}{" "}
        <button type="button" className="ghost" disabled={Boolean(working)}
          onClick={() => void act("restore", { md5: item.md5 })}>Use this data</button>
      </li>)}</ul></details>}
    <DataDrift base={base} project={project} />
  </div>;
}
