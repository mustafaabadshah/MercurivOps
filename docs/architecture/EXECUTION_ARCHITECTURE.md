# Execution architecture

Status: proposed M00 contract, pending review.

| Contract | Required fields and invariants |
| --- | --- |
| ExecutionPlan | tenant, workspace, repository, plan ID, immutable revision, canonical SHA-256 digest, base commit, objective, risk, steps, estimated spend, verification criteria |
| ExecutionStep | step ID, registered tool/version, typed arguments, exact provider target, dependencies, required scopes, risk and approval class, expected result, timeout and rollback references |
| Approval | tenant, plan ID/revision/digest, actor, role, scope, approved targets, optional step ID, policy version, timestamps and expiry |
| ToolInvocation | invocation and correlation IDs, plan/step refs, principal, target, argument digest, credential reference, attempt number, idempotency key |
| ProviderResult | invocation, external identifiers, outcome class, retry metadata, observed timestamp, sanitized response or artifact reference |
| VerificationEvidence | verifier identity, invocation/plan refs, observed target and revision, check criteria, pass/fail/unknown, timestamp, source link or artifact digest |
| AuditEvent | tenant, workspace, actor or service, action, object, policy decision, correlation ID, timestamp and sanitized evidence refs |

Collapse equivalent serialized plans to the same canonical digest with deterministic field ordering. Store state separately from immutable revisions. Approval is bound to the full payload and expires or is revoked under policy. Editing target, arguments, dependency edges, risk or verification creates a new revision requiring approval.

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Validating
    Validating --> AwaitingApproval
    Validating --> Failed
    AwaitingApproval --> Queued
    Queued --> Running
    Running --> AwaitingStepApproval
    AwaitingStepApproval --> Running
    Running --> Verifying
    Running --> Reconciling
    Reconciling --> Running
    Reconciling --> NeedsReview
    Verifying --> Succeeded
    Verifying --> Failed
    Verifying --> NeedsReview
    Running --> Failed
    Queued --> Cancelled
    Running --> CancelRequested
    CancelRequested --> Reconciling
    CancelRequested --> Cancelled
```

The API records drafts and validations. Governance transitions approved revisions to queued through a transaction and outbox. Temporal schedules eligible steps after dependency completion, applies resource locks by tenant and external target, and persists stable attempt IDs. Step states are pending, ready, waiting for approval, running, reconciling, verifying, succeeded, failed, skipped, or cancelled. A child only becomes ready when required parents are verified. Retryable reads and confirmed transient pre-write failures may back off. Known rejection fails the step. A timeout after possible acceptance is ambiguous and enters reconciliation.

Before every mutation, the execution gateway validates current membership, repository grant, capability, stored digest, approval and expiry, policy, exact target, credential scope and environment lock. Extra approval gates cover production deployment, privilege escalation and destructive changes. The worker resolves short-lived credentials outside the sandbox and grants only the explicitly brokered subset needed inside. Resource, egress and time limits apply to every sandbox.

For a PR, use the exact approved repository, expected base, branch identity and proposed commit. After a crash, reconcile by branch and PR head before retrying. Independently fetch the PR and its head SHA, then match the Actions run to the required head and workflow. For dispatch, an accepted provider response moves to verification. Record a run ID when provided, or reconcile by approved ref, workflow and correlation metadata when available. If matching is ambiguous, report needs review and avoid automatic redispatch.

Cancellation stops new work. Reconcile in-flight writes and preserve their audit trail. Rollback is an explicit plan with its own authorization when policy requires it. Plan success requires all mandatory checks to pass. A provider acceptance or sandbox exit code alone cannot verify the engineering outcome.
