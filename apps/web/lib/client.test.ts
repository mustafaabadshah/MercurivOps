import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ApiError,
  ClientTimeoutError,
  createClient,
  isRetryableRead,
  parseChatEvent,
} from "./client.ts";

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

test("GET builds a typed request and parses JSON", async () => {
  let seen: { url?: string; method?: string } = {};
  const client = createClient({
    baseUrl: "http://api.test/api/v1",
    fetchImpl: async (input, init) => {
      seen = { url: String(input), method: init?.method };
      return jsonResponse({ operations: [{ state: "EXECUTED" }] });
    },
  });
  const res = await client.listMageExecutions("/workspaces/w/projects/p");
  assert.equal(seen.url, "http://api.test/api/v1/workspaces/w/projects/p/mage/executions");
  assert.equal(seen.method, "GET");
  assert.equal((res.operations[0] as { state: string }).state, "EXECUTED");
});

test("structured ApiError from detail", async () => {
  const client = createClient({
    baseUrl: "http://api.test",
    fetchImpl: async () => jsonResponse({ detail: "Explicit Mage execution grant is required." }, 403),
  });
  await assert.rejects(() => client.post("/x", {}), (error: unknown) => {
    assert.ok(error instanceof ApiError);
    assert.equal((error as ApiError).status, 403);
    assert.match((error as ApiError).detail, /grant is required/);
    return true;
  });
});

test("bounded read retry on 500, mutations never retried", async () => {
  let reads = 0;
  const readClient = createClient({
    baseUrl: "http://api.test",
    retryReads: 1,
    fetchImpl: async () => { reads += 1; return reads === 1 ? jsonResponse({}, 500) : jsonResponse({ ok: true }); },
  });
  assert.deepEqual(await readClient.get("/x"), { ok: true });
  assert.equal(reads, 2);

  let writes = 0;
  const writeClient = createClient({
    baseUrl: "http://api.test",
    fetchImpl: async () => { writes += 1; return jsonResponse({ detail: "boom" }, 500); },
  });
  await assert.rejects(() => writeClient.post("/x", {}));
  assert.equal(writes, 1);
  assert.equal(isRetryableRead("POST", 500), false);
});

test("timeout vs caller cancellation are distinguished", async () => {
  const slowFetch: typeof fetch = async (_input, init) => new Promise((_resolve, reject) => {
    if (init?.signal?.aborted) { reject(new DOMException("Aborted", "AbortError")); return; }
    init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
  });
  const timeoutClient = createClient({ baseUrl: "http://api.test", timeoutMs: 20, fetchImpl: slowFetch });
  await assert.rejects(() => timeoutClient.get("/x"), (error: unknown) => error instanceof ClientTimeoutError);

  const controller = new AbortController();
  const cancelClient = createClient({ baseUrl: "http://api.test", timeoutMs: 5000, fetchImpl: slowFetch });
  const pending = cancelClient.get("/x", controller.signal);
  controller.abort();
  await assert.rejects(() => pending, (error: unknown) => (error as Error).name === "AbortError");
});

test("streaming parses split/multiple frames and unknown events", async () => {
  const encoder = new TextEncoder();
  const frames = [
    'event: project\ndata: {"project_id":"p1","name":"Lab"}\n\n',
    'event: delta\ndata: "hello"\n\n',
    'event: future\ndata: {"x":1}\n\n',
    'event: done\ndata: {"conversation_id":"c1"}\n\n',
  ].join("");
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      // Split across odd byte boundaries to exercise incremental decoding.
      controller.enqueue(encoder.encode(frames.slice(0, 11)));
      controller.enqueue(encoder.encode(frames.slice(11, 41)));
      controller.enqueue(encoder.encode(frames.slice(41)));
      controller.close();
    },
  });
  const client = createClient({
    baseUrl: "http://api.test",
    fetchImpl: async () => new Response(stream, { status: 200, headers: { "content-type": "text/event-stream" } }),
  });
  const events: string[] = [];
  await client.streamChat("/chat", { question: "x" }, event => events.push(event.type));
  assert.deepEqual(events, ["project", "delta", "unknown", "done"]);
});

test("parseChatEvent rejects malformed required fields without throwing", () => {
  assert.equal(parseChatEvent("project", {}).type, "unknown");
  assert.equal(parseChatEvent("done", { conversation_id: 5 }).type, "unknown");
  assert.equal(parseChatEvent("tool", { name: "x", allowed: true }).type, "tool");
});
