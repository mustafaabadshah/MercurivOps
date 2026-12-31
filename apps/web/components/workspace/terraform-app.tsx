"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Plan = {
  id: string; digest: string; replaces: boolean; remove: boolean; takes_over: boolean;
  action: "none" | "create" | "update" | "replace" | "delete"; commit: string; port: number;
};
type Status = { state: string; detail: string; version: string; manages: boolean; plan: Plan | null };

/** What the saved plan does, in one sentence. */
function meaning(plan: Plan): string {
  const version = `version ${plan.commit.slice(0, 7)} on port ${plan.port}`;
  if (plan.action === "delete") return "Terraform will remove the app. It stops answering.";
  if (plan.takes_over) return `Terraform will replace the running app with ${version}. The app is away for a short time.`;
  if (plan.action === "replace") return `Terraform will remove the old app and start ${version}. The app is away for a short time.`;
  if (plan.action === "update") return `Terraform will change the app in place: ${version}.`;
  return `Terraform will add one app: ${version}, open only on this computer.`;
}

const count = (plan: Plan) => {
  const add = plan.action === "create" || plan.action === "replace" ? 1 : 0;
  const remove = plan.action === "delete" || plan.action === "replace" ? 1 : 0;
  return `Plan: ${add} to add, ${plan.action === "update" ? 1 : 0} to change, ${remove} to remove.`;
};

/** Plan, approve and apply the app on this computer with Terraform. */
export function TerraformApp({ url, busy, onChange }: { url: string; busy: boolean; onChange: () => Promise<void> }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const read = useCallback(async () => setStatus(await load<Status>(`${url}/terraform`)), [url]);
  // Read again when a job starts or ends; ``busy`` is followed by the card around this one.
  useEffect(() => { read().catch(failure => setError(failureMessage(failure))); }, [read, busy]);

  async function act(path: string, body: object) {
    setWorking(true); setError("");
    try { await post(`${url}/terraform/${path}`, body); await onChange(); }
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

  if (!status) return error ? <div className="error" role="alert">{error}</div> : <p className="muted">Checking Terraform…</p>;
  if (status.state === "NOT_INSTALLED") return <p className="banner warn">Terraform is not installed on this computer.</p>;
  const going = busy || status.state === "WORKING";
  const proposed = going ? null : status.plan;
  const off = going || working;
  return <div className="stack" data-testid="terraform-app">
    {off && <p role="status"><span className="spinner" aria-hidden="true" />{going
      ? "Terraform is working. The first time can take several minutes." : "Getting ready…"}</p>}
    {!off && status.detail && <p role="status" className={["HEALTHY", "REMOVED", "NO_CHANGES"].includes(status.state) ? "muted" : "banner warn"}>{status.detail}</p>}
    {proposed && <div className="stack" aria-label="Terraform plan">
      <p><strong>{count(proposed)}</strong></p>
      <p className={proposed.replaces ? "banner warn" : undefined}>{meaning(proposed)}</p>
      <details><summary>Technical details</summary>
        <p className="muted">Terraform {status.version}. Approval covers only this saved plan: <code>{proposed.digest.slice(0, 16)}</code></p></details>
    </div>}
    {!status.manages && !proposed && !going && <p className="muted">Making a plan builds this repository&apos;s own code in Docker. It gets none of your keys.</p>}
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row">
      {proposed && <button type="button" className="primary" disabled={off} onClick={() => void act("apply",
        { proposal: proposed.id, digest: proposed.digest, replaces: proposed.replaces })}>
        {proposed.remove ? "Approve & remove the app" : proposed.takes_over ? "Approve & replace the running app" : "Approve & apply"}</button>}
      <button type="button" className={proposed ? "ghost" : "primary"} disabled={off} onClick={() => void plan()}>
        {proposed ? "Make a new plan" : status.manages ? "Check for changes" : "Make a plan"}</button>
      {status.manages && !proposed?.remove && <button type="button" className="ghost" disabled={off}
        onClick={() => void act("plan", { remove: true })}>Plan to remove it</button>}
    </div>
  </div>;
}
