import type { Activity, BudgetInterrupt, BudgetStageSummary, PlanSummary } from "./conversation-types";

/** Raw tool payloads (JSON, Command(...)) are for logs, not for people. */
export function plainText(value: string): string {
  return /^\s*(\{|\[\{|Command\()/.test(value) ? "" : value;
}

export function buildManagedInterrupt(threadId: string, rawPayload: Record<string, unknown> | undefined) {
  if (!threadId || !rawPayload || typeof rawPayload.requirement !== "string") return null;
  return {
    thread_id: threadId,
    payload: {
      requirement: rawPayload.requirement,
      provider_id: typeof rawPayload.provider_id === "string" ? rawPayload.provider_id : "github",
      toolkit: typeof rawPayload.toolkit === "string" ? rawPayload.toolkit : "github",
      authorize_url: typeof rawPayload.authorize_url === "string" ? rawPayload.authorize_url : undefined,
      attempt_id: typeof rawPayload.attempt_id === "string" ? rawPayload.attempt_id : undefined,
      message: typeof rawPayload.message === "string" ? rawPayload.message : "Authorization required.",
      repository_name: typeof rawPayload.repository_name === "string" ? rawPayload.repository_name : undefined,
      resource_id: typeof rawPayload.resource_id === "string" ? rawPayload.resource_id : undefined,
      connection_id: typeof rawPayload.connection_id === "string" ? rawPayload.connection_id : undefined,
    },
  };
}

export function budgetInterruptFromPayload(raw: unknown): BudgetInterrupt | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const payload = raw as Record<string, unknown>;
  const reason = typeof payload.reason === "string" ? payload.reason : "";
  const kind = typeof payload.kind === "string" ? payload.kind : "";
  const isBudget = kind === "budget_exhausted"
    || ["turn_budget_exhausted", "whole_run_allowance_exhausted"].includes(reason);
  if (!isBudget) return null;
  const stringList = (value: unknown) =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  const stages = Array.isArray(payload.stages)
    ? payload.stages.filter((item): item is BudgetStageSummary => Boolean(item) && typeof item === "object")
    : [];
  return {
    reason: reason || "turn_budget_exhausted",
    message: typeof payload.message === "string" && payload.message.trim()
      ? payload.message : "Run paused — resource limit reached.",
    detail: typeof payload.detail === "string" && payload.detail.trim() ? payload.detail : undefined,
    resumable: payload.resumable !== false,
    resume_from: typeof payload.resume_from === "string" ? payload.resume_from : null,
    completed_stages: stringList(payload.completed_stages),
    incomplete_stages: stringList(payload.incomplete_stages),
    stages,
    remaining: payload.remaining && typeof payload.remaining === "object" && !Array.isArray(payload.remaining)
      ? payload.remaining as Record<string, unknown> : null,
    verification_status: typeof payload.verification_status === "string" ? payload.verification_status : undefined,
    evidence_available: payload.evidence_available && typeof payload.evidence_available === "object"
      && !Array.isArray(payload.evidence_available)
      ? payload.evidence_available as Record<string, unknown> : null,
  };
}

export function planFromPayload(payload: Record<string, unknown>): PlanSummary {
  return {
    plan_id: typeof payload.plan_id === "string" ? payload.plan_id : undefined,
    revision: typeof payload.revision === "number" ? payload.revision : undefined,
    digest: typeof payload.digest === "string" ? payload.digest : typeof payload.plan_digest === "string" ? payload.plan_digest : undefined,
    summary: typeof payload.summary === "string" ? payload.summary : typeof payload.step_summary === "string" ? payload.step_summary : undefined,
    status: typeof payload.status === "string" ? payload.status : typeof payload.approval_state === "string" ? payload.approval_state
      : payload.approval_required === true ? "APPROVAL_REQUIRED_AT_CREATION" : undefined,
    steps: Array.isArray(payload.steps) ? payload.steps : undefined,
    workflow_id: typeof payload.workflow_id === "string" ? payload.workflow_id : undefined,
    validation: payload.validation,
    objective: typeof payload.objective === "string" ? payload.objective : undefined,
    dependencies: Array.isArray(payload.dependencies) ? payload.dependencies : undefined,
    acceptance_criteria: Array.isArray(payload.acceptance_criteria) ? payload.acceptance_criteria : undefined,
    source_references: Array.isArray(payload.source_references) ? payload.source_references : undefined,
    unknowns: Array.isArray(payload.unknowns) ? payload.unknowns : undefined,
    // Which code the plan was written for; approval is refused once that has changed.
    base_commit: typeof payload.base_commit === "string" ? payload.base_commit : undefined,
    evidence_revision: typeof payload.evidence_revision === "string" ? payload.evidence_revision : undefined,
  };
}

export function mergePlanSummary(previous: PlanSummary, incoming: PlanSummary): PlanSummary {
  return { ...previous, ...Object.fromEntries(Object.entries(incoming).filter(([, value]) => value !== undefined)) };
}

export function activityFromEvent(type: string, payload: Record<string, unknown>): Activity | null {
  const textOf = (value: unknown, fallback = "") => typeof value === "string" && value.trim() ? value : fallback;
  switch (type) {
    case "tool_started":
    case "tool_completed":
    case "tool_failed": {
      const callId = textOf(payload.call_id);
      const rawName = textOf(payload.name) || textOf(payload.tool) || "tool";
      const verdict = textOf(payload.policy_decision) || (payload.allowed === false ? "blocked" : "");
      const detail = [
        textOf(payload.kind), textOf(payload.specialist),
        textOf(payload.status), plainText(textOf(payload.reason) || textOf(payload.summary)),
        verdict ? `policy ${verdict}` : "",
        typeof payload.duration_ms === "number" ? `${payload.duration_ms}ms` : "",
        textOf(payload.evidence_ref),
      ].filter(Boolean).join(" · ");
      return {
        kind: "tool",
        text: `${type === "tool_started" ? "Started" : type === "tool_completed" ? "Finished" : "Failed"}: ${rawName.replaceAll("_", " ")}`,
        callId,
        detail: detail || undefined,
      };
    }
    case "delegation_started":
    case "delegation_completed":
    case "delegation_failed": {
      const specialist = textOf(payload.specialist) || textOf(payload.delegated_role) || textOf(payload.agent) || "specialist";
      const objective = textOf(payload.objective) || textOf(payload.task) || textOf(payload.child_task);
      const label = type === "delegation_started" ? "Delegated" : type === "delegation_completed" ? "Delegation finished" : "Delegation failed";
      return {
        kind: "delegation",
        text: `${label}: ${specialist}${objective ? " — " + objective.slice(0, 160) : ""}`,
        callId: textOf(payload.delegation_id) || undefined,
        detail: textOf(payload.reason) || undefined,
        specialist,
        objective: objective || undefined,
        phase: type === "delegation_started" ? "started" : type === "delegation_completed" ? "completed" : "failed",
      };
    }
    case "plan_created":
    case "plan_updated":
    case "plan_approval_required": {
      const digest = textOf(payload.digest) || textOf(payload.plan_digest);
      const summary = textOf(payload.summary) || textOf(payload.step_summary) || textOf(payload.reason);
      const label = type === "plan_updated" ? "Plan updated" : type === "plan_approval_required" ? "Plan review required" : "Plan drafted";
      return {
        kind: "plan",
        text: `${label}${digest ? " · " + digest.slice(0, 12) : ""}${summary ? " · " + summary.slice(0, 160) : ""}`,
        detail: textOf(payload.status) || textOf(payload.approval_state) || undefined,
      };
    }
    case "verification_started":
    case "verification_completed":
      return {
        kind: "verification",
        text: `Verification ${type === "verification_completed" ? textOf(payload.status, "completed") : "started"}`,
        detail: textOf(payload.reason) || undefined,
      };
    case "workflow_started":
    case "workflow_investigation_result":
    case "workflow_completed":
    case "workflow_failed": {
      const wfId = textOf(payload.workflow_id);
      const status = textOf(payload.status);
      const reason = textOf(payload.reason) || textOf(payload.code);
      const label = type === "workflow_started" ? "started" : type === "workflow_failed" ? "failed" : "completed";
      return {
        kind: "workflow",
        text: `CI investigation ${label}${wfId ? " · " + wfId.slice(0, 12) : ""}${status ? " · " + status : ""}${reason ? " · " + reason.slice(0, 120) : ""}`,
      };
    }
    case "interrupt":
    case "run_interrupted": {
      const budget = budgetInterruptFromPayload(payload);
      if (budget) {
        const detail = [
          budget.completed_stages.length ? `Completed: ${budget.completed_stages.join(", ")}` : "",
          budget.incomplete_stages.length ? `Incomplete: ${budget.incomplete_stages.join(", ")}` : "",
          budget.resume_from ? `Resume from: ${budget.resume_from}` : "",
        ].filter(Boolean).join(" · ");
        return {
          kind: "interrupt",
          text: "Run paused — resource limit reached",
          detail: detail || budget.detail,
        };
      }
      const reason = textOf(payload.reason);
      return { kind: "interrupt", text: `Run paused${reason ? ": " + reason : " for review"}` };
    }
    case "auth_required":
    case "auth_pending":
    case "account_selection_required":
    case "grant_required":
    case "granted":
    case "connected":
    case "resumed":
    case "completed":
    case "cancelled":
    case "failed":
    case "approval_required":
    case "managed_phase": {
      const phase = textOf(payload.phase) || type;
      const toolkit = textOf(payload.toolkit);
      return { kind: "interrupt", text: `Authorization phase: ${phase}${toolkit ? " · " + toolkit : ""}` };
    }
    case "run_started": return { kind: "status", text: "Waiting for the model to answer" };
    case "run_resumed": return { kind: "status", text: "Agent run resumed" };
    case "run_completed": return { kind: "status", text: "Agent run completed" };
    case "run_failed": return {
      kind: "status",
      text: `Agent run failed${textOf(payload.error_type) ? " · " + textOf(payload.error_type) : ""}`,
    };
    case "run_cancelled": return { kind: "status", text: "Run cancelled. Accepted operations retain their recorded outcomes." };
    case "cancellation_requested": return { kind: "status", text: "Cancellation requested" };
    default: return null;
  }
}
