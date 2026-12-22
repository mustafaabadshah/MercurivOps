# MercurivOps v3.0 Product Vision

> **Historical status (2026-12-15):** This v3.0 product vision is historical. Current architecture authority is [ADR-030 v4.1](../architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md), with [CURRENT.md](../CURRENT.md) as the live execution index and [PRODUCT_RECOVERY.md](PRODUCT_RECOVERY.md) as recovery context.

**MercurivOps — Universal Agentic Engineering & DevOps Platform**

MercurivOps is a vendor-neutral, conversational engineering control plane (DevOps-first with complete software engineering capabilities). Developers connect repositories, local directories, SSH hosts, Kubernetes clusters, cloud environments, and MCP servers through one conversational interface.

## Core Loop
`Connect project → Discuss requirements → Investigate → Research current options → Compare feasible architectures & costs → Select & approve → Execute → Independently verify → Maintain`

## Distribution & Architecture Principles
- **Primary Cognitive Runtime:** Deep Agents + LangGraph (`foundation/agent_runtime/`), with optional future `Codex` / `OpenHands` / `OpenCode` execution backends.
- **Separation of Authority:** Models propose; deterministic policy (`L0–L4`, `R0–R5`, `emergency_halt`) authorizes; scoped backends execute; independent verifiers confirm outcomes.
- **Compliance Separation:** The 75 `AADE-INT-01` internship use cases remain an independent compliance track alongside the v3.0 commercial roadmap (`M33–M99`).
