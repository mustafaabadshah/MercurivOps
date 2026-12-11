"""Reviewed adapter for runtime requirements in a stored public repository snapshot."""

import hashlib
import re
import tomllib

from pydantic import Field

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    ProjectReadAdapter,
    ProjectReadContext,
    ProjectSnapshot,
    RegisteredOperation,
)

CONNECTOR_ID = "project-manifest"
CAPABILITY_ID = "project-manifest.python.inspect"


class ManifestInput(Contract):
    pass


class PythonRequirement(Contract):
    path: str
    requires_python: str | None = Field(max_length=120)
    content_sha256: str
    source_revision: str


def manifest(snapshot: ProjectSnapshot) -> str | None:
    return next((text for path, text in snapshot.documents if path == "pyproject.toml" and len(text) <= 32_768), None)


def supports(snapshot: ProjectSnapshot) -> bool:
    return (snapshot.kind == "git_repository" and snapshot.provider == "github"
            and re.fullmatch(r"[0-9a-f]{40}", snapshot.revision) is not None and manifest(snapshot) is not None)


def inspect_python(_arguments: ManifestInput, context: ProjectReadContext) -> PythonRequirement:
    raw = manifest(context.snapshot)
    if raw is None:
        raise ValueError("Project manifest is unavailable.")
    project = tomllib.loads(raw).get("project")
    requirement = project.get("requires-python") if isinstance(project, dict) else None
    if requirement is not None and (not isinstance(requirement, str) or not re.fullmatch(r"[0-9.,*<>=!~ \t]+", requirement)):
        raise ValueError("Invalid Python version requirement.")
    return PythonRequirement(
        path="pyproject.toml", requires_python=requirement,
        content_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(), source_revision=context.snapshot.revision,
    )


def verify_python(output: PythonRequirement, context: ProjectReadContext) -> bool:
    raw = manifest(context.snapshot)
    return (raw is not None and output.path == "pyproject.toml" and output.source_revision == context.snapshot.revision
            and hashlib.sha256(raw.encode("utf-8")).hexdigest() == output.content_sha256)


def register_project_manifest(registry: ConnectorRegistry) -> None:
    definition = ConnectorDefinition(
        connector_id=CONNECTOR_ID, version="1.0.0", name="Project manifest", technology="python",
        provider="mercurivops", category="project_metadata", mechanism="internal_service",
        description="Read the declared Python requirement from an indexed project manifest.",
        environments=("control_plane",), authentication_methods=("workspace_session",),
        minimum_compatibility="MercurivOps M40.6", maturity="T4", trust="first_party",
    )
    operation = OperationContract(
        capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Inspect Python requirement",
        environment="control_plane", required_permissions=("project:read",), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only",
        timeout_seconds=5, max_response_bytes=2_048, verification="manifest_hash_and_indexed_revision", maturity="T4",
    )
    registry.register_project_read(ProjectReadAdapter(definition, ManifestInput, (
        RegisteredOperation(operation, ManifestInput, PythonRequirement, inspect_python, verify_python),
    ), supports))
