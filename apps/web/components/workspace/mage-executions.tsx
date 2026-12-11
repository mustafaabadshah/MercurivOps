"use client";

import { useEffect, useState } from "react";
import { failureMessage } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";

type Receipt = {
  operation_id: string;
  pipeline_uuid: string;
  state: string;
  provider_run_id: string | null;
  verified: boolean;
  observed_state: string | null;
  unreconciled: boolean;
  failure_reason?: string | null;
};

const LABELS: Record<string, string> = {
  EXECUTED: "executed",
  FAILED: "failed",
  BLOCKED: "blocked",
  RECONCILIATION_REQUIRED: "reconciliation required",
  QUEUED: "queued",
  DISPATCHING: "dispatching",
  VERIFIED: "confirmed",
};

function label(state: string): string {
  return LABELS[state] ?? String(state ?? "queued").replaceAll("_", " ").toLowerCase();
}

function tone(item: Receipt): string {
  if (item.verified || item.state === "EXECUTED") return "success";
  if (item.state === "FAILED") return "danger";
  if (item.state === "BLOCKED" || item.state === "RECONCILIATION_REQUIRED" || item.unreconciled) return "warn";
  if (item.state === "QUEUED" || item.state === "DISPATCHING") return "accent";
  return "";
}

export function MageExecutions({ base, projectId }: { base: string; projectId: string }) {
  const [operations, setOperations] = useState<Receipt[]>([]);
  const [error, setError] = useState("");
  const [nonce, setNonce] = useState(0);
  const path = base + "/projects/" + encodeURIComponent(projectId) + "/mage/executions";

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const res = await webClient.get<{ operations: Receipt[] }>(path);
        if (active) { setOperations(res.operations); setError(""); }
      } catch (failure) {
        if (active) setError(failureMessage(failure));
      }
    })();
    return () => { active = false; };
  }, [path, nonce]);

  return <section className="workspace-sections" aria-label="Mage executions">
    <div className="row section-row">
      <h3>Mage executions</h3>
      <button onClick={() => setNonce(value => value + 1)}>Refresh</button>
    </div>
    {operations.length === 0
      ? <p className="muted">No Mage operations in this project yet.</p>
      : <ul className="mage-execution-list">
        {operations.map(item => <li key={item.operation_id} className="mage-execution-card">
          <div className="row section-row">
            <div className="stack">
              <strong>{item.operation_id}</strong>
              <span className="meta">{item.pipeline_uuid}</span>
            </div>
            <div className="row">
              <span className={["pill", tone(item)].filter(Boolean).join(" ")}>{label(item.state)}</span>
              {item.verified && <span className="pill success">verified</span>}
            </div>
          </div>
          <details>
            <summary className="meta">Execution details</summary>
            <dl className="mage-execution-meta">
              <dt>Provider run</dt><dd>{item.provider_run_id ?? "Not recorded"}</dd>
              <dt>Observed state</dt><dd>{item.observed_state ?? "Unknown"}</dd>
              <dt>Reconciliation</dt><dd>{item.unreconciled ? "Reconciliation required" : "Reconciled"}</dd>
              {item.failure_reason && <><dt>Failure reason</dt><dd>{item.failure_reason}</dd></>}
            </dl>
          </details>
        </li>)}
      </ul>}
    {error && <p role="alert">{error}</p>}
  </section>;
}