# Security and execution review

R1.2 materially consolidated identity and current membership/grant authority. It did not replace every domain guard. Current base membership, connection provenance, exact resource identity, approval digest and provider-side verification are complementary. Repeated ad hoc interpretation of those facts is the consolidation target; deleting checks is not.

```mermaid
flowchart LR
 Credential[Platform session / API / device credential] --> Principal[Current canonical principal]
 Principal --> Tenant[Active account and dual membership]
 Tenant --> Grant[Current owner / bounded grant / parent]
 Grant --> Policy[Capability and exact resource policy]
 Policy --> Approval[Immutable human approval when required]
 Approval --> Worker[Scoped worker or device]
 Worker --> Broker[Execution-only credential reference]
 Worker --> Observe[Independent outcome evidence]
```

Preserve issuer+subject mapping with no email auto-link, recent authentication, unlink-final-method protection, current membership, session invalidation and native memory-only credentials. A production OIDC provider should own generic recovery/MFA/identity lifecycle; MercurivOps must retain product resource authority. Live issuer, account recovery and native OIDC qualification are still open. No new cross-tenant exploit was established by P0.

Broker production absence fails closed, which is good containment. A configured encrypted local file is not managed KMS, short-lived provider identity or recovery certification. Evaluate official provider SDKs and a maintained token broker before extending a universal OAuth system. Prevent app/model code from resolving provider write secrets; minimize each worker's database, network and credential privileges. WorkerScope is a software scope, not OS/process hostile-code isolation.

```mermaid
stateDiagram-v2
 [*] --> Proposed
 Proposed --> Approved: exact content/resource and current approver
 Approved --> Queued: durable operation
 Queued --> Claimed: proposed lease and attempt fence
 Claimed --> DispatchIntent: record before send
 DispatchIntent --> Observing
 DispatchIntent --> Unknown: crash or lost reply
 Unknown --> Reconciling: read independently, do not blindly retry
 Observing --> Verified
 Observing --> Failed
 Reconciling --> Verified
 Reconciling --> ManualReview
 Queued --> Canceled
```

This lifecycle is a proposed shared contract. Existing provider states are not all equivalent. Mage's committed DISPATCHING crash gap remains High; R0.1 reproduced the orphan scan omission. An operation fence cannot prevent an external write unless the provider honors a corresponding condition/idempotency primitive. Never claim universal exactly-once execution.

Execution choices:

| Boundary | Recommendation and missing verification |
|---|---|
| Provider API | Typed narrow adapters with explicit consent, dispatch/readback identities and provider-specific recovery |
| Hosted customer code | Adopt/evaluate managed sandbox or hardened runtime; ordinary subprocess/container alone is not hostile multi-tenant isolation |
| Local Agent | Retain pairing/device identity, realpath containment, expiring directory/command grants, exact review and revoke. Qualify install/update/platform support before customer reliance |
| Internal platform | Trusted process only; never provide unrestricted API-host shell to the model |

[gVisor](https://gvisor.dev/docs/) and [Firecracker](https://firecracker-microvm.github.io/) provide different isolation mechanisms with compatibility and operational costs. [E2B](https://docs.e2b.dev/) is a managed candidate, not an automatic security endorsement. Compare egress, secret injection, resource/time limits, teardown, artifact retention, regional processing and incident ownership before adoption. No vendor was registered or sandbox launched.

Restore contract proposal: quarantine restored control plane; disable dispatch and provider credentials; identify snapshot epoch; invalidate/revalidate sessions with IdP; replay newer revocation ledger from independent durable authority or require owner reauthorization; reconcile grants/account scopes; verify uncertain operations read-only; release dispatch only after recorded security sign-off. PostgreSQL restore alone cannot know post-snapshot revocations. This contract is unimplemented and full-system DR remains open.
