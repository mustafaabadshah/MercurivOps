"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Plan = { digest: string; commit: string; upgrade: boolean; resources: string[] };
type Status = { state: string; detail: string; url: string; can_go_back: boolean; missing: string; plan: Plan | null; commit?: string };

/** Plan, approve and run the app on a small Kubernetes on this computer. */
export function KubernetesApp({ base, project, onState }: {
  base: string; project: string; onState?: (state: string, commit: string) => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/app-run`;
  const [status, setStatus] = useState<Status | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Status>(`${url}/kubernetes`)), [url]);
  const going = status?.state === "WORKING";
  // "Healthy" only while there is a link: the cluster was checked just now.
  const state = status?.url ? "HEALTHY" : status?.state ?? "";
  const commit = status?.commit ?? "";
  useEffect(() => { onState?.(state, commit); }, [state, commit]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read]);
  // Looked at now and then while nothing happens too: a cluster that stopped must not keep reading "and answers".
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (going || !document.hidden) read().catch(() => { /* the next look tries again */ });
    }, going ? 4_000 : 20_000);
    return () => window.clearInterval(timer);
  }, [going, read]);

  async function act(path: string, body: object) {
    setWorking(true); setError("");
    try { await post(`${url}/kubernetes/${path}`, body); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { await read().catch(() => { /* an earlier error is shown */ }); setWorking(false); }
  }
  async function plan() {
    setWorking(true); setError("");
    try {
      const latest = await load<{ commit: string; has_dockerfile: boolean }>(`${url}/preview`);
      if (!latest.has_dockerfile) { setError("This version has no Dockerfile. Ask in chat to add one, then merge it."); return; }
      await act("plan", { commit: latest.commit });
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }

  if (!status) return error ? <div className="error" role="alert">{error}</div> : <p className="muted">Checking Kubernetes…</p>;
  const off = working || going;
  const waiting = going ? null : status.plan;
  return <div className="stack" data-testid="kubernetes-app">
    <strong>Run it on Kubernetes on this computer</strong>
    {status.missing && <p className="banner warn">The tool image {status.missing} is not downloaded on this computer.</p>}
    {off && <p role="status"><span className="spinner" aria-hidden="true" />{going
      ? "Working. Starting Kubernetes can take several minutes." : "Getting ready…"}</p>}
    {!off && status.detail && <p role="status" className={["HEALTHY", "REMOVED"].includes(status.state) ? "muted" : "banner warn"}>{status.detail}</p>}
    {waiting && <p>Helm will {waiting.upgrade ? "upgrade to" : "install"} version <code>{waiting.commit.slice(0, 7)}</code>:
      {" "}{waiting.resources.join(" and ")}, open only on this computer.</p>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {waiting && <button type="button" className="primary" disabled={off}
        onClick={() => void act("apply", { digest: waiting.digest })}>Approve &amp; deploy</button>}
      <button type="button" className={waiting ? "ghost" : "primary"} disabled={off || Boolean(status.missing)}
        onClick={() => void plan()}>{waiting ? "Make a new plan" : "Make a Kubernetes plan"}</button>
      {status.url && <a href={status.url} target="_blank" rel="noreferrer">Open the app</a>}
      {status.can_go_back && <button type="button" className="ghost" disabled={off} onClick={() => void act("rollback", {})}>Go back</button>}
      {!off && <button type="button" className="ghost" onClick={() => void act("remove", {})}>Remove Kubernetes</button>}
    </div>
  </div>;
}
