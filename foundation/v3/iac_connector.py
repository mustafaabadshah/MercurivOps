"""Typed Terraform, OpenTofu, and Ansible connector contracts and capability manifests (M56)."""
from __future__ import annotations

from pydantic import BaseModel

from foundation.v3.capability_registry import CapabilityManifest

CONNECTOR_ID = "iac"


class IacOperationSpec(BaseModel):
    operation_id: str
    summary: str
    read_only: bool = True
    approval_required: bool = False
    idempotent: bool = True
    side_effect_class: str = "read"


IAC_OPERATIONS: dict[str, IacOperationSpec] = {
    "iac.project.discover": IacOperationSpec(
        operation_id="iac.project.discover",
        summary="Discover Terraform, OpenTofu, and Ansible files, lockfiles, and tool readiness",
    ),
    "iac.config.audit": IacOperationSpec(
        operation_id="iac.config.audit",
        summary="Audit IaC configs for provisioners, mutable modules, and unsafe Ansible tasks",
    ),
    "iac.config.validate": IacOperationSpec(
        operation_id="iac.config.validate",
        summary="Validate Terraform or OpenTofu configuration syntax and schemas",
    ),
    "iac.state.inspect": IacOperationSpec(
        operation_id="iac.state.inspect",
        summary="Inspect protected IaC state lineage, serial, and resource count without exposing secrets",
    ),
    "iac.plan.create": IacOperationSpec(
        operation_id="iac.plan.create",
        summary="Generate and inspect a saved Terraform/OpenTofu plan with risk and cost summary",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="iac_plan",
    ),
    "iac.plan.apply": IacOperationSpec(
        operation_id="iac.plan.apply",
        summary="Apply an exact owner-approved saved Terraform/OpenTofu plan with state locking",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="iac_apply",
    ),
    "ansible.playbook.check": IacOperationSpec(
        operation_id="ansible.playbook.check",
        summary="Run safe syntax/check-mode preview of a reviewed Ansible playbook",
    ),
    "ansible.playbook.run": IacOperationSpec(
        operation_id="ansible.playbook.run",
        summary="Execute an exact approved Ansible playbook against pinned authorized SSH hosts",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="ansible_run",
    ),
}


def build_iac_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id=op.operation_id,
            technology="opentofu" if op.operation_id.startswith("iac.") else "ansible",
            mechanism="cli",
            maturity="T4" if not op.read_only else "T5",
            mutates_state=not op.read_only,
            risk_level="R3" if op.operation_id in ("iac.plan.apply", "ansible.playbook.run") else ("R1" if op.approval_required else "R0"),
            max_autonomy="L2" if op.approval_required else "L0",
            required_permissions=["iac:write"] if op.approval_required else ["iac:read"],
        )
        for op in IAC_OPERATIONS.values()
    ]


class IacConnector:
    connector_id = CONNECTOR_ID

    def describe(self) -> dict[str, object]:
        return {
            "connector_id": CONNECTOR_ID,
            "provider_name": "Governed IaC (Terraform, OpenTofu, Ansible)",
            "operations": [op.model_dump() for op in IAC_OPERATIONS.values()],
        }
