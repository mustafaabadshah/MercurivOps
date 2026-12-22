import { apiOrigin, workspaceFetch } from "./workspace-api";

export type WorkflowProvenanceFlag = "true" | "false" | "unknown" | "unavailable";
export type WorkflowProvenanceSource =
  | "composio_managed_github_read_only"
  | "m50_github_engine"
  | "mixed"
  | "unknown"
  | "unavailable";

const COMPOSIO_SOURCE = "composio_managed_github_read_only";
const M50_SOURCE = "m50_github_engine";

export function formatWorkflowProvenanceFlag(
  value: unknown,
  provenanceStatus?: string | null,
): WorkflowProvenanceFlag {
  if (value === true) return "true";
  if (value === false) return "false";
  if (value === "unavailable" || value === "unknown") return value;
  if (provenanceStatus === "unavailable") return "unavailable";
  return "unknown";
}

export function formatWorkflowProvenanceKey(
  provenance: Record<string, unknown> | null | undefined,
  keys: string[],
  provenanceStatus?: string | null,
): WorkflowProvenanceFlag {
  const status =
    typeof provenanceStatus === "string"
      ? provenanceStatus
      : provenance && typeof provenance.provenance_status === "string"
        ? provenance.provenance_status
        : undefined;
  if (provenance && typeof provenance === "object") {
    for (const key of keys) {
      const value = provenance[key];
      if (value === true || value === false) return formatWorkflowProvenanceFlag(value, status);
    }
  }
  return formatWorkflowProvenanceFlag(undefined, status);
}

export function formatWorkflowAllowlistUnchanged(
  provenance: Record<string, unknown> | null | undefined,
): WorkflowProvenanceFlag {
  const status =
    provenance && typeof provenance.provenance_status === "string" ? provenance.provenance_status : undefined;
  if (provenance && typeof provenance === "object") {
    if (typeof provenance.allowlist_unchanged === "boolean") {
      return formatWorkflowProvenanceFlag(provenance.allowlist_unchanged, status);
    }
    const nested = provenance.composio_managed;
    if (nested && typeof nested === "object" && typeof (nested as Record<string, unknown>).allowlist_unchanged === "boolean") {
      return formatWorkflowProvenanceFlag((nested as Record<string, unknown>).allowlist_unchanged, status);
    }
  }
  return formatWorkflowProvenanceFlag(undefined, status);
}

export function resolveWorkflowProvenanceSource(
  provenance: Record<string, unknown> | null | undefined,
  fallbackSource?: string | null,
): WorkflowProvenanceSource {
  const status =
    provenance && typeof provenance.provenance_status === "string" ? provenance.provenance_status : undefined;
  const normalize = (value: unknown): WorkflowProvenanceSource | null => {
    if (typeof value !== "string") return null;
    const text = value.trim();
    if (text === COMPOSIO_SOURCE) return COMPOSIO_SOURCE;
    if (text === M50_SOURCE) return M50_SOURCE;
    if (text === "mixed") return "mixed";
    if (text === "unavailable") return "unavailable";
    if (text === "unknown") return "unknown";
    return null;
  };
  if (provenance && typeof provenance === "object") {
    for (const key of ["evidence_retrieved_via", "evidence_retrieval_source"]) {
      const explicit = normalize(provenance[key]);
      if (explicit) return explicit;
    }
    const sources = provenance.evidence_sources;
    if (sources && typeof sources === "object") {
      const map = sources as Record<string, unknown>;
      const composioCount = typeof map[COMPOSIO_SOURCE] === "number" ? (map[COMPOSIO_SOURCE] as number) : 0;
      const m50Count = typeof map[M50_SOURCE] === "number" ? (map[M50_SOURCE] as number) : 0;
      if (composioCount > 0 && m50Count > 0) return "mixed";
      if (composioCount > 0) return COMPOSIO_SOURCE;
      if (m50Count > 0) return M50_SOURCE;
    }
    const composio = provenance.composio_managed;
    const m50 = provenance.m50_github_engine;
    const composioUsed = composio && typeof composio === "object" ? (composio as Record<string, unknown>).used : undefined;
    const m50Used = m50 && typeof m50 === "object" ? (m50 as Record<string, unknown>).used : undefined;
    if (composioUsed === true && m50Used === true) return "mixed";
    if (composioUsed === true) return COMPOSIO_SOURCE;
    if (m50Used === true) return M50_SOURCE;
  }
  if (status === "unavailable") return "unavailable";
  const fallback = normalize(fallbackSource);
  if (fallback) return fallback;
  return "unknown";
}

export function normalizeWorkflowRunId(raw: string): string {
  const trimmed = raw.trim();
  if (!/^[0-9]+$/.test(trimmed) || /^0+$/.test(trimmed)) {
    throw new Error("Run ID must be a positive integer.");
  }
  const normalized = trimmed.replace(/^0+/, "");
  if (normalized.length > 64) {
    throw new Error("Run ID must be a positive integer.");
  }
  return normalized;
}

export type WorkflowWriteExecution = { enabled: boolean; reason?: string };

export type WorkflowCapabilityGap = {
  need: string;
  code: string;
  available: boolean;
  managed_capability_available?: boolean;
  tool_slug?: string | null;
  fallback_allowed: boolean;
  bypass_allowed: boolean;
  message?: string;
};

export type WorkflowCapability = {
  need: string;
  tool_slug: string;
  available: boolean;
  managed_capability_available?: boolean;
  fallback_allowed?: boolean;
  bypass_allowed?: boolean;
};

export type WorkflowCapabilityReport = {
  source: string;
  evidence_retrieval_source?: string | null;
  log_retrieval_source?: string | null;
  managed_execution_used?: boolean | null;
  provenance_status?: string | null;
  allowlist?: string[];
  schema_tools?: string[];
  excluded_meta_tools?: string[];
  policy_aligned?: boolean;
  capabilities: WorkflowCapability[];
  capability_gaps: WorkflowCapabilityGap[];
};

export type WorkflowSummary = {
  workflow_id: string;
  workspace_id: string;
  project_id: string;
  status: string;
  objective: string;
  repository: {
    repository_record_id: string;
    github_repository_id: number;
    installation_id: number;
    full_name: string;
  };
  created_by: string;
  created_by_role: string;
  created_at: number;
  updated_at: number;
  attempt: number;
  proposal_id: string | null;
  proposal_digest: string | null;
  approval_digest: string | null;
  failure: { stage: string; code: string; reason: string } | null;
  write_execution: WorkflowWriteExecution;
  write_execution_enabled: boolean;
  capability_gaps: WorkflowCapabilityGap[];
  latest_plan_revision?: number;
  latest_plan_digest?: string | null;
};

export type WorkflowEvidenceFile = {
  path?: string;
  blob?: string;
  content?: string;
  retrieved_via?: string;
  managed_capability_available?: boolean;
  [key: string]: unknown;
};

export type WorkflowEvidenceItemProvenance = {
  used?: boolean | null;
  source?: string | null;
  managed_execution_used?: boolean | null;
  managed_capability_used?: boolean | null;
  managed_execute_called?: boolean | null;
  evidence_retrieved_via?: string | null;
  evidence_retrieval_source?: string | null;
  provenance_status?: string | null;
  fallback_allowed?: boolean;
  bypass_allowed?: boolean;
  execution_mode?: string | null;
  session_ids?: string[];
  tool_call_count?: number;
  tools_used?: string[];
  allowlist_unchanged?: boolean | null;
  [key: string]: unknown;
};

export type WorkflowEvidenceItem = {
  evidence_id: string;
  evidence_type?: string;
  retrieved_via?: string;
  retrieval_source?: string;
  source_tool?: string;
  availability?: string;
  unavailable_reason?: string | null;
  unavailable_code?: string | null;
  path?: string | null;
  commit_sha?: string | null;
  content_digest?: string | null;
  redaction?: { applied?: boolean; redacted_count?: number; [key: string]: unknown };
  truncation?: { truncated?: boolean; max_bytes?: number; [key: string]: unknown };
  [key: string]: unknown;
};

export type WorkflowEvidenceGap = {
  code: string;
  need?: string;
  available?: boolean;
  reason?: string;
  detail?: string;
  fallback_allowed?: boolean;
  bypass_allowed?: boolean;
  message?: string;
  [key: string]: unknown;
};

export type WorkflowEvidence = {
  source: string;
  retrieval_source?: string;
  provenance?: {
    evidence_retrieved_via?: string | null;
    evidence_retrieval_source?: string | null;
    managed_execution_used?: boolean | null;
    managed_capability_used?: boolean | null;
    managed_execute_called?: boolean | null;
    provenance_status?: string | null;
    evidence_mode?: string;
    evidence_sources?: Record<string, number>;
    composio_managed?: WorkflowEvidenceItemProvenance;
    m50_github_engine?: WorkflowEvidenceItemProvenance & { used?: boolean | null; source?: string | null; operations_used?: string[]; log_available?: boolean; capability_gap_code?: string };
    capability_gap_codes?: string[];
    write_execution_enabled?: boolean;
    [key: string]: unknown;
  };
  repository?: Record<string, unknown> | null;
  failing_run?: Record<string, unknown> | null;
  jobs?: Array<Record<string, unknown>>;
  log_excerpt?: string | null;
  log_redacted_count?: number | null;
  log_truncated?: boolean | null;
  log_available?: boolean;
  log_retrieval_source?: string;
  log_failure_code?: string | null;
  log?: Record<string, unknown> | null;
  triage?: Record<string, unknown> | null;
  files?: WorkflowEvidenceFile[];
  items?: WorkflowEvidenceItem[];
  evidence_gaps?: WorkflowEvidenceGap[];
  runtime_gaps?: string[];
  managed_capabilities?: WorkflowCapability[];
  capability_gaps?: WorkflowCapabilityGap[];
  [key: string]: unknown;
};

export type WorkflowDiagnosis = {
  failure_summary?: string;
  likely_root_cause?: string;
  reasoning?: string;
  confidence?: number;
  uncertainty?: string;
  missing_evidence?: string[];
  limitations?: string[];
  remediation?: string[];
  actionable?: boolean;
  affected_locations?: Array<{ path?: string; line?: number | null; evidence_id?: string }>;
  supporting_evidence_ids?: string[];
  supporting_evidence?: Array<Record<string, unknown>>;
  proposed_edits?: Array<{ path?: string; action?: string; content?: string }>;
  diagnosis_digest?: string;
  validation?: { validated?: boolean; [key: string]: unknown };
  [key: string]: unknown;
};

export type WorkflowPatchValidation = {
  status?: string;
  reason?: string | null;
  message?: string | null;
  [key: string]: unknown;
};

export type WorkflowProposedChanges = {
  root_cause?: string | null;
  explanation?: string | null;
  confidence?: number | null;
  failure_summary?: string | null;
  likely_root_cause?: string | null;
  reasoning?: string | null;
  uncertainty?: string | null;
  missing_evidence?: string[];
  limitations?: string[];
  remediation?: string[];
  actionable?: boolean;
  affected_locations?: Array<{ path?: string; line?: number | null; evidence_id?: string }>;
  supporting_evidence_ids?: string[];
  supporting_evidence?: Array<Record<string, unknown>>;
  diagnosis?: WorkflowDiagnosis | null;
  proposed_edits?: Array<{ path?: string; action?: string; content?: string }>;
  patch?: Record<string, unknown> | null;
  patch_validation?: WorkflowPatchValidation | null;
  patch_status?: string | null;
  unified_diff?: string | null;
  proposal?: Record<string, unknown> | null;
  proposal_id?: string | null;
  proposal_digest?: string | null;
  base_branch?: string | null;
  base_commit?: string | null;
  target_branch?: string | null;
  approval_operations?: string[];
  unexecuted?: boolean;
  write_execution_enabled?: boolean;
  investigation_digest?: string | null;
  [key: string]: unknown;
};

export type WorkflowInvestigation = {
  contract_version?: string;
  workflow_id?: string;
  investigation_digest?: string;
  diagnosis_digest?: string;
  failing_run_id?: string | null;
  commit_sha?: string | null;
  base_branch?: string | null;
  evidence_gap_codes?: string[];
  provenance?: Record<string, unknown>;
  diagnosis?: WorkflowDiagnosis | null;
  patch_validation?: WorkflowPatchValidation | null;
  approval_scope?: string;
  [key: string]: unknown;
};

export type WorkflowCandidateRun = {
  id: string;
  id_text: string;
  workflow_id?: string | null;
  name?: string | null;
  status?: string | null;
  conclusion?: string | null;
  head_branch?: string | null;
  head_sha?: string | null;
  event?: string | null;
  attempt?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
  html_url?: string | null;
  [key: string]: unknown;
};

export type WorkflowCandidateRunsResponse = {
  workspace_id?: string;
  project_id?: string;
  evidence_mode?: string;
  source: string;
  repository?: Record<string, unknown> | null;
  runs: WorkflowCandidateRun[];
  total_failed_runs: number;
  provenance?: WorkflowEvidenceItemProvenance;
  write_execution?: WorkflowWriteExecution;
  write_execution_enabled?: boolean;
  [key: string]: unknown;
};

export type WorkflowTestVerification = {
  baseline_command?: Record<string, unknown> | null;
  validation_command?: Record<string, unknown> | null;
  verification?: Record<string, unknown> | null;
  patch_validation?: WorkflowPatchValidation | null;
  workspace_mode?: string | null;
  workspace_base_revision?: string | null;
};

export type WorkflowAuditEvent = {
  id: string;
  sequence: number;
  stage: string;
  status: string;
  recorded_at: string;
  detail: Record<string, unknown>;
  prev_digest?: string;
  event_digest?: string;
};

export type WorkflowApproval = {
  approval_id?: string;
  actor_id?: string;
  actor_role?: string;
  approved_at?: string;
  approved_operations?: string[];
  approval_digest?: string;
  proposal_id?: string;
  proposal_digest?: string;
  decision?: string;
  decision_scope?: string;
  execution_permitted?: boolean;
  investigation_digest?: string;
  diagnosis_digest?: string;
  reason?: string | null;
  recorded_at?: string;
  write_execution_enabled?: boolean;
  [key: string]: unknown;
};

export type WorkflowPlanDiagnosis = {
  failure_summary?: string | null;
  root_cause?: string | null;
  uncertainty?: string | null;
  confidence?: number | null;
  missing_evidence?: string[];
  limitations?: string[];
  remediation?: string[];
  actionable?: boolean;
  [key: string]: unknown;
};

export type WorkflowPlanProposedScope = {
  files?: Array<{ path?: string | null; action?: string }>;
  patch_digest?: string | null;
  proposal_id?: string | null;
  proposal_digest?: string | null;
  unexecuted?: boolean;
  [key: string]: unknown;
};

export type WorkflowPlanValidation = {
  contract_revision?: string | null;
  required?: boolean;
  network_access?: string;
  shell_allowed?: boolean;
  result?: Record<string, unknown> | null;
  patch_validation?: Record<string, unknown> | null;
  independent_verification?: Record<string, unknown> | null;
  [key: string]: unknown;
};

export type WorkflowPlanRevision = {
  plan_id: string;
  workflow_id?: string;
  workspace_id?: string;
  project_id?: string;
  repository?: Record<string, unknown> | null;
  revision: number;
  parent_revision_id?: string | null;
  status: string;
  superseded?: boolean;
  base_commit?: string | null;
  base_branch?: string | null;
  evidence_digest?: string;
  evidence_refs?: Array<Record<string, unknown>>;
  diagnosis?: WorkflowPlanDiagnosis;
  diagnosis_digest?: string;
  capability_gaps?: Array<Record<string, unknown>>;
  proposed_change_scope?: WorkflowPlanProposedScope;
  patch_digest?: string | null;
  validation?: WorkflowPlanValidation;
  validation_contract_revision?: string | null;
  content_digest: string;
  created_by?: string;
  created_by_role?: string;
  created_at?: number | string;
  audit_linkage?: Record<string, unknown>;
  [key: string]: unknown;
};

export type WorkflowModelAuthorizationDecision = {
  allowed?: boolean;
  reason?: string;
  requested?: boolean;
  [key: string]: unknown;
};

export type WorkflowModelAuthorization = {
  offline?: boolean;
  offline_quality_label?: string | null;
  live_calls?: boolean;
  authorization_mode?: string | null;
  proposal_permission?: WorkflowModelAuthorizationDecision | null;
  live_provider_authorization?: WorkflowModelAuthorizationDecision | null;
  [key: string]: unknown;
};

export type WorkflowDetail = {
  workflow_id: string;
  workspace_id: string;
  project_id: string;
  status: string;
  objective: string;
  repository: WorkflowSummary["repository"];
  created_by: string;
  created_by_role: string;
  created_at: number;
  updated_at: number;
  attempt: number;
  resumed_at: number | null;
  lease_expires_at: number | null;
  write_execution: WorkflowWriteExecution;
  write_execution_enabled: boolean;
  proposal_id: string | null;
  proposal_digest: string | null;
  approval_digest: string | null;
  approval: WorkflowApproval | null;
  evidence: WorkflowEvidence;
  proposed_changes: WorkflowProposedChanges | null;
  test_verification: WorkflowTestVerification;
  capability_report: WorkflowCapabilityReport;
  capability_gaps: WorkflowCapabilityGap[];
  evidence_gaps?: WorkflowEvidenceGap[];
  managed_capabilities: WorkflowCapability[];
  contract_version?: string;
  investigation?: WorkflowInvestigation | null;
  failure: { stage: string; code: string; reason: string } | null;
  audit_history: WorkflowAuditEvent[];
  audit: {
    events: WorkflowAuditEvent[];
    chain_valid: boolean;
    workspace_chain_valid: boolean | null;
  };
  result?: Record<string, unknown> | null;
  execution_plan?: WorkflowPlanRevision | null;
  plan_revisions?: WorkflowPlanRevision[];
  latest_plan_revision?: number;
  latest_plan_digest?: string | null;
  model_authorization?: WorkflowModelAuthorization | null;
};

export type WorkflowListResponse = {
  workflows: WorkflowSummary[];
  write_execution: WorkflowWriteExecution;
  capability_report: WorkflowCapabilityReport;
};

export type WorkflowStartPayload = {
  objective?: string;
  run_id?: string;
  base_branch?: string;
  evidence_paths?: string[];
  repository_id?: string;
};

export type WorkflowDecisionPayload = {
  reason?: string;
  approved_operations?: string[];
  plan_id?: string;
  plan_revision?: number;
  plan_digest?: string;
};

export class WorkflowApiError extends Error {
  status: number;
  code?: string;
  workflowId?: string;
  failureStage?: string;
  payload?: Record<string, unknown>;

  constructor(message: string, status: number, payload?: Record<string, unknown>) {
    super(message);
    this.name = "WorkflowApiError";
    this.status = status;
    this.payload = payload;
    this.code = typeof payload?.code === "string" ? payload.code : undefined;
    this.workflowId = typeof payload?.workflow_id === "string" ? payload.workflow_id : undefined;
    this.failureStage = typeof payload?.failure_stage === "string" ? payload.failure_stage : undefined;
  }
}

async function workflowRequest<T>(path: string, init: RequestInit = {}, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  const response = await workspaceFetch(`${apiOrigin}/api/v1${path}`, {
    credentials: "include",
    signal,
    ...init,
    headers,
  });
  let payload: Record<string, unknown> | undefined;
  try {
    const parsed = await response.json();
    payload = parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : undefined;
  } catch {
    payload = undefined;
  }
  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new Event("mercurivops-auth-required"));
    }
    const detail = typeof payload?.detail === "string" ? payload.detail : `Request failed (${response.status}).`;
    throw new WorkflowApiError(detail, response.status, payload);
  }
  return (payload ?? {}) as T;
}

function workflowsPath(base: string, projectId: string) {
  return `${base}/projects/${projectId}/workflows`;
}

export function listProjectWorkflows(
  base: string,
  projectId: string,
  signal?: AbortSignal,
): Promise<WorkflowListResponse> {
  return workflowRequest<WorkflowListResponse>(`${workflowsPath(base, projectId)}?limit=50`, { method: "GET" }, signal);
}

export function listCandidateWorkflowRuns(
  base: string,
  projectId: string,
  options: { repositoryId?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<WorkflowCandidateRunsResponse> {
  const params: string[] = [];
  if (options.limit !== undefined) params.push(`limit=${encodeURIComponent(String(options.limit))}`);
  if (options.repositoryId) params.push(`repository_id=${encodeURIComponent(options.repositoryId)}`);
  const query = params.length > 0 ? `?${params.join("&")}` : "";
  return workflowRequest<WorkflowCandidateRunsResponse>(
    `${workflowsPath(base, projectId)}/runs${query}`,
    { method: "GET" },
    signal,
  );
}

export function getProjectWorkflow(
  base: string,
  projectId: string,
  workflowId: string,
  signal?: AbortSignal,
): Promise<WorkflowDetail> {
  return workflowRequest<WorkflowDetail>(
    `${workflowsPath(base, projectId)}/${encodeURIComponent(workflowId)}`,
    { method: "GET" },
    signal,
  );
}

export function startProjectWorkflow(
  base: string,
  projectId: string,
  payload: WorkflowStartPayload,
  idempotencyKey?: string,
): Promise<WorkflowDetail> {
  return workflowRequest<WorkflowDetail>(workflowsPath(base, projectId), {
    method: "POST",
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
    body: JSON.stringify(payload),
  });
}

export function approveProjectWorkflow(
  base: string,
  projectId: string,
  workflowId: string,
  payload: WorkflowDecisionPayload = {},
): Promise<WorkflowDetail> {
  return workflowRequest<WorkflowDetail>(
    `${workflowsPath(base, projectId)}/${encodeURIComponent(workflowId)}/approve`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function rejectProjectWorkflow(
  base: string,
  projectId: string,
  workflowId: string,
  payload: WorkflowDecisionPayload = {},
): Promise<WorkflowDetail> {
  return workflowRequest<WorkflowDetail>(
    `${workflowsPath(base, projectId)}/${encodeURIComponent(workflowId)}/reject`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function resumeProjectWorkflow(
  base: string,
  projectId: string,
  workflowId: string,
): Promise<WorkflowDetail> {
  return workflowRequest<WorkflowDetail>(
    `${workflowsPath(base, projectId)}/${encodeURIComponent(workflowId)}/resume`,
    { method: "POST" },
  );
}

export type ConversationWorkflowItem = {
  link_id: string;
  workspace_id: string;
  conversation_id: string;
  user_message_id?: number | null;
  assistant_message_id?: number | null;
  agent_run_id?: string | null;
  project_id: string;
  workflow_id: string;
  created_by: string;
  created_at: number;
  updated_at: number;
  workflow?: Record<string, unknown>;
};

export type ConversationWorkflowsResponse = {
  workspace_id: string;
  conversation_id: string;
  items: ConversationWorkflowItem[];
  next_cursor: string | number | null;
  write_execution_enabled: boolean;
};

export function listConversationWorkflows(
  base: string,
  conversationId: string,
  options: { limit?: number; before?: string | number | null; signal?: AbortSignal } = {},
): Promise<ConversationWorkflowsResponse> {
  const params = new URLSearchParams();
  if (options.limit !== undefined) params.set("limit", String(options.limit));
  if (options.before !== null && options.before !== undefined) params.set("before", String(options.before));
  const query = params.toString();
  const path = `${base}/conversations/${encodeURIComponent(conversationId)}/workflows${query ? `?${query}` : ""}`;
  return workflowRequest<ConversationWorkflowsResponse>(path, { signal: options.signal });
}
