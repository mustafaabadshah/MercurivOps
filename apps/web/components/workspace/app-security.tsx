"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { relativeTime } from "./chat-summary";

type Hole = { name: string; have: string; fix: string; severity: string };
export type Security = { checking: boolean; last: { at: number; version: string; problem?: string; total: number; serious: number; base: number;
  base_serious: number; again?: boolean; packages: Hole[] } | null };

/** The daily look for known security holes in the version that runs, and what to do about them. */
export function AppSecurity({ base, project, ask }: { base: string; project: string; ask: (text: string) => void }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-security`;
  const [found, setFound] = useState<Security | null>(null);
  const [error, setError] = useState("");
  const read = useCallback(() => load<Security>(url).then(setFound).catch(failure => setError(failureMessage(failure))), [url]);
  useEffect(() => { void read(); }, [read]);
  const checking = Boolean(found?.checking);
  useEffect(() => {
    if (!checking) return;
    const timer = window.setInterval(() => void read(), 4000);
    return () => window.clearInterval(timer);
  }, [checking, read]);

  const last = found?.last;
  const serious = last?.packages.filter(item => ["CRITICAL", "HIGH"].includes(item.severity)) ?? [];
  return <div className="stack" data-testid="app-security">
    <div className="section-row"><strong>Security</strong>
      <button type="button" className="ghost" disabled={checking || !found} onClick={() => { setError(""); post<Security>(url, {}).then(setFound).catch(failure => setError(failureMessage(failure))); }}>
        {checking ? "Checking…" : "Check now"}</button></div>
    {error && <div className="error" role="alert">{error}</div>}
    {checking && <p role="status" className="muted">Trivy reads the running version. This takes one to four minutes, and you can leave this page.</p>}
    {found && !last && !checking && <p className="muted">Not checked yet. MercurivOps checks the running version once a day and tells you on Slack about new serious holes.</p>}
    {last?.problem && <p><span className="pill warn">Not checked</span> The last try, {relativeTime(last.at)}, did not finish: {last.problem}</p>}
    {last && !last.problem && <>
      <p><span className={`pill ${last.serious ? "warn" : "success"}`}>{last.serious ? `${last.serious} serious` : "No serious holes"}</span>{" "}
        Version <code>{last.version.slice(0, 7)}</code>, checked {relativeTime(last.at)}. {last.total} known hole{last.total === 1 ? " has" : "s have"} a fix.</p>
      {last.base > 0 && !(last.base_serious && last.again) && <p>{last.base} in the base system, {last.base_serious || "none"} serious. The next new version takes the newest base by itself.</p>}
      {last.base_serious > 0 && last.again && <div className="row fix-line"><p>{last.base} in the base system, {last.base_serious} serious. Running the app again takes the newest base.</p>
        <button type="button" onClick={() => ask("deploy this app")}>Run again</button></div>}
      {last.packages.length > 0 && <div className="row fix-line"><p>{last.packages.length} of your own packages: {last.packages.slice(0, 6)
        .map(item => `${item.name} ${item.have} → ${item.fix}`).join(", ")}{last.packages.length > 6 ? "…" : ""}</p>
        <button type="button" onClick={() => ask(`Update these packages in requirements.txt to a version without the known security holes: ${
          (serious.length ? serious : last.packages).slice(0, 8).map(item => `${item.name} (now ${item.have}, fixed in ${item.fix})`).join(", ")}. Change nothing else.`)}>Ask for the fix</button></div>}
      <small className="muted">Known holes only, and only those that have a fix.</small>
    </>}
  </div>;
}
