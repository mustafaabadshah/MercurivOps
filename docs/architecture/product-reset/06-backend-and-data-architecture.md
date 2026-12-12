# Backend and data boundaries

Use a consolidated modular monolith plus separately scoped workers. Current process boundaries are justified by execution authority, not by provider names. The 12,678-line create_app module combines routing, SQL, credential resolution, engine construction and worker closures; extracting a route without its service/authority contract would merely redistribute coupling.

Proposed internal boundaries (no directory move authorized): identity owns principal and lifecycle; workspace owns context/history; connections owns account/grant metadata; agent owns conversation/run adaptation; execution owns approvals/attempts/receipts; platform owns configuration, persistence, usage and telemetry. Provider adapters remain plugins to these boundaries. Keep application and graph-saver transactions explicitly reconciled, not assumed atomic.

| Option | Assessment |
|---|---|
| Existing monolith with stable API | Lowest migration risk, but growing change coupling |
| Stronger modular monolith | Recommended; service ownership and typed ports, same public routes |
| Separate agent process | Later if long-lived cancellation/latency/isolation measurements justify it; durable scope and lease required first |
| Worker/event architecture | Already partly present via durable operations; strengthen attempts/observations without adding a message broker by default |
| Managed harness | Candidate behind same authority contract; introduces external data/retention/billing dependency |
| Microservices/full rewrite | No measured scaling or organizational need; high migration cost |

Provider proposal/operation tables duplicate common metadata, but cannot simply merge because resource identity, approval and unknown-outcome semantics differ. First define a common read projection and attempt envelope over existing records. Migrate one adapter with dual-read consistency checks, preserve IDs, and only later consider additive table convergence. No destructive migration or competing write authority.

Target product-facing API concerns: conversations/messages, runs/events, approval review, accounts/resources, artifacts, operations/evidence. Version events with run/conversation/operation IDs, sequence, timestamps and explicit event types. These are proposed contracts, not a new parallel protocol service. Existing APIs/SDKs remain behind compatibility adapters until actual callers migrate.

Keep PostgreSQL and Alembic; do not introduce Redis, vector DB or Temporal without a demonstrated bottleneck or missing semantic. Existing search/indexing should be evaluated on grounded retrieval tasks first. Data export/deletion, private artifacts and restore reconciliation stay release gates. Integer epoch timestamps need an additive capacity review: PostgreSQL Integer cannot represent arbitrary future epochs. The R1.2 fixture correction did not qualify a long-term time schema.

No dead endpoint has been proved unused merely because it has an old milestone name. Identify frontend, SDK, worker and test callers before removal. Measure extraction success by fewer cross-boundary imports and duplicated authority decisions, not line count alone.
