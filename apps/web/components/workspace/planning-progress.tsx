import type { Activity, PlanSummary } from "./conversation-types";

type Props = {
  plans: PlanSummary[]; activity: Activity[]; delegations: unknown[];
  status: string; verificationStatus?: string; canRefresh: boolean;
  refresh: "idle" | "loading" | "loaded" | "error"; onRefresh: () => void;
};

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && !!item.trim()) : [];
}

/** Read-only view of saved planning evidence. Refreshing never starts work. */
export function PlanningProgress({ plans, activity, delegations, status, verificationStatus, canRefresh, refresh, onRefresh }: Props) {
  if (!plans.length && !activity.some(item => item.kind === "plan" || item.kind === "delegation")) return null;
  const findings = delegations.flatMap(value => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const record = value as Record<string, unknown>;
    const handoff = record.document_handoff && typeof record.document_handoff === "object" && !Array.isArray(record.document_handoff)
      ? record.document_handoff as Record<string, unknown> : record.findings || record.unknowns ? record : {};
    const name = typeof record.specialist === "string" ? record.specialist : "Specialist";
    const facts = strings(handoff.findings);
    const unknowns = strings(handoff.unknowns);
    const refs = strings(handoff.evidence_refs);
    return facts.length || unknowns.length || refs.length ? [{ name, facts, unknowns, refs }] : [];
  });
  const interrupted = ["INTERRUPTED", "UNKNOWN", "FAILED", "CANCELLED"].includes(status)
    || verificationStatus === "PARTIAL_COMPLETION";
  // Nothing saved and nothing to refresh: an empty card only adds noise.
  if (!plans.length && !findings.length && !(interrupted && canRefresh)) return null;
  return <section className="card stack" aria-label="Saved planning progress">
    <strong>Planning progress</strong>
    <p className="muted">Recorded run status · {status || "Status unavailable"}</p>
    {verificationStatus && <p className="muted">Verification · {verificationStatus}</p>}
    {plans.length > 0 && <p className="muted">{plans.length} recorded plan{plans.length === 1 ? "" : "s"} available below.</p>}
    {findings.length > 0 ? <details>
      <summary>Saved specialist findings</summary>
      {findings.map((item, index) => <div key={index} className="stack">
        <strong>{item.name}</strong>
        {!!item.facts.length && <ul>{item.facts.map((fact, i) => <li key={i}>{fact}</li>)}</ul>}
        {!!item.unknowns.length && <p>Open questions · {item.unknowns.join(" · ")}</p>}
        {!!item.refs.length && <p>References · {item.refs.join(" · ")}</p>}
      </div>)}
    </details> : <p className="muted">No structured specialist findings are available in this record.</p>}
    {interrupted && canRefresh && <div className="stack">
      <p className="muted">Refresh reads the saved record. It does not rerun the review.</p>
      <button type="button" className="ghost" disabled={refresh === "loading"} onClick={onRefresh}>
        {refresh === "loading" ? "Loading saved progress…" : "Refresh saved progress"}
      </button>
      {refresh === "loaded" && <p role="status">Saved progress refreshed.</p>}
      {refresh === "error" && <p role="alert">Could not refresh saved progress. Existing details are still shown.</p>}
    </div>}
  </section>;
}
