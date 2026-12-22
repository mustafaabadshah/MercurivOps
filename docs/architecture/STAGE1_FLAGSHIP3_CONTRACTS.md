# MercurivOps — Stage 1 Flagship 3 Canonical Contracts

**Status:** Active Stage 1 Engineering Contract  
**Baseline commit:** `8740107` (`codex/product-recovery`)  
**First flagship:** Flagship 3 — Repo / Local Dir → Generate Dockerfile, Compose, CI, K8s manifests → Validate in local Docker `25.0.3`  
**Cloud reference target:** Local Docker / `k3s` / `kind` (zero cloud bill for Stage 1)

---

## Locked Architecture Decisions

| Decision | Choice | Notes |
| :--- | :--- | :--- |
| First Flagship | **Flagship 3** | Build, containerize, generate CI/K8s manifests, validate locally |
| Execution Target | **Hybrid** | Read/plan locally via `LocalDirectoryGrant`; build/validate inside isolated Docker |
| Durable Workflow Engine | **Temporal-ready contract** | `foundation/orchestration/workflow_contract.py` defines deterministic transitions so Temporal workers plug in without coupling business logic to LangGraph |
| Composio Live Auth | **Opt-in (unchanged)** | `COMPOSIO_API_KEY` stays opt-in until `MERCURIVOPS_MANAGED_EXECUTION_MODE=session` and vendor Auth Config are explicitly enabled |
| Cloud Target (Stage 1) | **Local Docker / `k3s` / `kind`** | No AWS/Azure/GCP paid resources required for Stage 1 acceptance |

---

## The Five Canonical Contracts

### 1. Identity & Context Contract
Every workflow carries an immutable server-resolved scope:
`workspace_id` + `user_id` + `project_id` + `repository_id` (or `grant_id`) + `conversation_id` + `workflow_id`.
Neither LLM outputs nor arbitrary frontend IDs may override server-verified identity or tenant ownership.

### 2. Capability Contract
Every executable capability must exist in the runtime capability registry with explicit `risk_level` (`R0`–`R5`), `execution_adapter` (`composio` | `native` | `mcp`), `required_scopes`, `approval_policy`, and real health/connection state (`not_configured`, `configured`, `connected`, `revoked`, `disconnected`, `unknown`).

### 3. Authorization Contract
- Interaction modes (`Ask`, `Plan`, `Execute`, `Autopilot`) are **not** permissions.
- Mutating operations require an explicit human-approved plan digest and an active non-revoked grant.
- Kill switches (`emergency_halt`) override all workflows outside the LLM runtime.

### 4. Durable Workflow Contract (Temporal-Ready)
Authoritative states in `foundation/orchestration/workflow_contract.py`:
`CREATED` → `CONTEXT_RESOLVED` → `PLANNING` → `AWAITING_APPROVAL` → `EXECUTING` → `VERIFYING` → `COMPLETED`
(plus `BLOCKED`, `FAILED`, `CANCELLED`, `REQUIRES_INPUT`, `RECOVERING`, `PARTIALLY_COMPLETED`).

Transitions are deterministic and reject skipping `AWAITING_APPROVAL` directly into `EXECUTING` or `COMPLETED`.

### 5. Evidence Contract
Every execution step produces an append-only, SHA-256-fingerprinted receipt (`receipt_digest`) containing `plan_id`, `plan_digest`, `checks`, `read_only`, and exact exit status. LLM prose alone never marks a workflow `VERIFIED_SUCCESS`.
