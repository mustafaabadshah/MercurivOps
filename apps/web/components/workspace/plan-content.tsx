import type { PlanSummary } from "./conversation-types";

function stepLabel(step: unknown, index: number) {
  if (typeof step === "string" && step.trim()) return step;
  if (step && typeof step === "object" && !Array.isArray(step)) {
    const record = step as Record<string, unknown>;
    for (const key of ["summary", "title", "description", "action", "name"]) {
      if (typeof record[key] === "string" && record[key].trim()) return record[key];
    }
  }
  return `Step ${index + 1}`;
}

/** Shared read-only representation of the plan fields supplied by the workspace. */
export function PlanContent({ plan }: { plan: PlanSummary }) {
  const status = plan.status === "APPROVAL_REQUIRED_AT_CREATION" ? "Approval required at creation"
    : plan.status === "APPROVAL_REQUESTED" ? "Approval requested" : plan.status === "APPROVED" ? "Approved"
    : plan.status === "APPROVAL_EXPIRED" ? "Approval expired" : plan.status || "Status unavailable";
  const missing = [
    !plan.objective && "objective", !Array.isArray(plan.dependencies) && "dependencies",
    !Array.isArray(plan.acceptance_criteria) && "acceptance criteria",
    !Array.isArray(plan.source_references) && "source references", !Array.isArray(plan.unknowns) && "open questions",
  ].filter(Boolean);
  return <div className="stack plan-content">
    <div className="row">
      <strong>{plan.summary || "Execution plan"}</strong>
      <small className="pill">{status}</small>
    </div>
    <small className="muted">Plan {plan.plan_id || "—"} · revision {plan.revision ?? "—"} · digest {plan.digest ? plan.digest.slice(0, 16) : "—"}</small>
    {plan.objective && plan.objective !== plan.summary && <p><strong>Objective</strong> · {plan.objective}</p>}
    {!!plan.steps?.length && <ol>{plan.steps.map((step, index) => <li key={index}>{stepLabel(step, index)}</li>)}</ol>}
    {([
      ["Dependencies", plan.dependencies], ["Acceptance criteria", plan.acceptance_criteria],
      ["Source references", plan.source_references], ["Open questions", plan.unknowns],
    ] as const).map(([label, values]) => values?.length ? <div key={label} className="stack">
      <strong>{label}</strong><ul>{values.map((value, index) => <li key={index}>{stepLabel(value, index)}</li>)}</ul>
    </div> : null)}
    {missing.length > 0 && <small className="muted">Not recorded · {missing.join(", ")}</small>}
  </div>;
}
