# Universal Connection Contract & Resource Grants (v3.1)

`foundation/v3/connection_broker.py`:
- **Lifecycle:** `DRAFT -> AUTHENTICATION_REQUIRED -> AUTHENTICATED -> RESOURCE_SELECTION_REQUIRED -> VERIFICATION_PENDING -> CONNECTED -> DEGRADED -> EXPIRED -> REVOKED -> FAILED`.
- **Ownership Scopes:** `PERSONAL` (owner-only), `PROJECT` (explicit project members), `ORGANIZATION`.
- **Resource Grants:** Separates authentication from authorized resources (`ResourceGrantView`, `ResourceGrantRecord`).
- **Effective Authority (`compute_effective_authority`):** Intersection of actor, role, workspace, ownership scope, active grant, permitted operation, connection status, and Emergency Halt.
- **Routing (`validate_private_route_request`):** `DIRECT_PROVIDER` blocks private/loopback/metadata IPs; `LOCAL_AGENT` requires an active enrolled device and destination grant (still blocking `169.254.*` metadata).
