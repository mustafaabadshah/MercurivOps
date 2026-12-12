# Architecture v4 recommendation

Approve direction B for owner review. Keep broad engineering capabilities as callable tools with model-selected strategy, optional planning/delegation and deterministic policy. The shared UI, Deep Agents, native adapters, scoped handles and independent readback warrant reuse.

```mermaid
flowchart LR
 User[Web or signed desktop] --> Edge[TLS and request limits]
 Edge --> Control[Modular control plane and OIDC boundary]
 Control --> DB[(PostgreSQL app records and scoped checkpoints)]
 Control --> Grant[Canonical grant decision]
 Control --> Budget[Durable run reservations]
 Grant --> Broker[Scoped broker and managed key protection]
 DB --> Dispatch[Fenced durable job dispatch]
 Dispatch --> Worker[Qualified isolated execution]
 Worker --> Provider[Authorized provider resources]
 Worker --> Evidence[Independent verification and private artifacts]
 Evidence --> DB
 Control --> Telemetry[OpenTelemetry to Prometheus and Grafana]
 Worker --> Telemetry
 Device[Governed Local Agent on customer machine] --> Control
```

This is a proposed deployment/trust-boundary diagram. Control plane authenticates principal and deterministic resource authority. Agent content is untrusted at the tool boundary. Worker identity, network egress, broker resolution and customer device are distinct trust boundaries. OIDC vendor, KMS vendor, object storage, geography and host remain undecided.

Retain modular monolith, account-first connectors, current workspace and Tauri, optional Mage under ADR-026, and telemetry commitment under ADR-027. Qualify PostgreSQL saver before replacing the current saver. Converge operations gradually through compatibility contracts. Defer Redis, Temporal, pgvector, cluster hosting and IDE until measured needs justify them. First external write requires live staging approval/resource binding, readback and lost-response recovery.

Owner decisions remain pilot audience, read-only beta value, desktop distribution, fallback policy, budget payer, residency/retention, identity/key/storage/hosting vendors, staging accounts and operational ownership. Default to restricted capabilities, explicit model choice and unavailable external writes while these are unresolved.
