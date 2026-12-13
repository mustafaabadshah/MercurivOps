# P2 agent harness and durable run controls

Verdict: **P2_AGENT_HARNESS_AND_RUN_CONTROL_LOCAL_VERIFIED**.

Implementation is frozen and verified at `f9821704284683058dca706de603649383df2adb`. Starting state was clean at `ab06b00646eeb5a0f9811e81e6f51e524640234d` on `codex/product-recovery`. Documentation/evidence is committed separately after this source freeze; the final handoff supplies the ending checkout revision. P1 remains accepted within its local evidence boundaries. Architecture v4.1 / ADR-030 and R1.1/R1.2 authority remain unchanged. This verdict is local qualification, not commercial release approval.

Sequence: P2-A typed progressive disclosure and maintained skills; P2-B actual graph events/cancellation/recovery; P2-C PostgreSQL run allowances/reservation/settlement. Each slice requires actual focused verification before the next. No P3 start, live model calls, paid usage, provider consent, external effects, new services or dependency installations are authorized.

Independent architecture/security review and all P1 external release gates remain open. No P2 acceptance gate is passed merely by this document or an interface definition. Original failures and corrected executions must be retained separately.

## Delivered implementation

- **A — relevant typed capabilities:** bounded, current-authority discovery; original typed governed tools remain registered, with only relevant schemas sent to the model. Trusted native skills and optional maintained subagents preserve scope. The controlled actual SDK wire comparison reduces initial schema bytes from 29,961 to 5,567 (81.4%), with the extra discovery call measured rather than hidden. See [capabilities and measurements](01-capabilities-and-measurements.md).
- **B — observable runs:** actual graph/tool events reach SSE clients during execution, with server-owned run/sequence identities. Stop requests cooperative cancellation, blocking tools finish at their boundary, and no subsequent model call is admitted. Owned persistent recovery returns saved outcomes without replaying work. The shared web/native conversation client consumes the same protocol. See [events and recovery](02-runtime-events-and-recovery.md).
- **C — durable control:** additive PostgreSQL migrations `p2_001` / `p2_002` retain existing AgentRun/GraphThread authority and bind attempts/resumes to a server-owned cumulative allowance. Physical retries, summary calls, specialists and direct fallback share reservation/settlement limits. Unknown usage stays held; stale generations cannot refund it. Prices are optional versioned estimates, not billing or paid entitlement. See [allowances](03-durable-allowance-and-usage.md).
- **Quality preparation:** eight independent outcome contracts and scoped host-owned traces, with ten harness integrity tests. No authorized real-model runner was used: all eight actual quality objectives remain NOT_RUN. See [evaluation preparation](04-agent-evaluation-preparation.md).

The maintained Deep Agents/LangGraph framework owns reasoning strategy, graph/tool execution, optional delegation, skills, checkpoint interruption and native context compaction. Custom code owns current policy, schema exposure, trusted package seeding, public event filtering, bounded SSE delivery, cancellation and durable accounting. There is no replacement planner, generic tool dispatcher or custom summarization algorithm. A small public native-summary extension applies disclosed tools before context budgeting and meters the configured summarizer through the same allowance.

## Customer-visible behavior and limits

Ordinary questions are not forced into repository investigation or delegation. Discovery can expose the exact typed tools needed for a wider task. Activity identifies the actual running tool and its return/failure; it does not claim independent verification of an external effect. Stop remains pending until execution reaches a cooperative boundary, and reload follows recorded state instead of replaying the request. Completed replies are recovered once. Ambiguous process loss requires review.

Public output uses sanitized lines, with an 8 KiB pending-line bound. A one-line answer can therefore appear only at completion; this is not token-latency qualification. Delivery queues are bounded to 64 events, and slow/disconnected clients detach without cancelling the run. Token deltas are not durable records. Cancellation cannot reverse an operation already accepted by another system. External receipts/fencing, hosted worker hardening and full-database restore reconciliation remain separate gates.

The durable defaults are 12 model attempts, 24 tool invocations, four delegations, 512,000 estimated capacity units and a 900-second whole-run deadline; a 90-second invocation guard remains. UTF-8 input estimates and requested 4,096-token output ceilings are not universally qualified provider billing caps. Missing usage is UNCERTAIN, not zero. Development mode preserves compatibility but does not establish production PostgreSQL guarantees.

## Verification and acceptance

The first full-backend execution against implementation checkpoint `80de4d590b677f894e3c546046606de6cdbcbbb0` completed: **581 passed, four failed, zero skipped**, in 1,329.16 seconds. The actual invocation began with 0.58 GiB available RAM and passed installed dependency consistency. All four failures were test fixtures. After correcting those fixtures, all **17 cases in their four modules passed**. At that point application source was unchanged, establishing a historical 585-case full-plus-fixture-correction selection, not a single all-green invocation. Original failures and the intermediate 15-pass/two-failure correction are retained. See [correction history](05-evidence-and-corrections.md).

Subsequent browser integration found a runtime regression: disclosure middleware correctly blocked revoked connector calls but omitted denial audit records and the existing discovery response's capabilities field. Denials now retain those contracts without invoking the revoked handler. A new independent denial test and 21-case discovery/wire/OAuth selection passed. This production change requires a new final full execution; the first run is historical evidence, not final-source acceptance. Legacy browser fixtures also now explicitly select their workspace/local model, and single-file sharding divides independent cases while keeping one worker.

The first preflight passed with 0.84 GiB available RAM: Ruff, prototype Python/JavaScript syntax and TypeScript. The Next.js production build passed. Both P2 browser journeys passed in Edge (13.4 seconds), independently observing the active read barrier, actual tool activity, cancellation and reload. Three P1 first-use journeys also passed. Workspace UI mode passed 11 mocked cases and explicitly skipped 34 backend-only cases in that invocation.

The backend-enabled browser selection now verifies all 30 existing backend integration cases, selecting three passes from final-browser-backend-3, 14 from final-browser-remaining-2, six from final-browser-shard2-1 and seven from final-browser-cloud; overlapping failed/not-run entries are superseded per case, not summed. Separate corrected Mage and GitLab account journeys each passed, giving 32 distinct backend-enabled integration cases. This is an explicitly reconciled selection, not a claim that the interrupted original npm invocation passed. All providers are controlled fixtures; the reference application's local health/cleanup is real local process evidence, not a cloud deployment.

Desktop TypeScript/Vite and offline Rust custom-protocol builds passed. The packaged Windows acceptance journey passed after its legacy Activity assertion was corrected, covering native bridge restrictions, registration, current grants, a real streamed proposal, exact approval, a separate controlled worker, receipts, restart/re-authentication recovery, compact layout/keyboard and revocation/sign-out. Screenshot review also corrected the pre-execution server label from Agent running to Agent run requested, so historical activity does not suggest the completed turn is still running. The final native journey passed again against that server wording (final-native-acceptance-3). Executable SHA-256: `3e6bfcd8e182bcffd22e2a705a27d855f7998935d33a019db501532139b6cb7d`. This is an unsigned debug package with a controlled backend, not native OIDC or distribution qualification. Original failures/screenshots remain separately retained.

The final preflight passed with 1.01 GiB available RAM, including all corrected TypeScript fixtures; Ruff also passed after the server wording correction. Fresh PostgreSQL-backed acceptance against `f982170` completed: **586 passed, zero failed, zero skipped, one warning**, in **1,372.67 seconds (22:52)**, runner exit 0. It began with 0.49 GiB available RAM. The warning is Pydantic UnsupportedFieldAttributeWarning for unused alias metadata on code during the personal-workspace concurrency case; the actual warning is retained in the acceptance output. No application/test/migration source changed during or after that run, and no other regression suite ran concurrently.

[Final backend accounting](evidence/final-backend-accounting.json), [browser accounting](evidence/browser-accounting.json), [native accounting](evidence/native-accounting.json), [all original/corrected runs](evidence/test-accounting.json), [evidence index](evidence/README.md) and [validation](evidence/validation.json) provide the exact boundaries. Validation checked 224 capture hashes, 46 implementation/test file hashes and nine documents, confirming the actual native executable, unchanged source freeze, eight NOT_RUN quality objectives and final cleanup. Public-text credential-pattern scanning found no matches; the changed-source scan separately reviewed an unchanged invalid SSH test input. These pattern scans do not establish universal secret detection.

Streaming timing is established by independent barriers: a real loopback client receives tool-start while the read handler is still blocked, then receives completion/cancellation after release. The installed SDK stream-consumer tests also close generation before cancellation confirmation and prevent another request. No numeric live-provider time-to-first-token or model-speed claim is made. Schema-byte reduction is not a token, quality or billing measurement.

| Gate | Status at this checkpoint | Evidence boundary |
|---|---|---|
| A native framework responsibilities | PASS | Installed source and actual graph/summary execution; no new runtime framework |
| B progressive disclosure and measurement | PASS | Controlled actual SDK request-body tests; bytes, not token/quality claims |
| C discovery/invocation authorization parity | PASS | Current grant/revocation and direct stale-call denials |
| D bounded skills and delegation | PASS | Exact trusted reads, traversal/write denial, parent allowance/delegation checks |
| E actual in-flight client events | PASS | Loopback HTTP tool-start observed before independent handler barrier releases |
| F reconnect and interrupted recovery | PASS | PostgreSQL process/session loss, owned recovery, web reload and native restart; external-operation fencing remains separate |
| G cancellation and external-effect honesty | PASS | Read barrier, streaming SDK close and no-next-model checks; no rollback claim |
| H durable cumulative allowance | PASS | Actual PostgreSQL resumes, physical retry/fallback and native-summary checks |
| I reservation/concurrency/settlement | PASS | Independent PostgreSQL processes, duplicate settle, generation, overrun and uncertain usage |
| J evaluation harness; live separate | PASS | Harness integrity only; live quality NOT_RUN |
| K P1 experience/model gateway | PASS | Gateway contracts, first-use UI and existing controlled journeys; actual handler progress is separate from policy/provider evidence |
| L R1.1/R1.2 compatibility | PASS | Fresh PostgreSQL migrations, identity, current authorization, tenant fences and scoped restore/revocation cases; broader restore gate retained |
| M shared web/native compatibility | PASS | Next.js/Vite/offline Rust builds and actual packaged Windows journey; native OIDC/signing remain open |
| N final verification/evidence integrity | PASS | Fresh 586-case final-source execution, reconciled UI results, actual exits/hashes and retained original failures/warning |
| O architecture/release traceability | PASS | ADR-030 and roadmap retained; independent review remains open |

## Local commits

1. `4f0471bf25b41dddcf6015335f98e325d3378655` — P2-A typed progressive disclosure.
2. `d434f51a907f736663eaebb38dfa88d5c2f04872` — P2-B observable events/cancellation.
3. `80de4d590b677f894e3c546046606de6cdbcbbb0` — P2-C durable allowances, context integration and evaluation preparation.
4. `f9821704284683058dca706de603649383df2adb` — preserve revoked connector denial contracts, qualify current browser/native fixtures and correct historical runtime status wording; final implementation freeze.

No remote is configured by this work; no remote push or live deployment was performed. Live model calls, live provider writes, cloud spending, host installations and new persistent services remain outside this execution. Database tests reused the existing dedicated PostgreSQL container with disposable owned databases, alongside the controlled loopback/native fixtures described above. Final cleanup found **zero owned test databases** and **zero listeners on the owned test ports**; the dedicated container is stopped (384 MiB / one CPU configuration retained). Capture validation and implementation-freeze records confirm the verified source revision. Independent architecture/security review remains pending.

## External gates retained

- Live OIDC and native OIDC.
- Managed key protection and credential broker recovery.
- Provider token refresh and genuine account consent.
- Live-model conformance and agent-quality measurements.
- Platform-managed model entitlement and commercial billing.
- Mage stale-dispatch recovery and external-operation fencing.
- Hardened hosted execution.
- Private artifact storage.
- Restore-time authorization reconciliation.
- Full-system disaster recovery.
- Reproducible normal dependency-fetch image build.
- Complete release-candidate regression.
- Hosted CI.
- Signed desktop distribution.
- Exposed DeepSeek credential rotation confirmation.
- Authorized private Git destination.
- OpenTelemetry, Prometheus and Grafana qualification.
- Independent security and architecture review.
- Commercial operational readiness.

P3 is not started. Recommended entry, following P2 local acceptance and explicit authorization: one complete account-first GitHub authorization/resource journey with current grants, credential recovery and independent read evidence. P4 then requires an explicitly authorized real-model evaluation budget. Neither phase is automatically authorized by local P2 fixtures.
