"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ApprovalMarker } from "./approval-review";

type Deployment = {
  operation_id: string;
  status: string;
  digest: string;
  proposal: { identity: { health_path: string; expected_marker: string; port: number }; deadline: number; effects: string[] };
  receipt: { observed_marker?: boolean; health_status?: number; health_body?: string };
};

const statuses: Record<string, string> = {
  PENDING: "Awaiting approval",
  QUEUED: "Approved and queued",
  DISPATCH_INTENT: "Dispatch recorded",
  OBSERVING: "Awaiting health evidence",
  BLOCKED_BEFORE_DISPATCH: "Blocked before dispatch",
  RECONCILIATION_REQUIRED: "Reconciliation required",
  VERIFIED: "Application healthy",
};

export function LocalDeploymentOperations({ base, project, conversation }: {
  base: string; project: string; conversation: string;
}) {
  const [operations, setOperations] = useState<Deployment[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const path = base + "/conversations/" + encodeURIComponent(conversation) + "/local-deployments";
    let lastJson = "[]";
    async function refresh() {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const result = await load<Deployment[]>(path, controller.signal);
        if (!controller.signal.aborted) {
          const nextJson = JSON.stringify(result);
          if (nextJson !== lastJson) { lastJson = nextJson; setOperations(result); }
        }
      } catch {
        if (!controller.signal.aborted && lastJson !== "[]") { lastJson = "[]"; setOperations([]); }
      }
    }
    void refresh();
    const timer = window.setInterval(refresh, 15000);
    return () => { controller.abort("unmount"); window.clearInterval(timer); };
  }, [base, conversation]);

  async function approve(operation: Deployment) {
    setBusy(operation.operation_id);
    setError("");
    try {
      const saved = await post<Deployment>(base + "/projects/" + encodeURIComponent(project) +
        "/local/deployments/" + operation.operation_id + "/approve", { operation_digest: operation.digest });
      setOperations(items => items.map(item => item.operation_id === saved.operation_id ? saved : item));
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      setBusy("");
    }
  }

  async function cleanup(operation: Deployment) {
    setBusy(operation.operation_id);
    setError("");
    try {
      await post(base + "/projects/" + encodeURIComponent(project) +
        "/local/deployments/" + operation.operation_id + "/cleanup", {});
      setOperations(items => items.filter(item => item.operation_id !== operation.operation_id));
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      setBusy("");
    }
  }

  if (!operations.length) return null;
  return <section className="stack" aria-label="Local deployment operations">
    {error && <p role="alert" className="banner error">{error}</p>}
    {operations.map(operation => {
      const expired = operation.proposal.deadline * 1000 <= Date.now();
      return <article key={operation.operation_id} className="conversation-evidence">
        <h3>Local application deployment</h3>
        {operation.status === "PENDING" && !expired && <ApprovalMarker id={operation.operation_id} title="Local application deployment" />}
        <p>Port {operation.proposal.identity.port} · {operation.proposal.identity.health_path}</p>
        <p role="status">{operation.status === "PENDING" && expired ? "Approval expired" :
          statuses[operation.status] ?? operation.status}</p>
        {operation.receipt.observed_marker && <p>Independent health verified for service {operation.proposal.identity.expected_marker}.</p>}
        {operation.receipt.health_status !== undefined && <p>Health status {operation.receipt.health_status}.</p>}
        {operation.status === "PENDING" && !expired && <button className="primary" disabled={Boolean(busy)}
          onClick={() => void approve(operation)}>Approve deployment</button>}
        {["VERIFIED", "OBSERVING", "RECONCILIATION_REQUIRED"].includes(operation.status) &&
          <button disabled={Boolean(busy)} onClick={() => void cleanup(operation)}>Clean up process</button>}
      </article>;
    })}
  </section>;
}
