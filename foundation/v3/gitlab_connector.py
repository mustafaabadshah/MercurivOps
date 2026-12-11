"""Typed GitLab CI/CD connector contract and capability manifests (M52)."""
from __future__ import annotations

from pydantic import BaseModel

from foundation.v3.capability_registry import CapabilityManifest

CONNECTOR_ID = "gitlab"


class GitLabOperationSpec(BaseModel):
    operation_id: str
    summary: str
    read_only: bool = True
    approval_required: bool = False
    idempotent: bool = True
    side_effect_class: str = "read"


GITLAB_OPERATIONS: dict[str, GitLabOperationSpec] = {
    "gitlab.project.inspect": GitLabOperationSpec(
        operation_id="gitlab.project.inspect",
        summary="Inspect GitLab project metadata and default branch",
    ),
    "gitlab.repo.branches": GitLabOperationSpec(
        operation_id="gitlab.repo.branches",
        summary="List branches in a GitLab project",
    ),
    "gitlab.file.read": GitLabOperationSpec(
        operation_id="gitlab.file.read",
        summary="Read repository file or .gitlab-ci.yml at ref",
    ),
    "gitlab.pipeline.list": GitLabOperationSpec(
        operation_id="gitlab.pipeline.list",
        summary="List recent GitLab CI/CD pipelines",
    ),
    "gitlab.pipeline.inspect": GitLabOperationSpec(
        operation_id="gitlab.pipeline.inspect",
        summary="Inspect a GitLab pipeline status and ref",
    ),
    "gitlab.job.list": GitLabOperationSpec(
        operation_id="gitlab.job.list",
        summary="List jobs for a GitLab pipeline",
    ),
    "gitlab.job.trace": GitLabOperationSpec(
        operation_id="gitlab.job.trace",
        summary="Read bounded, secret-redacted GitLab job trace logs",
    ),
    "gitlab.pipeline.test_report": GitLabOperationSpec(
        operation_id="gitlab.pipeline.test_report",
        summary="Inspect JUnit test report summary for a GitLab pipeline",
    ),
    "gitlab.job.artifacts": GitLabOperationSpec(
        operation_id="gitlab.job.artifacts",
        summary="Inspect job artifact metadata for a GitLab job",
    ),
    "gitlab.pipeline.triage": GitLabOperationSpec(
        operation_id="gitlab.pipeline.triage",
        summary="Diagnose failed GitLab pipeline jobs from trace and test evidence",
    ),
    "gitlab.pipeline.run": GitLabOperationSpec(
        operation_id="gitlab.pipeline.run",
        summary="Trigger a GitLab CI/CD pipeline for an approved ref and variables",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="ci_dispatch",
    ),
    "gitlab.pipeline.cancel": GitLabOperationSpec(
        operation_id="gitlab.pipeline.cancel",
        summary="Cancel an active GitLab CI/CD pipeline",
        read_only=False,
        approval_required=True,
        idempotent=True,
        side_effect_class="ci_cancel",
    ),
    "gitlab.job.retry": GitLabOperationSpec(
        operation_id="gitlab.job.retry",
        summary="Retry a failed or canceled GitLab CI/CD job",
        read_only=False,
        approval_required=True,
        idempotent=False,
        side_effect_class="ci_dispatch",
    ),
}

GITLAB_PERMISSION_MATRIX: dict[str, dict[str, str]] = {
    op_id: {
        "scope": "read" if op.read_only else "ci:write",
        "approval": "none" if not op.approval_required else "owner_required",
        "side_effect": op.side_effect_class,
    }
    for op_id, op in GITLAB_OPERATIONS.items()
}


def build_gitlab_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id=op.operation_id,
            technology=CONNECTOR_ID,
            mechanism="native_api",
            maturity="T4" if not op.read_only else "T5",
            mutates_state=not op.read_only,
            risk_level="R2" if op.approval_required else "R0",
            max_autonomy="L2" if op.approval_required else "L0",
            required_permissions=["api"] if op.approval_required else ["read_api"],
        )
        for op in GITLAB_OPERATIONS.values()
    ]


class GitLabConnector:
    connector_id = CONNECTOR_ID

    def describe(self) -> dict[str, object]:
        return {
            "connector_id": CONNECTOR_ID,
            "provider_name": "GitLab CI/CD",
            "operations": [op.model_dump() for op in GITLAB_OPERATIONS.values()],
        }

    def health(self, *, configured: bool, revoked: bool = False) -> dict[str, str]:
        if revoked:
            return {"connector_id": CONNECTOR_ID, "status": "revoked", "details": "Connection revoked."}
        if not configured:
            return {"connector_id": CONNECTOR_ID, "status": "unconfigured", "details": "No GitLab connection configured."}
        return {"connector_id": CONNECTOR_ID, "status": "healthy", "details": "GitLab CI/CD adapter ready."}
