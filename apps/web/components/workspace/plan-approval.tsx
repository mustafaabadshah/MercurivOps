"use client";

import { useState } from "react";
import { failureMessage, post } from "../../lib/workspace-api";
import type { PlanSummary } from "./conversation-types";

/** Records the owner's approval on the server first; work starts only after it is confirmed. */
export function PlanApproval({ base, conversation, run, plan, owner, busy, onApproved }: {
  base: string; conversation: string | null; run: string; plan: PlanSummary; owner: boolean; busy: boolean;
  onApproved: (digest: string) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const approved = plan.status === "APPROVED";
  const closed = ["APPROVAL_EXPIRED", "CANCELLED", "OUT_OF_DATE"].includes(plan.status ?? "");
  const ready = Boolean(conversation && run && plan.plan_id && plan.digest);

  async function approve() {
    if (saving || busy || !ready) return;
    setSaving(true); setError("");
    try {
      const result = await post<{ digest: string; status: string }>(
        `${base}/conversations/${encodeURIComponent(conversation!)}/runs/${encodeURIComponent(run)}`
        + `/plans/${encodeURIComponent(plan.plan_id!)}/approve`, { digest: plan.digest });
      if (result.status !== "approved" || !result.digest) throw new Error("The server did not confirm the approval.");
      onApproved(result.digest);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setSaving(false); }
  }

  if (!owner) return <p className="muted">A workspace owner must approve this plan.</p>;
  if (closed) return <p className="muted">{plan.status === "CANCELLED" ? "This plan was cancelled."
    : plan.status === "OUT_OF_DATE" ? "The code has changed since this plan was written." : "This approval expired."} Ask for a new plan to continue.</p>;
  return <>
    <button type="button" className="primary" data-testid="chat-plan-approve"
      data-next-step={approved ? undefined : "Read the plan, then approve it"} data-next-action="Review plan"
      disabled={busy || saving || !ready} onClick={() => void approve()}>
      {saving ? "Approving…" : busy ? "Working…" : approved ? "Start work" : "Approve & start"}
    </button>
    {!ready && !busy && <small className="muted">Available once this plan is saved.</small>}
    {error && <div className="error" role="alert">Not approved. {error}</div>}
  </>;
}
