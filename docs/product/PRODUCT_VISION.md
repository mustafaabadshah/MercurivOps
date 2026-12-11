# MercurivOps v3.0 Product Vision

**MercurivOps — Universal Agentic Engineering & DevOps Platform**

MercurivOps is a vendor-neutral, conversational engineering control plane (DevOps-first with complete software engineering capabilities). Developers connect repositories, local directories, SSH hosts, Kubernetes clusters, cloud environments, and MCP servers through one conversational interface.

## Core Loop
`Connect project → Discuss requirements → Investigate → Research current options → Compare feasible architectures & costs → Select & approve → Execute → Independently verify → Maintain`

## Distribution & Architecture Principles
- **Primary Cognitive Runtime:** Deep Agents + LangGraph (`foundation/agent_runtime/`), with optional future `Codex` / `OpenHands` / `OpenCode` execution backends.
- **Separation of Authority:** Models propose; deterministic policy (`L0–L4`, `R0–R5`, `emergency_halt`) authorizes; scoped backends execute; independent verifiers confirm outcomes.
- **Compliance Separation:** The 75 `AADE-INT-01` internship use cases remain an independent compliance track alongside the v3.0 commercial roadmap (`M33–M99`).
