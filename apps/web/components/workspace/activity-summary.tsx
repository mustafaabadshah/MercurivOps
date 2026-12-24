import type { Activity } from "./conversation-types";

const categories = [
  ["status", "Run updates"],
  ["delegation", "Specialist activity"],
  ["plan", "Plan updates"],
  ["verification", "Verification"],
] as const;

/** Summarizes recorded events without inferring that an unrecorded stage finished. */
export function ActivitySummary({ activity, delegations = [] }: { activity: Activity[]; delegations?: unknown[] }) {
  if (!activity.length && !delegations.length) return null;
  const counts = categories.map(([kind, label]) => ({
    kind, label, count: activity.filter(item => item.kind === kind).length,
  })).filter(item => item.count > 0);
  const latest = activity[activity.length - 1];
  const handoffs = activity.filter(item => item.kind === "delegation");
  const recordedIds = new Set(handoffs.map(item => item.callId).filter(Boolean));
  const additional = delegations.flatMap(value => {
    if (typeof value === "string") return [{ name: value, id: "" }];
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const record = value as Record<string, unknown>;
    const name = typeof record.specialist === "string" ? record.specialist : "";
    const id = typeof record.delegation_id === "string" ? record.delegation_id : "";
    return name && (!id || !recordedIds.has(id)) ? [{ name, id }] : [];
  });
  const stages = activity.filter(item => ["status", "delegation", "plan", "verification", "interrupt"].includes(item.kind)).slice(-12);
  return <section className="activity-summary" aria-label="Recorded run activity">
    <strong>Run activity</strong>
    {latest && <p className="muted">Latest recorded update · {latest.text}</p>}
    {counts.length > 0 && <ul aria-label="Recorded event categories">
      {counts.map(item => <li key={item.kind}>{item.label} <span>{item.count}</span></li>)}
    </ul>}
    {(handoffs.length > 0 || additional.length > 0) && <div className="activity-detail" aria-label="Specialist handoffs">
      <strong>Specialist handoffs</strong>
      <ol>{handoffs.map((item, index) => <li key={item.callId || index}>
        <span>{item.specialist || item.text}</span> · {item.phase || "Recorded"}
        {item.objective && <p className="muted">{item.objective}</p>}
        {item.detail && <p className="muted">{item.detail}</p>}
      </li>)}{additional.map((item, index) => <li key={item.id || `record-${index}`}>
        {item.name} · Recorded delegation
      </li>)}</ol>
    </div>}
    {stages.length > 0 && <details className="activity-detail">
      <summary>Recorded stage progress</summary>
      <ol>{stages.map((item, index) => <li key={index}>{item.text}</li>)}</ol>
    </details>}
  </section>;
}
