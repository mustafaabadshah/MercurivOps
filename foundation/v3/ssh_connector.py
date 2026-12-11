"""Typed SSH & Remote Engineering connector contract and capability manifests (M55)."""
from __future__ import annotations

from pydantic import BaseModel

from foundation.v3.capability_registry import CapabilityManifest

CONNECTOR_ID = "ssh"


class SshOperationSpec(BaseModel):
    operation_id: str
    summary: str
    read_only: bool = True
    approval_required: bool = False
    idempotent: bool = True
    side_effect_class: str = "read"


SSH_OPERATIONS: dict[str, SshOperationSpec] = {
    "ssh.connection.verify": SshOperationSpec(
        operation_id="ssh.connection.verify",
        summary="Verify pinned SSH host identity and bounded read-only connectivity",
    ),
    "ssh.environment.discover": SshOperationSpec(
        operation_id="ssh.environment.discover",
        summary="Discover remote OS, architecture, resources, and installed engineering tools",
    ),
    "ssh.project.inspect": SshOperationSpec(
        operation_id="ssh.project.inspect",
        summary="Inspect authorized remote repository commit, branch, and config files",
    ),
    "ssh.file.read": SshOperationSpec(
        operation_id="ssh.file.read",
        summary="Read a bounded file inside an authorized remote root",
    ),
    "ssh.service.inspect": SshOperationSpec(
        operation_id="ssh.service.inspect",
        summary="Inspect remote service status and bounded redacted logs",
    ),
    "ssh.file.write": SshOperationSpec(
        operation_id="ssh.file.write",
        summary="Apply an approved hash-verified file change inside an authorized remote root",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="remote_file_write",
    ),
    "ssh.command.run": SshOperationSpec(
        operation_id="ssh.command.run",
        summary="Execute a reviewed typed remote engineering operation (never arbitrary shell)",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="remote_typed_command",
    ),
}

SSH_PERMISSION_MATRIX: dict[str, dict[str, str]] = {
    op_id: {
        "scope": "read" if op.read_only else "ssh:write",
        "approval": "none" if not op.approval_required else "owner_required",
        "side_effect": op.side_effect_class,
    }
    for op_id, op in SSH_OPERATIONS.items()
}


def build_ssh_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id=op.operation_id,
            technology="ssh",
            mechanism="ssh",
            maturity="T4" if not op.read_only else "T5",
            mutates_state=not op.read_only,
            risk_level="R2" if op.approval_required else "R0",
            max_autonomy="L2" if op.approval_required else "L0",
            required_permissions=["ssh:write"] if op.approval_required else ["ssh:read"],
        )
        for op in SSH_OPERATIONS.values()
    ]


class SshConnector:
    connector_id = CONNECTOR_ID

    def describe(self) -> dict[str, object]:
        return {
            "connector_id": CONNECTOR_ID,
            "provider_name": "Governed SSH Remote Engineering",
            "operations": [op.model_dump() for op in SSH_OPERATIONS.values()],
        }

    def health(self, *, configured: bool, host_verified: bool = False, revoked: bool = False) -> dict[str, str]:
        if revoked:
            return {"connector_id": CONNECTOR_ID, "status": "revoked", "details": "SSH connection revoked."}
        if not configured:
            return {"connector_id": CONNECTOR_ID, "status": "unconfigured", "details": "No SSH connection configured."}
        if not host_verified:
            return {"connector_id": CONNECTOR_ID, "status": "verification_required", "details": "Host key must be pinned."}
        return {"connector_id": CONNECTOR_ID, "status": "healthy", "details": "Pinned SSH connection ready."}
