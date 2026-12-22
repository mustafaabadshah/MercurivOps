import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const clientSource = readFileSync(path.join(root, "lib/client.ts"), "utf8");
const hookSource = readFileSync(path.join(root, "components/workspace/use-conversation.ts"), "utf8");
const chatView = readFileSync(path.join(root, "components/workspace/chat-view.tsx"), "utf8");

// Execute the real TypeScript parser in Node (no browser/React required).
const transpiled = ts.transpileModule(clientSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const client = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString("base64")}`);
const { parseChatEvent, CHAT_EVENT_CONTRACT_VERSION } = client;

assert.equal(CHAT_EVENT_CONTRACT_VERSION, "m41.chat.v1");

// 1. Runtime lifecycle, planning, delegation, tool, verification, workflow, interrupts, assistant output.
const runtimeCases = [
  ["run_started", { delivery: "graph" }],
  ["run_resumed", { delivery: "graph", resumed_from: "thread-1" }],
  ["run_completed", { status: "COMPLETED" }],
  ["run_failed", { error_type: "ValueError" }],
  ["run_cancelled", {}],
  ["plan_created", { plan_id: "p1", revision: 1, digest: "a".repeat(64), summary: "Plan", steps: [{ summary: "Step 1" }] }],
  ["plan_updated", { plan_digest: "b".repeat(64), status: "updated" }],
  ["plan_approval_required", { workflow_id: "wf1", plan_id: "p1", revision: 2, digest: "c".repeat(64), decision_only: true, execution_permitted: false, write_execution_enabled: false }],
  ["delegation_started", { specialist: "cicd_engineer", delegation_id: "del1", child_task: "Inspect CI logs", status: "started" }],
  ["delegation_completed", { specialist: "cicd_engineer", delegation_id: "del1", status: "completed", summary: "done", duration_ms: 12, evidence_ref: "tool:abc" }],
  ["delegation_failed", { specialist: "cicd_engineer", delegation_id: "del1", status: "failed", reason: "denied" }],
  ["tool_started", { call_id: "c1", name: "run_ci_investigation_workflow", kind: "workflow", specialist: "cicd_engineer", status: "started", policy_decision: "allowed" }],
  ["tool_completed", { call_id: "c1", name: "run_ci_investigation_workflow", kind: "workflow", specialist: "cicd_engineer", status: "completed", policy_decision: "allowed", summary: "ok", duration_ms: 42, evidence_ref: "tool:c1" }],
  ["tool_failed", { call_id: "c2", name: "invoke_managed_tool", kind: "managed", status: "blocked", policy_decision: "denied", summary: "outside delegated authority", duration_ms: 0, evidence_ref: "tool:c2" }],
  ["verification_started", { task_contract: { kind: "ci_investigation" }, workflow_results_count: 1 }],
  ["verification_completed", { status: "verified", legacy_status: "VERIFIED_SUCCESS", checks: [{ name: "commit_sha", status: "pass" }], reasons: ["Verified"], unverified_claims: [] }],
  ["workflow_started", { objective: "Investigate CI", workflow_project_id: "proj", repository_id: "repo", idempotency_key: "chat-1", write_execution_enabled: false }],
  ["workflow_investigation_result", { workflow_id: "wf1", status: "AWAITING_APPROVAL", plan_id: "p1", plan_revision: 1, plan_digest: "d".repeat(64), decision_only: true, execution_permitted: false, write_execution_enabled: false }],
  ["workflow_completed", { workflow_id: "wf1", status: "APPROVED" }],
  ["workflow_failed", { workflow_id: "wf1", status: "FAILED", code: "P7_FAILED" }],
  ["auth_required", { phase: "auth_required", toolkit: "github", requirement: "AUTH_REQUIRED", authorize_url: "https://backend.composio.dev/connect/abc", attempt_id: "att1", repository_name: "owner/repo" }],
  ["grant_required", { phase: "grant_required", toolkit: "github", requirement: "RESOURCE_GRANT_REQUIRED" }],
  ["account_selection_required", { phase: "account_selection_required", toolkit: "github" }],
  ["approval_required", { phase: "approval_required", toolkit: "github" }],
  ["connected", { phase: "connected", connection_id: "conn1" }],
  ["granted", { phase: "granted", resource_id: "res1" }],
  ["resumed", { phase: "resumed" }],
  ["completed", { phase: "completed", toolkit: "github", workflow_id: "wf1" }],
  ["cancelled", { phase: "cancelled" }],
  ["failed", { phase: "failed", reason: "Emergency halt active" }],
  ["response_delta", { text: "partial" }],
  ["response_snapshot", { text: "final" }],
];
let sequence = 0;
for (const [kind, payload] of runtimeCases) {
  sequence += 1;
  const parsed = parseChatEvent("runtime", {
    contract_version: "m41.chat.v1",
    run_id: "run-1",
    sequence,
    type: kind,
    timestamp_ms: 1796500000000 + sequence,
    payload,
  });
  assert.equal(parsed.type, "runtime", `runtime event ${kind} must parse`);
  assert.equal(parsed.kind, kind);
  assert.equal(parsed.runId, "run-1");
  assert.equal(parsed.sequence, sequence);
  assert.equal(parsed.contractVersion, "m41.chat.v1");
  assert.equal(parsed.timestampMs, 1796500000000 + sequence);
  assert.deepEqual(parsed.payload, payload, `payload preserved for ${kind}`);
}

// 2. Enriched legacy events preserve structured fields.
const meta = parseChatEvent("meta", {
  contract_version: "m41.chat.v1",
  provider: "local",
  model: "mercurivops-local-evidence",
  model_mode: "local_evidence",
  mode: "ask",
  task_type: "chat",
  specialist: "cicd_engineer",
  runtime_engine: "deepagents",
  thread_id: "thread-1",
  conversation_id: "conv-1",
  run_id: "run-1",
  status: "COMPLETED",
  delegations: ["cicd_engineer"],
  delegation_records: [{ specialist: "cicd_engineer", status: "completed" }],
  verification_status: "PARTIAL_COMPLETION",
  verification_reasons: ["CI log evidence unavailable"],
  verification_checks: [{ name: "log_evidence", status: "gap" }],
  unverified_claims: [],
  workflow_results: [{ workflow_id: "wf1", status: "AWAITING_APPROVAL" }],
  drafted_plans: [{ plan_id: "p1", digest: "e".repeat(64), steps: [{ summary: "Step" }] }],
  model_resolution: { state: "LOCAL_EVIDENCE", model_mode: "local_evidence" },
  provenance: { commit: "a".repeat(40), evidence_revision: "1" },
  re_grounding_applied: true,
  fallback_used: false,
});
assert.equal(meta.type, "meta");
assert.equal(meta.provider, "local");
assert.equal(meta.modelMode, "local_evidence");
assert.equal(meta.runtimeEngine, "deepagents");
assert.equal(meta.threadId, "thread-1");
assert.equal(meta.conversationId, "conv-1");
assert.equal(meta.runId, "run-1");
assert.equal(meta.verificationStatus, "PARTIAL_COMPLETION");
assert.deepEqual(meta.verificationReasons, ["CI log evidence unavailable"]);
assert.equal(meta.verificationChecks.length, 1);
assert.equal(meta.workflowResults[0].workflow_id, "wf1");
assert.equal(meta.draftedPlans[0].plan_id, "p1");
assert.equal(meta.modelResolution.state, "LOCAL_EVIDENCE");
assert.equal(meta.provenance.evidence_revision, "1");
assert.equal(meta.reGroundingApplied, true);

const legacyTool = parseChatEvent("tool", {
  name: "run_ci_investigation_workflow",
  allowed: true,
  call_id: "c1",
  kind: "workflow",
  specialist: "cicd_engineer",
  policy_decision: "allowed",
  status: "completed",
  duration_ms: 42,
  evidence_ref: "tool:c1",
  summary: "ok",
});
assert.equal(legacyTool.type, "tool");
assert.equal(legacyTool.name, "run_ci_investigation_workflow");
assert.equal(legacyTool.allowed, true);
assert.equal(legacyTool.detail.call_id, "c1");
assert.equal(legacyTool.detail.specialist, "cicd_engineer");
assert.equal(legacyTool.detail.policy_decision, "allowed");
assert.equal(legacyTool.detail.evidence_ref, "tool:c1");

const legacyPlan = parseChatEvent("plan", { plan_id: "p1", digest: "f".repeat(64), steps: [{ summary: "Prepare fix" }], summary: "Plan" });
assert.equal(legacyPlan.type, "plan");
assert.equal(legacyPlan.digest, "f".repeat(64));
assert.equal(legacyPlan.plan.steps.length, 1);

const verificationEvent = parseChatEvent("verification", {
  status: "VERIFIED_SUCCESS",
  reasons: ["Verified against concrete workflow receipts"],
  checks: [{ name: "repository_identity", status: "pass", detail: "owner/repo", evidence_ref: "workflow" }],
  unverified_claims: [],
  contract_version: "m41.chat.v1",
});
assert.equal(verificationEvent.type, "verification");
assert.equal(verificationEvent.verification.status, "VERIFIED_SUCCESS");
assert.equal(verificationEvent.verification.checks.length, 1);
assert.equal(verificationEvent.verification.contractVersion, "m41.chat.v1");

const workflowEvent = parseChatEvent("workflow", {
  workflow_id: "wf1",
  status: "AWAITING_APPROVAL",
  repository: { full_name: "owner/repo", base_commit: "a".repeat(40) },
  evidence_provenance: { source: "composio_managed_github_read_only", log_available: false },
  diagnosis: { root_cause: "calculate() adds instead of multiplies" },
  proposed_correction: { unified_diff: "--- a/x\n+++ b/x", unexecuted: true },
  validation: { patch_status: "validated" },
  plan_id: "p1",
  plan_revision: 1,
  plan_digest: "a".repeat(64),
  decision_only: true,
  execution_permitted: false,
  write_execution_enabled: false,
  uncertainties: ["CI job logs unavailable"],
});
assert.equal(workflowEvent.type, "workflow");
assert.equal(workflowEvent.result.workflow_id, "wf1");
assert.equal(workflowEvent.result.execution_permitted, false);
assert.equal(workflowEvent.result.write_execution_enabled, false);
assert.equal(workflowEvent.result.proposed_correction.unexecuted, true);
assert.deepEqual(workflowEvent.result.uncertainties, ["CI job logs unavailable"]);

const interruptEvent = parseChatEvent("interrupt", {
  reason: "auth_required",
  thread_id: "thread-1",
  payload: {
    requirement: "AUTH_REQUIRED",
    provider_id: "github",
    toolkit: "github",
    attempt_id: "att1",
    authorize_url: "https://backend.composio.dev/connect/abc",
    repository_name: "owner/repo",
    message: "Connect GitHub",
  },
});
assert.equal(interruptEvent.type, "interrupt");
assert.equal(interruptEvent.thread_id, "thread-1");
assert.equal(interruptEvent.reason, "auth_required");
assert.equal(interruptEvent.payload.attempt_id, "att1");
assert.equal(interruptEvent.payload.repository_name, "owner/repo");

const interruptReasonOnly = parseChatEvent("interrupt", { payload: { reason: "provider_rate_limit" } });
assert.equal(interruptReasonOnly.type, "interrupt");
assert.equal(interruptReasonOnly.reason, "provider_rate_limit");

const evidenceEvent = parseChatEvent("evidence", [{ path: "src/calc.py", commit: "a".repeat(40), url: "https://github.com/o/r/blob/a/src/calc.py", excerpt: "return a + b" }]);
assert.equal(evidenceEvent.type, "evidence");
assert.equal(evidenceEvent.items[0].excerpt, "return a + b");

const deltaEvent = parseChatEvent("delta", "Final answer text");
assert.equal(deltaEvent.type, "delta");
assert.equal(deltaEvent.text, "Final answer text");

const doneEvent = parseChatEvent("done", {
  contract_version: "m41.chat.v1",
  conversation_id: "conv-1",
  run_id: "run-1",
  thread_id: "thread-1",
  runtime_engine: "deepagents",
  status: "INTERRUPTED",
  verification_status: "PARTIAL_COMPLETION",
});
assert.equal(doneEvent.type, "done");
assert.equal(doneEvent.conversationId, "conv-1");
assert.equal(doneEvent.runId, "run-1");
assert.equal(doneEvent.threadId, "thread-1");
assert.equal(doneEvent.runtimeEngine, "deepagents");
assert.equal(doneEvent.status, "INTERRUPTED");
assert.equal(doneEvent.verificationStatus, "PARTIAL_COMPLETION");

const emptyDone = parseChatEvent("done", {});
assert.equal(emptyDone.type, "done");
assert.equal(parseChatEvent("error", "stream failed").message, "stream failed");
assert.equal(parseChatEvent("runtime", { run_id: "bad" }).type, "unknown");
assert.equal(parseChatEvent("unknown-event", {}).type, "unknown");

// 3. UI/hook contract checks (real rendering is exercised by the browser journey).
for (const marker of [
  'data-testid="chat-verification-card"',
  'data-testid="chat-plan-card"',
  'data-testid="chat-workflow-result"',
  'data-testid="chat-workflow-repository"',
  'data-testid="chat-workflow-provenance"',
  'data-testid="chat-workflow-diagnosis"',
  'data-testid="chat-workflow-correction"',
  'data-testid="chat-workflow-plan"',
  'data-testid="chat-resume-state"',
  'data-testid="chat-managed-interrupt"',
  'data-testid="chat-local-evidence-badge"',
  'data-testid="chat-recovery-status"',
  "Approve decision (no execution)",
  "Reject proposal",
  "approveProjectWorkflow",
  "rejectProjectWorkflow",
  "Local evidence · deterministic (no live model reasoning)",
  "write_execution_enabled=false",
  "execution_permitted=false",
  "P7_1_WRITE_EXECUTION_DISABLED",
  "decision_only=true",
]) {
  assert.ok(chatView.includes(marker), `missing M41 chat UI marker: ${marker}`);
}
assert.ok(chatView.includes("Independent verification"), "missing verification card");
assert.ok(chatView.includes("Execution plan"), "missing plan card");
assert.ok(chatView.includes("Open Workflow panel"), "missing Workflow panel link");
assert.ok(chatView.includes("Evidence excerpt"), "missing expandable evidence excerpt");
assert.ok(chatView.includes('aria-label="Grant repository"'), "managed grant input must stay accessible");
assert.ok(chatView.includes("Authorize {chat.managedInterrupt.payload.provider_id}"), "managed authorize link must remain");
assert.ok(chatView.includes("Continue investigation"), "managed continue control must remain");

// No workflow execute route/helper or arbitrary approval scope in chat UI.
assert.ok(!/\/execute\b/.test(chatView), "chat-view must not reference an execute route");
assert.ok(!/executeProjectWorkflow|executeWorkflow|execute_approved_github_change/.test(chatView), "chat-view must not expose workflow execute helpers");
assert.ok(!chatView.includes("approved_operations"), "chat decisions must not send arbitrary approved_operations");
assert.ok(!/\/execute\b/.test(hookSource), "use-conversation must not reference an execute route");
assert.ok(!/executeProjectWorkflow|executeWorkflow|execute_approved_github_change/.test(hookSource), "use-conversation must not expose workflow execute helpers");

// Durable replay/recovery and honest local labeling wiring.
for (const marker of [
  "/runs/",
  "/events?after=",
  "/recover",
  "setRecoveredRunId",
  "applySnapshot",
  "resumePhase",
  "structuredError",
  "setWorkflowResults",
  "modelMode",
  "local_evidence",
]) {
  assert.ok(hookSource.includes(marker), `missing M41 hook contract marker: ${marker}`);
}

// No credential-shaped literals in frontend M41 files.
for (const [name, source] of [["client.ts", clientSource], ["use-conversation.ts", hookSource], ["chat-view.tsx", chatView]]) {
  assert.ok(!/ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|github_pat_/.test(source), `${name} must not embed credentials`);
}

console.log("m41-chat-contract: PASS (event parser round-trip, verified/plan/workflow/auth UI, decision-only controls, replay, local labeling, no execute route)");
