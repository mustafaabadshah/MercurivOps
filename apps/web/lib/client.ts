// M62 shared client: framework-agnostic transport + typed contracts + SSE parsing.
// No React, Next.js, DOM storage or browser globals are required (fetch/AbortSignal only).

export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE";

export interface ClientOptions {
  baseUrl: string;
  fetchImpl?: typeof fetch;
  credentials?: RequestCredentials;
  timeoutMs?: number;
  retryReads?: number;
  defaultHeaders?: Record<string, string>;
  authenticate?: () => Record<string, string> | Promise<Record<string, string>>;
}

export interface Context {
  repository_id: string | null;
  project_id: string | null;
}

export class ApiError extends Error {
  status: number;
  detail: string;
  details?: unknown;
  constructor(status: number, detail: string, details?: unknown) {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.details = details;
  }
}

export class ClientTimeoutError extends Error {
  constructor() {
    super("Request timed out.");
    this.name = "ClientTimeoutError";
  }
}

export function isReadMethod(method: HttpMethod): boolean {
  return method === "GET";
}

// Only idempotent reads are safe to retry. Mutations are never auto-retried.
export function isRetryableRead(method: HttpMethod, status: number): boolean {
  return isReadMethod(method) && (status >= 500 || status === 429);
}

export const CHAT_EVENT_CONTRACT_VERSION = "m41.chat.v1";

export type ChatVerification = {
  status: string;
  reasons: string[];
  checks: unknown[];
  unverified_claims: string[];
  contractVersion?: string;
};

export type LocalDirectoryGrantRequired = {
  detected_path?: string | null;
  required_capabilities?: string[];
  active_device_count?: number;
  grant_route?: string;
  next_action?: string;
};

export type ChatMeta = {
  contractVersion?: string;
  provider?: string;
  model?: string;
  modelMode?: string;
  mode?: string;
  taskType?: string;
  specialist?: string;
  runtimeEngine?: string;
  threadId?: string;
  conversationId?: string;
  runId?: string;
  status?: string;
  delegations?: unknown[];
  delegationRecords?: unknown[];
  verificationStatus?: string;
  verificationReasons?: string[];
  verificationChecks?: unknown[];
  unverifiedClaims?: string[];
  workflowResults?: Record<string, unknown>[];
  draftedPlans?: Record<string, unknown>[];
  modelResolution?: Record<string, unknown>;
  provenance?: Record<string, unknown>;
  reGroundingApplied?: boolean;
  localDirectoryGrantRequired?: LocalDirectoryGrantRequired;
  fallbackUsed?: boolean;
};

export type ChatEvent =
  | {
      type: "runtime";
      runId: string;
      sequence: number;
      kind: string;
      payload: Record<string, unknown>;
      contractVersion?: string;
      timestampMs?: number;
    }
  | { type: "project"; projectId: string; name: string }
  | { type: "delta"; text: string }
  | { type: "evidence"; items: unknown[] }
  | { type: "tool"; name: string; allowed: boolean; detail: Record<string, unknown> }
  | { type: "status"; stage: string; engine?: string }
  | ({ type: "meta" } & ChatMeta)
  | { type: "plan"; digest?: string; plan: Record<string, unknown> }
  | { type: "verification"; verification: ChatVerification }
  | { type: "workflow"; result: Record<string, unknown> }
  | { type: "interrupt"; reason?: string; thread_id?: string; payload?: Record<string, unknown> }
  | { type: "conversation_saved"; conversationId: string }
  | {
      type: "done";
      conversationId?: string;
      runId?: string;
      threadId?: string;
      runtimeEngine?: string;
      status?: string;
      verificationStatus?: string | null;
      contractVersion?: string;
    }
  | { type: "error"; message: string }
  | { type: "unknown"; raw: string };

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

export function parseChatEvent(event: string, payload: unknown): ChatEvent {
  const data = record(payload);
  const version = typeof data.contract_version === "string" ? data.contract_version : undefined;
  switch (event) {
    case "runtime":
      return typeof data.run_id === "string" && typeof data.sequence === "number" && Number.isSafeInteger(data.sequence)
        && data.sequence > 0 && typeof data.type === "string"
        ? {
            type: "runtime",
            runId: data.run_id,
            sequence: data.sequence,
            kind: data.type,
            payload: record(data.payload),
            ...(version ? { contractVersion: version } : {}),
            ...(typeof data.timestamp_ms === "number" ? { timestampMs: data.timestamp_ms } : {}),
          }
        : { type: "unknown", raw: event };
    case "project":
      return typeof data.project_id === "string"
        ? { type: "project", projectId: data.project_id, name: String(data.name ?? data.project_id) }
        : { type: "unknown", raw: event };
    case "delta":
      return typeof payload === "string" ? { type: "delta", text: payload } : { type: "unknown", raw: event };
    case "evidence":
      return Array.isArray(payload) ? { type: "evidence", items: payload } : { type: "unknown", raw: event };
    case "tool": {
      if (typeof data.name !== "string") return { type: "unknown", raw: event };
      const { name, allowed, ...detail } = data;
      return { type: "tool", name, allowed: Boolean(allowed), detail };
    }
    case "status":
      return typeof data.stage === "string"
        ? { type: "status", stage: data.stage, ...(typeof data.engine === "string" ? { engine: data.engine } : {}) }
        : { type: "unknown", raw: event };
    case "meta": {
      if (typeof data.model !== "string" && typeof data.model_mode !== "string" && typeof data.status !== "string") {
        return { type: "unknown", raw: event };
      }
      const meta: ChatMeta & { type: "meta" } = { type: "meta" };
      if (version) meta.contractVersion = version;
      if (typeof data.provider === "string") meta.provider = data.provider;
      if (typeof data.model === "string") meta.model = data.model;
      if (typeof data.model_mode === "string") meta.modelMode = data.model_mode;
      if (typeof data.mode === "string") meta.mode = data.mode;
      if (typeof data.task_type === "string") meta.taskType = data.task_type;
      if (typeof data.specialist === "string") meta.specialist = data.specialist;
      if (typeof data.runtime_engine === "string") meta.runtimeEngine = data.runtime_engine;
      if (typeof data.thread_id === "string") meta.threadId = data.thread_id;
      if (typeof data.conversation_id === "string") meta.conversationId = data.conversation_id;
      if (typeof data.run_id === "string") meta.runId = data.run_id;
      if (typeof data.status === "string") meta.status = data.status;
      if (Array.isArray(data.delegations)) meta.delegations = data.delegations;
      if (Array.isArray(data.delegation_records)) meta.delegationRecords = data.delegation_records;
      if (typeof data.verification_status === "string") meta.verificationStatus = data.verification_status;
      if (Array.isArray(data.verification_reasons)) meta.verificationReasons = stringList(data.verification_reasons);
      if (Array.isArray(data.verification_checks)) meta.verificationChecks = data.verification_checks;
      if (Array.isArray(data.unverified_claims)) meta.unverifiedClaims = stringList(data.unverified_claims);
      if (Array.isArray(data.workflow_results)) meta.workflowResults = data.workflow_results.map(record);
      if (Array.isArray(data.drafted_plans)) meta.draftedPlans = data.drafted_plans.map(record);
      if (data.model_resolution && typeof data.model_resolution === "object" && !Array.isArray(data.model_resolution)) {
        meta.modelResolution = record(data.model_resolution);
      }
      if (data.provenance && typeof data.provenance === "object" && !Array.isArray(data.provenance)) {
        meta.provenance = record(data.provenance);
      }
      if (data.re_grounding_applied === true) meta.reGroundingApplied = true;
      if (data.local_directory_grant_required && typeof data.local_directory_grant_required === "object") {
        meta.localDirectoryGrantRequired = data.local_directory_grant_required as LocalDirectoryGrantRequired;
      }
      if (data.fallback_used === true) meta.fallbackUsed = true;
      return meta;
    }
    case "plan": {
      const plan = record(payload);
      return Object.keys(plan).length
        ? { type: "plan", ...(typeof plan.digest === "string" ? { digest: plan.digest } : {}), plan }
        : { type: "unknown", raw: event };
    }
    case "verification": {
      if (typeof data.status !== "string") return { type: "unknown", raw: event };
      return {
        type: "verification",
        verification: {
          status: data.status,
          reasons: stringList(data.reasons),
          checks: Array.isArray(data.checks) ? data.checks : [],
          unverified_claims: stringList(data.unverified_claims ?? data.unverifiedClaims),
          ...(version ? { contractVersion: version } : {}),
        },
      };
    }
    case "workflow": {
      const result = record(payload);
      return Object.keys(result).length ? { type: "workflow", result } : { type: "unknown", raw: event };
    }
    case "interrupt": {
      const nested = record(data.payload);
      const reason = typeof data.reason === "string" ? data.reason
        : typeof nested.reason === "string" ? nested.reason : undefined;
      const thread_id = typeof data.thread_id === "string" ? data.thread_id : undefined;
      return { type: "interrupt", reason, thread_id, payload: Object.keys(nested).length ? nested : undefined };
    }
    case "conversation_saved":
      return typeof data.conversation_id === "string"
        ? { type: "conversation_saved", conversationId: data.conversation_id }
        : { type: "unknown", raw: event };
    case "done": {
      const done: ChatEvent & { type: "done" } = {
        type: "done",
        ...(typeof data.conversation_id === "string" ? { conversationId: data.conversation_id } : {}),
        ...(typeof data.run_id === "string" ? { runId: data.run_id } : {}),
        ...(typeof data.thread_id === "string" ? { threadId: data.thread_id } : {}),
        ...(typeof data.runtime_engine === "string" ? { runtimeEngine: data.runtime_engine } : {}),
        ...(typeof data.status === "string" ? { status: data.status } : {}),
        ...(typeof data.verification_status === "string" || data.verification_status === null
          ? { verificationStatus: data.verification_status as string | null }
          : {}),
        ...(version ? { contractVersion: version } : {}),
      };
      return done;
    }
    case "error": {
      if (typeof payload === "string") return { type: "error", message: payload || "stream error" };
      const message = typeof data.message === "string" ? data.message
        : typeof data.reason === "string" ? data.reason
          : typeof data.detail === "string" ? data.detail : "stream error";
      return { type: "error", message };
    }
    default:
      return { type: "unknown", raw: event };
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

async function detailOf(response: Response): Promise<{ message: string; details?: unknown }> {
  try {
    const data = await response.json();
    if (typeof data?.detail === "string") return { message: data.detail, details: data.detail };
    if (data?.detail && typeof data.detail === "object") {
      const detail = data.detail as Record<string, unknown>;
      const message = typeof detail.reason === "string" ? detail.reason
        : typeof detail.message === "string" ? detail.message
          : `Request failed (${response.status}).`;
      return { message, details: detail };
    }
    return { message: `Request failed (${response.status}).`, details: data?.detail };
  } catch {
    return { message: `Request failed (${response.status}).` };
  }
}

export interface StreamOptions {
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

export function createClient(options: ClientOptions) {
  const fetchImpl = options.fetchImpl ?? (globalThis.fetch as typeof fetch);
  const timeoutMs = options.timeoutMs ?? 30_000;
  const retryReads = options.retryReads ?? 1;
  const credentials = options.credentials ?? "omit";
  const base = options.baseUrl.replace(/\/$/, "");

  async function authHeaders(): Promise<Record<string, string>> {
    const auth = options.authenticate ? await options.authenticate() : {};
    return { ...(options.defaultHeaders ?? {}), ...auth };
  }

  async function request<T>(method: HttpMethod, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
    const attempts = isReadMethod(method) ? retryReads : 0;
    for (let attempt = 0; ; attempt += 1) {
      const timeoutSignal = AbortSignal.timeout(timeoutMs);
      const combined = signal ? AbortSignal.any([signal, timeoutSignal]) : timeoutSignal;
      if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
      const headers = await authHeaders();
      if (body !== undefined) headers["Content-Type"] = "application/json";
      let response: Response;
      try {
        response = await fetchImpl(base + path, {
          method,
          credentials,
          headers,
          body: body === undefined ? undefined : JSON.stringify(body),
          signal: combined,
        });
      } catch (error) {
        if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
        if (timeoutSignal.aborted) throw new ClientTimeoutError();
        throw error;
      }
      if (response.ok) {
        if (response.status === 204) return {} as T;
        const text = await response.text();
        if (!text) return {} as T;
        try {
          return JSON.parse(text) as T;
        } catch {
          throw new ApiError(response.status, "Malformed JSON response.");
        }
      }
      if (isRetryableRead(method, response.status) && attempt < attempts) {
        const retryAfter = Number(response.headers.get("retry-after"));
        await sleep(Number.isFinite(retryAfter) && retryAfter > 0 ? Math.min(retryAfter * 1000, 2000) : 250);
        continue;
      }
      const detail = await detailOf(response);
      throw new ApiError(response.status, detail.message, detail.details);
    }
  }

  async function streamChat(path: string, body: unknown, handle: (event: ChatEvent) => void, stream: StreamOptions = {}): Promise<void> {
    const headers = await authHeaders();
    headers["Content-Type"] = "application/json";
    headers["Accept"] = "text/event-stream";
    const response = await fetchImpl(base + path, {
      method: "POST", credentials, headers, body: JSON.stringify(body), signal: stream.signal,
    });
    if (!response.ok) {
      const detail = await detailOf(response);
      throw new ApiError(response.status, detail.message, detail.details);
    }
    if (!response.body) throw new ApiError(0, "Response stream unavailable.");
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    let completed = false;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        pending += value;
        const frames = pending.split(/\r?\n\r?\n/);
        pending = frames.pop() ?? "";
        for (const frame of frames) {
          const eventLine = frame.split(/\r?\n/).find(line => line.startsWith("event:"));
          const dataLines = frame.split(/\r?\n/).filter(line => line.startsWith("data:"));
          if (!eventLine || dataLines.length === 0) continue;
          const event = eventLine.slice(6).trim();
          let payload: unknown;
          try {
            payload = JSON.parse(dataLines.map(line => line.slice(5).trimStart()).join("\n"));
          } catch {
            continue; // malformed frame: skip rather than crash the stream
          }
          const parsed = parseChatEvent(event, payload);
          if (event === "done") completed = true;
          if (event === "error") {
            throw new ApiError(0, parsed.type === "error" ? parsed.message : "The response stream failed.");
          }
          if (parsed.type === "unknown") { handle(parsed); continue; }
          handle(parsed);
        }
      }
      if (!completed) throw new ApiError(0, "The response ended before completion.");
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  const mage = (projectPath: string) => projectPath + "/mage";
  return {
    get: <T>(path: string, signal?: AbortSignal) => request<T>("GET", path, undefined, signal),
    post: <T>(path: string, body: unknown = {}, signal?: AbortSignal) => request<T>("POST", path, body, signal),
    delete: <T>(path: string, signal?: AbortSignal) => request<T>("DELETE", path, undefined, signal),
    streamChat,
    // Typed Mage workflow helpers (authoritative backend contracts).
    listMageProposals: (projectPath: string) => request<{ proposals: Array<{ proposal_id: string; status: string; pipeline_uuid: string; schedule_id: string; digest: string }> }>("GET", mage(projectPath) + "/proposals"),
    listMageExecutions: (projectPath: string) => request<{ operations: Array<Record<string, unknown>> }>("GET", mage(projectPath) + "/executions"),
    prepareMageRun: (projectPath: string, body: unknown) => request<Record<string, unknown>>("POST", mage(projectPath) + "/executions", body),
    approveMageProposal: (projectPath: string, proposalId: string) => request<Record<string, unknown>>("POST", mage(projectPath) + "/executions/" + proposalId + "/approve", {}),
    enqueueMageRun: (projectPath: string, proposalId: string, body: { operation_id: string; trigger_token: string }) => request<{ operation_id: string; state: string }>("POST", mage(projectPath) + "/executions/" + proposalId + "/enqueue", body),
    getArtifacts: (projectPath: string) => request<{ latest?: { bundle_id?: string } }>("GET", projectPath + "/artifacts"),
    getConnections: () => request<{ connections: Array<Record<string, unknown>> }>("GET", "/connections/v31"),
  };
}

export type SharedClient = ReturnType<typeof createClient>;
