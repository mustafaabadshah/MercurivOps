"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { UnifiedApprovalCard } from "./unified-approval-card";
import { failureMessage } from "../../lib/workspace-api";
import {
  WorkflowApiError,
  WorkflowCandidateRunsResponse,
  WorkflowDecisionPayload,
  WorkflowDetail,
  WorkflowListResponse,
  WorkflowStartPayload,
  WorkflowSummary,
  approveProjectWorkflow,
  formatWorkflowAllowlistUnchanged,
  formatWorkflowProvenanceFlag,
  formatWorkflowProvenanceKey,
  getProjectWorkflow,
  listCandidateWorkflowRuns,
  listProjectWorkflows,
  normalizeWorkflowRunId,
  rejectProjectWorkflow,
  resolveWorkflowProvenanceSource,
  resumeProjectWorkflow,
  startProjectWorkflow,
} from "../../lib/workflow-api";

const DISABLED_WRITE_BANNER =
  "GitHub write execution is disabled in P7.1 — approval records the human decision only; no branch, commit, or pull request is created.";
const CAPABILITY_GAP_NOTICE =
  "CI job logs are not available through Composio's managed read-only tools; no direct API fallback is used.";

function formatTimestamp(value: string | number | null | undefined) {
  if (value === null || value === undefined || value === "") return "—";
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toISOString();
}

function statusStyle(status: string) {
  const color =
    status === "APPROVED" || status === "AWAITING_APPROVAL"
      ? "var(--mv-success, #1f7a4d)"
      : status === "FAILED" || status === "REJECTED"
        ? "var(--mv-danger, #b42318)"
        : "var(--mv-text-muted, #475467)";
  return {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: 999,
    border: `1px solid ${color}`,
    color,
    fontSize: 11,
    fontWeight: 700,
    letterSpacing: 0.3,
  } as const;
}

function errorDetail(error: unknown) {
  if (error instanceof WorkflowApiError) {
    const parts = [error.message];
    if (error.code) parts.push(`code=${error.code}`);
    if (error.failureStage) parts.push(`stage=${error.failureStage}`);
    if (error.workflowId) parts.push(`workflow=${error.workflowId}`);
    return parts.join(" · ");
  }
  return failureMessage(error);
}

function newIdempotencyKey() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `wf-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function WorkflowPanel({
  base,
  projectId,
  owner,
}: {
  base: string;
  projectId: string;
  owner: boolean;
}) {
  const [list, setList] = useState<WorkflowListResponse | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [detail, setDetail] = useState<WorkflowDetail | null>(null);
  const [objective, setObjective] = useState("Investigate the failing CI run and prepare a minimal verified fix.");
  const [runId, setRunId] = useState("");
  const [reason, setReason] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [candidateRuns, setCandidateRuns] = useState<WorkflowCandidateRunsResponse | null>(null);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState("");
  const detailGenRef = useRef(0);
  const listGenRef = useRef(0);
  const runsGenRef = useRef(0);

  const loadDetail = useCallback(
    async (workflowId: string) => {
      const gen = ++detailGenRef.current;
      const next = await getProjectWorkflow(base, projectId, workflowId);
      if (gen !== detailGenRef.current) return next;
      setDetail(next);
      setSelectedId(next.workflow_id);
      return next;
    },
    [base, projectId],
  );

  const refresh = useCallback(
    async (preferredId?: string) => {
      const gen = ++listGenRef.current;
      setLoading(true);
      setError("");
      try {
        const res = await listProjectWorkflows(base, projectId);
        if (gen !== listGenRef.current) return;
        setList(res);
        setWorkflows(res.workflows);
        const target = (preferredId === "" ? "" : (preferredId || selectedId)) || res.workflows[0]?.workflow_id || "";
        if (target) {
          await loadDetail(target);
        } else {
          detailGenRef.current += 1;
          setDetail(null);
          setSelectedId("");
        }
      } catch (err) {
        if (gen !== listGenRef.current) return;
        setError(errorDetail(err));
      } finally {
        if (gen === listGenRef.current) setLoading(false);
      }
    },
    [base, projectId, loadDetail, selectedId],
  );

  const loadCandidateRuns = useCallback(async () => {
    const gen = ++runsGenRef.current;
    setRunsLoading(true);
    setRunsError("");
    try {
      const res = await listCandidateWorkflowRuns(base, projectId, { limit: 20 });
      if (gen !== runsGenRef.current) return;
      setCandidateRuns(res);
    } catch (err) {
      if (gen !== runsGenRef.current) return;
      setCandidateRuns(null);
      if (err instanceof WorkflowApiError && err.status === 409) {
        const code = err.code ? ` (${err.code})` : "";
        setRunsError(
          `Failed CI run discovery is unavailable in the current evidence mode${code}. P7.3 requires managed_investigation mode with an authorized managed GitHub connection; no direct API fallback is used.`,
        );
      } else {
        setRunsError(errorDetail(err));
      }
    } finally {
      if (gen === runsGenRef.current) setRunsLoading(false);
    }
  }, [base, projectId]);

  useEffect(() => {
    detailGenRef.current += 1;
    listGenRef.current += 1;
    runsGenRef.current += 1;
    setDetail(null);
    setSelectedId("");
    setCandidateRuns(null);
    void refresh("");
    void loadCandidateRuns();
    return () => {
      detailGenRef.current += 1;
      listGenRef.current += 1;
      runsGenRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, projectId]);

  async function selectWorkflow(workflowId: string) {
    const gen = detailGenRef.current + 1;
    setSelectedId(workflowId);
    setLoading(true);
    setError("");
    setNotice("");
    try {
      await loadDetail(workflowId);
    } catch (err) {
      if (gen === detailGenRef.current) setError(errorDetail(err));
    } finally {
      if (gen === detailGenRef.current) setLoading(false);
    }
  }

  async function startWorkflow() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload: WorkflowStartPayload = {};
      const trimmed = objective.trim();
      if (trimmed) payload.objective = trimmed;
      if (runId.trim()) {
        payload.run_id = normalizeWorkflowRunId(runId);
      }
      const created = await startProjectWorkflow(base, projectId, payload, newIdempotencyKey());
      setDetail(created);
      setSelectedId(created.workflow_id);
      setNotice(`Workflow ${created.workflow_id} is ${created.status}.`);
      const res = await listProjectWorkflows(base, projectId);
      setList(res);
      setWorkflows(res.workflows);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  async function decide(action: "approve" | "reject") {
    if (!detail) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const trimmed = reason.trim();
      const payload: WorkflowDecisionPayload = trimmed ? { reason: trimmed } : {};
      if (action === "approve" && detail.execution_plan) {
        payload.plan_id = detail.execution_plan.plan_id;
        payload.plan_revision = detail.execution_plan.revision;
        payload.plan_digest = detail.execution_plan.content_digest;
      }
      const updated =
        action === "approve"
          ? await approveProjectWorkflow(base, projectId, detail.workflow_id, payload)
          : await rejectProjectWorkflow(base, projectId, detail.workflow_id, payload);
      setDetail(updated);
      setNotice(
        action === "approve"
          ? "Human approval recorded. Write execution remains disabled; no GitHub branch, commit, or pull request was created."
          : "Rejection recorded. Write execution remains disabled.",
      );
      const res = await listProjectWorkflows(base, projectId);
      setList(res);
      setWorkflows(res.workflows);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  async function resume() {
    if (!detail) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await resumeProjectWorkflow(base, projectId, detail.workflow_id);
      setDetail(updated);
      setNotice(`Workflow resumed as ${updated.status} (attempt ${updated.attempt}).`);
      const res = await listProjectWorkflows(base, projectId);
      setList(res);
      setWorkflows(res.workflows);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  const gaps = detail?.capability_gaps ?? list?.capability_report.capability_gaps ?? [];
  const gapCodes = gaps.map((gap) => gap.code).join(", ") || "CAPABILITY_GAP_CI_JOB_LOGS";
  const evidence = detail?.evidence;
  const changes = detail?.proposed_changes;
  const tests = detail?.test_verification;
  const approval = detail?.approval;
  const executionPlan = detail?.execution_plan ?? null;
  const planRevisions = detail?.plan_revisions ?? [];
  const modelAuthorization = detail?.model_authorization ?? null;
  const canDecide = owner && detail?.status === "AWAITING_APPROVAL";
  const canResume = owner && (detail?.status === "FAILED" || detail?.status === "RUNNING");

  return (
    <section aria-label="P7.1 engineering workflow" className="mv-card" style={{ padding: "12px 14px" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <div>
          <strong style={{ fontSize: 13 }}>Engineering workflow (P7.1)</strong>
          <span style={{ marginLeft: 8, fontSize: 11, opacity: 0.85 }}>
            Approval decision only · write execution disabled
          </span>
        </div>
        <button type="button" className="mv-btn-ghost" disabled={loading || busy} onClick={() => { void refresh(selectedId); void loadCandidateRuns(); }}>
          {loading ? "Refreshing..." : "Refresh workflows"}
        </button>
      </div>

      <div
        role="status"
        data-testid="workflow-write-disabled-banner"
        style={{
          marginTop: 8,
          padding: "8px 10px",
          borderRadius: 6,
          border: "1px solid var(--mv-border)",
          background: "rgba(180, 83, 9, 0.08)",
          fontSize: 12,
          fontWeight: 600,
        }}
      >
        {DISABLED_WRITE_BANNER}
      </div>

      <div
        role="note"
        data-testid="workflow-capability-gap"
        style={{
          marginTop: 8,
          padding: "8px 10px",
          borderRadius: 6,
          border: "1px dashed var(--mv-border)",
          fontSize: 12,
        }}
      >
        <strong>Capability gap: {gapCodes}</strong>
        <div>{CAPABILITY_GAP_NOTICE}</div>
        <div style={{ fontSize: 11, opacity: 0.85, marginTop: 4 }}>
          fallback_allowed: false · bypass_allowed: false · managed read-only allowlist unchanged
        </div>
        {gaps.map((gap) => (
          <div key={`${gap.code}-${gap.need}`} style={{ fontSize: 11, opacity: 0.85, marginTop: 2 }}>
            {gap.need}: {gap.code} (available: {String(gap.available)}, fallback_allowed: {String(gap.fallback_allowed)},
            bypass_allowed: {String(gap.bypass_allowed)})
          </div>
        ))}
      </div>

      <div
        role="note"
        data-testid="workflow-p73-readonly-note"
        style={{ marginTop: 8, fontSize: 11, opacity: 0.9 }}
      >
        P7.3 read-only CI investigation: authorized Composio managed read-only evidence (frozen allowlist), M50 redacted
        CI logs, evidence-grounded diagnosis, and an optional unexecuted patch. Approval records a decision only; no
        GitHub write execution path exists.
      </div>

      <div data-testid="workflow-candidate-runs" style={{ marginTop: 10, fontSize: 11 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <strong>Failed CI runs (read-only discovery)</strong>
          <span style={{ opacity: 0.85 }}>
            {runsLoading
              ? "Loading failed CI runs..."
              : candidateRuns
                ? `${candidateRuns.total_failed_runs} failed run(s) via ${resolveWorkflowProvenanceSource(candidateRuns.provenance, candidateRuns.source)}`
                : "Run discovery not available"}
          </span>
        </div>
        {runsError && (
          <div role="note" data-testid="workflow-runs-unavailable" style={{ marginTop: 4, opacity: 0.9 }}>
            {runsError}
          </div>
        )}
        {candidateRuns && candidateRuns.runs.length === 0 && (
          <div style={{ marginTop: 4, opacity: 0.85 }}>No failed workflow runs were found for the authorized repository.</div>
        )}
        {candidateRuns && candidateRuns.runs.length > 0 && (
          <div role="list" style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
            {candidateRuns.runs.map((run) => (
              <button
                key={run.id_text}
                type="button"
                role="listitem"
                aria-pressed={runId === run.id_text}
                className={runId === run.id_text ? "mv-btn-primary" : "mv-btn-ghost"}
                disabled={busy}
                onClick={() => setRunId(run.id_text)}
                style={{ fontSize: 11, textAlign: "left" }}
              >
                <span>#{run.id_text}</span> · {run.name ?? "workflow"} · {run.conclusion ?? run.status ?? "unknown"}
                <div style={{ fontSize: 10, opacity: 0.8 }}>
                  {run.head_branch ?? "—"} @ {(run.head_sha ?? "—").slice(0, 12)} · id_text {run.id_text}
                </div>
              </button>
            ))}
          </div>
        )}
        {candidateRuns && (
          <div style={{ fontSize: 10, opacity: 0.85, marginTop: 4 }}>
            source: {resolveWorkflowProvenanceSource(candidateRuns.provenance, candidateRuns.source)} · evidence_mode:{" "}
            {candidateRuns.evidence_mode ?? "—"} · provenance_status:{" "}
            {String(candidateRuns.provenance?.provenance_status ?? "unknown")} · managed capability used:{" "}
            {formatWorkflowProvenanceKey(candidateRuns.provenance, ["managed_capability_used", "managed_execution_used"])} · managed
            execute called:{" "}
            {formatWorkflowProvenanceKey(candidateRuns.provenance, ["managed_execute_called", "managed_execution_used"])} ·
            allowlist unchanged: {formatWorkflowAllowlistUnchanged(candidateRuns.provenance)} · fallback_allowed: false · bypass_allowed: false ·
            write_execution_enabled: {String(Boolean(candidateRuns.write_execution_enabled))}
          </div>
        )}
      </div>

      <div style={{ marginTop: 10, display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-end" }}>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, flex: "1 1 280px", fontSize: 11 }}>
          Objective
          <input
            aria-label="Workflow objective"
            value={objective}
            maxLength={2000}
            onChange={(event) => setObjective(event.target.value)}
            style={{ padding: "6px 8px", fontSize: 12 }}
          />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, width: 130, fontSize: 11 }}>
          Optional run ID
          <input
            aria-label="Optional CI run ID"
            inputMode="numeric"
            value={runId}
            onChange={(event) => setRunId(event.target.value.replace(/[^0-9]/g, ""))}
            style={{ padding: "6px 8px", fontSize: 12 }}
          />
        </label>
        <button type="button" className="mv-btn-primary" disabled={busy || loading} onClick={() => void startWorkflow()}>
          {busy ? "Working..." : "Start workflow"}
        </button>
      </div>

      {error && (
        <p role="alert" style={{ color: "var(--mv-danger)", fontSize: 12, marginTop: 8 }}>
          {error}
        </p>
      )}
      {notice && (
        <p role="status" style={{ fontSize: 12, marginTop: 8 }}>
          {notice}
        </p>
      )}

      <div style={{ marginTop: 10 }}>
        <strong style={{ fontSize: 12 }}>Workflows</strong>
        {loading && workflows.length === 0 && <div style={{ fontSize: 12, marginTop: 4 }}>Loading workflows...</div>}
        {!loading && workflows.length === 0 && (
          <div style={{ fontSize: 12, marginTop: 4, opacity: 0.85 }}>
            No engineering workflows yet for this project. Start one above to produce evidence and a digest-bound proposal.
          </div>
        )}
        {workflows.length > 0 && (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }} role="list">
            {workflows.map((item) => (
              <button
                key={item.workflow_id}
                type="button"
                role="listitem"
                aria-pressed={selectedId === item.workflow_id}
                className={selectedId === item.workflow_id ? "mv-btn-primary" : "mv-btn-ghost"}
                disabled={busy}
                onClick={() => void selectWorkflow(item.workflow_id)}
                style={{ fontSize: 11, textAlign: "left" }}
              >
                <span>{item.workflow_id}</span> · <span style={statusStyle(item.status)}>{item.status}</span>
                <div style={{ fontSize: 10, opacity: 0.8 }}>
                  {item.repository.full_name} · attempt {item.attempt}
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      {detail && (
        <div style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 10 }}>
          <section aria-label="Workflow status" style={{ fontSize: 12 }}>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <strong>{detail.workflow_id}</strong>
              <span style={statusStyle(detail.status)}>{detail.status}</span>
              <span style={{ fontSize: 11, opacity: 0.85 }}>
                write_execution.enabled={String(detail.write_execution.enabled)} ({detail.write_execution.reason || "P7_1_WRITE_EXECUTION_DISABLED"})
              </span>
            </div>
            <div style={{ marginTop: 4 }}>{detail.objective}</div>
            <div style={{ fontSize: 11, opacity: 0.85, marginTop: 4 }}>
              Repository: {detail.repository.full_name} (#{detail.repository.github_repository_id}, installation{" "}
              {detail.repository.installation_id}, record {detail.repository.repository_record_id})
            </div>
            <div style={{ fontSize: 11, opacity: 0.85 }}>
              Created by {detail.created_by} ({detail.created_by_role}) · created {formatTimestamp(detail.created_at)} ·
              updated {formatTimestamp(detail.updated_at)} · attempt {detail.attempt}
              {detail.resumed_at ? ` · resumed ${formatTimestamp(detail.resumed_at)}` : ""}
              {detail.lease_expires_at ? ` · lease expires ${formatTimestamp(detail.lease_expires_at)}` : ""}
            </div>
            {detail.failure && (
              <div role="alert" style={{ marginTop: 6, color: "var(--mv-danger)", fontSize: 12 }}>
                Failure at {detail.failure.stage}: {detail.failure.code} — {detail.failure.reason}
              </div>
            )}
          </section>

          {/* The decision itself is recorded in the owner-gated "Human approval decision" section below. */}
          <UnifiedApprovalCard
            base={base}
            projectId={projectId}
            workflowId={detail.workflow_id}
            status={detail.status}
            plan={detail.execution_plan || null}
            approval={detail.approval || undefined}
            repository={detail.repository}
            busy={busy}
            error=""
            notice=""
            onDecide={decide}
            showDecision={false}
          />

          <section aria-label="Immutable execution plans" style={{ fontSize: 12 }}>
            <strong>Execution plans (immutable, revisioned)</strong>
            {!executionPlan && (
              <div style={{ fontSize: 11, opacity: 0.85, marginTop: 2 }}>
                No persisted execution plan is available for this workflow.
              </div>
            )}
            {executionPlan && (
              <div data-testid="workflow-execution-plan" style={{ marginTop: 4, fontSize: 11 }}>
                <div>
                  Plan {executionPlan.plan_id} · revision {executionPlan.revision}
                  {executionPlan.parent_revision_id ? ` · parent ${executionPlan.parent_revision_id}` : ""} · status{" "}
                  {executionPlan.status} · content_digest: {executionPlan.content_digest}
                </div>
                <div style={{ fontSize: 10, opacity: 0.85, marginTop: 2 }}>
                  base_commit: {executionPlan.base_commit ?? "—"} · evidence_digest: {executionPlan.evidence_digest ?? "—"} ·
                  diagnosis_digest: {executionPlan.diagnosis_digest ?? "—"} · patch_digest:{" "}
                  {executionPlan.patch_digest ?? "—"} · validation_contract_revision:{" "}
                  {executionPlan.validation_contract_revision ?? "—"}
                </div>
                <div style={{ fontSize: 10, opacity: 0.85, marginTop: 2 }}>
                  created by {executionPlan.created_by ?? "—"} ({executionPlan.created_by_role ?? "—"}) at{" "}
                  {formatTimestamp(executionPlan.created_at)} · evidence refs:{" "}
                  {Array.isArray(executionPlan.evidence_refs) ? executionPlan.evidence_refs.length : 0}
                </div>
                {executionPlan.diagnosis && (
                  <div style={{ marginTop: 4 }}>
                    {executionPlan.diagnosis.failure_summary && (
                      <div>
                        <strong>Plan failure summary:</strong> {executionPlan.diagnosis.failure_summary}
                      </div>
                    )}
                    {executionPlan.diagnosis.root_cause && (
                      <div>
                        <strong>Plan root cause:</strong> {executionPlan.diagnosis.root_cause}
                      </div>
                    )}
                    {executionPlan.diagnosis.uncertainty && (
                      <div>
                        <strong>Plan uncertainty:</strong> {executionPlan.diagnosis.uncertainty}
                      </div>
                    )}
                    <div style={{ fontSize: 10, opacity: 0.85 }}>
                      actionable: {String(Boolean(executionPlan.diagnosis.actionable))} · confidence:{" "}
                      {executionPlan.diagnosis.confidence === null || executionPlan.diagnosis.confidence === undefined
                        ? "—"
                        : String(executionPlan.diagnosis.confidence)}
                    </div>
                  </div>
                )}
                {Array.isArray(executionPlan.capability_gaps) && executionPlan.capability_gaps.length > 0 && (
                  <div style={{ marginTop: 2, fontSize: 10 }}>
                    Plan capability gaps:{" "}
                    {executionPlan.capability_gaps
                      .map((gap) => `${String(gap.code ?? "GAP")}${gap.message ? ` — ${String(gap.message)}` : ""}`)
                      .join(" · ")}
                  </div>
                )}
                {executionPlan.proposed_change_scope && (
                  <div data-testid="workflow-plan-proposed-scope" style={{ marginTop: 4 }}>
                    <div>
                      Proposed scope (unexecuted):{" "}
                      {Array.isArray(executionPlan.proposed_change_scope.files) &&
                      executionPlan.proposed_change_scope.files.length > 0
                        ? executionPlan.proposed_change_scope.files
                            .map((file) => `${String(file.action ?? "modify")} ${String(file.path ?? "file")}`)
                            .join(" · ")
                        : "no validated patch proposed"}
                    </div>
                    <div style={{ fontSize: 10, opacity: 0.85 }}>
                      unexecuted: {String(Boolean(executionPlan.proposed_change_scope.unexecuted))} · proposal:{" "}
                      {executionPlan.proposed_change_scope.proposal_id ?? "—"} · proposal_digest:{" "}
                      {executionPlan.proposed_change_scope.proposal_digest ?? "—"} · no GitHub write is executed
                    </div>
                  </div>
                )}
                {executionPlan.validation && (
                  <div data-testid="workflow-plan-validation" style={{ marginTop: 4 }}>
                    <div>
                      Validation contract: {executionPlan.validation.contract_revision ?? "—"} · network_access:{" "}
                      {executionPlan.validation.network_access ?? "denied"} · shell_allowed:{" "}
                      {String(Boolean(executionPlan.validation.shell_allowed))}
                    </div>
                    <div style={{ fontSize: 10, opacity: 0.85 }}>
                      validation status:{" "}
                      {String(
                        executionPlan.validation.result?.status ??
                          executionPlan.validation.result?.reason ??
                          "unavailable",
                      )}{" "}
                      · independent verification:{" "}
                      {String(executionPlan.validation.independent_verification?.verdict ?? "—")}
                    </div>
                  </div>
                )}
              </div>
            )}
            {planRevisions.length > 0 && (
              <div style={{ marginTop: 6, fontSize: 11 }}>
                <div>Plan revisions (immutable; superseded revisions are preserved):</div>
                <ol style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: 10 }}>
                  {planRevisions.map((plan) => (
                    <li key={plan.plan_id} style={{ marginBottom: 2 }}>
                      rev {plan.revision} · {plan.status} · plan_id: {plan.plan_id} · parent:{" "}
                      {plan.parent_revision_id ?? "—"} · digest: {plan.content_digest}
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </section>

          {modelAuthorization && (
            <section aria-label="Model authorization" data-testid="workflow-model-authorization" style={{ fontSize: 12 }}>
              <strong>Model authorization (proposal permission and live provider use are separate)</strong>
              <div style={{ marginTop: 2, fontSize: 11 }}>
                authorization_mode: {modelAuthorization.authorization_mode ?? "—"} · offline:{" "}
                {String(Boolean(modelAuthorization.offline))} · live_calls:{" "}
                {String(Boolean(modelAuthorization.live_calls))}
                {modelAuthorization.offline ? " · offline proposal only — not live model quality" : ""}
              </div>
              {modelAuthorization.offline_quality_label && (
                <div style={{ fontSize: 10, opacity: 0.85 }}>quality label: {modelAuthorization.offline_quality_label}</div>
              )}
              <div style={{ marginTop: 2, fontSize: 10, opacity: 0.85 }}>
                proposal_permission: {String(Boolean(modelAuthorization.proposal_permission?.allowed))} (
                {modelAuthorization.proposal_permission?.reason ?? "—"}) · live_provider_authorization:{" "}
                {String(Boolean(modelAuthorization.live_provider_authorization?.allowed))} (
                {modelAuthorization.live_provider_authorization?.reason ?? "—"})
              </div>
            </section>
          )}

          {evidence && (
            <section aria-label="Workflow evidence" style={{ fontSize: 12 }}>
              <strong>Evidence</strong>
              <div style={{ fontSize: 11, opacity: 0.85, marginTop: 2 }}>
                Evidence source: {resolveWorkflowProvenanceSource(evidence.provenance, evidence.source)}
                {" · "}managed capability used:{" "}
                {formatWorkflowProvenanceKey(evidence.provenance, ["managed_capability_used", "managed_execution_used"])}
                {" · "}managed execute called:{" "}
                {formatWorkflowProvenanceKey(evidence.provenance, ["managed_execute_called", "managed_execution_used"])}
              </div>
              <div data-testid="workflow-evidence-provenance" style={{ fontSize: 10, opacity: 0.85, marginTop: 2 }}>
                retrieval_source: {resolveWorkflowProvenanceSource(evidence.provenance, evidence.retrieval_source ?? evidence.source)} · evidence_mode:{" "}
                {String(evidence.provenance?.evidence_mode ?? "—")} · provenance_status:{" "}
                {String(evidence.provenance?.provenance_status ?? "unknown")} · managed execution mode:{" "}
                {String(evidence.provenance?.composio_managed?.execution_mode ?? "—")} · allowlist unchanged:{" "}
                {formatWorkflowAllowlistUnchanged(evidence.provenance)} · fallback_allowed: false · bypass_allowed: false
                {Array.isArray(evidence.provenance?.composio_managed?.tools_used) &&
                  evidence.provenance?.composio_managed?.tools_used.length > 0 &&
                  ` · tools: ${evidence.provenance.composio_managed.tools_used.join(", ")}`}
              </div>
              {evidence.provenance?.m50_github_engine && (
                <div data-testid="workflow-m50-provenance" style={{ fontSize: 10, opacity: 0.85, marginTop: 2 }}>
                  M50 GitHub evidence engine: source {String(evidence.provenance.m50_github_engine.source ?? "unavailable")} ·
                  log_available: {formatWorkflowProvenanceFlag(evidence.log_available)} · operations:{" "}
                  {Array.isArray(evidence.provenance.m50_github_engine.operations_used) && evidence.provenance.m50_github_engine.operations_used.length > 0
                    ? evidence.provenance.m50_github_engine.operations_used.join(", ")
                    : "unavailable"} · capability gap:{" "}
                  {String(evidence.provenance.m50_github_engine.capability_gap_code ?? "unavailable")} · fallback_allowed: false · bypass_allowed: false
                </div>
              )}
              {evidence.failing_run && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  Failing run: #{String(evidence.failing_run.id_text ?? evidence.failing_run.id ?? "—")} · {String(evidence.failing_run.name ?? "workflow")} ·{" "}
                  {String(evidence.failing_run.status ?? "unknown")} / {String(evidence.failing_run.conclusion ?? "unknown")} · head{" "}
                  {String(evidence.failing_run.head_sha ?? "—")}
                </div>
              )}
              {Array.isArray(evidence.jobs) && evidence.jobs.length > 0 && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  Jobs:{" "}
                  {evidence.jobs
                    .map(
                      (job) =>
                        `${String(job.name ?? "job")} (${String(job.conclusion ?? job.status ?? "unknown")}; via ${String(job.retrieved_via ?? "unknown")})`,
                    )
                    .join(" · ")}
                </div>
              )}
              {evidence.triage && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  Triage: {String(evidence.triage.failure_category ?? "unknown")} —{" "}
                  {String(evidence.triage.summary ?? evidence.triage.reason ?? "")}
                </div>
              )}
              <div data-testid="workflow-m50-log-provenance" style={{ fontSize: 10, opacity: 0.85, marginTop: 4 }}>
                CI log provenance: retrieved_via{" "}
                {String(evidence.log_retrieval_source ?? "unavailable")} (source tool read_logs; M50 GitHub evidence engine only —
                managed Composio log capability unavailable, no direct API fallback) · log_available:{" "}
                {formatWorkflowProvenanceFlag(evidence.log_available)}
              </div>
              {evidence.log_available === false && (
                <div
                  role="note"
                  data-testid="workflow-log-unavailable"
                  style={{
                    marginTop: 4,
                    padding: 8,
                    borderRadius: 6,
                    border: "1px dashed var(--mv-border)",
                    fontSize: 11,
                  }}
                >
                  CI job logs unavailable from the M50 GitHub evidence engine ({" "}
                  {String(evidence.log_failure_code ?? "CI_LOG_UNAVAILABLE")}). No direct API fallback is used and no log excerpt
                  was fabricated.
                </div>
              )}
              {typeof evidence.log_excerpt === "string" && evidence.log_excerpt.length > 0 && (
                <div style={{ marginTop: 4 }}>
                  <div style={{ fontSize: 11 }}>
                    Redacted CI log excerpt (redacted: {String(evidence.log_redacted_count ?? 0)}, truncated:{" "}
                    {String(Boolean(evidence.log_truncated))})
                  </div>
                  <pre
                    data-testid="workflow-log-excerpt"
                    style={{
                      margin: "4px 0 0",
                      padding: 8,
                      borderRadius: 6,
                      border: "1px solid var(--mv-border)",
                      overflowX: "auto",
                      fontSize: 11,
                      whiteSpace: "pre-wrap",
                    }}
                  >
                    {evidence.log_excerpt}
                  </pre>
                </div>
              )}
              {Array.isArray(evidence.files) && evidence.files.length > 0 && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  Evidence files:{" "}
                  {evidence.files
                    .map(
                      (file) =>
                        `${String(file.path ?? "file")} (retrieved_via: ${String(file.retrieved_via ?? "unknown")}; managed_capability_available: ${formatWorkflowProvenanceFlag(file.managed_capability_available)})`,
                    )
                    .join(" · ")}
                </div>
              )}
              {Array.isArray(evidence.items) && evidence.items.length > 0 && (
                <div data-testid="workflow-evidence-items" style={{ marginTop: 6, fontSize: 11 }}>
                  <div>Evidence items (evidence-grounded provenance):</div>
                  <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                    {evidence.items.map((item) => (
                      <li key={item.evidence_id} style={{ marginBottom: 2 }}>
                        <span>{item.evidence_id}</span> · {item.evidence_type ?? "evidence"} · retrieved_via:{" "}
                        {String(item.retrieved_via ?? "—")} · retrieval_source: {String(item.retrieval_source ?? "—")} ·
                        availability: {String(item.availability ?? "available")}
                        {item.path ? ` · path: ${String(item.path)}` : ""}
                        {item.commit_sha ? ` · commit: ${String(item.commit_sha)}` : ""}
                        {item.unavailable_code ? ` · unavailable: ${String(item.unavailable_code)}` : ""}
                        {item.redaction?.applied
                          ? ` · redacted: ${String(item.redaction.redacted_count ?? 0)}`
                          : ""}
                        {item.truncation?.truncated ? " · truncated" : ""}
                        {item.content_digest ? ` · digest: ${String(item.content_digest)}` : ""}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {Array.isArray(evidence.evidence_gaps) && evidence.evidence_gaps.length > 0 && (
                <div data-testid="workflow-evidence-gaps" style={{ marginTop: 4, fontSize: 11 }}>
                  <div>Evidence gaps:</div>
                  <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
                    {evidence.evidence_gaps.map((gap, index) => (
                      <li key={`${String(gap.code ?? "gap")}-${index}`}>
                        {String(gap.code ?? "EVIDENCE_GAP")}: {String(gap.message ?? gap.reason ?? gap.detail ?? gap.need ?? "")}{" "}
                        (fallback_allowed: {String(gap.fallback_allowed ?? false)}, bypass_allowed:{" "}
                        {String(gap.bypass_allowed ?? false)})
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {Array.isArray(detail.evidence_gaps) && detail.evidence_gaps.length > 0 && (
                <div data-testid="workflow-investigation-gaps" style={{ marginTop: 4, fontSize: 11 }}>
                  Investigation evidence gaps:{" "}
                  {detail.evidence_gaps
                    .map((gap) => `${String(gap.code ?? "GAP")}${gap.message ? ` — ${String(gap.message)}` : ""}`)
                    .join(" · ")}
                </div>
              )}
              {Array.isArray(evidence.managed_capabilities) && evidence.managed_capabilities.length > 0 && (
                <details style={{ marginTop: 4, fontSize: 11 }}>
                  <summary>Managed read-only capability availability (Composio allowlist; not used for retrieved evidence)</summary>
                  <div style={{ marginTop: 4 }}>
                    {evidence.managed_capabilities
                      .map(
                        (capability) =>
                          `${capability.need} → ${capability.tool_slug}: ${capability.available ? "available" : "unavailable"}`,
                      )
                      .join(" · ")}
                  </div>
                </details>
              )}
            </section>
          )}

          {changes && (
            <section aria-label="Proposed changes" style={{ fontSize: 12 }}>
              <strong>Proposed changes</strong>
              <div style={{ fontSize: 11, opacity: 0.85, marginTop: 2 }}>
                No execute control is provided. Approval records a decision only; write execution is disabled in P7.1.
              </div>
              <div data-testid="workflow-p73-decision-note" style={{ fontSize: 11, opacity: 0.85, marginTop: 2 }}>
                P7.3 diagnosis is evidence-grounded and the optional patch remains unexecuted. Approval records a human
                decision only; no GitHub write execution path exists.
              </div>
              {changes.failure_summary && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  <strong>Failure summary:</strong> {changes.failure_summary}
                </div>
              )}
              {changes.reasoning && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  <strong>Reasoning:</strong> {changes.reasoning}
                </div>
              )}
              {changes.uncertainty && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  <strong>Uncertainty:</strong> {changes.uncertainty}
                </div>
              )}
              {typeof changes.actionable === "boolean" && (
                <div style={{ marginTop: 2, fontSize: 11 }}>Actionable: {String(changes.actionable)}</div>
              )}
              {Array.isArray(changes.supporting_evidence_ids) && changes.supporting_evidence_ids.length > 0 && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  Supporting evidence IDs: {changes.supporting_evidence_ids.join(", ")}
                </div>
              )}
              {Array.isArray(changes.missing_evidence) && changes.missing_evidence.length > 0 && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  <strong>Missing evidence:</strong> {changes.missing_evidence.join(" · ")}
                </div>
              )}
              {Array.isArray(changes.limitations) && changes.limitations.length > 0 && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  <strong>Limitations:</strong> {changes.limitations.join(" · ")}
                </div>
              )}
              {Array.isArray(changes.remediation) && changes.remediation.length > 0 && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  <strong>Remediation:</strong> {changes.remediation.join(" · ")}
                </div>
              )}
              {Array.isArray(changes.affected_locations) && changes.affected_locations.length > 0 && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  Affected locations:{" "}
                  {changes.affected_locations
                    .map(
                      (location) =>
                        `${String(location.path ?? "file")}${location.line ? `:${String(location.line)}` : ""}${location.evidence_id ? ` [${String(location.evidence_id)}]` : ""}`,
                    )
                    .join(" · ")}
                </div>
              )}
              {changes.diagnosis?.diagnosis_digest && (
                <div style={{ marginTop: 2, fontSize: 10, opacity: 0.85 }}>
                  diagnosis_digest: {String(changes.diagnosis.diagnosis_digest)} · diagnosis validated:{" "}
                  {String(Boolean(changes.diagnosis.validation?.validated))}
                </div>
              )}
              {changes.root_cause && (
                <div style={{ marginTop: 4 }}>
                  <strong style={{ fontSize: 11 }}>Root cause:</strong> {changes.root_cause}
                </div>
              )}
              {changes.explanation && (
                <div style={{ marginTop: 4, fontSize: 11 }}>{changes.explanation}</div>
              )}
              <div style={{ marginTop: 4, fontSize: 11 }}>
                Confidence: {changes.confidence === null || changes.confidence === undefined ? "—" : String(changes.confidence)}
                {" · "}Proposal: {changes.proposal_id ?? detail.proposal_id ?? "—"}
                {" · "}Digest: {changes.proposal_digest ?? detail.proposal_digest ?? "—"}
              </div>
              <div style={{ marginTop: 2, fontSize: 11 }}>
                Base branch: {changes.base_branch ?? "—"} · Base commit: {changes.base_commit ?? "—"} · Target branch:{" "}
                {changes.target_branch ?? "—"}
              </div>
              {Array.isArray(changes.approval_operations) && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  Approval scope requested: {changes.approval_operations.join(", ")}
                </div>
              )}
              {Array.isArray(changes.proposed_edits) && changes.proposed_edits.length > 0 && (
                <div style={{ marginTop: 4, fontSize: 11 }}>
                  Proposed edits:{" "}
                  {changes.proposed_edits.map((edit) => `${String(edit.action ?? "modify")} ${String(edit.path ?? "file")}`).join(" · ")}
                </div>
              )}
              {changes.patch_validation && (
                <div data-testid="workflow-patch-validation" style={{ marginTop: 4, fontSize: 11 }}>
                  Patch validation: {String(changes.patch_validation.status ?? "—")}
                  {changes.patch_validation.reason ? ` · ${String(changes.patch_validation.reason)}` : ""}
                  {changes.patch_validation.message ? ` · ${String(changes.patch_validation.message)}` : ""}
                </div>
              )}
              {!changes.unified_diff && (
                <div data-testid="workflow-diagnosis-only-notice" style={{ marginTop: 4, fontSize: 11 }}>
                  No validated patch was produced; diagnosis and guidance are available for review. Approval records a
                  decision only; no GitHub write is executed.
                </div>
              )}
              {changes.unified_diff && (
                <pre
                  data-testid="workflow-unified-diff"
                  style={{
                    margin: "6px 0 0",
                    padding: 8,
                    borderRadius: 6,
                    border: "1px solid var(--mv-border)",
                    overflowX: "auto",
                    fontSize: 11,
                    whiteSpace: "pre",
                  }}
                >
                  {changes.unified_diff}
                </pre>
              )}
            </section>
          )}

          {tests && (
            <section aria-label="Test and verification results" style={{ fontSize: 12 }}>
              <strong>Test / verification results</strong>
              <div style={{ marginTop: 4, fontSize: 11 }}>
                Baseline: {String(tests.baseline_command?.command ?? tests.baseline_command?.executable ?? "—")}{" "}
                {Array.isArray(tests.baseline_command?.args) ? (tests.baseline_command?.args as unknown[]).join(" ") : ""} → exit{" "}
                {String(tests.baseline_command?.exit_code ?? "—")} (timed out: {String(Boolean(tests.baseline_command?.timed_out))})
              </div>
              <div style={{ marginTop: 2, fontSize: 11 }}>
                Validation: {String(tests.validation_command?.command ?? tests.validation_command?.executable ?? "—")}{" "}
                {Array.isArray(tests.validation_command?.args) ? (tests.validation_command?.args as unknown[]).join(" ") : ""} → exit{" "}
                {String(tests.validation_command?.exit_code ?? "—")} (timed out: {String(Boolean(tests.validation_command?.timed_out))})
              </div>
              <div style={{ marginTop: 2, fontSize: 11 }}>
                Independent verification: {String(tests.verification?.verdict ?? "—")} (verified:{" "}
                {String(Boolean(tests.verification?.verified))}, original preserved:{" "}
                {String(Boolean(tests.verification?.original_preserved))})
              </div>
              <div style={{ marginTop: 2, fontSize: 11 }}>
                Workspace mode: {tests.workspace_mode ?? "—"} · base revision {tests.workspace_base_revision ?? "—"}
              </div>
              {tests.patch_validation && (
                <div style={{ marginTop: 2, fontSize: 11 }}>
                  Patch validation: {String(tests.patch_validation.status ?? "—")}
                  {tests.patch_validation.reason ? ` · ${String(tests.patch_validation.reason)}` : ""}
                </div>
              )}
            </section>
          )}

          <section aria-label="Human approval decision" style={{ fontSize: 12 }}>
            <strong>Approval</strong>
            <div style={{ marginTop: 4, fontSize: 11 }}>
              Status: {detail.status}
              {detail.approval_digest ? ` · approval_digest: ${detail.approval_digest}` : ""}
              {approval?.actor_id ? ` · actor: ${String(approval.actor_id)} (${String(approval.actor_role ?? "—")})` : ""}
              {approval?.approved_at ? ` · approved at: ${formatTimestamp(String(approval.approved_at))}` : ""}
              {approval?.recorded_at ? ` · recorded at: ${formatTimestamp(String(approval.recorded_at))}` : ""}
            </div>
            {approval && (
              <div style={{ marginTop: 2, fontSize: 11 }}>
                Decision: {String(approval.decision ?? "APPROVED")}
                {Array.isArray(approval.approved_operations) && approval.approved_operations.length > 0
                  ? ` · approved operations: ${approval.approved_operations.join(", ")}`
                  : ""}
                {approval.decision_scope ? ` · decision_scope: ${String(approval.decision_scope)}` : ""}
                {approval.execution_permitted !== undefined
                  ? ` · execution_permitted: ${String(Boolean(approval.execution_permitted))}`
                  : ""}
                {approval.reason ? ` · reason: ${String(approval.reason)}` : ""}
                {approval.write_execution_enabled === false ? " · write_execution_enabled: false" : ""}
              </div>
            )}
            {approval && (approval.investigation_digest || approval.diagnosis_digest) && (
              <div style={{ marginTop: 2, fontSize: 10, opacity: 0.85 }}>
                {approval.investigation_digest ? `investigation_digest: ${String(approval.investigation_digest)}` : ""}
                {approval.investigation_digest && approval.diagnosis_digest ? " · " : ""}
                {approval.diagnosis_digest ? `diagnosis_digest: ${String(approval.diagnosis_digest)}` : ""}
              </div>
            )}
            {approval && Boolean(approval.plan_id || approval.plan_revision || approval.plan_digest) && (
              <div data-testid="workflow-approval-plan-binding" style={{ marginTop: 2, fontSize: 10, opacity: 0.85 }}>
                plan_id: {String(approval.plan_id ?? "—")} · plan_revision: {String(approval.plan_revision ?? "—")} ·
                plan_digest: {String(approval.plan_digest ?? "—")} · approval_binds_plan:{" "}
                {String(Boolean(approval.approval_binds_plan))}
              </div>
            )}
            {canDecide && (
              <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 6 }}>
                <label style={{ fontSize: 11 }}>
                  Decision reason (optional)
                  <input
                    aria-label="Approval or rejection reason"
                    value={reason}
                    maxLength={1000}
                    onChange={(event) => setReason(event.target.value)}
                    style={{ display: "block", width: "100%", padding: "6px 8px", fontSize: 12, marginTop: 3 }}
                  />
                </label>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="mv-btn-primary"
                    disabled={busy}
                    onClick={() => void decide("approve")}
                  >
                    Approve decision (no execution)
                  </button>
                  <button
                    type="button"
                    className="mv-btn-ghost"
                    disabled={busy}
                    onClick={() => void decide("reject")}
                  >
                    Reject proposal
                  </button>
                </div>
              </div>
            )}
            {!owner && detail.status === "AWAITING_APPROVAL" && (
              <div style={{ marginTop: 4, fontSize: 11, opacity: 0.85 }}>
                Workspace owner approval is required to record a decision.
              </div>
            )}
            {canResume && (
              <div style={{ marginTop: 6 }}>
                <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void resume()}>
                  Resume workflow (owner)
                </button>
              </div>
            )}
          </section>

          <section aria-label="Workflow audit history" style={{ fontSize: 12 }}>
            <strong>Audit history</strong>
            <div style={{ marginTop: 2, fontSize: 11, opacity: 0.85 }}>
              Workflow chain: {detail.audit.chain_valid ? "valid" : "INVALID"} · Workspace audit chain:{" "}
              {detail.audit.workspace_chain_valid === null
                ? "not checked"
                : detail.audit.workspace_chain_valid
                  ? "valid"
                  : "INVALID"}
            </div>
            <ol style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 11 }}>
              {(detail.audit_history || []).map((event) => (
                <li key={event.id} style={{ marginBottom: 4 }}>
                  <span>
                    #{event.sequence} {event.stage} [{event.status}] @ {formatTimestamp(event.recorded_at)}
                  </span>
                  <div style={{ opacity: 0.85, wordBreak: "break-word" }}>
                    {JSON.stringify(event.detail)}
                  </div>
                </li>
              ))}
            </ol>
          </section>
        </div>
      )}
    </section>
  );
}
