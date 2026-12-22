"""Pure, independently testable helpers for LocalDirectoryGrant validation and preflight payloads."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ALLOWED_GRANT_CAPABILITIES = frozenset({
    "READ_PROJECT",
    "WRITE_EXECUTION_WORKSPACE",
    "EXECUTE_APPROVED_COMMANDS",
})


def normalize_canonical_root(raw: str | None) -> str:
    """Strip and validate a non-empty canonical directory root."""
    value = (raw or "").strip()
    if not value:
        raise ValueError("Directory grant canonical_root cannot be empty.")
    return value


def filter_grant_capabilities(capabilities: Iterable[str]) -> list[str]:
    """Filter requested grant capabilities to the allowed platform set (default READ_PROJECT)."""
    filtered = [c for c in capabilities if c in ALLOWED_GRANT_CAPABILITIES]
    return filtered or ["READ_PROJECT"]


def format_grant_audit_label(capabilities: Iterable[str]) -> str:
    """Build an accurate audit summary matching the actually granted capabilities."""
    caps = list(capabilities)
    if caps == ["READ_PROJECT"]:
        return "read-only directory grant"
    return f"directory grant ({', '.join(caps)})"


def build_local_dir_preflight_payload(
    *,
    workspace_id: str,
    detected_path: str | None,
    active_device_count: int,
) -> dict[str, Any]:
    """Construct the structured preflight payload for chat-detected local directory paths."""
    count = max(0, int(active_device_count))
    return {
        "detected_path": detected_path,
        "required_capabilities": ["READ_PROJECT"],
        "active_device_count": count,
        "grant_route": f"/workspaces/{workspace_id}/devices/{{device_id}}/grants",
        "next_action": (
            "Attach an existing LocalDirectoryGrant in Projects → Local Agent."
            if count > 0
            else "Enroll a local device first, then create a read-only LocalDirectoryGrant in Projects → Local Agent."
        ),
    }
