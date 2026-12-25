import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const helpersSource = readFileSync(path.join(root, "components/workspace/conversation-helpers.ts"), "utf8");
const hookSource = readFileSync(path.join(root, "components/workspace/use-conversation.ts"), "utf8");
const chatView = readFileSync(path.join(root, "components/workspace/chat-view.tsx"), "utf8");

const transpiled = ts.transpileModule(helpersSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const helpers = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString("base64")}`);
const { budgetInterruptFromPayload, activityFromEvent } = helpers;

// 1. Non-budget interrupts are not misclassified as resource-limit pauses.
assert.equal(budgetInterruptFromPayload({ requirement: "AUTH_REQUIRED", provider_id: "github" }), null);
assert.equal(budgetInterruptFromPayload({ reason: "auth_required" }), null);
assert.equal(budgetInterruptFromPayload(undefined), null);
assert.equal(budgetInterruptFromPayload("budget"), null);

// 2. Budget interrupt payload preserves stage separation and resumability.
const parsed = budgetInterruptFromPayload({
  reason: "turn_budget_exhausted",
  kind: "budget_exhausted",
  message: "Run paused — resource limit reached (agent turn budget exhausted).",
  detail: "Stage 'solution_architect' model-call limit reached.",
  resumable: true,
  resume_from: "solution_architect",
  completed_stages: ["repository_intelligence"],
  incomplete_stages: ["solution_architect"],
  stages: [
    {
      name: "repository_intelligence",
      status: "completed",
      model_calls_used: 2,
      model_calls_limit: 6,
      tool_calls_used: 3,
      tool_calls_limit: 8,
      duration_seconds: 1.2,
      has_handoff: true,
    },
    {
      name: "solution_architect",
      status: "failed",
      model_calls_used: 1,
      model_calls_limit: 1,
      tool_calls_used: 1,
      tool_calls_limit: 4,
      duration_seconds: 0.4,
      failure_reason: "Stage 'solution_architect' model-call limit reached.",
    },
  ],
  remaining: { model_calls: 20 },
  verification_status: "PARTIAL_COMPLETION",
  evidence_available: {
    receipt_count: 2,
    paths: ["README.md", "app.py"],
    delegation_records: 1,
    repository_coverage: "complete",
  },
});
assert.ok(parsed, "budget payload must parse");
assert.equal(parsed.reason, "turn_budget_exhausted");
assert.equal(parsed.resumable, true);
assert.equal(parsed.resume_from, "solution_architect");
assert.deepEqual(parsed.completed_stages, ["repository_intelligence"]);
assert.deepEqual(parsed.incomplete_stages, ["solution_architect"]);
assert.equal(parsed.stages.length, 2);
assert.equal(parsed.stages[1].failure_reason, "Stage 'solution_architect' model-call limit reached.");
assert.equal(parsed.evidence_available?.repository_coverage, "complete");

// Allowance exhaustion and missing optional fields still parse with safe defaults.
const allowance = budgetInterruptFromPayload({ reason: "whole_run_allowance_exhausted", resumable: false });
assert.ok(allowance);
assert.equal(allowance.resumable, false);
assert.deepEqual(allowance.completed_stages, []);
assert.deepEqual(allowance.incomplete_stages, []);
assert.deepEqual(allowance.stages, []);

// 3. Activity timeline distinguishes budget pause from auth prompts.
const budgetActivity = activityFromEvent("run_interrupted", {
  reason: "turn_budget_exhausted",
  kind: "budget_exhausted",
  completed_stages: ["repository_intelligence"],
  incomplete_stages: ["solution_architect"],
});
assert.ok(budgetActivity);
assert.equal(budgetActivity.kind, "interrupt");
assert.match(budgetActivity.text, /resource limit/i);
assert.match(budgetActivity.detail || "", /Completed: repository_intelligence/);
assert.match(budgetActivity.detail || "", /Incomplete: solution_architect/);

const authActivity = activityFromEvent("interrupt", { reason: "auth_required" });
assert.ok(authActivity);
assert.equal(authActivity.kind, "interrupt");
assert.match(authActivity.text, /Run paused: auth_required/);

// 4. UI wiring keeps refresh read-only and resume separate from refresh.
for (const marker of [
  'data-testid="chat-budget-interrupt"',
  'data-testid="chat-budget-stages"',
  'data-testid="chat-budget-resume"',
  'data-testid="chat-budget-refresh"',
  "Completed stages",
  "Incomplete stages",
  "Stage resource usage",
  "Refresh loads saved progress only and never reruns stages",
  "Resume from saved progress",
  "resumeInterrupted",
  "budgetInterrupt",
]) {
  assert.ok(chatView.includes(marker), `missing budget interrupt chat marker: ${marker}`);
}
for (const marker of [
  "budgetInterruptFromPayload",
  "setBudgetInterrupt",
  "resumeInterrupted",
  "Resume from the interrupted stage using the saved checkpointed evidence. Do not repeat completed stages.",
]) {
  assert.ok(hookSource.includes(marker), `missing budget interrupt hook marker: ${marker}`);
}
assert.ok(chatView.includes('"interrupted (resource limit)"'), "status label must surface resource-limit interruption");

console.log("budget-interrupt.contract: PASS (payload parsing, stage separation, activity text, refresh/resume UI wiring)");
