"use client";

import { useState } from "react";
import { failureMessage, post } from "../../lib/workspace-api";

type Workflow = { workflow_id: string; status: string; source: { framework: string; entry_point: string; source_digest: string };
  strategy: { strategy: string; rationale: string; executable: boolean; blocked_reason: string | null };
  deployment: { operation_id: string; status: string; digest: string; receipt: Record<string, unknown> } };

export function LocalDeploymentPanel({ base, projectId }: { base: string; projectId: string }) {
  const [workflow, setWorkflow] = useState<Workflow>();
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const root = base + "/projects/" + encodeURIComponent(projectId);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function compose() {
    void run(async () => {
      setWorkflow(await post<Workflow>(root + "/operational/compose", { constraints: {} }));
    });
  }

  function approve() {
    void run(async () => {
      if (!workflow?.deployment) return;
      const saved = await post<Workflow["deployment"]>(root + "/local/deployments/" + workflow.deployment.operation_id + "/approve",
        { operation_digest: workflow.deployment.digest });
      setNotice("Deployment approved and queued for the local worker.");
      setWorkflow({ ...workflow, deployment: saved });
    });
  }

  function cleanup() {
    void run(async () => {
      if (!workflow?.deployment) return;
      const result = await post<{ terminated: boolean }>(root + "/local/deployments/" + workflow.deployment.operation_id + "/cleanup", {});
      setNotice(result.terminated ? "Reviewed process terminated." : "Cleanup was not possible for this process.");
    });
  }

  return <details className="mv-card stack" onToggle={event => {
    if (event.currentTarget.open && !workflow) void run(async () => {});
  }}>
    <summary>Local deployment</summary>
    <p>Compose a governed local deployment for the reviewed reference application.</p>
    <button disabled={busy} onClick={compose}>Compose deployment</button>
    {workflow && <dl>
      <dt>Framework</dt><dd>{workflow.source.framework} · {workflow.source.entry_point}</dd>
      <dt>Strategy</dt><dd>{workflow.strategy.strategy.replaceAll("_", " ")}</dd>
      <dt>Eligible</dt><dd>{workflow.strategy.executable ? "executable" : "blocked: " + (workflow.strategy.blocked_reason ?? "unknown")}</dd>
      <dt>Rationale</dt><dd>{workflow.strategy.rationale}</dd>
      <dt>Workflow</dt><dd><code>{workflow.workflow_id}</code></dd>
      {workflow.deployment && <>
        <dt>Deployment</dt><dd>{workflow.deployment.status.toLowerCase().replaceAll("_", " ")}</dd>
        {workflow.deployment.receipt && workflow.deployment.receipt.observed_marker &&
          <><dt>Health</dt><dd>verified</dd></>}
      </>}
    </dl>}
    {workflow?.deployment && workflow.deployment.status === "PENDING" &&
      <button disabled={busy} onClick={approve}>Approve deployment</button>}
    {workflow?.deployment && ["VERIFIED", "OBSERVING", "RECONCILIATION_REQUIRED"].includes(workflow.deployment.status) &&
      <button disabled={busy} onClick={cleanup}>Clean up process</button>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
