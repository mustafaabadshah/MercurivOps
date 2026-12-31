"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Last = { state: "SAME" | "CHANGED" | "NOT_ENOUGH" | "NOT_READY" | "FAILED"; detail: string; at: number };
type Status = { trained: boolean; last: Last | null; columns: string[] };

/** Whether people send the app the same kind of numbers its model learned from. */
export function DataDrift({ base, project }: { base: string; project: string }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/data/incoming`;
  const [status, setStatus] = useState<Status | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { load<Status>(url).then(setStatus).catch(() => { /* not on this computer */ }); }, [url]);
  if (!status?.trained) return null;
  async function check() {
    setWorking(true); setError("");
    try { setStatus(await post<Status>(`${url}/check`, {})); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  const last = status.last;
  return <div className="stack" data-testid="data-drift">
    <strong>Do people send the same kind of data?</strong>
    <p className="muted">Evidently compares the numbers your app received with the numbers its model learned from. After your first check I also look once a day while the app runs.</p>
    {last && <p role="status" className={last.state === "CHANGED" ? "banner warn" : undefined}>{last.detail}{" "}
      <small className="muted">{new Date(last.at * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</small></p>}
    {last?.state === "CHANGED" && <p>The model may answer worse for this data. Collect such rows with the right answer, add them to your data file, and train again.</p>}
    {last?.state === "NOT_READY" && <p>Ask in chat: “Save the numbers /predict receives as a row in /data/inputs.csv, with the column names {status.columns.join(", ")}, and keep /data in the Dockerfile with VOLUME.”</p>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row"><button type="button" className="ghost" disabled={working} onClick={() => void check()}>
      {working ? "Checking. The first time takes some minutes…" : "Check now"}</button></div>
  </div>;
}
