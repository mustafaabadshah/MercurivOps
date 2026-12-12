# Proposed logical and deployment design

All nodes below are a recommendation, not an implemented architecture migration. Existing qualified foundations are retained.

```mermaid
flowchart TB
 Client[Shared web/native workspace] --> Contract[Conversation / run / review / artifact API]
 Contract --> Identity[Existing principal and current tenant authority]
 Contract --> Context[Authorized project and conversation context]
 Context --> Harness[Maintained Deep Agents harness]
 Harness --> Skills[Proposed trusted versioned guidance]
 Harness --> Discovery[Proposed relevant capability disclosure]
 Discovery --> Gateway[Existing deterministic policy and bounded tool invocation]
 Gateway --> Reads[Typed read adapters]
 Gateway --> Draft[Isolated draft and validation tools]
 Gateway --> Execution[Durable exact-approved operations]
 Execution --> Worker[Scoped operation workers]
 Worker --> Providers[External provider / Local Agent]
 Providers --> Evidence[Independent observation and receipts]
 Harness --> Events[Proposed truthful versioned events]
 Evidence --> Events
 Events --> Client
```

The application-facing protocol should describe actual work: message delta, source acquired, tool started/completed/failed, artifact created, approval required, operation queued/dispatched, observation recorded, outcome verified/unknown, run paused/completed. Avoid exporting hidden reasoning. Each event has stable scope/sequence and restart semantics. A transport disconnect does not establish operation cancellation or undo an external effect.

```mermaid
flowchart LR
 Browser[Browser / optional shared desktop] --> Web[Web frontend]
 Browser --> API[API control plane]
 API --> PG[(Managed PostgreSQL)]
 API --> Agent[Agent execution in API initially or separate worker when justified]
 Agent --> PG
 API --> Ops[Scoped operation worker using same code image]
 Ops --> PG
 Ops --> KMS[Qualified managed key / credential service]
 Ops --> External[Authorized external API / Local Agent]
 Agent --> Artifacts[Private artifact storage]
 Agent -. optional after qualification .-> Sandbox[Managed or hardened hosted sandbox]
 API --> Telemetry[OpenTelemetry / Prometheus / Grafana]
 Agent --> Telemetry
 Ops --> Telemetry
```

Minimum pilot footprint: frontend, API, necessary scoped operation worker, PostgreSQL, private artifacts/keys, telemetry. Separate agent service only when cancellation/concurrency/resource isolation measurements justify it; do not add a queue to avoid defining transaction ownership. Hosted sandbox can remain unavailable while qualified read/draft/local workflows serve the pilot. Ordinary hosted subprocess/container remains trusted-development scope.

Use existing durable database coordination initially; maintain request/run/conversation/operation/attempt correlation. OpenTelemetry, Prometheus and Grafana are required platform capabilities, distinct from a future customer Grafana connector. P0 found no complete end-to-end platform telemetry qualification. Dashboard/catalog presence does not establish instrumentation. Define error/latency, queue age, stuck claim, denied invocation, unknown outcome and budget consumption signals with alert/runbook ownership.

No capacity, availability, RPO/RTO or cost target is claimed achieved. Load profiles and operating ownership must precede scale claims. Keep Redis, Temporal, vector database and Kubernetes hosting deferred unless measured need exceeds current contracts. Region, vendor, retention and spend are owner decisions.
