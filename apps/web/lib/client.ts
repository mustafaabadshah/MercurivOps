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
  constructor(status: number, detail: string) {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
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

export type ChatEvent =
  | { type: "runtime"; runId: string; sequence: number; kind: string; payload: Record<string, unknown> }
  | { type: "project"; projectId: string; name: string }
  | { type: "delta"; text: string }
  | { type: "evidence"; items: unknown[] }
  | { type: "tool"; name: string; allowed: boolean }
  | { type: "status"; stage: string }
  | { type: "meta"; provider?: string; model?: string }
  | { type: "plan"; digest: string }
  | { type: "interrupt"; reason?: string; thread_id?: string; payload?: Record<string, unknown> }
  | { type: "conversation_saved"; conversationId: string }
  | { type: "done"; conversationId: string }
  | { type: "error"; message: string }
  | { type: "unknown"; raw: string };

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

export function parseChatEvent(event: string, payload: unknown): ChatEvent {
  const data = record(payload);
  switch (event) {
    case "runtime":
      return typeof data.run_id === "string" && typeof data.sequence === "number" && Number.isSafeInteger(data.sequence)
        && data.sequence > 0 && typeof data.type === "string"
        ? { type: "runtime", runId: data.run_id, sequence: data.sequence, kind: data.type, payload: record(data.payload) }
        : { type: "unknown", raw: event };
    case "project":
      return typeof data.project_id === "string"
        ? { type: "project", projectId: data.project_id, name: String(data.name ?? data.project_id) }
        : { type: "unknown", raw: event };
    case "delta":
      return typeof payload === "string" ? { type: "delta", text: payload } : { type: "unknown", raw: event };
    case "evidence":
      return Array.isArray(payload) ? { type: "evidence", items: payload } : { type: "unknown", raw: event };
    case "tool":
      return typeof data.name === "string"
        ? { type: "tool", name: data.name, allowed: Boolean(data.allowed) }
        : { type: "unknown", raw: event };
    case "status":
      return typeof data.stage === "string" ? { type: "status", stage: data.stage } : { type: "unknown", raw: event };
    case "meta":
      return typeof data.model === "string"
        ? { type: "meta", provider: typeof data.provider === "string" ? data.provider : undefined, model: data.model }
        : { type: "unknown", raw: event };
    case "plan":
      return typeof data.digest === "string" ? { type: "plan", digest: data.digest } : { type: "unknown", raw: event };
    case "interrupt": {
      const nested = record(data.payload);
      const reason = typeof data.reason === "string" ? data.reason
        : typeof nested.reason === "string" ? nested.reason : undefined;
      const thread_id = typeof data.thread_id === "string" ? data.thread_id : undefined;
      return { type: "interrupt", reason, thread_id, payload: Object.keys(nested).length ? nested : undefined };
    }
    case "conversation_saved":
    case "done":
      return typeof data.conversation_id === "string"
        ? { type: event, conversationId: data.conversation_id }
        : { type: "unknown", raw: event };
    case "error":
      return { type: "error", message: typeof data.message === "string" ? data.message : "stream error" };
    default:
      return { type: "unknown", raw: event };
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

async function detailOf(response: Response): Promise<string> {
  try {
    const data = await response.json();
    return typeof data?.detail === "string" ? data.detail : `Request failed (${response.status}).`;
  } catch {
    return `Request failed (${response.status}).`;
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
      throw new ApiError(response.status, await detailOf(response));
    }
  }

  async function streamChat(path: string, body: unknown, handle: (event: ChatEvent) => void, stream: StreamOptions = {}): Promise<void> {
    const headers = await authHeaders();
    headers["Content-Type"] = "application/json";
    headers["Accept"] = "text/event-stream";
    const response = await fetchImpl(base + path, {
      method: "POST", credentials, headers, body: JSON.stringify(body), signal: stream.signal,
    });
    if (!response.ok) throw new ApiError(response.status, await detailOf(response));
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
