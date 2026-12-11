"""Typed Docker & Podman container connector contract and capability manifests (M53)."""
from __future__ import annotations

from pydantic import BaseModel

from foundation.v3.capability_registry import CapabilityManifest

CONNECTOR_ID = "container_runtime"


class ContainerOperationSpec(BaseModel):
    operation_id: str
    summary: str
    read_only: bool = True
    approval_required: bool = False
    idempotent: bool = True
    side_effect_class: str = "read"


CONTAINER_OPERATIONS: dict[str, ContainerOperationSpec] = {
    "container.runtime.inspect": ContainerOperationSpec(
        operation_id="container.runtime.inspect",
        summary="Inspect Docker or Podman runtime availability, version, and rootless posture",
    ),
    "container.dockerfile.audit": ContainerOperationSpec(
        operation_id="container.dockerfile.audit",
        summary="Audit Dockerfile or Containerfile for security and determinism issues",
    ),
    "container.compose.audit": ContainerOperationSpec(
        operation_id="container.compose.audit",
        summary="Audit Docker Compose configuration for privilege and secret-exposure risks",
    ),
    "container.image.list": ContainerOperationSpec(
        operation_id="container.image.list",
        summary="List locally built or pulled container images",
    ),
    "container.image.inspect": ContainerOperationSpec(
        operation_id="container.image.inspect",
        summary="Inspect image config, digest, entrypoint, user, and exposed ports",
    ),
    "container.image.history": ContainerOperationSpec(
        operation_id="container.image.history",
        summary="Inspect image layer history",
    ),
    "container.sbom.inspect": ContainerOperationSpec(
        operation_id="container.sbom.inspect",
        summary="Inspect image SBOM / provenance metadata",
    ),
    "container.image.verify": ContainerOperationSpec(
        operation_id="container.image.verify",
        summary="Independently verify built image digest and runtime posture",
    ),
    "container.build.triage": ContainerOperationSpec(
        operation_id="container.build.triage",
        summary="Diagnose failed container build logs and Dockerfile step errors",
    ),
    "container.image.build": ContainerOperationSpec(
        operation_id="container.image.build",
        summary="Build a container image from an approved Dockerfile and build context",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="container_build",
    ),
    "container.image.push": ContainerOperationSpec(
        operation_id="container.image.push",
        summary="Push a verified container image digest to an authorized registry",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="registry_push",
    ),
    "container.image.prune": ContainerOperationSpec(
        operation_id="container.image.prune",
        summary="Remove scoped intermediate or untagged build images",
        read_only=False,
        approval_required=True,
        idempotent=True,
        side_effect_class="container_cleanup",
    ),
}

CONTAINER_PERMISSION_MATRIX: dict[str, dict[str, str]] = {
    op_id: {
        "scope": "read" if op.read_only else "container:write",
        "approval": "none" if not op.approval_required else "owner_required",
        "side_effect": op.side_effect_class,
    }
    for op_id, op in CONTAINER_OPERATIONS.items()
}


def build_container_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id=op.operation_id,
            technology="docker",
            mechanism="cli",
            maturity="T4" if not op.read_only else "T5",
            mutates_state=not op.read_only,
            risk_level="R2" if op.approval_required else "R0",
            max_autonomy="L2" if op.approval_required else "L0",
            required_permissions=["container:write"] if op.approval_required else ["container:read"],
        )
        for op in CONTAINER_OPERATIONS.values()
    ]


class ContainerRuntimeConnector:
    connector_id = CONNECTOR_ID

    def describe(self) -> dict[str, object]:
        return {
            "connector_id": CONNECTOR_ID,
            "provider_name": "Docker / Podman Container Runtime",
            "operations": [op.model_dump() for op in CONTAINER_OPERATIONS.values()],
        }

    def health(self, *, available: bool, runtime_kind: str = "docker", revoked: bool = False) -> dict[str, str]:
        if revoked:
            return {"connector_id": CONNECTOR_ID, "status": "revoked", "details": "Container connection revoked."}
        if not available:
            return {"connector_id": CONNECTOR_ID, "status": "unavailable", "details": "No Docker/Podman runtime available."}
        return {"connector_id": CONNECTOR_ID, "status": "healthy", "details": f"{runtime_kind} runtime ready."}
