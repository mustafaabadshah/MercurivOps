export const apiOrigin = process.env.NEXT_PUBLIC_MERCURIVOPS_API || "http://127.0.0.1:8100";
const api = apiOrigin + "/api/v1";
let platformFetch: typeof fetch = (input, init) => fetch(input, init);
let transportKind: "web" | "native" = "web";

export function configureWorkspaceTransport(transport: typeof fetch, kind: "web" | "native" = "web") {
  platformFetch = transport;
  transportKind = kind;
}
export const workspaceTransportKind = () => transportKind;

export const workspaceFetch: typeof fetch = (input, init) => platformFetch(input, init);

export type User = { id?: string; name: string; github: boolean; github_configured?: boolean };
export type Workspace = { id: string; name: string; role: string; organization_id: string };
export type Repository = {
  id: string; name: string; commit: string | null; needs_index: boolean; partial: boolean; index_epoch: number;
};
export type Project = { id: string; name: string };
export type Conversation = {
  id: string; title: string; repository_id: string | null; project_id: string | null; account_resource_id?: string | null; updated_at: number;
};
export type Message = { role: string; content: string };
export type Evidence = { path: string; commit: string; url?: string };
export type Context = { repository_id: string | null; project_id: string | null; account_resource_id?: string | null };
export const generalContext: Context = { repository_id: null, project_id: null, account_resource_id: null };
export type AccountResource = {
  context_key: string;
  connection_id: string;
  account: string;
  external_account_id?: string | null;
  installation_id: number;
  repository_id: number;
  resource_id: string;
  repository_name: string;
  grant_id: string;
  subject_scope: string;
  project_id?: string | null;
  is_owner: boolean;
};

export async function request(path: string, body?: object, method = "POST", signal?: AbortSignal) {
  const response = await workspaceFetch(api + path, {
    credentials: "include",
    signal,
    ...(body === undefined ? {} : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new Event("mercurivops-auth-required"));
    }
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${response.status}).`);
  }
  return response;
}

export async function load<T>(path: string, signal?: AbortSignal): Promise<T> {
  return (await request(path, undefined, "GET", signal)).json();
}

export async function loadOrPost<T>(path: string, body?: object): Promise<T> {
  return (await request(path, body)).json();
}

export async function post<T>(path: string, body: object = {}): Promise<T> {
  return (await request(path, body)).json();
}

export async function put<T>(path: string, body: object): Promise<T> {
  return (await request(path, body, "PUT")).json();
}

export function failureMessage(error: unknown) {
  return error instanceof Error ? error.message : "Request failed.";
}

export async function readEvents(response: Response, handle: (event: string, payload: unknown) => void) {
  if (!response.body) throw new Error("Response stream unavailable.");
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
        const lines = frame.split(/\r?\n/);
        const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
        if (!event || !data) continue;
        const payload = JSON.parse(data);
        if (event === "error") throw new Error(typeof payload === "string" ? payload : "The response stream failed.");
        handle(event, payload);
        if (event === "done") completed = true;
      }
    }
    if (!completed) throw new Error("The response ended before completion.");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
