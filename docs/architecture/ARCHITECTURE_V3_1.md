# MercurivOps Architecture v3.1

**Core Principle:** Maximum intelligence within explicitly authorized boundaries.

## Evolution from v3.0 to v3.1
- **Preserved v3.0 Foundations:** Deep Agents + LangGraph, Canonical `ProjectContext`, M33–M49 engineering intelligence, M40 universal connector SDK & exact approvals, M41 governed MCP, M50 GitHub, M51 Jenkins, and the chat-first Next.js workspace.
- **Adaptive Agent Intelligence (`foundation/agent_runtime/adaptive_harness.py`):** Harness profiles (`ADAPTIVE`, `STRUCTURED`, `WORKFLOW`, `BASELINE_LEGACY`) with identical deterministic authority, optional specialist delegation, compact dynamic capability discovery (`foundation/v3/capability_registry.py`), agent-managed working memory (`AgentWorkingMemory`), and shared `ResourceMeterSnapshot`.
- **Self-Service Multi-Tenant Connections & Credential Broker (`foundation/v3/connection_broker.py`):** User-owned connections (`PERSONAL`, `PROJECT`, `ORGANIZATION`), `ResourceGrantView`, `UniversalCredentialBroker` (tenant+connection AAD-bound Fernet encryption), OAuth CSRF/PKCE transactions, `DIRECT_PROVIDER` vs `LOCAL_AGENT` private routing, and quarantined custom MCP onboarding (`REVIEW_REQUIRED`).
- **External Backend Contract (`ExternalAgentBackendContract`):** Provider-neutral interface for optional isolated backends (`deep_agents`, `freehand_isolated`, `codex`, `opencode`, `openhands`) without exposing credentials.

## Native desktop boundary

The Windows Tauri app packages the same React workspace, public assets and design tokens as the web app. A desktop transport implements the shared client's fetch contract. It exchanges email credentials for an opaque, revocable session and attaches the session only to its configured API origin. The renderer holds the session in memory. Restart requires sign-in, while conversations, authorized records and execution receipts remain on the API.

The API stores a domain-separated digest for native sessions and applies the existing membership, project and operation policy. The shell restricts WebView navigation to app content and the packaged CSP permits the local API. The Windows app exposes one native command for opening allowlisted provider authorization URLs in the system browser. [Connected account authorization](ACCOUNT_AUTHORIZATION.md) documents the callback, session binding, database rollout, and external validation. The Local Agent remains the broker for reviewed machine operations. Externally deployed desktop API trust configuration remains a deployment gate.
