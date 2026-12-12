"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ApprovalMarker } from "./approval-review";

type Evidence = {
  unified_diff?: string;
  verification?: { pre_hashes: Record<string, string | null>; post_hashes: Record<string, string | null>;
    source_hashes: Record<string, string | null> };
  reconciled?: boolean;
};

type Review = {
  id: string; device_id: string; device_name: string | null; project_id: string; status: string;
  operation_digest: string; capability_id: string; connector_instance_id: string;
  execution_workspace_id: string; source_snapshot: string; risk: string; expires_at: number;
  limits: { files: number; bytes: number }; can_approve: boolean; approved_at: number | null;
  edits: { path: string; operation: string; content: string; expected_base_sha256: string | null }[];
  result: { result?: Evidence | null; reason?: string | null };
};

const labels: Record<string, string> = {
  PENDING: "Awaiting exact approval", QUEUED: "Approved and queued", DISPATCHED: "Dispatched",
  SUCCEEDED: "Verified mutation", RECONCILIATION_REQUIRED: "Reconciliation required",
  FAILED: "Failed", BLOCKED: "Blocked", EXPIRED: "Expired", CANCELED: "Canceled",
};

export function PatchOperations({ base, conversation }: { base: string; conversation: string }) {
  const [operations, setOperations] = useState<Review[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const read = useCallback(() => load<Review[]>(base + "/conversations/" + encodeURIComponent(conversation) + "/operations"),
                           [base, conversation]);
  const polling = operations.some(item => ["PENDING", "QUEUED", "DISPATCHED"].includes(item.status));
  useEffect(() => {
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const data = await read();
        if (current) setOperations(data);
      } catch (failure) {
        if (current) setError(failureMessage(failure));
      } finally {
        if (current && polling) timer = setTimeout(refresh, 1800);
      }
    };
    void refresh();
    return () => { current = false; clearTimeout(timer); };
  }, [read, polling]);

  async function approve(item: Review) {
    setBusy(item.id);
    setError("");
    try {
      await post(base + "/devices/" + encodeURIComponent(item.device_id) +
        "/operations/" + encodeURIComponent(item.id) + "/approve", { operation_digest: item.operation_digest });
      setOperations(await read());
    } catch (failure) {
      setError(failureMessage(failure));
      const latest = await read().catch(() => null);
      if (latest) setOperations(latest);
    } finally { setBusy(""); }
  }

  if (!operations.length && !error) return null;
  return <section className="stack" aria-label="Governed operations">
    {error && <p className="banner error" role="alert">{error}</p>}
    {operations.map(item => {
      const evidence = item.result.result;
      return <article className="card stack" key={item.id}>
        <h2>Governed patch</h2>
        {item.can_approve && item.status === "PENDING" && <ApprovalMarker id={item.id} title="Proposed file changes" />}
        <p role="status">{labels[item.status] ?? item.status}</p>
        <details open={item.status === "PENDING"}>
          <summary>Review exact changes</summary>
          <details><summary>Technical details</summary><dl className="patch-scope">
            <div><dt>Operation</dt><dd><code>{item.id}</code></dd></div>
            <div><dt>Project</dt><dd><code>{item.project_id}</code></dd></div>
            <div><dt>Device</dt><dd>{item.device_name ?? item.device_id}</dd></div>
            <div><dt>Connector instance</dt><dd><code>{item.connector_instance_id}</code></dd></div>
            <div><dt>Capability</dt><dd>{item.capability_id} · {item.risk}</dd></div>
            <div><dt>Execution workspace</dt><dd><code>{item.execution_workspace_id}</code></dd></div>
            <div><dt>Source snapshot</dt><dd><code>{item.source_snapshot}</code></dd></div>
            <div><dt>Approval digest</dt><dd><code>{item.operation_digest}</code></dd></div>
            <div><dt>Limits</dt><dd>{item.limits.files} files · {item.limits.bytes.toLocaleString()} bytes</dd></div>
            <div><dt>Expiry</dt><dd>{new Date(item.expires_at * 1000).toLocaleString()}</dd></div>
          </dl></details>
          {item.edits.map(edit => <div className="stack" key={edit.path}>
            <h3>{edit.operation === "modify" ? "Modify" : "Create"} <code>{edit.path}</code></h3>
            <small>Base hash <code>{edit.expected_base_sha256 ?? "New file"}</code></small>
            <pre className="patch-content" tabIndex={0} aria-label={"Proposed contents of " + edit.path}>{edit.content}</pre>
          </div>)}
        </details>
        {item.can_approve && <button className="primary" disabled={Boolean(busy)}
          onClick={() => void approve(item)}>Approve exact changes</button>}
        {item.result.reason && <p>{item.result.reason}</p>}
        {item.status === "RECONCILIATION_REQUIRED" && <>
          <p>The worker must reconcile observed file state before the outcome can be confirmed.</p>
          <button onClick={() => void read().then(setOperations).catch(failure => setError(failureMessage(failure)))}>
            Refresh operation status
          </button>
        </>}
        {evidence?.unified_diff && <div className="stack">
          <h3>Actual diff</h3>
          <pre className="patch-content" tabIndex={0} aria-label="Actual patch diff">{evidence.unified_diff}</pre>
        </div>}
        {evidence?.verification && <details>
          <summary>Verified file hashes</summary>
          <dl className="patch-scope">
            {Object.entries(evidence.verification.post_hashes).map(([path, digest]) => <div key={path}>
              <dt><code>{path}</code></dt>
              <dd>Before <code>{evidence.verification?.pre_hashes[path] ?? "Absent"}</code></dd>
              <dd>After <code>{digest ?? "Absent"}</code></dd>
              <dd>Original source <code>{evidence.verification?.source_hashes[path] ?? "Absent"}</code></dd>
            </div>)}
          </dl>
        </details>}
      </article>;
    })}
  </section>;
}
