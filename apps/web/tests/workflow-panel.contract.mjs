import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const panel = readFileSync(path.join(root, "components/workspace/workflow-panel.tsx"), "utf8");
const api = readFileSync(path.join(root, "lib/workflow-api.ts"), "utf8");
const explorer = readFileSync(path.join(root, "components/workspace/engineering-explorer.tsx"), "utf8");

// Persistent disabled-write banner and capability-gap notice.
assert.ok(
  panel.includes(
    "GitHub write execution is disabled in P7.1 — approval records the human decision only; no branch, commit, or pull request is created.",
  ),
  "missing persistent disabled-write banner",
);
assert.ok(
  panel.includes(
    "CI job logs are not available through Composio's managed read-only tools; no direct API fallback is used.",
  ),
  "missing capability-gap notice",
);
assert.ok(panel.includes("CAPABILITY_GAP_CI_JOB_LOGS"), "missing capability-gap code fallback");
assert.ok(panel.includes("fallback_allowed: false") && panel.includes("bypass_allowed: false"), "missing fail-closed flags");

// Required visibility sections.
for (const label of [
  'aria-label="Workflow evidence"',
  'aria-label="Proposed changes"',
  'aria-label="Test and verification results"',
  'aria-label="Human approval decision"',
  'aria-label="Workflow audit history"',
  'data-testid="workflow-unified-diff"',
  'data-testid="workflow-log-excerpt"',
]) {
  assert.ok(panel.includes(label), `missing required UI section ${label}`);
}
assert.ok(panel.includes("retrieved_via"), "evidence provenance label missing");
assert.ok(panel.includes("Approve decision (no execution)"), "owner approval control missing");
assert.ok(panel.includes("Reject proposal"), "owner reject control missing");
assert.ok(panel.includes("Resume workflow (owner)"), "owner resume control missing");
assert.ok(panel.includes("owner && detail?.status === \"AWAITING_APPROVAL\""), "approval controls must be owner gated");
assert.ok(panel.includes("owner && (detail?.status === \"FAILED\" || detail?.status === \"RUNNING\")"), "resume control must be owner gated");

// No execute path or execute action anywhere in the P7.1 workflow API/panel.
assert.ok(!/\/execute\b/.test(api), "workflow-api must not reference an execute route");
assert.ok(!/\/execute\b/.test(panel), "workflow-panel must not reference an execute route");
assert.ok(!/executeProjectWorkflow|executeWorkflow|\/execute\b/.test(panel), "workflow-panel must not expose execute");
assert.ok(!api.includes("approved_operations: body"), "approval API must not accept arbitrary client execution scope");

// API routes match the authenticated P7.1 endpoints (list/start/get/approve/reject/resume only).
assert.ok(api.includes("workflowsPath(base, projectId)}"), "missing workflow collection API path");
assert.ok(api.includes("${encodeURIComponent(workflowId)}"), "missing workflow detail API path");
for (const suffix of ["/approve", "/reject", "/resume"]) {
  assert.ok(api.includes("${encodeURIComponent(workflowId)}" + suffix), `missing workflow API route suffix ${suffix}`);
}

// Panel integration in existing project engineering workspace.
assert.ok(explorer.includes('import { WorkflowPanel } from "./workflow-panel";'), "WorkflowPanel import missing");
assert.ok(explorer.includes("<WorkflowPanel"), "WorkflowPanel not rendered in EngineeringExplorer");

console.log("workflow-panel.contract: PASS (visibility, disabled-write banner, capability gap, no execute route)");
