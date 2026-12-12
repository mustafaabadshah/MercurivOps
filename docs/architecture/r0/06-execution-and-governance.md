# Execution and governance

```mermaid
flowchart LR
 Draft --> Exact[Immutable intent and resource]
 Exact --> Review[Trusted actor approval]
 Review --> Queue[Persist scoped operation]
 Queue --> Claim[Worker conditional claim]
 Claim --> Auth[Reload ownership, grant, secret version and policy]
 Auth --> Dispatch
 Dispatch --> Readback[Independent provider observation]
 Readback --> Receipt
 Dispatch --> Uncertain[Reconciliation required]
 Uncertain --> Readback
```

Mage is the clearest trace. foundation/app.py:9773–10018 exposes preparation, approval, execute and enqueue routes. foundation/v3/mage_worker.py:137–195 persists a job, conditionally changes QUEUED to DISPATCHING and reloads proposal, approval and connection ownership. Lines 195–326 handle previous receipts, externally observed run identity and finalization. A controlled native journey verifies the worker, reload and revoke. Do not infer that every connector has the same recovery semantics. For example, GitHub and Jenkins have separate approve/execute handlers and tables. A committed claim followed by process loss before a provider ID is persisted deserves an explicit stale-claim recovery policy. Confirm by failure injection; no duplicate dispatch was observed in R0.

Local Agent enrolls, receives device/directory grants, checks pre-intent, applies bounded operations and reconciles in services/local_agent/agent.py:97–180,302–525. services/local_agent/terminal_exec.py:45 onward validates requests, limits output and scrubs inherited environment. Filesystem grants and separate processes reduce authority. They do not establish hostile tenant isolation on a shared host. Before hosting customer code require ephemeral per-job isolation, read-only base, resource/time limits, scoped egress and short-lived credentials; compare sandboxed runtimes with microVMs using a reviewed benign isolation suite. Keep user-operated devices opt-in and revocable.

ConnectorGateway authorizes registered reads, validates schemas, checks grants, filters output and revalidates after use. Patch and MCP mutation methods bind digest, deadline, permission and control state (connector_gateway.py:24–100). MCP mutation currently evaluates a local.workspace.patch policy action; future distinct capabilities need their own policy identity. Quarantine unreviewed tools, pin transport/manifest identity, validate resolved network destinations on redirects, bound payload size and treat tool descriptions/results as untrusted. Capability admission, discovery and dispatch must each enforce tenant policy. Live custom remote transport safety and network-level egress are unverified.

Prefer a database job table with conditional claims, leases, heartbeat, fencing, deadlines, cancellation before dispatch and reconciliation after ambiguity. Measure lease expiry, backlog age and double-dispatch before selecting a queue. A dedicated queue may improve throughput but cannot provide external idempotency. Consider Temporal only for demonstrated durable multi-step compensation needs.

**Provider divergence.** Azure mutation discovery at foundation/v3/azure_mutations.py:241–259 explicitly selects expired DISPATCH_INTENT/OBSERVING/RECONCILIATION_REQUIRED leases. Dispatch at 277–312 records a 90-second lease and validates reservation ownership before the provider call. Reconciliation at 331–397 observes the resource and releases on a verified outcome. By comparison, Mage's pending scan selects QUEUED or RECONCILIATION_REQUIRED (mage_worker.py:130–136), while its claim commits DISPATCHING. A stale Mage claim needs an independently demonstrated recovery path. Adopt a common state-transition contract, retaining separate provider observation methods.
