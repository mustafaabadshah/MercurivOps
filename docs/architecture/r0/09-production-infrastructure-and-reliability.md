# Production topology and reliability

Current compose.yaml defines PostgreSQL with health check and an API on loopback. Dockerfile.api, phase1.yml and m32-integration.yml provide build/CI inputs. The packaged native build and static Next build have local evidence. The checked-in Compose stack does not describe the complete multi-tenant deployment. /health, /ready and /health/runtime plus X-Request-ID exist in foundation/app.py:932–940,1013–1048. ADR-027 records required platform observability. Customer Grafana discovery is planned and separate.

```mermaid
flowchart LR
 C[Web and signed desktop] --> Edge[TLS edge and limits]
 Edge --> API[Stateless control plane]
 API --> PG[(Managed PostgreSQL)]
 API --> Obj[(Private object storage)]
 API --> Vault[Broker with KMS]
 PG --> W[Separate isolated execution pool]
 W --> Vault
 W --> Egress[Allowlisted providers]
 API --> Telemetry[OTel collector]
 W --> Telemetry
 Telemetry --> Metric[Prometheus and Grafana]
```

**Candidate only.** Managed application hosting simplifies web and API rollout if it supports long-lived SSE and private networking. A VM/container deployment allows tailored workers but makes patching, backups and node recovery operator duties. Managed containers suit independently scaled workers with task identities and resource controls. Cluster orchestration adds scheduling flexibility and operational overhead. Defer Kubernetes hosting until measured isolation or throughput requirements justify it. Separate development, staging and production accounts, keys, DBs, artifact stores and provider registrations. Prove migration, restore, rollback and deletion replay in staging.

| Planning scenario, active customers | Likely constraint | Evidence to collect before scaling |
|---|---|---|
| 10 | Provider consent, synchronous calls, first useful response | Trace a complete journey; record DB wait, model wait, stream opening and independent readback |
| 100 | Concurrent streams, exhausted DB pools, provider rate limits | Mixed read/write soak, request cancellation, worker retry and tenant fairness |
| 1,000 | Queue age, worker availability, checkpoint contention | Multiple API/worker replicas, connection pool sizing, stale leases, restore and noisy tenant tests |
| 10,000 | Per-tenant isolation, partition growth, retention cost | Load by tenant distribution and message size, hot-key analysis, SLO burn and disaster recovery |

These are planning scenarios, with no measured capacity implied. Candidate private-beta objectives: monthly API availability 99.5%, p95 interactive non-model reads under 750 ms, p95 stream acknowledgement under 2 s, 99% of accepted operations reaching verified or explicitly uncertain within the operation deadline, recovery within 4 hours and at most 15 minutes of committed data loss. Establish baselines and obtain owner approval first. Separately measure first substantive output and rate of uncertain outcomes so a quick acknowledgement cannot hide slow work.

Propagate request, run and operation correlation through DB handoff. Measure queue depth/age, claim delays, approval waits, external timeouts, failures, denied authority, uncertain outcomes, model usage, DB pool saturation and customer journey availability. Use bounded labels for provider, operation family, outcome class and environment. Keep tenant IDs in restricted audit records, redact prompts/secrets and exclude callback query strings. Alert on queue age, stalled dispatch, elevated uncertain outcomes and recovery failure. Test retry backoff, breaker behavior, shutdown and disconnect cancellation under controlled concurrency.
