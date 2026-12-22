# M63 Handoff — Native Desktop Application

> **Historical reconciliation (2026-12-15):** Retained as historical M63 handoff (M63 remains an unaccepted historical gate; product recovery moved on to P1–P3). The repository now has commits on `main` (`a7a3ef7`) and `codex/product-recovery` (HEAD `b66fb1f5f1cb1152894b1e12375286ce18e3da52`, 41 commits, clean tree) but still **no remote**; the exact pre-M63.1 tree remains unrecoverable. Sharing and native rebuild gaps were superseded by P1–P3. See [CURRENT](../CURRENT.md) and [ROADMAP](ROADMAP.md); original text and hashes below are preserved.

M62 is accepted locally:

`M62_SHARED_CLIENT_CONTRACTS_LOCAL_VERIFIED_EXTERNAL_GATES_OPEN`

M63 readiness:

`M63_LOCAL_IMPLEMENTATION_READY_EXTERNAL_GATES_OPEN`

## Shared client location and import

- Core: `apps/web/lib/client.ts` → `createClient(options)` (framework-agnostic; no React/Next/DOM storage).
- Re-exports: `apps/web/lib/client-contracts.ts`.
- Web composition: `apps/web/lib/web-client.ts` (`webClient`, cookie auth, `credentials: "include"`).
- Types: `ClientOptions`, `Transport`/`TransportRequest`, `ApiError`, `ClientTimeoutError`, `ChatEvent`, `Context`.

## Public API / transport interface

- `get<T>(path, signal?)`, `post<T>(path, body, signal?)`, `delete<T>(path, signal?)`.
- `streamChat(path, body, onEvent, { signal })` — typed SSE.
- Typed helpers: `listMageProposals`, `listMageExecutions`, `prepareMageRun`, `approveMageProposal`, `enqueueMageRun`, `getArtifacts`, `getConnections`.
- Transport: injected `fetchImpl`, `baseUrl`, `credentials`, `authenticate()` header adapter, `timeoutMs`, bounded `retryReads` (GET only; mutations never auto-retried).

## Authentication adapter requirements (M63)

- Inject a desktop credential provider via `options.authenticate` (no browser localStorage/cookies dependency in core).
- Store session/provider credentials in the OS credential store; never in shared client state or logs.
- Backend remains authoritative for authorization and trusted approval.

## Context and streaming contracts

- Authoritative project binding via `Context {repository_id, project_id}` and server `project` event; missing/unauthorized project fails closed.
- Streaming events: `project`, `delta`, `evidence`, `tool`, `status`, `meta`, `plan`, `interrupt`, `done`, `error`, `unknown`. Raw `done` means completion; `error` throws `ApiError`. No automatic replay of agent requests.

## Governed operation contracts

- References from Chat: proposal id; `enqueueMageRun` returns `{operation_id, state}` (authoritative from the operation record).
- `listMageExecutions` returns authoritative `state`/`operation_id`/`pipeline_uuid` + receipt fields. Keep stream state separate from durable operation state.

## Verification (M62 final)

- Backend: **352 passed, 1 skipped**, 0 failed (627.01s).
- Node client tests: **6 passed**; backend contract tests: **2 passed**.
- Mocked Playwright: **4 passed**; configured integrated Playwright: **30 historical + 1 Mage = 31 passed**.
- `tsc` + production build pass.

## Desktop integration prerequisites

- Desktop shell (Electron/Tauri) with OS credential store and injected `authenticate`.
- Reuse `createClient` transport + `ChatEvent` parser; do not reimplement governance.
- Preserve Architecture v3.1, ADR-026/027, M64–M99 (M70 Prometheus/Grafana/OpenTelemetry; M71 RCA; M72 governed remediation).

## Remaining external blockers

Live Mage execution, PostgreSQL external, production identity, hardened isolation, VERIFIED_LIVE hosted models, DeepSeek key rotation, Git baseline. Controlled transport ≠ live execution; scripted models are not VERIFIED_LIVE evidence.
