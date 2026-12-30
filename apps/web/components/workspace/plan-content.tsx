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

const STATUS_LABELS: Record<string, string> = {
  APPROVAL_REQUIRED_AT_CREATION: "Waiting for your approval", APPROVAL_REQUESTED: "Waiting for your approval",
  PENDING_APPROVAL: "Waiting for your approval", AWAITING_APPROVAL: "Waiting for your approval",
  APPROVED: "Approved", APPROVAL_EXPIRED: "Approval expired", CANCELLED: "Cancelled",
  MERGED: "Merged", PULL_REQUEST_OPEN: "Pull request opened", OPENING_PULL_REQUEST: "Opening the pull request",
  CHANGES_WAITING: "Changes waiting for your approval", CHANGES_EXPIRED: "Changes expired",
  CHANGES_DISMISSED: "Changes dismissed",
  NOT_CONFIRMED: "Check GitHub", BLOCKED: "Blocked",
  REPLACED: "Replaced by a newer plan", OUT_OF_DATE: "Out of date: the code has changed",
  NOT_OPEN: "No longer open: ask again in its chat", CANNOT_APPROVE: "Cannot be approved: not tied to a code version",
};

export const statusLabel = (code: string | undefined) => code ? STATUS_LABELS[code]
  ?? code.charAt(0) + code.slice(1).toLowerCase().replaceAll("_", " ") : "";

/** Shared read-only representation of the plan fields supplied by the workspace. */
export function PlanContent({ plan }: { plan: PlanSummary }) {
  const status = statusLabel(plan.status) || "Status unavailable";
  const missing = [
    !plan.objective && "objective", !Array.isArray(plan.dependencies) && "dependencies",
    !Array.isArray(plan.acceptance_criteria) && "acceptance criteria",
    !Array.isArray(plan.source_references) && "source references", !Array.isArray(plan.unknowns) && "open questions",
  ].filter(Boolean);
  return <div className="stack plan-content">
    <div className="row">
      <strong>{plan.summary?.replace(/\s*\(R\d\)$/, "") || "Execution plan"}</strong>
      <small className="pill">{status}</small>
    </div>
    {plan.objective && plan.objective !== plan.summary && <p><strong>Objective</strong> · {plan.objective}</p>}
    {!!plan.steps?.length && <ol>{plan.steps.map((step, index) => <li key={index}>{stepLabel(step, index)}</li>)}</ol>}
    <details data-review>
      <summary className="muted">Plan details</summary>
      <small className="muted">Plan {plan.plan_id || "—"} · revision {plan.revision ?? "—"} · digest {plan.digest ? plan.digest.slice(0, 16) : "—"}</small>
      {missing.length > 0 && <small className="muted"> · Not recorded: {missing.join(", ")}</small>}
      {([
        ["Dependencies", plan.dependencies], ["Acceptance criteria", plan.acceptance_criteria],
        ["Source references", plan.source_references], ["Open questions", plan.unknowns],
      ] as const).map(([label, values]) => values?.length ? <div key={label} className="stack">
        <strong>{label}</strong><ul>{values.map((value, index) => <li key={index}>{stepLabel(value, index)}</li>)}</ul>
      </div> : null)}
    </details>
  </div>;
}
