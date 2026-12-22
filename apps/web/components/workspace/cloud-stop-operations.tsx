"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ApprovalMarker } from "./approval-review";

type Stop = {
  operation_id: string;
  status: string;
  digest: string;
  intent: {
    resource: { account_id: string; region: string; resource_id: string; canonical_id: string };
    ownership: { classification: string };
    precondition: string;
    postcondition: string;
    effects: string[];
    deadline: number;
    cost: { incremental_compute: string; approved_maximum: string; currency: string; horizon_hours: number };
  };
  receipt: { observed_state?: string; attribution?: string; arm_status?: string; operation_status?: string };
};

const statuses: Record<string, string> = {
  PENDING: "Awaiting approval",
  QUEUED: "Approved and queued",
  DISPATCH_INTENT: "Dispatch recorded",
  OBSERVING: "Awaiting provider and VM evidence",
  BLOCKED_BEFORE_DISPATCH: "Blocked before dispatch",
  RECONCILIATION_REQUIRED: "Reconciliation required",
  VERIFIED: "Stopped state observed",
};

export function CloudStopOperations({ base, project, conversation, provider = "aws" }: {
  base: string; project: string; conversation: string; provider?: "aws" | "azure" | "gcp";
}) {
  const azure = provider === "azure";
  const gcp = provider === "gcp";
  const [operations, setOperations] = useState<Stop[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const path = base + "/conversations/" + encodeURIComponent(conversation) +
      (azure ? "/azure-deallocations" : gcp ? "/gcp-stops" : "/cloud-stops");
    let lastJson = "[]";
    async function refresh() {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const result = await load<Stop[]>(path, controller.signal);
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
  }, [base, conversation, azure, gcp]);

  async function approve(operation: Stop) {
    setBusy(operation.operation_id);
    setError("");
    try {
      const saved = await post<Stop>(base + "/projects/" + encodeURIComponent(project) +
        (azure ? "/azure-cloud/deallocate/" : gcp ? "/gcp/stop/" : "/aws/stop/") +
        encodeURIComponent(operation.operation_id) + "/approve", { operation_digest: operation.digest });
      setOperations(items => items.map(item => item.operation_id === saved.operation_id ? saved : item));
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      setBusy("");
    }
  }

  if (!operations.length) return null;
  return <section className="stack" aria-label={azure ? "Azure VM operations" : gcp ? "GCP instance operations" : "EC2 operations"}>
    {error && <p role="alert" className="banner error">{error}</p>}
    {operations.map(operation => {
      const { intent, receipt } = operation;
      const expired = intent.deadline * 1000 <= Date.now();
      const title = gcp ? "Google Cloud instance stop" : azure ? "Azure VM deallocation" : "Graceful EC2 stop";
      return <article key={operation.operation_id} className="conversation-evidence">
        <h3>{title}</h3>
        {operation.status === "PENDING" && !expired && <ApprovalMarker id={operation.operation_id} title={title} />}
        <p>{intent.resource.account_id} · {intent.resource.region} · {intent.resource.resource_id.split("/").at(-1)}</p>
        <p role="status">{operation.status === "PENDING" && expired ? "Approval expired" :
          azure && operation.status === "VERIFIED" ? "Deallocated state observed" : statuses[operation.status] ?? operation.status}</p>
        <p>Expected state changes from {intent.precondition} to {intent.postcondition}.</p>
        {intent.effects.map(effect => <p key={effect}>{effect}</p>)}
        {receipt.observed_state && <p>Observed state: {receipt.observed_state.toLowerCase()}</p>}
        {receipt.arm_status && <p>ARM operation status {receipt.arm_status}</p>}
        {gcp && receipt.operation_status && <p>GCP operation status {receipt.operation_status}</p>}
        {receipt.attribution === "STATE_OBSERVED_ATTRIBUTION_UNKNOWN" && <p>Which action caused this state remains uncertain.</p>}
        <details>
          <summary>Scope, ownership and cost</summary>
          <p>{intent.ownership.classification.toLowerCase().replaceAll("_", " ")}</p>
          <p>Reviewed incremental estimate {intent.cost.currency} {intent.cost.incremental_compute} over {intent.cost.horizon_hours} h.
            Approved limit {intent.cost.currency} {intent.cost.approved_maximum}.</p>
          <p>Approval expires {new Date(intent.deadline * 1000).toLocaleString()}.</p>
          <code>{intent.resource.canonical_id}</code>
        </details>
        {operation.status === "PENDING" && !expired && <button className="primary" disabled={Boolean(busy)}
          onClick={() => void approve(operation)}>{gcp ? "Approve graceful stop" : azure ? "Approve deallocation" : "Approve graceful stop"}</button>}
      </article>;
    })}
  </section>;
}
