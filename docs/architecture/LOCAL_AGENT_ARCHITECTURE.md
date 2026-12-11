# Distributed Local Agent Architecture (M35)

- **Standalone Outbound Worker (`services/local_agent/agent.py`):** Runs as an independent OS process (`python -m services.local_agent.agent` or `mercurivops agent start`) with zero public inbound ports on the developer machine.
- **Control-Plane Models (`foundation/store.py`):** `LocalEnrollmentToken`, `EnrolledDevice`, `LocalDirectoryGrant`, and `LocalOperation`.
- **Read-Only Scope (M35):** Supports `list_files`, `read_file`, `snapshot`, and `env_inventory` (`services/local_agent/env_inventory.py`). Writes and governed terminal execution remain deferred to M36.
- **Shared Client Surface Contract:** Web, CLI (`cli/mercurivops.py`), and future Desktop/IDE clients share the same `EnrolledDevice`, `LocalDirectoryGrant`, and `LocalOperation` contracts.
