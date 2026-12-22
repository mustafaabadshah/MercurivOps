"""Pure enrolled-device serialization helpers extracted from foundation/app.py (Phase 3 Slice 2)."""
from __future__ import annotations

import json
from typing import Any


def serialize_enrolled_device(device: Any) -> dict[str, Any]:
    """Serialize an EnrolledDevice ORM row safely for workspace API responses."""
    return {
        "id": device.id,
        "display_name": device.display_name,
        "os_family": device.os_family,
        "arch": device.arch,
        "agent_version": device.agent_version,
        "status": device.status,
        "last_seen_at": device.last_seen_at,
        "capabilities": json.loads(device.capabilities_json or "[]"),
        "environment": json.loads(device.environment_json or "{}"),
    }
