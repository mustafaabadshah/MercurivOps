import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const panel = readFileSync(path.join(root, "components/workspace/workflow-panel.tsx"), "utf8");
const api = readFileSync(path.join(root, "lib/workflow-api.ts"), "utf8");

// P7.3 API contract: failed CI run discovery + 64-bit run ID preservation.
assert.ok(api.includes("listCandidateWorkflowRuns"), "missing candidate run discovery API client");
assert.ok(
  api.includes("`${workflowsPath(base, projectId)}/runs${query}`"),
  "candidate runs API must use the authenticated /workflows/runs endpoint",
);
assert.ok(api.includes("id: string"), "candidate run type must preserve exact 64-bit id as a decimal string");
assert.ok(api.includes("id_text: string"), "candidate run type must preserve 64-bit id_text");
assert.ok(api.includes("run_id?: string"), "start payload must use decimal-string run IDs only");
assert.ok(api.includes("normalizeWorkflowRunId"), "missing decimal-string run ID validator");
assert.ok(!api.includes("run_id?: number"), "start payload must not accept or coerce numeric run IDs");
assert.ok(api.includes("formatWorkflowProvenanceFlag"), "missing unified provenance flag formatter");
assert.ok(api.includes("formatWorkflowProvenanceKey"), "missing unified provenance key formatter");
assert.ok(api.includes("resolveWorkflowProvenanceSource"), "missing unified provenance source resolver");
assert.ok(api.includes("formatWorkflowAllowlistUnchanged"), "missing unified allowlist provenance formatter");
assert.ok(api.includes("WorkflowEvidenceItem"), "missing P7.3 evidence item type");
assert.ok(api.includes("WorkflowInvestigation"), "missing P7.3 investigation view type");

// P7.3 panel contract: run selection, provenance, log unavailability, diagnosis, unexecuted patch.
for (const marker of [
  'data-testid="workflow-p73-readonly-note"',
  'data-testid="workflow-candidate-runs"',
  'data-testid="workflow-evidence-provenance"',
  'data-testid="workflow-m50-provenance"',
  'data-testid="workflow-m50-log-provenance"',
  'data-testid="workflow-log-unavailable"',
  'data-testid="workflow-evidence-items"',
  'data-testid="workflow-evidence-gaps"',
  'data-testid="workflow-patch-validation"',
  'data-testid="workflow-diagnosis-only-notice"',
  'data-testid="workflow-p73-decision-note"',
]) {
  assert.ok(panel.includes(marker), `missing P7.3 UI marker ${marker}`);
}
assert.ok(panel.includes("listCandidateWorkflowRuns"), "panel must discover failed CI runs");
assert.ok(panel.includes("run.id_text"), "panel must display and submit id_text for 64-bit run IDs");
assert.ok(panel.includes("normalizeWorkflowRunId(runId)"), "panel must submit canonical decimal-string run IDs");
assert.ok(!panel.includes("Number(normalizedRunId)"), "panel must not convert run IDs to JS numbers");
assert.ok(!panel.includes("Number.isSafeInteger"), "panel must not use JS safe-integer coercion for run IDs");
assert.ok(panel.includes("formatWorkflowProvenanceKey"), "panel must render unified provenance flags without false defaults");
assert.ok(panel.includes("resolveWorkflowProvenanceSource"), "panel must render resolved evidence provenance source");
assert.ok(!panel.includes("Boolean(evidence.provenance?.managed_capability_used)"), "panel must not default missing provenance flags to false");
assert.ok(panel.includes("m50_github_engine"), "panel must label M50 GitHub evidence provenance");
assert.ok(panel.includes("M50 GitHub evidence engine"), "panel must identify the M50 GitHub evidence engine");
assert.ok(panel.includes("No direct API fallback is used"), "unavailable M50 log must state no fallback");
assert.ok(panel.includes("P7.3 diagnosis is evidence-grounded"), "panel must explain P7.3 decision-only scope");
assert.ok(panel.includes("decision_scope"), "panel must display approval decision scope");
assert.ok(panel.includes("execution_permitted"), "panel must display execution_permitted");
assert.ok(panel.includes("investigation_digest"), "panel must display investigation digest");
assert.ok(panel.includes("diagnosis_digest"), "panel must display diagnosis digest");
assert.ok(panel.includes("fallback_allowed: false") && panel.includes("bypass_allowed: false"), "panel must keep fail-closed flags visible");

// Still no execute path or mutation control anywhere in workflow API/panel.
assert.ok(!/\/execute\b/.test(api), "workflow-api must not reference an execute route");
assert.ok(!/\/execute\b/.test(panel), "workflow-panel must not reference an execute route");
assert.ok(!/executeProjectWorkflow|executeWorkflow|execute_approved_github_change/.test(panel + api), "workflow API/panel must not expose execution helpers");
assert.ok(!api.includes("approved_operations: body"), "approval API must not accept arbitrary client execution scope");

console.log("p7-3-workflow-panel.contract: PASS (run discovery, 64-bit ids, provenance, diagnosis, decision-only, no execute route)");
