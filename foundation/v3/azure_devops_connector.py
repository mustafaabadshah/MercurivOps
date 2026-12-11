"""Typed Azure DevOps & Azure Pipelines connector contract and capability manifests (M52)."""
from __future__ import annotations

from pydantic import BaseModel

from foundation.v3.capability_registry import CapabilityManifest

CONNECTOR_ID = "azure_devops"


class AzureOperationSpec(BaseModel):
    operation_id: str
    summary: str
    read_only: bool = True
    approval_required: bool = False
    idempotent: bool = True
    side_effect_class: str = "read"


AZURE_OPERATIONS: dict[str, AzureOperationSpec] = {
    "azure.project.inspect": AzureOperationSpec(
        operation_id="azure.project.inspect",
        summary="Inspect Azure DevOps project metadata",
    ),
    "azure.pipeline.list": AzureOperationSpec(
        operation_id="azure.pipeline.list",
        summary="List Azure Pipelines definitions in a project",
    ),
    "azure.pipeline.inspect": AzureOperationSpec(
        operation_id="azure.pipeline.inspect",
        summary="Inspect an Azure Pipeline definition",
    ),
    "azure.pipeline.runs": AzureOperationSpec(
        operation_id="azure.pipeline.runs",
        summary="List runs for an Azure Pipeline",
    ),
    "azure.build.inspect": AzureOperationSpec(
        operation_id="azure.build.inspect",
        summary="Inspect correlated Azure Build status and result",
    ),
    "azure.build.timeline": AzureOperationSpec(
        operation_id="azure.build.timeline",
        summary="Inspect Azure Build timeline stages, jobs, and tasks",
    ),
    "azure.build.logs": AzureOperationSpec(
        operation_id="azure.build.logs",
        summary="Read bounded, secret-redacted Azure Build log output",
    ),
    "azure.build.test_results": AzureOperationSpec(
        operation_id="azure.build.test_results",
        summary="Inspect Azure Build test run summary",
    ),
    "azure.build.artifacts": AzureOperationSpec(
        operation_id="azure.build.artifacts",
        summary="Inspect Azure Build artifact metadata",
    ),
    "azure.pipeline.triage": AzureOperationSpec(
        operation_id="azure.pipeline.triage",
        summary="Diagnose failed Azure Build from timeline, logs, and test results",
    ),
    "azure.pipeline.run": AzureOperationSpec(
        operation_id="azure.pipeline.run",
        summary="Queue an Azure Pipeline run for an approved branch and parameters",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="ci_dispatch",
    ),
    "azure.build.cancel": AzureOperationSpec(
        operation_id="azure.build.cancel",
        summary="Cancel an active Azure Build",
        read_only=False,
        approval_required=True,
        idempotent=True,
        side_effect_class="ci_cancel",
    ),
}

AZURE_PERMISSION_MATRIX: dict[str, dict[str, str]] = {
    op_id: {
        "scope": "read" if op.read_only else "ci:write",
        "approval": "none" if not op.approval_required else "owner_required",
        "side_effect": op.side_effect_class,
    }
    for op_id, op in AZURE_OPERATIONS.items()
}


def build_azure_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id=op.operation_id,
            technology=CONNECTOR_ID,
            mechanism="native_api",
            maturity="T4" if not op.read_only else "T5",
            mutates_state=not op.read_only,
            risk_level="R2" if op.approval_required else "R0",
            max_autonomy="L2" if op.approval_required else "L0",
            required_permissions=["vso.build_execute"] if op.approval_required else ["vso.build"],
        )
        for op in AZURE_OPERATIONS.values()
    ]


class AzureDevOpsConnector:
    connector_id = CONNECTOR_ID

    def describe(self) -> dict[str, object]:
        return {
            "connector_id": CONNECTOR_ID,
            "provider_name": "Azure DevOps Pipelines",
            "operations": [op.model_dump() for op in AZURE_OPERATIONS.values()],
        }

    def health(self, *, configured: bool, revoked: bool = False) -> dict[str, str]:
        if revoked:
            return {"connector_id": CONNECTOR_ID, "status": "revoked", "details": "Connection revoked."}
        if not configured:
            return {"connector_id": CONNECTOR_ID, "status": "unconfigured", "details": "No Azure DevOps connection configured."}
        return {"connector_id": CONNECTOR_ID, "status": "healthy", "details": "Azure Pipelines adapter ready."}
