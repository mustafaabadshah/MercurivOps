# MercurivOps v3.0 Commercial Requirements Registry

*Separate from the 75 `AADE-INT-01` internship use cases (`use_cases/`).*

| Req ID | Domain | Description | Target | Impl Status | Verification |
| --- | --- | --- | --- | --- | --- |
| `UNI-01` | Project Onboarding | Canonical `ProjectContext` supporting git, local dir, SSH, cloud, k8s, MCP | M33-v3 / M34 | `IMPLEMENTED` (contract + GitHub/local slice) | `PASS` (unit/API) |
| `UNI-02` | Project Onboarding | Conversational GitHub URL extraction, SSRF guard & snapshot onboarding | M33-v3 / M34 | `IMPLEMENTED` | `PASS` (contract + API) |
| `DEV-01` | Local Agent | Scoped `DeviceIdentity`, `DirectoryGrant`, traversal & symlink/junction block | M33-v3 / M35 | `IMPLEMENTED` (PoC slice) | `PASS` (adversarial tests) |
| `REP-01` | Repo Intelligence | Artifact classification (`PRESENT_VALID`..`NOT_APPLICABLE`) + preserve-first | M33-v3 / M37 | `IMPLEMENTED` | `PASS` (fixture tests) |
| `CON-01` | Capability Fabric | Universal registry with `T0–T6` maturity across API/MCP/CLI/SSH/Browser/SDK | M33-v3 / M40 | `IMPLEMENTED` | `PASS` |
| `KNW-01` | Tech Knowledge | Source-backed technology records with freshness TTL & conflict detection | M33-v3 / M38 | `IMPLEMENTED` (seed + fixtures) | `PASS` |
| `PIP-01` | Pipeline Synthesis | Constraint-aware candidate DAG enumeration, compatibility & deduplication | M33-v3 / M44 | `IMPLEMENTED` (PoC) | `PASS` |
| `CST-01` | FinOps | Pre-deployment TCO estimator & live billing integration | M47 / M75 | `SCAFFOLDED` | `NOT RUN` |
| `DES-01` / `IDE-01` | Clients | Tauri Desktop & VS Code extension sharing Local Agent | M62–M69 | `NOT_IMPLEMENTED` | `NOT RUN` |
| `BRW-01` / `MKT-01` | Browser / Market | Isolated Playwright worker & signed connector marketplace | M67–M87 | `NOT_IMPLEMENTED` | `NOT RUN` |

M40.4 adds common lifecycle routes for the three built-in families and closes alternate stored Knowledge reads after revocation. The existing registry evidence for CON-01 covers capability declarations. Universal provisioning for reviewed adapters, exact mutation approval, and effect reconciliation remain partial.

M40.7 extends the local evidence for CON-01 and DEV-01 with reviewed connector provisioning, scoped credential health, approval-required discovery and verified Local Agent patch execution through the active workspace. KNW-01 has scoped interactive read and revocation coverage. The frontend parity gate remains partial, and the governed local MCP implementation gate remains closed. [Consolidated acceptance](../milestones/M40_CONSOLIDATED_ACCEPTANCE.md)

M40.7.1 closed the local frontend parity gate. M41 adds verified local MCP reads to CON-01 using the existing SDK and gateway. MCP mutation approval and reconciliation, general remote execution and live providers remain open. [M41 integration](MCP_INTEGRATION.md)
