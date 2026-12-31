"use client";

import { FormEvent, ReactNode, useCallback, useEffect, useRef, useState } from "react";
import MarkdownBody from "../../app/markdown";
import { NextStep } from "./next-step";
import { AccountResource, Context, failureMessage, generalContext, load, post, put, Project, Repository } from "../../lib/workspace-api";
import { AccountChoice, buildChatToolGroups, ChatTools, ConnectorInstanceChoice } from "./chat-tools";
import { useConversation } from "./use-conversation";
import { WorkspaceIcon } from "./workspace-icon";
import { ApprovalReview } from "./approval-review";
import { PlanApproval } from "./plan-approval";
import { PlanContent } from "./plan-content";
import { AppRun } from "./app-run";
import { AutoApprove } from "./auto-approve";
import { AppAlert } from "./app-alert";
import { appPhase, fromChange, isBroken, useAppStatus } from "../../lib/app-status";
import { planOutOfDate } from "../../lib/activity";
import { PlanChanges } from "./plan-changes";
import { ActivitySummary } from "./activity-summary";
import { doneWords, WorkingPanel } from "./working-panel";
import { AppPanel, TaskCard } from "./chat-layout";
import { useLatest } from "./use-latest";
import { HomeLists } from "./home-lists";
import type { ActivityPlan } from "../../lib/activity";
import { SlackAlerts } from "./slack-alerts";
import { DataVersions } from "./data-versions";
import { HelmChart } from "./helm-chart";
import { KubernetesApp } from "./kubernetes-app";
import { GoalSteps } from "./goal-steps";
import { asksForEdit, changeGoal, chatbotGoal, goalOf } from "../../lib/goal-request";
import { UnifiedApprovalCard } from "./unified-approval-card";
import { PlanningProgress } from "./planning-progress";
import { DocumentReview } from "./document-review";
import { InlineGitHubConnectCard } from "./inline-github-connect";
import { GitHubAppRepositories, useOpenConnector } from "./github-app-repositories";
import { ModelReadiness, ModelSetup } from "./model-setup";
import { ModelMenu } from "./model-menu";
import { approveProjectWorkflow, getProjectWorkflow, rejectProjectWorkflow, WorkflowDecisionPayload } from "../../lib/workflow-api";

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function textOf(value: unknown, fallback = "") {
  return typeof value === "string" && value.trim() ? value : typeof value === "number" ? String(value) : fallback;
}

function listOf(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function workflowOverlay(detail: Record<string, unknown>, previous: Record<string, unknown>) {
  const overlay: Record<string, unknown> = {};
  for (const key of [
    "status", "approval", "execution_plan", "latest_plan_revision", "latest_plan_digest",
    "write_execution", "write_execution_enabled", "repository", "failure", "capability_gaps", "evidence_gaps",
  ]) {
    if (detail[key] !== undefined) overlay[key] = detail[key];
  }
  if (detail.approval) overlay.approval_state = "recorded";
  return { ...previous, ...overlay, decision_only: true, execution_permitted: false, write_execution_enabled: false };
}

function resumeStateLabel(phase: string, status: string) {
  switch (phase) {
    case "waiting_for_authorization": return "Waiting for authorization";
    case "repository_grant_required": return "Repository grant required";
    case "granting_repository": return "Granting repository access…";
    case "resuming": return "Resuming interrupted task…";
    case "resumed": return "Resumed";
    case "cancelling": return "Cancelling…";
    case "cancelled": return "Cancelled";
    case "cancelled_or_expired": return "Authorization cancelled or expired";
    case "failed": return "Resume failed — retry or cancel";
    default: return status ? `Authorization status: ${status}` : "Waiting for authorization";
  }
}

// The approval button sends instructions for the agent; people only need to see what they did.
function shownText({ role, content }: { role: string; content: string }) {
  const approved = role === "user" && /^Approved plan \S+ \(digest [0-9a-f]+\)( by Auto-approve)?\./.exec(content);
  if (!approved) return content;
  return approved[1] ? "Auto-approve approved the plan. Prepare the exact changes." : "I approved the plan. Prepare the exact changes for me to review.";
}

function stepText(step: unknown, index: number) {
  if (typeof step === "string") return step;
  const record = asRecord(step);
  const label = textOf(record.summary) || textOf(record.title) || textOf(record.description) || textOf(record.action) || textOf(record.name);
  return label || `Step ${index + 1}`;
}

type AppAsk = { kind: "run" | "status" | "stop" | "merge" | "unclear" | "slack" | "terraform" | "data" | "goal" | "helm" | "change" | "chatbot"; project: string; conversation: string; text: string; trained?: string;
  /** For a "change": when it was asked, and the part of the sentence that went to the model. */
  at?: number; sent?: string };

/** Short requests about the running app or the pull request, answered from real records instead of the model.
 * Anything that asks to write or change code goes to the model as usual. */
function appRequest(text: string): AppAsk["kind"] | null {
  const said = text.trim();
  if (said.length > 300 || /https?:|\brepo|github/i.test(said)) return null;
  if (/\b(difference|compare|versus|vs)\b/i.test(said)) return null;  // a question about two tools, not an order to use one
  if (chatbotGoal(said)) return "chatbot";
  const goal = goalOf(said);
  if ([goal.data, goal.run, goal.slack].filter(Boolean).length > 1
    && !/^(how|why|what|explain)\b/i.test(said) && !/\b(code|write|fix|add|create|don'?t)\b/i.test(said)) return "goal";
  if (said.length > 200) return null;
  if (/^(please\s+|ok\s+|yes\s+)?(now\s+)?merge(\s+(it|this|that|the (pull request|pr|changes?)))?(\s+now)?(\s+please)?\s*[.!]?$/i.test(said)) return "merge";
  if (!/^(how|why|what|explain)\b/i.test(said) && !/\b(code|file|plan|workflow|pipeline)\b/i.test(said)
    && (/\bslack\b/i.test(said) || /\b(stop|pause|turn (on|off)) (the |my )?alerts?\b/i.test(said)
      || /\b(tell|alert|notify|message|warn) me\b.{0,30}\b(stops?|breaks?|down|fails?|crash\w*|slow)\b/i.test(said))) return "slack";
  // Work on a cluster the person already has (restart, scale, pods) is the agent's, with its own approval.
  if (/\b(helm|kubernetes|k8s)\b/i.test(said) && !/^(how|why|what|explain)\b/i.test(said) && !/\b(fix|plan|don'?t)\b/i.test(said)
    && !/\b(restart\w*|roll\w*|scale|pods?|namespaces?|deployments?|cluster|logs?)\b/i.test(said)) return "helm";
  if (/\b(data drift|has (my |the )?data changed)\b|^show (me )?(my |the )?(training )?data[.!?\s]*$/i.test(said)) return "data";
  if (/\b(dvc|track (my |the |this )?data|train (it |the model |my model )?again|retrain|which data|(old|previous|earlier) data)\b/i.test(said)
    && !/^(how|why|what|explain)\b/i.test(said) && !/\b(code|write|fix|don'?t)\b/i.test(said)) return "data";
  if (/\bterraform\b/i.test(said) && !/^(how|why|what|explain)\b/i.test(said) && !/\b(files?|code|write|create|add|fix|don'?t)\b/i.test(said)) return "terraform";
  if (/\b(plan|dockerfile|workflow|pipeline|add|write|create|fix|change|don'?t)\b/i.test(said)) return null;
  if (/\b(stop|shut down)\b[^.?!]{0,20}\b(app|it|container)\b/i.test(said) && !/^(how|why|should)\b/i.test(said)) return "stop";
  if ((/\b(links?|url|address)\b/i.test(said) && /\b(app|it|live|deploy\w*|others?|grafana)\b/i.test(said) && !/^(why|explain|should|will)\b|\b(safe|secure|risk\w*)\b/i.test(said))
    || /^(is|are)\b.{0,40}\b(running|live|up|deployed)\b/i.test(said)) return "status";
  if (/^(how|why|what|when|should|explain)\b/i.test(said)) return null;
  return /\b(deploy|go live|make (it|this|the app) live|(run|start) (this|my|the) (app|project))\b/i.test(said) ? "run" : null;
}

const appAnswer: Record<AppAsk["kind"], string> = {
  run: "I can run the latest merged code in Docker on this computer. Press Approve & run. The links appear here when it answers.",
  status: "This is your app right now. While it runs, Open the app is its link.",
  stop: "Here is your app. If it is running, press Stop below.",
  merge: "",
  slack: "Here are your Slack alerts. I send one message when your app breaks and one when it recovers.",
  terraform: "Terraform can run this app on this computer. First I make a plan, and nothing changes until you approve it.",
  data: "Your data stays on this computer. I train on it in a limited container, then you review the change as a pull request.",
  change: "Here are your steps. Each change waits for your approval, and only you merge.",
  chatbot: "Here are your steps. I prepare all the files, you type the keys, and only you merge.",
  helm: "I can run your app on a small Kubernetes on this computer, after you approve the plan. For another cluster, I can prepare a Helm chart and a workflow that publishes your app's image, as a pull request.",
  goal: "Here are your steps, in order. Each change waits for your approval.",
  unclear: "I want to get this right. What should I change or check? For example: “fix the error on the /predict page” or “add a test for the model”.",
};

/** "fix it", "make it better": nothing says what "it" is. */
const isVague = (text: string) =>
  /^\s*(please\s+)?(can you\s+)?(just\s+)?(fix|improve|change|update|make)\s+(it|this|that|things?|everything|the (app|project|code))(\s+(better|good|nice|work))?(\s+please)?\s*[.!?]*$/i.test(text);

function WorkflowResultCard({ base, projectId, owner, initial, openExecutions, onUpdated }: {
  base: string; projectId?: string; owner: boolean; initial: Record<string, unknown>;
  openExecutions: () => void; onUpdated?: (workflowId: string, detail: Record<string, unknown>) => void;
}) {
  const [view, setView] = useState<Record<string, unknown>>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const workflowId = textOf(view.workflow_id);
  const effectiveProject = textOf(view.project_id) || projectId || "";

  useEffect(() => { setView(initial); }, [initial]);

  useEffect(() => {
    if (!workflowId || !effectiveProject) return;
    let cancelled = false;
    getProjectWorkflow(base, effectiveProject, workflowId).then(detail => {
      if (!cancelled) setView(previous => workflowOverlay(asRecord(detail), previous));
    }).catch(() => { /* The chat result remains authoritative when detail refresh is unavailable. */ });
    return () => { cancelled = true; };
  }, [base, effectiveProject, workflowId]);

  async function decide(action: "approve" | "reject") {
    if (!workflowId || !effectiveProject || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      let planId = textOf(view.plan_id);
      let revision = typeof view.plan_revision === "number" ? view.plan_revision as number
        : typeof view.plan_revision === "string" && /^[0-9]+$/.test(view.plan_revision) ? Number(view.plan_revision) : undefined;
      let digest = textOf(view.plan_digest);
      const plan = asRecord(view.execution_plan);
      if (!planId) planId = textOf(plan.plan_id) || textOf(plan.id);
      if (revision === undefined && typeof plan.revision === "number") revision = plan.revision as number;
      if (!digest) digest = textOf(plan.content_digest) || textOf(plan.digest);
      if (!planId || revision === undefined || !digest) {
        try {
          const latest = asRecord(await getProjectWorkflow(base, effectiveProject, workflowId));
          const latestPlan = asRecord(latest.execution_plan);
          if (!planId) planId = textOf(latestPlan.plan_id) || textOf(latestPlan.id) || textOf(latest.plan_id);
          if (revision === undefined) {
            revision = typeof latestPlan.revision === "number" ? latestPlan.revision as number
              : typeof latest.latest_plan_revision === "number" ? latest.latest_plan_revision as number : undefined;
          }
          if (!digest) digest = textOf(latestPlan.content_digest) || textOf(latestPlan.digest) || textOf(latest.latest_plan_digest);
        } catch { /* Decision endpoint still validates immutable plan metadata. */ }
      }
      const payload: WorkflowDecisionPayload = {};
      if (planId) payload.plan_id = planId;
      if (revision !== undefined) payload.plan_revision = revision;
      if (digest) payload.plan_digest = digest;
      const updated = action === "approve"
        ? await approveProjectWorkflow(base, effectiveProject, workflowId, payload)
        : await rejectProjectWorkflow(base, effectiveProject, workflowId, payload);
      const updatedRecord = asRecord(updated);
      setView(previous => workflowOverlay(updatedRecord, previous));
      setNotice(action === "approve"
        ? "Human approval recorded. Write execution remains disabled; no GitHub branch, commit, or pull request was created."
        : "Rejection recorded. Write execution remains disabled.");
      onUpdated?.(workflowId, updatedRecord);
    } catch (failure) {
      setError(failureMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const repository = asRecord(view.repository);
  const evidence = asRecord(view.evidence);
  const evidenceRepository = asRecord(evidence.repository);
  const provenance = asRecord(view.evidence_provenance);
  const nestedProvenance = asRecord(provenance.provenance);
  const repoLabel = textOf(repository.full_name) || textOf(repository.repository_full_name)
    || textOf(repository.github_repository_id) || textOf(evidenceRepository.full_name)
    || textOf(evidenceRepository.repository_full_name) || textOf(view.repository_id) || "Repository not identified";
  const failingRun = asRecord(evidence.failing_run);
  const commit = textOf(repository.base_commit) || textOf(failingRun.head_sha) || textOf(failingRun.commit_sha)
    || textOf(evidenceRepository.commit_sha) || textOf(repository.commit_sha);
  const jobs = listOf(evidence.jobs).map(asRecord);
  const failingJob = jobs.find(job => ["failure", "failed", "timed_out", "cancelled"].includes(textOf(job.conclusion).toLowerCase())) ?? jobs[0] ?? {};
  const steps = listOf(failingJob.steps).map(asRecord);
  const failingStep = steps.find(step => ["failure", "failed", "timed_out"].includes(textOf(step.conclusion).toLowerCase()))
    ?? asRecord(evidence.triage);
  const failingStepName = textOf(failingStep.name) || textOf(failingStep.failing_step);
  const logExcerpt = textOf(evidence.log_excerpt) || textOf(asRecord(evidence.log).excerpt);
  const logSource = textOf(provenance.log_retrieval_source) || textOf(evidence.log_retrieval_source);
  const logAvailable = provenance.log_available ?? evidence.log_available;
  const retrievalSource = textOf(provenance.source) || textOf(provenance.retrieval_source) || textOf(nestedProvenance.evidence_retrieved_via) || textOf(evidence.source) || "unknown";
  const diagnosis = asRecord(view.diagnosis);
  const correction = asRecord(view.proposed_correction);
  const rootCause = textOf(diagnosis.root_cause) || textOf(diagnosis.likely_root_cause) || textOf(correction.root_cause);
  const explanation = textOf(diagnosis.explanation) || textOf(diagnosis.reasoning) || textOf(correction.explanation);
  const diagValidation = asRecord(diagnosis.validation);
  const diagnosisValidation = Object.keys(diagValidation).length > 0
    ? diagValidation
    : asRecord(asRecord(view.validation).diagnosis);
  const validation = asRecord(view.validation);
  const patchValidation = asRecord(correction.patch_validation);
  const patchStatus = textOf(patchValidation.status) || textOf(correction.patch_status) || textOf(validation.patch_status)
    || textOf(asRecord(validation.patch).status) || "not reported";
  const patchMessage = textOf(patchValidation.message) || textOf(asRecord(validation.patch).message);
  const unifiedDiff = textOf(correction.unified_diff) || textOf(asRecord(correction.patch).unified_diff);
  const edits = listOf(correction.proposed_edits);
  const gaps = Array.from(new Set([
    ...listOf(view.evidence_gaps).map(item => typeof item === "string" ? item : textOf(asRecord(item).code) || textOf(asRecord(item).message)),
    ...listOf(view.capability_gaps).map(item => typeof item === "string" ? item : textOf(asRecord(item).code) || textOf(asRecord(item).message)),
    ...listOf(evidence.evidence_gaps).map(item => typeof item === "string" ? item : textOf(asRecord(item).code) || textOf(asRecord(item).message)),
  ].filter(Boolean)));
  const uncertainties = listOf(view.uncertainties).map(item => textOf(item)).filter(Boolean);
  const plan = asRecord(view.execution_plan);
  const planId = textOf(view.plan_id) || textOf(plan.plan_id) || textOf(plan.id);
  const planRevision = typeof view.plan_revision === "number" ? view.plan_revision
    : typeof plan.revision === "number" ? plan.revision : view.latest_plan_revision;
  const planDigest = textOf(view.plan_digest) || textOf(plan.content_digest) || textOf(plan.digest) || textOf(view.latest_plan_digest);
  const approval = asRecord(view.approval);
  const status = textOf(view.status, "UNKNOWN");
  const approvalState = textOf(approval.status) || textOf(approval.decision) || textOf(view.approval_state) || (Object.keys(approval).length ? "recorded" : "pending_owner_decision");
  const awaitingDecision = !Object.keys(approval).length && ["AWAITING_APPROVAL", "PENDING_APPROVAL", "READY_FOR_APPROVAL"].includes(status.toUpperCase());
  const writeReason = textOf(asRecord(view.write_execution).reason) || "P7_1_WRITE_EXECUTION_DISABLED";

  return <section className="card stack" role="region" aria-label="CI investigation result"
    data-testid="chat-workflow-result" data-workflow-id={workflowId} data-workflow-status={status}>
    <div className="row">
      <strong>CI investigation · {repoLabel}</strong>
      <code data-testid="chat-workflow-status">{status}</code>
    </div>
    {workflowId && <small className="muted">Workflow {workflowId}</small>}
    <p className="muted" data-testid="chat-workflow-repository">
      Repository <strong>{repoLabel}</strong>
      {commit && <> · commit <code>{commit.slice(0, 12)}</code></>}
      {textOf(failingRun.id) && <> · run <code>{textOf(failingRun.id)}</code></>}
      {textOf(failingJob.job_id) || textOf(failingJob.id) ? <> · job <code>{textOf(failingJob.job_id) || textOf(failingJob.id)}</code></> : null}
      {failingStepName && <> · step <strong>{failingStepName}</strong></>}
    </p>
    <div className="stack" data-testid="chat-workflow-provenance">
      <small>Evidence provenance: {retrievalSource} · log source: {logSource || "unavailable"} · log available: {logAvailable === true ? "true" : logAvailable === false ? "false" : "unknown"}</small>
      {gaps.length > 0 && <ul data-testid="chat-workflow-gaps">{gaps.map(gap => <li key={gap}><code>{gap}</code></li>)}</ul>}
      {logAvailable === false && <p className="muted">CI job logs are not available through the managed read-only tools; the gap is reported explicitly and no direct API fallback is used.</p>}
      {logExcerpt && <details><summary>Extracted log excerpt</summary><pre>{logExcerpt.slice(0, 4000)}</pre></details>}
    </div>
    {rootCause && <div className="stack" data-testid="chat-workflow-diagnosis">
      <strong>Diagnosis</strong>
      <p>{rootCause}</p>
      {explanation && <p className="muted">{explanation.slice(0, 2000)}</p>}
      {Object.keys(diagnosisValidation).length > 0 && <small className="muted">
        Diagnosis validation: {textOf(diagnosisValidation.status) || textOf(diagnosisValidation.verdict) || textOf(diagnosisValidation.validated) || "recorded"}
      </small>}
    </div>}
    <div className="stack" data-testid="chat-workflow-correction">
      <strong>Proposed correction · unexecuted</strong>
      <small className="muted">No branch, commit, or pull request is created. Isolated validation: {patchStatus}{patchMessage ? ` — ${patchMessage}` : ""}</small>
      {edits.length > 0 && <ul>{edits.map((edit, index) => <li key={index}>{textOf(asRecord(edit).path) || textOf(asRecord(edit).file) || stepText(edit, index)}</li>)}</ul>}
      {unifiedDiff && <details><summary>Unified diff (not applied)</summary><pre data-testid="chat-workflow-diff">{unifiedDiff.slice(0, 6000)}</pre></details>}
    </div>
    {(planId || planDigest || planRevision !== undefined) && <div className="stack" data-testid="chat-workflow-plan">
      <strong>Immutable plan · decision only</strong>
      <small className="muted">Plan {planId || "—"} · revision {String(planRevision ?? "—")} · digest {planDigest ? planDigest.slice(0, 16) : "—"} · approval {approvalState}</small>
      <small className="muted">decision_only=true · execution_permitted=false · write_execution_enabled=false · {writeReason}</small>
      {Object.keys(approval).length > 0 && <small className="muted" data-testid="chat-workflow-approval">
        Approval state: {approvalState}{textOf(approval.reason) ? ` · ${textOf(approval.reason)}` : ""}
      </small>}
    </div>}
    <UnifiedApprovalCard
      base={base}
      projectId={effectiveProject}
      workflowId={workflowId}
      status={status}
      plan={Object.keys(plan).length > 0 ? (plan as any) : null}
      approval={approval}
      repository={repository}
      busy={busy}
      error={error}
      notice={notice}
      onDecide={decide}
      approveLabel="Approve decision (no execution)"
      rejectLabel="Reject proposal"
      canDecide={owner}
      ownerRequiredNotice="Owner decision required for the decision-only plan review."
      disabledReason={
        awaitingDecision
          ? "GitHub write execution is disabled in P7.1 - approval records the human decision only; no branch, commit, or pull request is created."
          : undefined
      }
    />
    {uncertainties.length > 0 && <details><summary>Uncertainties · {uncertainties.length}</summary>
      <ul>{uncertainties.map((item, index) => <li key={index}>{item}</li>)}</ul>
    </details>}
    {(textOf(asRecord(view.failure).reason) || textOf(view.failure)) && <p className="banner error">{textOf(asRecord(view.failure).reason) || textOf(view.failure)}</p>}
    <div className="row">
      <button type="button" className="ghost" onClick={openExecutions}>Open Workflow panel</button>
    </div>
  </section>;
}


/** Once changes exist, the approved plan is history: one line that opens. */
function PlanFold({ done, children }: { done: boolean; children: ReactNode }) {
  return done ? <details className="finished-change"><summary>✓ Plan approved</summary>{children}</details> : <>{children}</>;
}

function progressText(activity: ReturnType<typeof useConversation>["activity"], hasSourceContext: boolean) {
  const latest = activity.at(-1);
  if (latest?.kind === "status" && latest.text === "Investigating repository" && !hasSourceContext) {
    return "Reviewing your request…";
  }
  if (latest?.kind === "status" || latest?.kind === "interrupt") return latest.text;
  if (latest?.kind === "plan") return "Preparing a proposal for your review…";
  if (latest?.kind === "tool") return "Looking things up…";
  return "Working on your request…";
}

const VERIFICATION_LABELS: Record<string, string> = {
  VERIFIED_SUCCESS: "checked",
  PARTIAL_COMPLETION: "partly checked",
  INSUFFICIENT_EVIDENCE: "not enough evidence",
  VERIFIED_FAILURE: "check failed",
};
const verificationLabel = (status: string) => VERIFICATION_LABELS[status] ?? status.toLowerCase().replaceAll("_", " ");

export function ContextPicker({ value, choose, repositories, projects, accountResources = [], disabled, label = "Chat context" }: {
  value: Context; choose: (context: Context) => void; repositories: Repository[]; projects: Project[];
  accountResources?: AccountResource[]; disabled?: boolean; label?: string;
}) {
  // A repository that has a project is listed once, as that project; a chat already on it keeps its entry.
  const named = new Set(projects.map(project => project.name.toLowerCase()));
  const alone = repositories.filter(repo => repo.id === value.repository_id || !named.has(repo.name.toLowerCase()));
  return <label className="context-picker"><span className="sr-only">{label}</span>
    <select disabled={disabled} value={value.account_resource_id ? "acct:" + value.account_resource_id
      : value.repository_id ? "repo:" + value.repository_id
      : value.project_id ? "project:" + value.project_id : ""} onChange={event => {
        const key = event.target.value;
        choose(key.startsWith("acct:") ? { ...generalContext, account_resource_id: key.slice(5) }
          : key.startsWith("repo:") ? { ...generalContext, repository_id: key.slice(5) }
          : key.startsWith("project:") ? { ...generalContext, project_id: key.slice(8) } : generalContext);
      }}>
      <option value="">General workspace</option>
      {accountResources.length > 0 && <optgroup label="Connected repositories">
        {accountResources.map(item => (
          <option key={item.context_key} value={"acct:" + item.context_key}>
            {item.repository_name} ({item.account})
          </option>
        ))}
      </optgroup>}
      {projects.length > 0 && <optgroup label="Projects">
        {projects.map(project => <option key={project.id} value={"project:" + project.id}>{project.name}</option>)}
      </optgroup>}
      {alone.length > 0 && <optgroup label="Repositories">
        {alone.map(repo => <option key={repo.id} value={"repo:" + repo.id}>{repo.name}</option>)}
      </optgroup>}
    </select>
  </label>;
}

export function ChatView({ base, chat, repositories, projects, openExecutions, openModels, openConnections, openStatus, operationPanel, refresh, owner = false, waiting = [] }: {
  base: string;
  chat: ReturnType<typeof useConversation>; repositories: Repository[]; projects: Project[];
  openExecutions: () => void; openModels: () => void; openConnections: () => void; openStatus: () => void;
  operationPanel?: ReactNode; owner?: boolean; refresh: () => Promise<void>; waiting?: ActivityPlan[];
}) {
  const question = chat.draft;
  const setQuestion = chat.setDraft;
  const [approvedPlans, setApprovedPlans] = useState<string[]>([]);
  const [readiness, setReadiness] = useState<ModelReadiness>();
  const [setup, setSetup] = useState(false);
  const [readinessError, setReadinessError] = useState("");
  async function refreshReadiness() {
    setReadinessError("");
    try { setReadiness(await load<ModelReadiness>(base + "/model/readiness?task_type=" + (task === "auto" ? "chat" : task))); }
    catch (error) { setReadiness(undefined); setReadinessError(failureMessage(error)); }
  }
  const composer = useRef<HTMLTextAreaElement>(null);
  const section = useRef<HTMLElement>(null);
  const latest = useLatest(section, chat.active, chat.busy);
  const { release } = latest;
  const contextMenu = useRef<HTMLDetailsElement>(null);
  const sourceDetails = useRef<HTMLDetailsElement>(null);
  const runDetails = useRef<HTMLDetailsElement>(null);
  const [mode, setMode] = useState("auto");
  const [task, setTask] = useState("auto");
  useEffect(() => { void refreshReadiness(); }, [base, task]);
  // Looks again while the model app is closed, so opening it clears the message without a reload.
  useEffect(() => {
    if (!readiness?.unreachable_at) return;
    const timer = window.setInterval(() => { void refreshReadiness(); }, 10000);
    return () => window.clearInterval(timer);
  }, [readiness?.unreachable_at, base, task]);
  const [accounts, setAccounts] = useState<AccountChoice[]>([]);
  const [instances, setInstances] = useState<ConnectorInstanceChoice[]>([]);
  const [accountResources, setAccountResources] = useState<AccountResource[]>([]);
  const [inventoryLoaded, setInventoryLoaded] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [associating, setAssociating] = useState(false);
  const pendingOnboardingKey = useRef<{ fingerprint: string; key: string } | null>(null);
  const [grantRepoInput, setGrantRepoInput] = useState("");
  const [grantDevices, setGrantDevices] = useState<{ id: string; display_name: string; status: string }[]>([]);
  const [selectedGrantDevice, setSelectedGrantDevice] = useState("");
  const [grantBusy, setGrantBusy] = useState(false);
  const [grantStatus, setGrantStatus] = useState("");
  const [grantError, setGrantError] = useState("");
  useEffect(() => {
    const req = chat.localDirectoryGrantRequired;
    if (!req || !owner || !req.active_device_count) return;
    let active = true;
    setGrantStatus("");
    setGrantError("");
    setSelectedGrantDevice("");
    load<{ id: string; display_name: string; status: string }[]>(base + "/devices")
      .then(items => {
        if (!active) return;
        setGrantDevices(items.filter(d => d.status !== "revoked"));
      })
      .catch(() => { if (active) setGrantDevices([]); });
    return () => { active = false; };
  }, [base, owner, chat.localDirectoryGrantRequired]);

  async function approveFolderGrant() {
    const req = chat.localDirectoryGrantRequired;
    if (!req?.detected_path || !selectedGrantDevice || grantBusy) return;
    setGrantBusy(true);
    setGrantError("");
    setGrantStatus("");
    try {
      const saved = await post<{ grant_id: string }>(
        base + "/devices/" + encodeURIComponent(selectedGrantDevice) + "/grants",
        {
          canonical_root: req.detected_path,
          project_id: chat.context.project_id ?? null,
          capabilities: ["READ_PROJECT"],
          ttl_seconds: 3600,
        },
      );
      setGrantStatus(`Read-only grant approved (${saved.grant_id.slice(0, 12)}). Re-send your prompt to inspect.`);
    } catch (failure) {
      setGrantError(failureMessage(failure));
    } finally {
      setGrantBusy(false);
    }
  }
  useEffect(() => {
    const suggested = chat.managedInterrupt?.payload.repository_name;
    if (suggested) setGrantRepoInput(current => current || suggested);
  }, [chat.managedInterrupt?.payload.repository_name]);
  const projectId = chat.context.project_id;
  const viaOpenConnector = useOpenConnector(base);
  // A project named like owner/repository that is not yet among the connected repositories.
  const projectName = projects.find(item => item.id === projectId)?.name ?? "";
  const shortProject = projectName.split("/").pop() || projectName;
  const unconnected = owner && viaOpenConnector && /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(projectName) &&
    !repositories.some(item => item.name.toLowerCase() === projectName.toLowerCase()) ? projectName : "";
  const repositoryId = chat.context.repository_id;
  const accountResourceId = chat.context.account_resource_id ?? null;
  const contextName = shortProject || (repositories.find(item => item.id === repositoryId)?.name
    ?? accountResources.find(item => item.context_key === accountResourceId)?.repository_name ?? "").split("/").pop() || "";

  useEffect(() => {
    let current = true;
    setInventoryLoaded(false);
    Promise.all([
      load<{ connections: AccountChoice[] }>(base + "/connections/v31"),
      load<ConnectorInstanceChoice[]>(base + "/connectors/instances?include_all=true"),
      load<{ resources: AccountResource[] }>(base + "/account-resources").catch(() => ({ resources: [] })),
    ]).then(([accountResult, instanceResult, resourceResult]) => {
      if (!current) return;
      setAccounts(accountResult.connections ?? []);
      setInstances(instanceResult ?? []);
      setAccountResources(resourceResult.resources ?? []);
      setInventoryLoaded(true);
    }).catch(() => {
      if (!current) return;
      // Preserve prior inventory/selections on transient fetch errors so
      // reconcileInventory does not wipe saved user selections.
      setInventoryLoaded(false);
    });
    return () => { current = false; };
  }, [base, projectId, repositoryId, accountResourceId]);

  const projectAccounts = accounts.filter(item => item.project_id === projectId && item.status === "CONNECTED");
  const awsChoices = projectAccounts.filter(item => item.provider_id === "aws" && item.aws_role);
  const azureChoices = projectAccounts.filter(item => item.provider_id === "azure_cloud" && item.azure_identity);
  const gcpChoices = projectAccounts.filter(item => item.provider_id === "gcp" && item.gcp_identity);
  const kubeChoices = projectAccounts.filter(item => item.provider_id === "kubernetes" && item.kube_identity);
  const groups = buildChatToolGroups(accounts, instances, projectId ?? "", repositoryId ?? undefined);

  useEffect(() => {
    if (!inventoryLoaded || !chat.ready) return;
    const offered = buildChatToolGroups(accounts, instances, projectId ?? "", repositoryId ?? undefined);
    const toolKeys = Array.from(new Set(offered.flatMap(group => group.choices.map(choice => choice.tool_key))));
    const connectionIds = accounts.filter(item =>
      item.status === "CONNECTED" && item.project_id === projectId).map(item => item.connection_id);
    chat.reconcileInventory(toolKeys, connectionIds);
  }, [accounts, instances, inventoryLoaded, projectId, repositoryId, chat.ready]);

  const repo = repositories.find(item => item.id === chat.context.repository_id);
  const stale = Boolean(repo && (repo.needs_index || !repo.commit));

  // "Deploy this", "give me the link" and "merge it" are answered with the real controls, not by the model.
  const [appAsk, setAppAsk] = useState<AppAsk | null>(null);
  const [mergeAsk, setMergeAsk] = useState(0);
  const [proposed, setProposed] = useState(0);
  const [mergeNote, setMergeNote] = useState("");
  // Kept across a reload of this tab, so the box does not vanish.
  useEffect(() => {
    try { setAppAsk(JSON.parse(window.sessionStorage.getItem("mercurivops.appAsk") ?? "null")); } catch { /* none kept */ }
  }, []);
  // A card answered here lands below older messages and change cards, so bring it into view when asked.
  const answered = useRef<HTMLElement>(null);
  const [asks, setAsks] = useState(0);
  useEffect(() => { if (asks) { release(); answered.current?.scrollIntoView({ block: "start" }); } }, [asks, release]);
  // A card beside a model reply does not pull the view away from the answer being written.
  function keepAppAsk(next: AppAsk | null) {
    if (next && next.kind !== "change" && !next.sent) setAsks(count => count + 1);
    setAppAsk(next);
    try { window.sessionStorage.setItem("mercurivops.appAsk", JSON.stringify(next)); } catch { /* not essential */ }
  }

  // Kept with the request, so the ticks survive a reload. "" means training found nothing to change.
  function noteTrained(proposal: string) {
    if (!appAsk) return;
    const next = { ...appAsk, trained: proposal };
    setAppAsk(next);
    try { window.sessionStorage.setItem("mercurivops.appAsk", JSON.stringify(next)); } catch { /* not essential */ }
  }
  // While the chat shows its own run buttons, the other run boxes must not repeat them.
  const showsRun = Boolean(appAsk && appAsk.project === projectId && appAsk.conversation === (chat.active ?? "")
    && (["run", "status", "stop", "terraform", "chatbot"].includes(appAsk.kind) || (appAsk.kind === "goal" && goalOf(appAsk.text).run)
      || (appAsk.kind === "change" && Boolean(changeGoal(appAsk.text)?.wants.run))));

  // The server keeps the goal, so a closed tab or another window finds it again.
  const [freshGoal, setFreshGoal] = useState(false);
  const goalUrl = (conversation: string) => `${base}/conversations/${encodeURIComponent(conversation)}/goal`;
  useEffect(() => {
    const conversation = chat.active;
    if (!conversation || !owner || !projectId) return;
    let current = true;
    load<{ goal: { text: string; trained: string | null; project_id: string; asked_at?: number } | null }>(goalUrl(conversation))
      .then(({ goal }) => {
        if (!current || goal?.project_id !== projectId) return;
        const change = changeGoal(goal.text);
        setAppAsk(shown => shown?.conversation === conversation && !["goal", "change", "chatbot"].includes(shown.kind) ? shown
          : { kind: chatbotGoal(goal.text) ? "chatbot" : change ? "change" : "goal", project: projectId, conversation, text: goal.text,
            trained: goal.trained ?? undefined, at: goal.asked_at, sent: change?.head });
      }).catch(() => { /* the chat still works without it */ });
    return () => { current = false; };
  }, [chat.active, owner, projectId, base]); // eslint-disable-line react-hooks/exhaustive-deps

  // A new chat gets its id after the first reply; the steps are tied to it then, and saved.
  useEffect(() => {
    if (!appAsk?.sent || appAsk.conversation || !chat.active
      || !chat.messages.some(item => item.role === "user" && item.content === appAsk.sent)) return;
    keepAppAsk({ ...appAsk, conversation: chat.active });
    if (appAsk.kind === "change") void put(goalUrl(chat.active), { text: appAsk.text, asked_at: appAsk.at }).catch(() => { /* kept in this tab */ });
  }, [chat.active, chat.messages, appAsk]); // eslint-disable-line react-hooks/exhaustive-deps

  function startPlan(planId: string, digest: string, by = "") {
    setApprovedPlans(ids => [...ids, planId]);
    return chat.send(
      `Approved plan ${planId} (digest ${digest})${by}. Call retrieve_repository_evidence with each file's path to get its full text, then save the exact edits with propose_plan_changes so I can review them before a pull request is opened. Call it even when the plan mentions a pull request: it only saves them here, and I open the pull request with a button. If that tool is not available, show the complete file changes here in chat. Do not apply anything to a live system.`,
      "execute", "coding");
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const change = owner && projectId ? changeGoal(question) : null;
    const here = appAsk?.kind === "change" && appAsk.conversation === (chat.active ?? "");
    const kind = !owner || !projectId || change ? null
      : !chat.messages.length && isVague(question) ? "unclear" as const : appRequest(question);
    // "merge it" while the steps are showing opens the popup and leaves the steps where they are.
    if (kind === "merge" && here) {
      setMergeAsk(count => count + 1);
      setQuestion("");
      return;
    }
    if (kind && projectId) {
      keepAppAsk({ kind, project: projectId, conversation: chat.active ?? "", text: question.trim(),
        ...(kind === "chatbot" ? { at: Math.floor(Date.now() / 1000) } : {}) });
      if (kind === "goal" && chat.active) {
        // Saved before training starts, so the training result has somewhere to be noted.
        try {
          await put(goalUrl(chat.active), { text: question.trim() });
          setFreshGoal(true);
        } catch { /* the steps still work by hand */ }
      }
      if (kind === "merge") {
        setMergeNote("There is nothing in this chat waiting to be merged.");
        setMergeAsk(count => count + 1);
      }
      setQuestion("");
      return;
    }
    // A card that asked for a first question stays while that question makes the chat.
    const carried = !change && !chat.active && appAsk && !appAsk.conversation && ["helm", "data"].includes(appAsk.kind);
    if (carried) keepAppAsk({ ...appAsk, sent: question.trim() });
    else if (!here) keepAppAsk(null);
    try {
      const current = await post<ModelReadiness>(base + "/model/readiness", {
        question: change?.head ?? question.trim(), task_type: task, mode,
        agent: Boolean(projectId || repositoryId || accountResourceId || ["plan", "execute", "autopilot"].includes(mode)),
      });
      setReadiness(current);
      if (!current.ready_to_attempt) { setSetup(true); return; }
    } catch (error) { setReadinessError(failureMessage(error)); return; }
    if (stale) return;
    const text = question;
    setQuestion("");
    if (change && projectId) {
      const next: AppAsk = { kind: "change", project: projectId, conversation: chat.active ?? "", text: text.trim(),
        at: Math.floor(Date.now() / 1000), sent: change.head };
      keepAppAsk(next);
      if (chat.active) await put(goalUrl(chat.active), { text: next.text, asked_at: next.at }).catch(() => undefined);
    }
    const edit = !change && owner && Boolean(projectId) && mode === "auto" && asksForEdit(text);
    if (!await chat.send(change?.head ?? text.trim(), edit ? "plan" : mode, edit ? "coding" : task)) {
      setQuestion(current => current || text);
      if (change && !chat.active) keepAppAsk(null);  // no chat was made to tie the steps to
    }
  }

  const [changeStage, setChangeStage] = useState<number | null>(null);
  const [latestChange, setLatestChange] = useState("");
  const [mergedHere, setMergedHere] = useState("");
  const [changeMade, setChangeMade] = useState({ at: 0, sha: "" });
  const followStage = useCallback((stage: number | null, latest?: string, merged?: string, at = 0, sha = "") => {
    setChangeMade(shown => shown.at === at && shown.sha === sha ? shown : { at, sha });
    setMergedHere(merged ?? "");
    setChangeStage(stage);
    setLatestChange(latest ?? "");
  }, []);
  const [appSlot, setAppSlot] = useState<HTMLDivElement | null>(null);
  const { status: appNow } = useAppStatus(owner && projectId && changeStage === 4
    ? `${base}/projects/${encodeURIComponent(projectId)}/app-run` : null);
  // The progress list speaks of a broken app only when this chat's change is the broken one.
  const appStep = appNow && (!isBroken(appPhase(appNow)) || fromChange(appNow.commit, mergedHere.split(" ")))
    ? appPhase(appNow) : null;
  const commits = repositories.flatMap(item => item.commit ? [item.commit] : []);
  const outdated = (plan: (typeof chat.plans)[number]) => !approvedPlans.includes(plan.plan_id ?? "") && planOutOfDate(plan, commits);
  // The list of code versions may be older than the plan, so it is read again before the plan is called old.
  const outdatedPlans = chat.plans.filter(outdated).map(plan => plan.plan_id).join();
  useEffect(() => { if (outdatedPlans) void refresh().catch(() => undefined); }, [outdatedPlans, refresh]);
  const planWaiting = chat.plans.some(plan => plan.status !== "APPROVED" && !outdated(plan)
    && !approvedPlans.includes(plan.plan_id ?? ""));
  // The plan Auto-approve would press next: the same one the card asks you about.
  const nextPlan = chat.plans.find(plan => !plan.workflow_id && !outdated(plan) && !approvedPlans.includes(plan.plan_id ?? "")
    && !["APPROVED", "APPROVAL_EXPIRED", "CANCELLED", "OUT_OF_DATE"].includes(plan.status ?? ""));
  async function approveNextPlan() {
    if (!nextPlan?.plan_id || !nextPlan.digest || !chat.active) return;
    const result = await post<{ digest: string }>(`${base}/conversations/${encodeURIComponent(chat.active)}/runs/`
      + `${encodeURIComponent(chat.recoveredRunId)}/plans/${encodeURIComponent(nextPlan.plan_id)}/approve?auto=1`, { digest: nextPlan.digest });
    await startPlan(nextPlan.plan_id, result.digest, " by Auto-approve");
  }

  const needsAttention = ["VERIFIED_FAILURE", "INSUFFICIENT_EVIDENCE"].includes(chat.verification?.status ?? "");
  const statusIsImportant = chat.modelMode === "local_evidence" || chat.model.startsWith("Local evidence") || chat.reGroundingApplied;
  const steps = chat.activity.flatMap(item => {
    const match = item.kind === "tool" ? /^(Finished|Failed): (.+)$/.exec(item.text) : null;
    if (!match || match[2] === "task") return [];
    return [{ label: doneWords(match[2]), failed: match[1] === "Failed" }];
  });
  // The same step several times in a row is one line with a count.
  const stepLines = steps.reduce<{ label: string; failed: boolean; times: number }[]>((lines, step) => {
    const last = lines.at(-1);
    if (last && last.label === step.label && last.failed === step.failed) last.times += 1;
    else lines.push({ ...step, times: 1 });
    return lines;
  }, []);
  const statusRow = (chat.recoveredRunId || chat.runtimeEngine) && <div className="row chat-execution-status" data-testid="chat-recovery-status">
      {chat.recoveredRunId && (() => {
        const isCancelled = chat.activity.some(item => item.kind === "status" && /^Run cancelled/i.test(item.text));
        const label = chat.activeRun || chat.busy
          ? "running"
          : isCancelled
            ? "cancelled"
            : chat.error
              ? "failed"
              : chat.budgetInterrupt
                ? "interrupted (resource limit)"
              : chat.managedInterrupt
                ? "interrupted"
                : chat.verification?.status === "PARTIAL_COMPLETION"
                  ? "partial completion"
                  : chat.verification?.status === "VERIFIED_FAILURE"
                    ? "failed"
                  : chat.wasRecovered
                        ? "recovered"
                        : "completed";
        return <small>Execution trace · run {chat.recoveredRunId.slice(0, 12)} · {label}</small>;
      })()}
      {chat.runtimeEngine && <small>{chat.runtimeEngine}</small>}
    </div>;
  const modelReady = Boolean(readiness?.ready_to_attempt && !readiness.unreachable_at && readiness.state !== "LOCAL_EVIDENCE");
  const providerName = readiness?.effective_provider === "custom" ? "Your server" : readiness?.effective_provider;
  const modelStatus = (
  <button type="button" className="ghost composer-readiness" onClick={() => setSetup(true)}>
            {readiness?.state === "LOCAL_EVIDENCE" ? "Local evidence · no model reasoning"
              : readiness?.unreachable_at ? `${providerName} · not running`
              : readiness?.ready_to_attempt ? `${providerName} · configured locally`
                : readinessError ? "Model status unavailable · retry setup" : readiness ? "Connect a model to start" : "Checking model readiness…"}
          </button>
  );
  const empty = !chat.messages.length && !chat.answer && !chat.busy;
  const canSuggest = !chat.busy && !chat.error && chat.messages.at(-1)?.role === "assistant";
  function suggest(prompt: string) {
    setQuestion(current => current.trim() ? current : prompt);
    composer.current?.focus();
  }
  return <section className="conversation" ref={section} data-empty={empty} aria-label="Conversation">
    {setup && <ModelSetup base={base} reason={readiness && !readiness.ready_to_attempt ? readiness.reason : undefined}
      close={() => { setSetup(false); composer.current?.focus(); }}
      configured={refreshReadiness} advanced={() => { setSetup(false); openModels(); }} />}
    {empty && <div className="chat-welcome">
      <span className="chat-welcome-mark" aria-hidden="true">
        <svg viewBox="0 0 32 32" fill="none"><path d="M5 24V10l11 10 11-13v17" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </span>
      <p className="chat-welcome-eyebrow">MercurivOps workspace</p>
      {projectName ? <>
        <h2>What should we do in {shortProject}?</h2>
        <p>Describe it in your own words. You review the plan and the exact edits before anything is changed.</p>
      </> : <>
        <h2>What are we working on?</h2>
        <p>Explore a project, develop an idea, or pick up where you left off.</p>
      </>}
    </div>}
    {(changeStage !== null || chat.plans.length > 0 || (chat.busy && approvedPlans.length > 0)) &&
      <TaskCard stage={planWaiting ? 0 : changeStage ?? 1} app={appStep}
        failed={fromChange(appNow?.failed_commit, [changeMade.sha])}
        working={!planWaiting && chat.busy && (changeStage ?? 1) >= 4 ? "Working on your new message…"
          : planWaiting || (changeStage ?? 1) !== 1 ? "" : chat.busy ? "Preparing the changes…"
          : changeStage === null ? "Ask me to prepare the changes." : ""} />}
    {chat.context.project_id && <AppPanel slot={setAppSlot} />}
    <div className="messages" role="log" aria-live="polite">
      {chat.hasEarlier && <button type="button" className="ghost" onClick={() => void chat.loadEarlier()}
        disabled={chat.busy || chat.loadingEarlier}>{chat.loadingEarlier ? "Loading earlier messages…" : "Load earlier messages"}</button>}
      {chat.messages.map((message, index) => {
        const msgId = message.message_id ?? message.id;
        const linkedWfIds = Array.from(new Set(
          (message.workflow_links ?? []).map(link => link.workflow_id).filter(Boolean),
        ));
        return <article className={`chat-message ${message.role}`} key={msgId ?? index}>
          <strong>{message.role === "user" ? "You" : "MercurivOps"}</strong>
          <MarkdownBody content={shownText(message)} reply={message.role === "assistant"} />
          {message.role === "assistant" && linkedWfIds.map(wfId => {
            const hist = chat.workflowHistory.find(item => item.workflow_id === wfId);
            const live = chat.workflowResults.find(item => textOf(item.workflow_id) === wfId);
            const initial = live ?? (hist?.workflow ? { ...hist.workflow, workflow_id: wfId, project_id: hist.project_id } : null);
            if (!initial) return null;
            return <WorkflowResultCard key={wfId} base={base} projectId={hist?.project_id || (chat.context.project_id ?? undefined)}
              owner={owner} initial={initial} openExecutions={openExecutions} onUpdated={chat.recordWorkflowUpdate} />;
          })}
        </article>;
      })}
      {chat.pendingQuestion && <article className="chat-message user" aria-label="Message being sent">
        <strong>You</strong><MarkdownBody content={shownText({ role: "user", content: chat.pendingQuestion })} />
      </article>}
      {chat.busy && <WorkingPanel activity={chat.activity} writing={Boolean(chat.answer)}
        fallback={progressText(chat.activity, Boolean(projectId || repositoryId))} />}
      {chat.answer && <article className="chat-message assistant">
        <strong>MercurivOps</strong><MarkdownBody content={chat.answer} reply />
      </article>}
      {appAsk && appAsk.project === projectId && appAsk.conversation === (chat.active ?? "") && <>
        {appAsk.kind !== "change" && !(appAsk.kind === "chatbot" && chat.messages.some(item => item.role === "user" && item.content === appAsk.text))
          && <article className="chat-message user"><strong>You</strong><p>{appAsk.text}</p></article>}
        <article ref={answered} className="chat-message assistant" aria-label="Deploy">
          <strong>MercurivOps</strong>
          <p>{appAsk.kind === "merge" ? mergeNote || "Ask again to open the merge popup." : appAnswer[appAsk.kind]}</p>
          {appAsk.kind === "change" && <>
            <p className="muted">You asked: {appAsk.text}</p>
            <GoalSteps key={appAsk.text} base={base} project={projectId} conversation={chat.active ?? ""}
              wants={changeGoal(appAsk.text)!.wants} askedAt={appAsk.at} madeAt={changeMade.at} mergeSha={changeMade.sha}
              change={latestChange} stage={changeStage} autoStart={false} onAutoStarted={() => undefined}
              onTrained={() => undefined} onProposed={() => setProposed(count => count + 1)} />
          </>}
          {appAsk.kind === "chatbot" && <GoalSteps key={appAsk.text} base={base} project={projectId} conversation={chat.active ?? ""}
            wants={chatbotGoal(appAsk.text)!.wants} request={appAsk.text} askedAt={appAsk.at} madeAt={changeMade.at} mergeSha={changeMade.sha}
            change={latestChange} stage={changeStage} autoStart={false} onAutoStarted={() => undefined}
            onTrained={() => undefined} onProposed={() => setProposed(count => count + 1)}
            onChatbot={(saved, at) => { keepAppAsk({ ...appAsk, conversation: saved.id, at }); chat.open(saved); }} />}
          {appAsk.kind === "slack" && <section className="card stack"><SlackAlerts base={base} project={projectId} /></section>}
          {appAsk.kind === "helm" && <section className="card stack">
            <KubernetesApp base={base} project={projectId} />
            <strong>Prepare a Helm chart for another cluster</strong>
            <HelmChart base={base} project={projectId} conversation={chat.active ?? ""} onProposed={() => setProposed(count => count + 1)} />
          </section>}
          {appAsk.kind === "data" && <section className="card stack"><DataVersions base={base} project={projectId}
            conversation={chat.active ?? ""} onProposed={() => setProposed(count => count + 1)} /></section>}
          {appAsk.kind === "goal" && <GoalSteps key={appAsk.text} base={base} project={projectId} conversation={chat.active ?? ""}
            wants={goalOf(appAsk.text)} trained={appAsk.trained} change={latestChange} stage={changeStage} mergeSha={changeMade.sha}
            autoStart={freshGoal} onAutoStarted={() => setFreshGoal(false)}
            onTrained={proposal => noteTrained(proposal)} onProposed={() => setProposed(count => count + 1)} />}
          {!["merge", "unclear", "slack", "data", "goal", "helm", "change", "chatbot"].includes(appAsk.kind) && <section className="card stack turn-card">
            <AppRun key={`${projectId}:${appAsk.kind}`} base={base} project={projectId} branch="" ask={appAsk.kind === "run"} terraform={appAsk.kind === "terraform"} />
          </section>}
        </article>
      </>}
    </div>
    {statusIsImportant && <div className="row chat-execution-status">
      {(chat.modelMode === "local_evidence" || chat.model.startsWith("Local evidence")) && <strong data-testid="chat-local-evidence-badge" title="Deterministic local evidence mode does not call a live reasoning model">Local evidence · deterministic (no live model reasoning)</strong>}
      {chat.reGroundingApplied && <small data-testid="chat-regrounded">The repository changed since earlier answers, so this one was checked again.</small>}
    </div>}
    {(chat.verification || chat.activity.length > 0 || chat.evidence.length > 0 || chat.recoveredRunId) &&
    <details className="run-details" ref={runDetails} open={needsAttention || undefined}>
      <summary>{steps.length > 0 && !chat.busy ? `Worked through ${steps.length} step${steps.length === 1 ? "" : "s"}` : "Details"}
        {chat.verification ? ` · ${verificationLabel(chat.verification.status)}` : ""}</summary>
      <div className="stack">
        {steps.length > 0 && <ul className="step-lines" aria-label="Steps taken">
          {stepLines.map((step, index) => <li key={index} data-failed={step.failed || undefined}>
            {step.failed ? "Did not work: " : ""}{step.label}{step.times > 1 ? ` (${step.times} times)` : ""}</li>)}
        </ul>}
    {chat.verification && <section className="card stack" role="region" aria-label="Verification result" data-testid="chat-verification-card" data-verification-status={chat.verification.status}>
      <div className="row"><strong>Independent verification</strong><code data-testid="chat-verification-status">{chat.verification.status}</code></div>
      {chat.verification.reasons.length > 0 && <ul>{chat.verification.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
      {chat.verification.checks.length > 0 && <details open={chat.verification.status === "VERIFIED_FAILURE" || chat.verification.status === "INSUFFICIENT_EVIDENCE"}>
        <summary>Verification checks · {chat.verification.checks.length}</summary>
        <ul>{chat.verification.checks.map((item, index) => {
          const check = asRecord(item);
          return <li key={index} data-check-status={textOf(check.status)}>
            <code>{textOf(check.name, "check")}</code>: {textOf(check.status)} — {textOf(check.detail)}
            {textOf(check.evidence_ref) && <small className="muted"> · {textOf(check.evidence_ref)}</small>}
          </li>;
        })}</ul>
      </details>}
      {chat.verification.unverified_claims.length > 0 && <div className="stack" data-testid="chat-unverified-claims">
        <strong>Unverified claims</strong>
        <ul>{chat.verification.unverified_claims.map((claim, index) => <li key={index}>{claim}</li>)}</ul>
      </div>}
    </section>}
    {(chat.activity.length > 0 || chat.recoveredRunId) && <details className="technical-log">
      <summary>For developers: technical log</summary>
      <div className="stack">
        {statusRow}
    <PlanningProgress plans={chat.plans} activity={chat.activity} delegations={chat.delegations}
      status={chat.savedRunStatus} verificationStatus={chat.verification?.status}
      canRefresh={Boolean(chat.active && chat.recoveredRunId && !chat.busy && !chat.activeRun)}
      refresh={chat.progressRefresh} onRefresh={() => void chat.refreshSavedProgress()} />
    <ActivitySummary activity={chat.activity} delegations={chat.delegations} />
    {chat.activity.length > 0 && <details className="conversation-evidence">
      <summary>Activity · {chat.activity.length} {chat.activity.length === 1 ? "event" : "events"}</summary>
      <ol className="activity-timeline">{chat.activity.map((item, index) => <li key={index} data-kind={item.kind}>
        <span>{item.text}</span>{item.detail && <small className="muted"> · {item.detail}</small>}
      </li>)}</ol>
      {(chat.activity.some(item => item.kind === "plan" || item.kind === "interrupt") || chat.workflowResults.length > 0) &&
        <button onClick={openExecutions}>Open executions</button>}
    </details>}
      </div>
    </details>}
    {chat.evidence.length > 0 && <details className="conversation-evidence" ref={sourceDetails}>
      <summary>Conversation repository evidence · {chat.evidence.length} files</summary>
      <ul>{chat.evidence.map(item => <li key={item.path}>
        {item.url?.startsWith("https://github.com/") ? <a href={item.url} target="_blank" rel="noreferrer">
          <code>{item.path}</code></a> : <code>{item.path}</code>}
        {item.commit && <small> · {item.commit.slice(0, 8)}</small>}
        {item.excerpt?.replace(/[`\s]/g, "") && <details><summary>Evidence excerpt</summary><pre>{item.excerpt.slice(0, 2000)}</pre></details>}
      </li>)}</ul>
    </details>}
      </div>
    </details>}
    {chat.budgetInterrupt && <section className="card stack" role="region" aria-label="Run interrupted by resource limit"
      data-testid="chat-budget-interrupt" data-resume-from={chat.budgetInterrupt.resume_from || ""}>
      <div className="row"><strong>Run paused — resource limit reached</strong><code>{chat.budgetInterrupt.reason}</code></div>
      {chat.budgetInterrupt.detail && <p className="muted">{chat.budgetInterrupt.detail}</p>}
      <div className="muted" style={{ whiteSpace: "pre-line" }}>{chat.budgetInterrupt.message}</div>
      <div className="stack" data-testid="chat-budget-stages">
        <div>
          <strong>Completed stages</strong>
          {chat.budgetInterrupt.completed_stages.length > 0
            ? <ul>{chat.budgetInterrupt.completed_stages.map(stage => <li key={stage} data-stage-status="completed">{stage}</li>)}</ul>
            : <p className="muted">None completed before the limit was reached.</p>}
        </div>
        <div>
          <strong>Incomplete stages</strong>
          {chat.budgetInterrupt.incomplete_stages.length > 0
            ? <ul>{chat.budgetInterrupt.incomplete_stages.map(stage => <li key={stage} data-stage-status="incomplete">
              {stage}{chat.budgetInterrupt?.resume_from === stage ? " · resume from here" : ""}
            </li>)}</ul>
            : <p className="muted">None.</p>}
        </div>
      </div>
      {chat.budgetInterrupt.evidence_available && <p className="muted" data-testid="chat-budget-evidence">
        Evidence available: {String(chat.budgetInterrupt.evidence_available.receipt_count ?? 0)} receipt(s)
        {typeof chat.budgetInterrupt.evidence_available.repository_coverage === "string"
          && ` · repository coverage ${chat.budgetInterrupt.evidence_available.repository_coverage}`}
        {Array.isArray(chat.budgetInterrupt.evidence_available.paths) && chat.budgetInterrupt.evidence_available.paths.length > 0
          && ` · ${chat.budgetInterrupt.evidence_available.paths.slice(0, 6).join(", ")}`}
      </p>}
      {chat.budgetInterrupt.stages.length > 0 && <details>
        <summary>Stage resource usage · {chat.budgetInterrupt.stages.length}</summary>
        <ul>{chat.budgetInterrupt.stages.map((stage, index) => {
          const modelUsed = typeof stage.model_calls_used === "number" ? stage.model_calls_used : 0;
          const modelLimit = typeof stage.model_calls_limit === "number" ? stage.model_calls_limit : 0;
          const toolUsed = typeof stage.tool_calls_used === "number" ? stage.tool_calls_used : 0;
          const toolLimit = typeof stage.tool_calls_limit === "number" ? stage.tool_calls_limit : 0;
          return <li key={`${stage.name || "stage"}-${index}`} data-stage-status={stage.status || "unknown"}>
            <code>{stage.name || "stage"}</code> · {stage.status || "unknown"} · model calls {modelUsed}/{modelLimit} · tool calls {toolUsed}/{toolLimit}
            {typeof stage.duration_seconds === "number" && <span className="muted"> · {stage.duration_seconds.toFixed(1)}s</span>}
            {stage.failure_reason && <small className="muted"> · {stage.failure_reason}</small>}
          </li>;
        })}</ul>
      </details>}
      <p className="muted">Refresh loads saved progress only and never reruns stages. Resume continues from the checkpointed stage using saved evidence.</p>
      <div className="row">
        <button type="button" className="primary" data-testid="chat-budget-resume"
          disabled={chat.busy || !chat.budgetInterrupt.resumable}
          onClick={() => void chat.resumeInterrupted(mode, task)}>
          {chat.busy ? "Working…" : "Resume from saved progress"}
        </button>
        <button type="button" className="ghost" data-testid="chat-budget-refresh"
          disabled={chat.busy || !chat.active || !chat.recoveredRunId || Boolean(chat.activeRun) || chat.progressRefresh === "loading"}
          onClick={() => void chat.refreshSavedProgress()}>
          {chat.progressRefresh === "loading" ? "Refreshing…" : "Refresh saved progress"}
        </button>
        <button type="button" className="ghost" onClick={openExecutions}>Open executions</button>
      </div>
    </section>}
    {chat.plans.length > 0 && <PlanFold done={changeStage !== null && !planWaiting}>
    <section className={planWaiting ? "card stack turn-card" : "card stack"} role="region" aria-label="Execution plan" data-testid="chat-plan-card" data-next-review tabIndex={-1}>
      {planWaiting && <span className="turn-label">Your turn: read the plan</span>}
      <strong>Execution plan</strong>
      {chat.plans.map((plan, planIndex) => <div key={plan.plan_id || plan.workflow_id || plan.digest || planIndex} className="stack" data-plan-digest={plan.digest || ""}>
        <PlanContent plan={approvedPlans.includes(plan.plan_id ?? "") ? { ...plan, status: "APPROVED" }
          : outdated(plan) ? { ...plan, status: "OUT_OF_DATE" } : plan} />
        {chat.active && chat.recoveredRunId && plan.plan_id && !chat.busy && !chat.activeRun &&
          <DocumentReview key={`${chat.recoveredRunId}:${plan.plan_id}`} base={base} conversation={chat.active}
            run={chat.recoveredRunId} plan={plan.plan_id} />}
        <div className="row">
          {/* Workflow plans are decided in their own workflow card. */}
          {!plan.workflow_id && <PlanApproval base={base} conversation={chat.active} run={chat.recoveredRunId}
            plan={approvedPlans.includes(plan.plan_id ?? "") ? { ...plan, status: "APPROVED" }
              : outdated(plan) ? { ...plan, status: "OUT_OF_DATE" } : plan}
            owner={owner} busy={chat.busy || Boolean(chat.activeRun)}
            onApproved={digest => void startPlan(plan.plan_id ?? "", digest)} />}
          <details className="plan-more"><summary>More</summary>
            {plan.digest && <button type="button" className="ghost" onClick={() => { void navigator.clipboard?.writeText(plan.digest!); }}>Copy digest</button>}
            <button type="button" className="ghost" onClick={openExecutions}>Executions</button>
          </details>
        </div>
      </div>)}
    </section></PlanFold>}
    {chat.context.project_id && [false, true].map(server => <AppAlert key={`${chat.context.project_id}:${server}`}
      base={base} project={chat.context.project_id!} server={server} owner={owner} busy={chat.busy || Boolean(chat.activeRun)}
      name={projectName.split("/").at(-1)} merged={mergedHere.split(" ")} started={chat.messages.length > 0 || chat.busy}
      onFix={request => void chat.send(request, "plan", "coding")} />)}
    {chat.active && chat.context.project_id && <PlanChanges key={chat.active} base={base} conversation={chat.active}
      owner={owner} busy={chat.busy || Boolean(chat.activeRun)} panel={appSlot} onStage={followStage} runsElsewhere={showsRun}
      refresh={proposed} mergeAsk={mergeAsk} onMergeAsked={setMergeNote}
      onRenew={request => void chat.send(request, "plan", "coding")} />}
    {/* Asked for where it is needed: this project is a GitHub repository MercurivOps cannot yet write to. */}
    {unconnected && chat.messages.some(item => item.role === "user") && <GitHubAppRepositories key={unconnected}
      base={base} only={unconnected} refresh={refresh}
      connected={name => void chat.send(`${name} is now connected. Continue with my last request.`, mode, task)} />}
    {(() => {
      const renderedIds = new Set<string>();
      for (const msg of chat.messages) {
        if (msg.role === "assistant") {
          for (const link of msg.workflow_links ?? []) {
            if (link.workflow_id) renderedIds.add(link.workflow_id);
          }
        }
      }
      const unlinkedHistory = chat.workflowHistory.filter(item => !renderedIds.has(item.workflow_id));
      const pendingLive = chat.workflowResults.filter(result => !renderedIds.has(textOf(result.workflow_id)));
      return <>
        {unlinkedHistory.map(item => item.workflow ? (
          <WorkflowResultCard key={`hist-${item.workflow_id}`} base={base}
            projectId={item.project_id || (chat.context.project_id ?? undefined)}
            owner={owner} initial={{ ...item.workflow, workflow_id: item.workflow_id, project_id: item.project_id }}
            openExecutions={openExecutions} onUpdated={chat.recordWorkflowUpdate} />
        ) : null)}
        {pendingLive.map((result, index) => (
          <WorkflowResultCard key={textOf(result.workflow_id) || index} base={base}
            projectId={chat.context.project_id ?? undefined}
            owner={owner} initial={result} openExecutions={openExecutions} onUpdated={chat.recordWorkflowUpdate} />
        ))}
      </>;
    })()}
    {chat.error && !chat.structuredError && <p className="banner error" role="alert">{chat.error}</p>}
    {chat.structuredError && <section className="banner error" role="alert" data-testid="chat-structured-error">
      <p>{chat.structuredError.reason || chat.error}</p>
      {chat.structuredError.state && <small>Readiness state: {chat.structuredError.state}</small>}
      <div className="row">
        {["not_configured", "revoked", "disconnected", "connection_required"].includes(chat.structuredError.state || "") && (
          <button type="button" className="ghost" onClick={openConnections}>Open Connectors</button>
        )}
        {["rate_limited", "provider_rate_limit"].includes(chat.structuredError.state || "") && (
          <button type="button" className="ghost" onClick={openModels}>Check Model Settings</button>
        )}
      </div>
      <button type="button" className="ghost" onClick={() => setSetup(true)}>Model setup</button>
    </section>}
    {chat.managedInterrupt && <section className="card stack" role="region" aria-label="In-chat authorization required" data-testid="chat-managed-interrupt" data-attempt-id={chat.managedInterrupt.payload.attempt_id || ""}>
      <strong>Connect {chat.managedInterrupt.payload.provider_id}</strong>
      <p className="muted">{chat.managedInterrupt.payload.message}</p>
      {chat.managedInterrupt.payload.repository_name && <p className="muted" data-testid="chat-managed-repository">Repository: <strong>{chat.managedInterrupt.payload.repository_name}</strong></p>}
      <p role="status" data-testid="chat-resume-state">Resume state: {resumeStateLabel(chat.resumePhase, chat.managedAuthStatus?.status || "")}</p>
      {chat.managedAuthStatus?.status === "connected" && !chat.managedAuthStatus.grant_ready && chat.managedAuthStatus.connection_id && (
        <div className="row">
          <input
            aria-label="Grant repository"
            placeholder={chat.managedInterrupt.payload.repository_name || "owner/repo"}
            value={grantRepoInput}
            onChange={event => setGrantRepoInput(event.target.value)}
          />
          <button
            type="button"
            className="primary"
            disabled={chat.busy || !/^[^/\s]+\/[^/\s]+$/.test(grantRepoInput.trim())}
            onClick={() => void chat.grantManagedRepo(grantRepoInput)}
          >
            Grant repository
          </button>
        </div>
      )}
      <div className="row">
        {chat.managedInterrupt.payload.authorize_url && chat.managedAuthStatus?.status !== "connected" && (
          <a className="primary" href={chat.managedInterrupt.payload.authorize_url} target="_blank" rel="noreferrer">
            Authorize {chat.managedInterrupt.payload.provider_id}
          </a>
        )}
        <button type="button" className="ghost" onClick={openConnections}>Open Connectors</button>
        <button type="button" disabled={chat.busy} onClick={() => void chat.resumeManaged()}>
          Continue investigation
        </button>
        <button type="button" className="ghost" disabled={chat.busy} onClick={() => void chat.resumeManaged(undefined, undefined, true)}>
          Cancel
        </button>
      </div>
    </section>}
    {chat.localDirectoryGrantRequired && <section className="card stack" role="region" aria-label="Local folder grant" data-testid="chat-local-dir-grant">
      <strong>Local folder grant required</strong>
      <p className="muted">Detected path: <code>{chat.localDirectoryGrantRequired.detected_path || "—"}</code></p>
      {chat.localDirectoryGrantRequired.next_action && <p className="muted">{chat.localDirectoryGrantRequired.next_action}</p>}
      {grantStatus && <p role="status">{grantStatus}</p>}
      {grantError && <p className="banner error" role="alert">{grantError}</p>}
      {owner && (chat.localDirectoryGrantRequired.active_device_count ?? 0) > 0 && grantDevices.length > 0 && !grantStatus && (
        <div className="row">
          <select aria-label="Select enrolled device" value={selectedGrantDevice} onChange={e => setSelectedGrantDevice(e.target.value)}>
            <option value="">Select enrolled device</option>
            {grantDevices.map(d => <option key={d.id} value={d.id}>{d.display_name} ({d.status})</option>)}
          </select>
          <button type="button" className="primary" disabled={!selectedGrantDevice || grantBusy} onClick={() => void approveFolderGrant()}>
            {grantBusy ? "Approving…" : "Approve read-only grant"}
          </button>
        </div>
      )}
    </section>}
    {(() => {
      const latestAssistant = chat.answer || [...chat.messages].reverse().find(m => m.role === "assistant")?.content || "";
      const showsConnect = /\/managed-integrations\/|connect-link|["'*`]*connect github["'*`]*/i.test(latestAssistant);
      if (chat.managedInterrupt || !showsConnect) return null;
      if (unconnected) return null;
      if (owner && viaOpenConnector) return <GitHubAppRepositories base={base} refresh={refresh}
        plan={name => suggest(`Inspect https://github.com/${name}, analyze its architecture, CI/CD, Docker, and Kubernetes setup, and draft a full governed deployment plan for my approval.`)} />;
      return (
        <InlineGitHubConnectCard
          base={base}
          openConnections={openConnections}
          onSelectRepo={repo => suggest(`Inspect ${repo.html_url}, analyze its architecture, CI/CD, Docker, and Kubernetes setup, and draft a full governed deployment plan for my approval.`)}
        />
      );
    })()}
    <ApprovalReview>{operationPanel}</ApprovalReview>
    {canSuggest && <details className="chat-suggestions">
      <summary>Suggested next steps</summary>
      <div className="row">
        <button type="button" onClick={event => {
          event.currentTarget.closest("details")?.removeAttribute("open");
          suggest("What should I do next based on your last response?");
        }}>Ask for next steps</button>
        {chat.evidence.length > 0 && <button type="button" onClick={() => {
          if (!sourceDetails.current) return;
          if (runDetails.current) runDetails.current.open = true;
          sourceDetails.current.open = true;
          sourceDetails.current.querySelector("summary")?.focus();
        }}>Review sources</button>}
      </div>
    </details>}
    {stale && <p role="status">Refresh this repository’s index in Projects before sending.</p>}
    <form className="conversation-composer" onSubmit={submit}>
      {latest.away && <button type="button" className="jump-latest" onClick={latest.jump}>↓ Jump to latest</button>}
      <NextStep />
      {owner && projectId && <AutoApprove base={base} project={projectId} conversation={chat.active ?? ""}
        busy={chat.busy || Boolean(chat.activeRun)}
        kubernetes={Boolean(appAsk && appAsk.conversation === (chat.active ?? "") && goalOf(appAsk.text).kubernetes
          && (appAsk.kind === "change" || appAsk.kind === "goal"))}
        plan={nextPlan ? { id: nextPlan.plan_id ?? "", ready: Boolean(chat.active && chat.recoveredRunId && nextPlan.plan_id && nextPlan.digest) } : null}
        approvePlan={approveNextPlan} ask={request => chat.send(request, "plan", "coding")}
        onChanged={() => setProposed(count => count + 1)} />}
      <label className="sr-only" htmlFor="workspace-question">Message</label>
      <textarea ref={composer} id="workspace-question" rows={1} maxLength={3000} required
        placeholder={projectName ? "For example: turn off debug mode and open a pull request" : "Ask anything"}
        value={question} onChange={event => setQuestion(event.target.value)}
        onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }} />
      <div className="composer-actions">
        {owner && projectId && <button type="button" className="ghost" onClick={openStatus}
          title="What is running, which tools work, and what happened">Status</button>}
        <details className="conversation-options context-menu" ref={contextMenu} data-menu>
          <summary className="composer-project" title={projectName || "Choose what this chat works on"}
            aria-label={`Project context: ${contextName || "Choose a project"}`}>
            <WorkspaceIcon name="projects" /><span>{contextName || "Choose a project"}</span></summary>
          <div className="conversation-options-panel stack">
            <strong>Chat context</strong>
            <ContextPicker value={chat.context} choose={context => { void chat.updateContext(context); if (contextMenu.current) contextMenu.current.open = false; }}
              repositories={repositories} projects={projects} accountResources={accountResources} disabled={chat.busy} />
            {accountResourceId && (() => {
              const selectedRes = accountResources.find(item => item.context_key === accountResourceId);
              if (!selectedRes) return null;
              return <div className="stack">
                <input type="text" placeholder="Optional new project name" value={newProjectName}
                  disabled={associating} onChange={e => setNewProjectName(e.target.value)} />
                <button type="button" className="ghost" data-keep-open disabled={associating || !newProjectName.trim()} onClick={async () => {
                  setAssociating(true);
                  const trimmedName = newProjectName.trim();
                  const fingerprint = `${trimmedName}::${selectedRes.connection_id}::${selectedRes.resource_id}`;
                  if (!pendingOnboardingKey.current || pendingOnboardingKey.current.fingerprint !== fingerprint) {
                    const rand = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
                      ? crypto.randomUUID().replace(/-/g, "")
                      : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
                    pendingOnboardingKey.current = { fingerprint, key: `onb_${rand}` };
                  }
                  const operationKey = pendingOnboardingKey.current.key;
                  try {
                    const onboarded = await post<{ project_id: string; status: string }>(
                      base + "/projects/onboard-account-repository",
                      {
                        operation_key: operationKey,
                        name: trimmedName,
                        connection_id: selectedRes.connection_id,
                        resource_id: selectedRes.resource_id,
                        label: selectedRes.repository_name,
                      },
                    );
                    pendingOnboardingKey.current = null;
                    setNewProjectName("");
                    await chat.updateContext({ ...generalContext, project_id: onboarded.project_id });
                    if (contextMenu.current) contextMenu.current.open = false;
                  } catch (err) { setReadinessError(failureMessage(err)); }
                  finally { setAssociating(false); }
                }}>Save to new project</button>
              </div>;
            })()}
          </div>
        </details>
        <ChatTools projectId={projectId ?? ""} openConnections={openConnections}
          excluded={chat.excluded} setConnectionEnabled={chat.setConnectionEnabled} groups={groups} />
        <span className="composer-status" aria-hidden="true" />
        {!modelReady && modelStatus}
        {owner && readiness?.effective_provider === "custom" && readiness.effective_model &&
          <ModelMenu base={base} model={readiness.effective_model} busy={chat.busy} changed={refreshReadiness} />}
      <details className="conversation-options" data-menu>
        <summary aria-label="Response options">{{ auto: "Auto", ask: "Ask", plan: "Plan", execute: "Execute", autopilot: "Autopilot" }[mode]}</summary>
        <div className="conversation-options-panel stack">
      {[
        { label: "AWS connection", choices: awsChoices, selected: chat.awsConnection, choose: chat.chooseAwsConnection },
        { label: "Azure connection", choices: azureChoices, selected: chat.azureConnection, choose: chat.chooseAzureConnection },
        { label: "GCP connection", choices: gcpChoices, selected: chat.gcpConnection, choose: chat.chooseGcpConnection },
        { label: "Kubernetes connection", choices: kubeChoices, selected: chat.kubeConnection, choose: chat.chooseKubeConnection },
      ].map(({ label, choices, selected, choose }) => (choices.length > 0 || selected) && <label key={label}>{label}
        <select value={selected} disabled={chat.busy} onChange={event => choose(event.target.value)}>
          <option value="">{choices.length > 1 ? "Choose a connection" : "No explicit selection"}</option>
          {selected && !choices.some(item => item.connection_id === selected) &&
            <option value={selected}>Selected connection unavailable</option>}
          {choices.map(item => <option key={item.connection_id} value={item.connection_id}>
            {item.display_name} · {item.kube_identity ? item.kube_identity.cluster_id + "/" + item.kube_identity.namespace :
              item.gcp_identity?.project_id ?? item.azure_identity?.subscription_id ?? item.aws_role?.account_id}
            {item.aws_role ? " · " + item.aws_role.region : ""}
          </option>)}
        </select>
      </label>)}
          <label>Mode<select value={mode} onChange={event => setMode(event.target.value)}>
            <option value="auto">Auto</option><option value="ask">Ask</option><option value="plan">Plan</option>
            <option value="execute">Execute</option><option value="autopilot">Autopilot</option>
          </select></label>
          <label>Task<select value={task} onChange={event => setTask(event.target.value)}>
            <option value="auto">Auto</option><option value="chat">Q&amp;A</option><option value="planning">Architecture</option>
            <option value="coding">Engineering</option><option value="review">Review</option>
          </select></label>
          {modelReady && modelStatus}
          <button className="ghost" type="button" onClick={() => setSetup(true)}>Model settings</button>
          {chat.model && <small>{chat.model}</small>}
          {!chat.active && <button className="ghost" type="button" disabled={chat.busy} onClick={chat.showEarlier}>Earlier messages</button>}
        </div>
      </details>
        {chat.activeRun ? <button type="button" className="primary" onClick={() => void chat.stop()} disabled={chat.cancelRequested}
          aria-label={chat.cancelRequested ? "Cancellation requested" : "Stop run"}>
          {chat.cancelRequested ? "Stopping…" : "Stop"}
        </button> : <button className="primary composer-send" aria-label={chat.busy ? "Sending" : "Send"} title="Send message"
          disabled={!chat.ready || chat.busy || stale || !question.trim()}>
          <WorkspaceIcon name="arrow" />
        </button>}
      </div>
    </form>
    {readiness && !readiness.ready_to_attempt && <p className="chat-hint" role="status">{readiness.reason} Your question will be preserved.</p>}
    {readiness?.unreachable_at && <p className="chat-hint" role="status">Nothing is answering at {readiness.unreachable_at}. Open your model app, or choose another model.</p>}
    {readinessError && <p role="alert">{readinessError}</p>}
    {empty && owner && !projects.length && !repositories.length && <ol className="setup-guide" aria-label="Getting started">
      <li><button type="button" className="primary" onClick={openConnections}>Connect GitHub</button></li>
      <li>Choose a project</li>
      <li>Describe a change</li>
    </ol>}
    {empty && <HomeLists base={base} recent={chat.recent} projects={projects} waiting={waiting} open={chat.open}
      choose={project => void chat.updateContext({ ...generalContext, project_id: project })} />}
    {empty && <div className="chat-starters" aria-label="Conversation starters">
      {(projectName ? [
        { icon: "activity", title: "Fix a problem", description: "Describe a bug and get a fix to review.", prompt: "Fix this problem and prepare a pull request: " },
        { icon: "knowledge", title: "Find risks", description: "Check for unsafe settings and bugs.", prompt: "Review this project for unsafe settings and bugs. List the most important ones first, with the file for each." },
        { icon: "projects", title: "Explain this project", description: "Understand its structure and purpose.", prompt: "Help me understand this project’s structure and purpose." },
      ] as const : [
        { icon: "projects", title: "Explore a project", description: "Understand its structure and purpose.", prompt: "Help me understand this project’s structure and purpose." },
        { icon: "activity", title: "Draft a work plan", description: "Break a goal into practical steps.", prompt: "Help me draft a step-by-step work plan for " },
        { icon: "knowledge", title: "Compare approaches", description: "Weigh options and trade-offs.", prompt: "Help me compare approaches for " },
      ] as const).map(starter => <button type="button" className="chat-starter" key={starter.title}
        onClick={() => suggest(starter.prompt)}>
        <span className="chat-starter-icon"><WorkspaceIcon name={starter.icon} /></span>
        <strong>{starter.title}</strong><span>{starter.description}</span>
      </button>)}
    </div>}
  </section>;
}
