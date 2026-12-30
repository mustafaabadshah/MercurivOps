import type { Message } from "../../lib/workspace-api";

export type Activity = {
  kind: string; text: string; callId?: string; detail?: string;
  specialist?: string; objective?: string; phase?: "started" | "completed" | "failed";
};

export type PlanSummary = {
  plan_id?: string;
  revision?: number;
  digest?: string;
  summary?: string;
  status?: string;
  plan_type?: string;
  requested_risk_level?: string;
  steps?: unknown[];
  workflow_id?: string;
  validation?: unknown;
  objective?: string;
  dependencies?: unknown[];
  acceptance_criteria?: unknown[];
  source_references?: unknown[];
  unknowns?: unknown[];
  base_commit?: string | null;
  evidence_revision?: string | null;
};

export type BudgetStageSummary = {
  name?: string;
  status?: string;
  model_calls_limit?: number;
  model_calls_used?: number;
  tool_calls_limit?: number;
  tool_calls_used?: number;
  wall_seconds_limit?: number;
  duration_seconds?: number;
  failure_reason?: string | null;
  has_handoff?: boolean;
  evidence_ref_count?: number;
};

export type BudgetInterrupt = {
  reason: string;
  message: string;
  detail?: string;
  resumable: boolean;
  resume_from?: string | null;
  completed_stages: string[];
  incomplete_stages: string[];
  stages: BudgetStageSummary[];
  remaining?: Record<string, unknown> | null;
  verification_status?: string;
  evidence_available?: Record<string, unknown> | null;
};

export type MessagePage = { items: Message[]; next_cursor: number | null };

export type RunEvent = {
  sequence: number;
  type: string;
  payload: Record<string, unknown>;
  contract_version?: string;
  timestamp_ms?: number;
};

export type RunSnapshot = {
  contract_version?: string;
  run_id?: string;
  thread_id?: string;
  status: string;
  cancel_requested: boolean;
  next_sequence: number;
  events: RunEvent[];
  response?: string | null;
  answer?: string | null;
  interrupted?: boolean;
  resumed?: boolean;
  runtime_engine?: string | null;
  model_mode?: string | null;
  model_resolution?: Record<string, unknown> | null;
  verification_status?: string | null;
  verification_reasons?: string[];
  verification_checks?: unknown[];
  unverified_claims?: string[];
  delegations?: unknown[];
  delegation_records?: unknown[];
  workflow_results?: Record<string, unknown>[];
  drafted_plans?: Record<string, unknown>[];
  tool_calls?: Record<string, unknown>[];
  provenance?: Record<string, unknown> | null;
  re_grounding_applied?: boolean;
  result?: Record<string, unknown> | null;
};

export type ResumeResult = {
  answer: string;
  status: string;
  thread_id?: string;
  run_id?: string;
  runtime_engine?: string;
  model_mode?: string;
  model_resolution?: Record<string, unknown> | null;
  verification_status?: string | null;
  verification_reasons?: string[];
  verification_checks?: unknown[];
  unverified_claims?: string[];
  workflow_results?: Record<string, unknown>[];
  drafted_plans?: Record<string, unknown>[];
  delegations?: unknown[];
  delegation_records?: unknown[];
  provenance?: Record<string, unknown> | null;
  re_grounding_applied?: boolean;
};
