# Permission matrix

Target policy for the first vertical slice. Confirm GitHub endpoint-specific permissions and repository eligibility in M03 before granting live access.

| Principal | Action and scope | Approval | Credential or grant | Audit event |
| --- | --- | --- | --- | --- |
| Workspace viewer | Read authorized repositories, plans and results | Membership and repository grant | Authenticated session | Resource access |
| Engineer | Request analysis or propose plan for authorized repo | Membership and repository grant | Authenticated session | Plan revision created |
| Authorized approver | Approve immutable revision or high-risk step | Role, scope, policy and expiry | Authenticated session | Approval issued or denied |
| Organization admin | Connect installation and manage grants/policy | Admin authority and provider access | Authenticated session | Grant or policy changed |
| Agent and retrieval services | Read scoped index and plan evidence, propose actions | Request scope and tenant model policy | Workload identity and scoped retrieval grant | Retrieval or agent proposal |
| GitHub indexing worker | Read tree and repository metadata | Repository grant | Short-lived installation token with Contents read | Repository index published |
| GitHub Actions reader | Inspect workflows and runs | Repository grant | Short-lived installation token with Actions read | Actions evidence collected |
| GitHub security reader | Inspect open secret alert metadata | Repository grant and eligibility | Short-lived installation token with Secret scanning alerts read | Alert metadata inspected |
| Execution worker | Create branch, workflow patch and PR | Approved revision and repository grant | Short-lived installation token with required Contents, Workflows and Pull requests writes | Branch, workflow or PR mutation |
| Execution worker | Dispatch configured workflow | Approved exact workflow and ref; step approval when risk requires | Short-lived installation token with Actions write | Dispatch attempted and observed |
| Independent verifier | Verify PR head and run outcome | Plan scope | Separate read-only installation scope | Verification evidence recorded |
| Cloud worker | Apply approved environment mutation | Plan and high-risk approval under policy | Short-lived federated cloud identity | Cloud change attempted and observed |

The prototype uses `GITHUB_TOKEN` from its process environment. It checks local request origin/session and stages a fixed workflow/ref. Phase 1 (`foundation/`) enforces workspace/organization membership and owner-only configuration locally; full role matrix, OPA policy evaluation, and production controls remain future work.

## Risk classification matrix

| Level | Example | Default behavior |
| --- | --- | --- |
| R0 — Read-only | Inspect repository or retrieve logs | Automatically allowed when authorized |
| R1 — Isolated | Modify sandbox files or run unit tests | Allowed within workspace policy |
| R2 — External reversible | Create branch or pull request | Approved plan required |
| R3 — Sensitive | Change secrets, merge PR, provision resources | Separate explicit approval |
| R4 — Critical | Production deployment, IAM changes, database migration | Strong approval and additional controls |
| R5 — Destructive | Delete repository, destroy database, force push | Blocked by default |

## User role matrix

| Role | Chat/read | Execute plans | Approve production | Manage policies |
| --- | --- | --- | --- | --- |
| Viewer | Yes | No | No | No |
| Developer | Yes | Scoped | No by default | No |
| Maintainer | Yes | Yes | Configurable | No |
| DevOps engineer | Yes | Yes | Configurable | Scoped |
| Security engineer | Yes | Security scope | Security scope | Scoped |
| Administrator | Yes | Yes | Configurable | Yes |
| Organization owner | Yes | Yes | Configurable | Yes |

## Mandatory P0 Guardrails (v2.0)

| Control | Enforcement |
| --- | --- |
| Least privilege | Agent-specific capabilities and temporary scoped credentials |
| Git-first changes | Infrastructure and Kubernetes changes through Git and PRs |
| Production restrictions | Production and destructive changes never exceed `L2` |
| Dry-run first | Every mutating tool provides a non-mutating preview |
| Blast-radius limits | Maximum resources, replicas, files, and spending affected |
| Prompt-injection protection | External content is data, never operational authority |
| Execution budgets | Maximum steps, retries, tokens, cost, and duration |
| Kill switch | Immediately block new agent actions and revoke tool access |
| Safe mode | Restrict the entire system to read-only (`L0`/`R0`) capabilities |
| Audit trail | Tamper-evident record of request, decision, approval, action, and verification |

## Global Kill Switch States

| State | Repo Read | Repo Writes / PRs | Infra Mutations | Scheduled Automations | Audit Access |
| --- | --- | --- | --- | --- | --- |
| **Normal** | Allowed | Policy + L2/L3 | GitOps + L2 | Policy-bounded | Available |
| **Safe Mode** | Allowed | Blocked | Blocked | Paused | Available |
| **Emergency Halt** | Blocked for agents | Blocked | Blocked & credentials revoked | Suspended | Available |
