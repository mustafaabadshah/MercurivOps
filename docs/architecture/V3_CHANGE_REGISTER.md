# MercurivOps Architecture v3.0 Change Register

| Area | Decision | Status | Impact / Migration |
| --- | --- | --- | --- |
| Primary Cognitive Runtime | Retain `deepagents` + `LangGraph` in `foundation/agent_runtime/` | Retained | Extend via dynamic capability discovery |
| Governance & Autonomy | Retain `L0–L4`, `R0–R5`, `policy.evaluate`, `emergency_halt`, `safe_mode` | Retained | Extend to Local Agent, connectors, and future surfaces |
| Internship Compliance | Preserve all 75 `AADE-INT-01` use case IDs & lab-only rules | Retained | Tracked separately from v3.0 commercial `UNI/DEV/KNW/PIP/...` IDs |
| Project Onboarding | Replace GitHub-only assumption with multi-source `ProjectContext` | New (M33-v3) | Backward-compatible mapping from `Repository` |
| Local Directory Access | Introduce `DeviceIdentity` + `DirectoryGrant` + canonical boundary | New (M33-v3) | Explicit grant required; no host-wide access |
| Tool Maturity | Add `T0–T6` capability maturity to `UniversalCapabilityRegistry` | New (M33-v3) | Distinguishes known (`T0`) from verified (`T5`) |
| Technology Knowledge | Add `TechnologyRecord` with source URL, hash, and freshness TTL | New (M33-v3) | Avoids relying on model memory for versions/pricing |
| Pipeline Synthesis | Replace single-template CI with constraint-aware DAG enumeration | New (M33-v3) | Finite, deduplicated candidate architectures |
| Desktop / IDE / Marketplace / Browser | Target v3.0 surfaces (`M51–M87`) | Planned | Shared contracts defined; not claimed implemented |
