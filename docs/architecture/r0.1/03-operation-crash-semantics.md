# Crash semantics and canonical operation lifecycle

R0-OPS-001. New diagnostic places an approved queued Mage operation into DISPATCHING, observes no provider effect, and independently checks normal and reconcile scans omit it. This is a deterministic stored crash-state reproduction. It does not emulate every OS termination window. The existing separate-process worker and lost-response tests provide complementary controlled evidence.

| Provider/path | Claim and lease | Dispatch, outcome and retry |
|---|---|---|
| Mage | QUEUED → DISPATCHING conditional update and commit. Recovery scans QUEUED or RECONCILIATION_REQUIRED | Run ID/readback when available. Lost response stays uncertain, avoids retrigger. Stale DISPATCHING recovery absent |
| Azure | ConnectorOperation claim records lease and resource reservation | Expired leases can enter observation/reconciliation, ownership and approval rechecked |
| GitHub | Dedicated proposal/operation, approval and execute handlers | Provider-specific readback. Universal fenced queue semantics unqualified |
| Generic patch/MCP | Digest/deadline/permission gate and dedicated operation/effect evidence | Device and MCP-specific verification, no universal provider exactly-once guarantee |

| Crash boundary | Available evidence / qualification |
|---|---|
| A before claim | Durable queued worker covered by existing process fixture |
| B after claim before dispatch | New Mage diagnostic reproduces orphan scan omission |
| C during dispatch request | Provider timeout/uncertainty logic exists, OS kill test NOT_RUN |
| D effect applied, reply lost | Existing Mage ambiguous fixture asserts one effect and no retry |
| E response received, receipt uncommitted | Process kill test NOT_RUN |
| F independent verification | Existing Mage reconciliation fixtures cover terminal success/failure, OS kill NOT_RUN |
| G reconciliation | Existing idempotent reconciliation fixture, OS kill NOT_RUN |
| H expired lease / simultaneous workers | Azure lease source traced; multi-process fencing qualification remains open |

## Proposed transitions

```mermaid
stateDiagram-v2
 [*] --> PROPOSED
 PROPOSED --> APPROVED: exact digest and current authority
 APPROVED --> QUEUED: durable operation
 QUEUED --> CLAIMED: compare and swap plus fence
 CLAIMED --> DISPATCH_INTENT: record attempt before send
 DISPATCH_INTENT --> VERIFYING: response or independent observation
 DISPATCH_INTENT --> UNKNOWN: crash or ambiguous result
 UNKNOWN --> RECONCILING: current read authority
 RECONCILING --> VERIFIED: independent effect evidence
 RECONCILING --> MANUAL_REVIEW: identity or outcome unresolved
 VERIFYING --> VERIFIED
 VERIFYING --> FAILED: independently known failure
 QUEUED --> CANCELED: before dispatch
 CLAIMED --> BLOCKED: expired approval or revoked grant
```

Each operation has stable tenant/project/resource identity, immutable proposal/approval digest, server-generated attempt ID, claim owner, monotonic fence, lease deadline, credential revision and evidence provenance. Conditional writes must match state and fence. A stale worker may submit observation evidence but cannot settle another attempt. Cancel before send requires an atomic transition. After dispatch intent, cancel records intent and requires reconciliation.

Use provider idempotency only when its documented operation supports it and the same identity/key is retained. GitHub workflow dispatch and Mage trigger need provider-specific reconciliation. Lack of a response is insufficient evidence to repeat an external mutation. Unresolved target identity, missing effect identity or expired read authority requires manual resolution. Preserve every original receipt and link corrected evidence.
