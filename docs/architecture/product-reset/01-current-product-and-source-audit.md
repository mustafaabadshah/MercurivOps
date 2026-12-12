# Current product and source audit

Baseline: clean `codex/product-recovery`, `2c5f07f458b40bfb00e6cc5d19f8eadbf4a86b0e`. P0 changed review documents and isolated diagnostic scripts only. [Measurements](evidence/source-measurements.json) are source/definition measurements, not live model performance.

| Surface | Actual implementation / evidence |
|---|---|
| Prototype | `server.py` and `web/app.js` retained; no startup changes |
| Shared product | One Next.js `app/page.tsx` renders WorkspaceApp; Tauri imports that same component |
| Navigation | Query-state views: chat, repositories/Projects, integrations/Discover, connectors/Connected, history/Search chats, knowledge, plans/Executions, operations/Automations, settings |
| API | FastAPI `foundation/app.py`: 12,678 lines, 307 literal route decorators. Historical inventory totals 321 including identity/account modules; computed decorators are excluded |
| Persistence | `foundation/store.py`: 1,288 lines, 87 classes including Base. This is not a count of 87 deployed tables. Alembic revision r12_001; maintained PostgreSQL graph saver |
| Runtime | `agent_runtime/runtime.py` builds Deep Agents; tool_adapter.py contains 1,797 lines and 59 unconditional tool definitions in an empty synthetic context |
| Domain code | 73 Python modules in foundation/v3, including typed connectors, deterministic generation/ranking and provider mutations |
| Workers | Operator-configured cloud/Mage/Local worker CLI; current actor/workspace/provider scope; provider-specific durable operation authorities |
| Native | Shared UI, memory-only bearer transport, restricted bridge/provider authorization opener; Local Agent is a separate boundary |
| Dependencies | Installed Deep Agents 0.7.44, LangGraph 1.2.25, checkpoint 4.3.2, PostgreSQL saver 3.3.0, SQLAlchemy 2.0.58, Alembic 1.20.1, Psycopg 3.3.9, PyJWT 2.15.1. No upgrades |

```mermaid
flowchart TB
 Web[Existing Next.js WorkspaceApp] --> API[Existing FastAPI control plane]
 Native[Existing Tauri shared WorkspaceApp] --> API
 API --> Direct[Direct stream_model path]
 API --> Harness[Deep Agents / LangGraph]
 Harness --> Tools[59 baseline application tools plus conditional provider tools]
 Tools --> Engines[Deterministic v3 engines and connector gateways]
 API --> DB[(Application PostgreSQL and scoped graph saver in production)]
 API --> Queue[Provider-specific durable operation records]
 Queue --> Worker[Scoped independent operation workers]
 Worker --> External[Provider APIs / Local Agent]
 External --> Receipt[Independent observations and receipts]
```

Authority resides in current identity/membership/grant records, exact approval and domain checks, not in prompts or capability descriptions. Existing v3 modules are not all separate deployed services. No evidence supports introducing microservices merely to match their names.

Documentation drift is real: SYSTEM_ARCHITECTURE.md still describes proposed Temporal/OPA/Kubernetes topology; ADR-028 explicitly defers these. PRD still prominently frames internship roles/modes. These are competing descriptions, not evidence that Temporal is running. Proposed current-document consolidation should preserve historical originals and clearly identify ADR-028/029 plus R1.1/R1.2 as current qualified boundaries.

Evidence labels throughout: SOURCE_VERIFIED (code), LOCALLY_VERIFIED (actual local application), CONTROLLED_VERIFIED (controlled historical tests), LIVE_VERIFIED (none in P0), HYPOTHESIS (proposal), NOT_VERIFIED (unestablished). See [source anchors](source-evidence.md).
