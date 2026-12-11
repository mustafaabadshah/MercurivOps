# Trust boundaries

```mermaid
flowchart LR
    U[User] --> API[Control API]
    GH[GitHub webhook] --> IN[Authenticated inbox]
    IN --> API
    API --> D[(Tenant data and retrieval)]
    API --> AG[Agent]
    AG --> MG[Model gateway]
    MG --> M[Model provider]
    API --> P[Policy decision]
    API --> T[Temporal]
    T --> W[Worker and tool gateway]
    W --> P
    W --> K[Credential broker]
    W --> S[Isolated sandbox]
    W --> GHAPI[GitHub or cloud API]
    S --> A[(Artifacts)]
    W --> O[Redacted telemetry]
```

| Crossing | Allowed data and control |
| --- | --- |
| User to API | Authenticated requests; resolve membership and grant independently of payload |
| GitHub to inbox | Raw signed webhook body; validate HMAC, installation and delivery key before queueing |
| API to tenant data | Tenant and repository context; scoped queries and row policies |
| API/agent to model | Approved context and redacted evidence; tenant model policy and provenance, no write credentials |
| API/worker to policy | Trusted actor and target attributes; deterministic decision with policy version |
| API to Temporal to worker | Scoped IDs and digests; worker reloads authoritative state and authorization |
| Worker to credential broker/provider | Approved tool scope and exact resource; short-lived credentials, redacted audit evidence |
| Worker to sandbox | Pinned inputs and least-privilege job identity; scoped filesystem, time, resource and network limits |
| Sandbox to artifacts | Approved paths and outputs; tenant keys, checksum and access policy |
| Services to telemetry | Correlation IDs and redacted metadata; restrict raw payloads and credentials |

The current prototype binds to loopback and uses a single local credential and SQLite history. Target tenant, model, worker and sandbox boundaries require implementation and testing.
