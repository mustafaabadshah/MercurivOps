"use client";

import { useCallback, useEffect, useState } from "react";
import type { PlanSummary } from "../components/workspace/conversation-types";
import { failureMessage, load } from "./workspace-api";

type PlanRecord = PlanSummary & { plan_type?: string; requested_risk_level?: string };
export type WorkspaceRun = {
  id: string; conversation_id: string | null; thread_id: string | null;
  status: string; summary: string; created_at: number; cancel_requested: boolean;
  drafted_plans?: PlanRecord[];
};
/** ``waits``: the person can approve something here now. The badge counts exactly these rows. */
export type ActivityPlan = PlanRecord & { runId: string; conversationId: string | null; createdAt: number; waits: boolean };
type Change = { plan_id?: string; status: string; merged?: boolean; title?: string };
type OpenChat = { conversationId: string | null; runId: string; plans: PlanRecord[] };

const PLAN_WAITS = ["APPROVAL_REQUIRED_AT_CREATION", "APPROVAL_REQUESTED", "PENDING_APPROVAL", "AWAITING_APPROVAL"];
const CHANGE_WAITS = ["PROPOSED", "APPROVED"];
const OUTCOME: Record<string, string> = {
  PROPOSED: "CHANGES_WAITING", APPROVED: "CHANGES_WAITING", EXECUTING: "OPENING_PULL_REQUEST",
  EXECUTED: "PULL_REQUEST_OPEN", BLOCKED: "BLOCKED", RECONCILIATION_REQUIRED: "NOT_CONFIRMED", EXPIRED: "CHANGES_EXPIRED",
  DISMISSED: "CHANGES_DISMISSED",
};

/** Approval is refused for a plan written for code that has since changed, so no screen should offer it. */
export const planOutOfDate = (plan: PlanSummary, commits: string[]) => PLAN_WAITS.includes(plan.status ?? "")
  && Boolean(plan.base_commit) && commits.length > 0 && !commits.includes(String(plan.base_commit));

/** What really happened to a plan: its saved file changes and pull request say more than its approval does. */
export function planOutcome(recorded: string | undefined, changes: Change[]): string | undefined {
  if (changes.some(change => change.merged)) return "MERGED";
  // A dismissed set of changes does not hide what an earlier one became.
  const last = changes.filter(change => change.status !== "DISMISSED").at(-1) ?? changes.at(-1);
  return last ? OUTCOME[last.status] ?? last.status : recorded;
}

/** Plans newest first, each with its real outcome and whether it waits for the person.
 * A plan can only be approved in its chat's newest run, for the code version it was written for. */
export function summarize(runs: WorkspaceRun[], changes: Record<string, Change[] | undefined>,
  newest: Record<string, string | undefined>, commits: string[], open?: OpenChat) {
  const plans: ActivityPlan[] = [];
  const seen = new Set<string>();
  const planned = new Set<string>();
  const known = new Set<string>();
  // Newest run first, so the first sight of a plan is its latest record.
  const all = [...runs].sort((a, b) => b.created_at - a.created_at);
  // The open chat's plans, in case the list has not caught up with them or they are older than it goes.
  const shown: WorkspaceRun | null = open ? { id: open.runId, conversation_id: open.conversationId, drafted_plans: open.plans,
    created_at: 0, thread_id: null, status: "", summary: "", cancel_requested: false } : null;
  if (shown) all.push(shown);
  for (const run of all) {
    for (const plan of [...(Array.isArray(run.drafted_plans) ? run.drafted_plans : [])].reverse()) {
      const key = plan.plan_id || plan.digest || `${run.id}:${plan.summary}`;
      if (seen.has(key)) continue;
      seen.add(key);
      if (plan.plan_id) known.add(plan.plan_id);
      const chat = run.conversation_id;
      const found = chat ? changes[chat] : [];
      const mine = (found ?? []).filter(change => change.plan_id === plan.plan_id);
      // Until its chat's changes are read, an expired approval may really be a merged pull request.
      let status = found === undefined ? undefined : planOutcome(plan.status, mine);
      let waits = mine.some(change => CHANGE_WAITS.includes(change.status));
      if (status !== undefined && !mine.length && PLAN_WAITS.includes(plan.status ?? "")) {
        const newer = planned.has(chat ?? run.id);
        if (newer) status = "REPLACED";
        else if (plan.workflow_id) waits = true;
        // A plan only the open chat holds may not say its code version yet; that chat shows its approve button.
        else if (run === shown && !plan.base_commit) waits = true;
        else if (!plan.base_commit || !plan.evidence_revision) status = "CANNOT_APPROVE";
        else if (!commits.includes(String(plan.base_commit))) status = "OUT_OF_DATE";
        else if (chat && newest[chat] === undefined) status = undefined;
        else if (chat && newest[chat] !== run.id) status = "NOT_OPEN";
        else waits = true;
      }
      planned.add(chat ?? run.id);
      plans.push({ ...plan, status, waits, runId: run.id, conversationId: chat, createdAt: run.created_at });
    }
  }
  // Changes waiting for a plan older than the list still need a row, or the badge would count what cannot be seen.
  for (const [chat, found] of Object.entries(changes)) {
    for (const change of found ?? []) {
      if (!CHANGE_WAITS.includes(change.status) || !change.plan_id || known.has(change.plan_id)) continue;
      known.add(change.plan_id);
      plans.push({ plan_id: change.plan_id, summary: change.title, status: "CHANGES_WAITING", waits: true,
        runId: "", conversationId: chat, createdAt: 0 });
    }
  }
  return { plans, waiting: plans.filter(plan => plan.waits).length };
}

/** One reading of recent activity, shared by the sidebar badge and the Activity page. */
export function useActivity(base: string, again: unknown, commits: string[], open?: OpenChat) {
  const [runs, setRuns] = useState<WorkspaceRun[]>([]);
  const [changes, setChanges] = useState<Record<string, Change[] | undefined>>({});
  const [newest, setNewest] = useState<Record<string, string | undefined>>({});
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    let current = true;
    const read = async () => {
      try {
        const found = await load<WorkspaceRun[]>(base + "/runs?limit=20");
        if (!Array.isArray(found)) throw new Error("The execution history response was invalid.");
        if (!current) return;
        setRuns(found); setLoaded(true); setError("");
        const planned = found.filter(run => run.drafted_plans?.length && run.conversation_id);
        await Promise.all([...new Set(planned.map(run => run.conversation_id!))].map(async chat => {
          const path = `${base}/conversations/${encodeURIComponent(chat)}`;
          try {
            const answer = await load<{ proposals?: Change[] }>(`${path}/change-proposals`);
            if (current) setChanges(all => ({ ...all, [chat]: answer.proposals ?? [] }));
          } catch {
            // Without them the plan keeps the status recorded on it.
            if (current) setChanges(all => ({ ...all, [chat]: all[chat] ?? [] }));
          }
          // Only a waiting plan needs to know whether its chat still shows it.
          if (!planned.some(run => run.conversation_id === chat
            && run.drafted_plans!.some(plan => PLAN_WAITS.includes(plan.status ?? "")))) return;
          try {
            const chatRuns = await load<{ id: string }[]>(`${path}/runs`);
            if (current) setNewest(all => ({ ...all, [chat]: chatRuns[0]?.id ?? "" }));
          } catch { /* that plan stays without a status, and uncounted */ }
        }));
      } catch (failure) {
        if (current) { setError(failureMessage(failure)); setLoaded(true); }
      }
    };
    void read();
    const timer = window.setInterval(() => void read(), 60_000);
    return () => { current = false; window.clearInterval(timer); };
  }, [base, revision, again]);

  return { runs, loaded, error, reload, ...summarize(runs, changes, newest, commits, open) };
}
