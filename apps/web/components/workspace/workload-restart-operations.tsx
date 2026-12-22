"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { ApprovalMarker } from "./approval-review";

type Restart = {
  operation_id: string;
  status: string;
  digest: string;
  intent: {
    resource: { account_id: string; region: string; resource_id: string; canonical_id: string };
    ownership: { classification: string };
    uid: string;
    marker: string;
    deadline: number;
    effects: string[];
    cost: { incremental_compute: string; approved_maximum: string; currency: string; horizon_hours: number };
  };
  receipt: { observed_marker?: boolean; observed_generation?: number; attribution?: string };
};

const statuses: Record<string, string> = {
  PENDING: "Awaiting approval",
  QUEUED: "Approved and queued",
  DISPATCH_INTENT: "Dispatch recorded",
  OBSERVING: "Awaiting rollout evidence",
  BLOCKED_BEFORE_DISPATCH: "Blocked before dispatch",
  RECONCILIATION_REQUIRED: "Reconciliation required",
  VERIFIED: "Rollout observed",
};

export function WorkloadRestartOperations({ base, project, conversation }: {
  base: string; project: string; conversation: string;
}) {
  const [operations, setOperations] = useState<Restart[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const path = base + "/conversations/" + encodeURIComponent(conversation) + "/kube-restarts";
    let lastJson = "[]";
    async function refresh() {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const result = await load<Restart[]>(path, controller.signal);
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

  async function approve(operation: Restart) {
    setBusy(operation.operation_id);
    setError("");
    try {
      const saved = await post<Restart>(base + "/projects/" + encodeURIComponent(project) +
        "/kube/restart/" + encodeURIComponent(operation.operation_id) + "/approve",
        { operation_digest: operation.digest });
      setOperations(items => items.map(item => item.operation_id === saved.operation_id ? saved : item));
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      setBusy("");
    }
  }

  if (!operations.length) return null;
  return <section className="stack" aria-label="Kubernetes restart operations">
    {error && <p role="alert" className="banner error">{error}</p>}
    {operations.map(operation => {
      const { intent, receipt } = operation;
      const expired = intent.deadline * 1000 <= Date.now();
      return <article key={operation.operation_id} className="conversation-evidence">
        <h3>Kubernetes rolling restart</h3>
        {operation.status === "PENDING" && !expired && <ApprovalMarker id={operation.operation_id} title="Kubernetes rolling restart" />}
        <p>{intent.resource.account_id} · {intent.resource.region} · {intent.resource.resource_id.split("/").at(-1)}</p>
        <p role="status">{operation.status === "PENDING" && expired ? "Approval expired" :
          statuses[operation.status] ?? operation.status}</p>
        {intent.effects.map(effect => <p key={effect}>{effect}</p>)}
        {receipt.observed_marker && <p>Restart marker observed on the same Deployment UID.</p>}
        {receipt.observed_generation !== undefined && <p>Controller observed generation {receipt.observed_generation}.</p>}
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
          onClick={() => void approve(operation)}>Approve rolling restart</button>}
      </article>;
    })}
  </section>;
}
