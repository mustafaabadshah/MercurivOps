# R0 commercial architecture review

**Recommendation: consolidate the existing control plane around one customer journey.** A developer can connect an account, select a repository, ask a question, review a proposal and recover evidence. Different portions of that journey have controlled integration evidence. No single production customer journey has been demonstrated.

The shared workspace, authorization checks and independently verified worker receipts justify preserving the implementation. Three boundaries prevent opening it to customer workloads today: durable state spans multiple stores, authorization and execution logic varies by provider, and host isolation and recovery are unqualified. A successful provider callback in a controlled test does not establish that production consent, refresh and revocation work with registered accounts.

Start with invited teams investigating a GitHub repository and reviewing a proposed change. Enable an external write only after its exact resource, approval, worker, independent readback and uncertain-outcome recovery pass in staging. Keep hosted arbitrary code outside that pilot.

[Gate decisions](12-verification-and-open-gates.md) · [Owner decisions](13-r0-final-report.md) · [Finding register](findings.json)
