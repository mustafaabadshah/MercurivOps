# Architecture v4 candidate decision record

Proposed logical architecture for option B. These interfaces are candidate boundaries.

```mermaid
flowchart LR
 Client[Shared workspace] --> Identity[Account and workspace authority]
 Identity --> Chat[Conversation and run service]
 Chat --> Agent[Adaptive agent with bounded tools]
 Agent --> Cap[Capability and grant authority]
 Cap --> Read[Scoped read adapter]
 Cap --> Proposal[Exact proposal and human review]
 Proposal --> Ledger[Operation ledger and dispatcher]
 Ledger --> Worker[Isolated scoped worker]
 Worker --> Verify[Independent verification]
 Verify --> Evidence[Evidence and artifact repository]
 Evidence --> Chat
 Chat --> Usage[Usage reservations and settlement]
```

| Approach | Security and reliability | UX, migration and development cost | Performance, operations and extensibility |
|---|---|---|---|
| A. Incremental hardening | Strengthens individual routes, leaves duplicate authority | Quickest isolated fixes, low immediate disruption | Simple deployment, increasing per-provider maintenance |
| B. Targeted consolidation **recommended** | Unifies grant, budget, dispatch and evidence contracts while retaining proven checks | Reuses clients and governed workflows; requires parity tests and staged migrations | Modular monolith, independent workers, measure bottlenecks before splitting |
| C. Major restructuring | Could strengthen isolation, initially loses existing behavioral assurance | Longer route/client compatibility period and greater beta risk | Potential scale benefits unmeasured; additional operational boundaries |
| D. Rewrite | Requires proving every trust boundary again | Greatest cost, lost recovery evidence, slowest private beta | Performance and extensibility speculative |

| Proposed component | Recommendation | Decision evidence or prerequisite |
|---|---|---|
| Modular monolith | ACCEPT | 305 main-router endpoints share identity and DB dependencies; move business logic behind modules |
| Deep Agents and LangGraph | MODIFY | Retain supervisor, reconcile direct streaming and graph budgets, preserve local evidence mode visibly |
| Account, connection, grant and operation authorities | ACCEPT | Distinguish owned identity, delegated resource, approved intent and worker execution |
| Governed capability gateway | MODIFY | Preserve typed reads and digest-bound mutations, migrate provider-specific routes incrementally |
| Separate workers | ACCEPT | Conditional claims and external readback already exercised on a controlled path |
| Hosted sandbox | NEEDS_EVIDENCE | Choose hardened runtime after isolation and resource tests |
| PostgreSQL | ACCEPT as target | Rehearse upgrades, concurrent claims and checkpoint migration on actual PostgreSQL |
| Private object storage | ACCEPT as target | Bind artifacts to immutable digests, tenant ACLs, retention and restore |
| Production OIDC | ACCEPT protocol; vendor NEEDS_EVIDENCE | Recoverability, subject linking, pricing model, residency and operating burden |
| Broker and KMS | MODIFY | Keep owner-bound handles; replace shared file key distribution for production |
| OTel, Prometheus, Grafana | ACCEPT | ADR-027, staging trace and alert drill required |
| Redis, pgvector, Temporal, Kubernetes hosting, IDE | DEFER | Introduce only for measured caching, retrieval, orchestration, scheduling or customer needs |
| Service per provider and wholesale rewrite | REJECT for initial beta | Existing shared contracts and integration evidence justify reuse |

Architecture and security owner reviews are pending. ACCEPT is a recommendation for discussion.
