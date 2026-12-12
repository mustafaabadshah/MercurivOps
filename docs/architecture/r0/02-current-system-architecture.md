# Current architecture

```mermaid
flowchart LR
 Web[Next workspace] --> API[FastAPI v1]
 Native[Tauri shared WorkspaceApp] --> API
 API --> SQL[(SQLAlchemy control records)]
 API --> Graph[Deep Agents runtime]
 API --> Stream[Direct model streaming]
 Graph --> CP[(SQLite checkpoint saver)]
 Graph --> Tools[Governed tools and callbacks]
 Tools --> Gateway[Connector gateway]
 API --> Gateway
 Gateway --> Provider[Provider adapter]
 API --> Vault[Connection broker]
 API --> Jobs[(Domain operation records)]
 Jobs --> W[Cloud or Mage worker]
 W --> Vault
 W --> Provider
 Device[Enrolled Local Agent] --> API
```

The API owns session and membership dependencies and also constructs provider contexts, persists messages, advances approvals and exposes execution routes. The two model paths converge on some shared tools but have different routing and persistence semantics. Provider operation tables and specialized workers encode similar state transitions. This is a module-boundary problem even with a single deployment. A service per provider would add network failure modes before solving authority duplication.

Retain an HTTP edge, identity/workspace domain, conversation/run service, capability and grant service, operation ledger, and evidence repository inside one control plane. Move secrets and external dispatch behind explicit worker interfaces. Standardize typed errors, pagination, stream cancellation and idempotency at those interfaces. Existing route wrappers should delegate incrementally. Explicit dependencies can replace closures without changing client routes. The source ledger lists each handler, method and source bounds. No module was proven unreachable by static inspection alone. No removal recommended on that basis.
