"use client";

import { PlanContent } from "./plan-content";
import type { PlanSummary } from "./conversation-types";

export interface DecisionPanelProps {
  status: string;
  approvalState: string;
  awaitingDecision: boolean;
  busy: boolean;
  error: string;
  notice: string;
  onDecide: (action: "approve" | "reject") => void;
  disabledReason?: string;
  approveLabel?: string;
  rejectLabel?: string;
  canDecide?: boolean;
  ownerRequiredNotice?: string;
}

export function DecisionPanel({
  status,
  approvalState,
  awaitingDecision,
  busy,
  error,
  notice,
  onDecide,
  disabledReason,
  approveLabel = "Approve",
  rejectLabel = "Reject",
  canDecide = true,
  ownerRequiredNotice = "Owner decision required for this proposal.",
}: DecisionPanelProps) {
  const state = approvalState.toUpperCase();
  const decisionLabel = state === "APPROVED" ? "Approved" : state === "REJECTED" ? "Rejected"
    : state === "RECORDED" ? "Recorded" : "Pending";
  const decisionTone = state === "APPROVED" || state === "RECORDED" ? "success" : "muted";

  return (
    <div className="stack decision-panel" data-testid="decision-panel">
      {notice && <div className="notice" role="status" data-testid="decision-notice">{notice}</div>}
      {error && <div className="error" role="alert" data-testid="decision-error">{error}</div>}
      
      <div className="row">
        <strong>Decision</strong>
        <small className={`pill ${decisionTone}`}>{decisionLabel}</small>
      </div>

      {awaitingDecision && (canDecide ? (
        <div className="stack">
          <p className="muted small">
            {disabledReason || "Review the proposed plan and record your decision. Write execution is disabled."}
          </p>
          <div className="row">
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => onDecide("approve")}
              data-testid="approve-button"
            >
              {busy ? "Recording…" : approveLabel}
            </button>
            <button
              type="button"
              className="ghost"
              disabled={busy}
              onClick={() => onDecide("reject")}
              data-testid="reject-button"
            >
              {rejectLabel}
            </button>
          </div>
        </div>
      ) : (
        <p className="muted small">{ownerRequiredNotice}</p>
      ))}
    </div>
  );
}

export interface UnifiedApprovalCardProps {
  base: string;
  projectId: string;
  workflowId: string;
  status: string;
  plan: PlanSummary | null;
  approval?: Record<string, unknown>;
  repository?: Record<string, unknown>;
  busy: boolean;
  error: string;
  notice: string;
  onDecide: (action: "approve" | "reject") => void;
  disabledReason?: string;
  approveLabel?: string;
  rejectLabel?: string;
  canDecide?: boolean;
  ownerRequiredNotice?: string;
  /** False when the host already renders its own decision controls. */
  showDecision?: boolean;
}

export function UnifiedApprovalCard({
  status,
  plan,
  approval = {},
  repository = {},
  busy,
  error,
  notice,
  onDecide,
  disabledReason,
  approveLabel,
  rejectLabel,
  canDecide,
  ownerRequiredNotice,
  showDecision = true,
}: UnifiedApprovalCardProps) {
  const approvalState = (approval.status as string) || (approval.decision as string) || (Object.keys(approval).length ? "recorded" : "pending_owner_decision");
  const awaitingDecision = !Object.keys(approval).length && ["AWAITING_APPROVAL", "PENDING_APPROVAL", "READY_FOR_APPROVAL"].includes(status.toUpperCase());

  return (
    <div className="stack unified-approval-card" data-testid="unified-approval-card">
      {plan ? (
        <PlanContent plan={plan} />
      ) : (
        <div className="stack plan-content placeholder">
          <p className="muted">No execution plan available for this workflow.</p>
        </div>
      )}

      {showDecision && <DecisionPanel
        status={status}
        approvalState={approvalState}
        awaitingDecision={awaitingDecision}
        busy={busy}
        error={error}
        notice={notice}
        onDecide={onDecide}
        disabledReason={disabledReason}
        approveLabel={approveLabel}
        rejectLabel={rejectLabel}
        canDecide={canDecide}
        ownerRequiredNotice={ownerRequiredNotice}
      />}
    </div>
  );
}
