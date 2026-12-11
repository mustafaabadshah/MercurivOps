# MercurivOps M40.5 execution report

**Verdict** — `M40_5_LOCAL_AGENT_MUTATION_MULTIPROCESS_VERIFIED`. M40.6 can begin with the remaining connector SDK and frontend parity work.

## Implementation

The Local Agent patch starts as a durable `PENDING` proposal in the existing operation table. The canonical digest binds exact edits and base hashes, actor, workspace, project when present, device, directory grant and revision, capability version, prepared source snapshot, target execution workspace, idempotency key, limits, and deadline. Approval rechecks current permissions through the shared connector gateway and atomically advances the proposal to `QUEUED`. A repeated approval returns the established record. A conflicting proposal under the same idempotency key receives HTTP 409.

Heartbeat claims the operation once and checks approval, deadline, grant, and policy again. The Local Agent restores the disposable execution copy under its original grant and local root consent, records the expected effect before writing, checks the deadline before each write, and reads back target and original-file hashes. The control plane requires matching verification before accepting success. The test independently checked source preservation and read the actual resulting diff.

An expired in-flight patch is surfaced as requiring reconciliation. A fresh worker inspects the persisted journal and actual files. Tests exercised interruption before writes, after one of two writes, and after both writes. The resulting states were failed with verified no effect, reconciliation required with a partial effect, and succeeded with the expected full effect. A restarted control plane read each recorded terminal outcome.

## Scope and remaining work

This milestone governs `local-agent.workspace.patch` in disposable copies. Existing workspace preparation and command execution retain their separate contracts. Per-file replacement can leave partial effects, which are retained for reconciliation. A dispatched patch can outlive revocation. Its worker can still post existing evidence while the device credential is valid. Recovery from an unavailable or expired device can require operator review.

PostgreSQL, production isolation, SDK extensibility, and full frontend parity remain open. Commercial and internship coverage retain their existing accounting. M41 remains closed.

## Verification

The FastAPI server and Local Agent patch executor ran in separate processes. The fixture initially failed a test, patched the copy, passed the test, and verified the original directory independently. The full backend regression collected 121 tests, passed 120, and skipped the PostgreSQL test because its URL was unavailable. Ruff, Python dependency and prototype syntax checks, TypeScript, and the Next.js production build passed. Three fixture and two FastAPI Edge tests passed. The integration runner passed in a fresh shell after its initial backend readiness timeout.

See the [captured mutation and diff](../../artifacts/m40_5/local_patch.json), [baseline](../../artifacts/m40_5/baseline.json), and [verification evidence](../../artifacts/m40_5/evidence.json).
