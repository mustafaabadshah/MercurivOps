"""Verify a proof paired with a manifest in a reviewed local project snapshot."""

import hashlib
import hmac
import re

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    ProjectCredentialConfiguration,
    ProjectReadAdapter,
    ProjectReadContext,
    ProjectSnapshot,
    RegisteredOperation,
)
from foundation.v3.project_manifest_connector import manifest, supports

CONNECTOR_ID = "project-proof"
CAPABILITY_ID = "project-proof.manifest.verify"


class ProofResult(Contract):
    content_sha256: str
    source_revision: str


def proof(snapshot: ProjectSnapshot) -> str:
    return next((text.strip() for path, text in snapshot.documents if path == "manifest.proof" and len(text) <= 80), "")


def supports_proof(snapshot: ProjectSnapshot) -> bool:
    return supports(snapshot) and bool(re.fullmatch("[0-9a-f]{64}", proof(snapshot)))


def verify_proof(context: ProjectReadContext) -> bool:
    raw = manifest(context.snapshot)
    if raw is None or context.credential is None:
        return False
    signed = hmac.new(context.credential.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signed, proof(context.snapshot))


def inspect_proof(_arguments: Contract, context: ProjectReadContext) -> ProofResult:
    raw = manifest(context.snapshot)
    if raw is None or not verify_proof(context):
        raise ValueError("Manifest proof did not verify.")
    return ProofResult(content_sha256=hashlib.sha256(raw.encode()).hexdigest(), source_revision=context.snapshot.revision)


def verify_result(result: ProofResult, context: ProjectReadContext) -> bool:
    raw = manifest(context.snapshot)
    return (raw is not None and result.content_sha256 == hashlib.sha256(raw.encode()).hexdigest()
            and result.source_revision == context.snapshot.revision)


def register_project_proof(registry: ConnectorRegistry) -> None:
    definition = ConnectorDefinition(
        connector_id=CONNECTOR_ID, version="1.0.0", name="Project manifest proof", technology="project_metadata",
        provider="mercurivops", category="project_metadata", mechanism="internal_service",
        description="Verify a manifest proof with a scoped workspace credential.",
        environments=("control_plane",), authentication_methods=("workspace_session", "workspace_credential"),
        minimum_compatibility="MercurivOps M40.6.1", maturity="T4", trust="first_party",
    )
    operation = OperationContract(
        capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Verify manifest proof", environment="control_plane",
        required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
        supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=5,
        max_response_bytes=1024, verification="scoped_manifest_proof", maturity="T4",
    )
    registry.register_project_read(ProjectReadAdapter(definition, ProjectCredentialConfiguration, (
        RegisteredOperation(operation, Contract, ProofResult, inspect_proof, verify_result),
    ), supports_proof, verify_proof))
