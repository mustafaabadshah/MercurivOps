"""GitOps intelligence: repository/application mapping and desired-versus-live drift analysis."""

import difflib
from hashlib import sha256
from typing import Literal

from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

PROVIDER = "gitops"
MAP = "gitops.application.map"
DRIFT = "gitops.application.drift"
CHANGE_PREPARE = "gitops.change.prepare"

SERVER_METADATA = ("resourceVersion", "uid", "creationTimestamp", "managedFields", "generation", "selfLink")


def _canonical(value: dict) -> str:
    import json
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class GitOpsApplication(Contract):
    repository: str = Field(min_length=1, max_length=200)
    base_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    manifest_path: str = Field(min_length=1, max_length=512)
    target_cluster: str = Field(min_length=1, max_length=128)
    namespace: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}[a-z0-9]$")
    resource_kind: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]*$")
    resource_name: str = Field(pattern=r"^[a-z][a-z0-9.-]{0,252}[a-z0-9]$")
    desired_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class GitOpsDrift(Contract):
    application: GitOpsApplication
    classification: Literal["IN_SYNC", "MATERIAL_DRIFT", "INCOMPLETE_EVIDENCE", "STALE_DESIRED_REVISION"]
    drift_fields: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


def normalize(manifest: dict) -> dict:
    if not isinstance(manifest, dict):
        return manifest
    out = {k: v for k, v in manifest.items() if k != "status"}
    meta = out.get("metadata")
    if isinstance(meta, dict):
        cleaned = dict(meta)
        for key in SERVER_METADATA:
            cleaned.pop(key, None)
        annotations = cleaned.get("annotations")
        if isinstance(annotations, dict):
            annotations.pop("kubectl.kubernetes.io/last-applied-configuration", None)
        out["metadata"] = cleaned
    return out


def compare_desired_live(application: GitOpsApplication, *, desired: dict | None, live: dict | None) -> GitOpsDrift:
    if desired is None:
        return GitOpsDrift(application=application, classification="INCOMPLETE_EVIDENCE",
                           evidence=("desired manifest unavailable",))
    if live is None:
        return GitOpsDrift(application=application, classification="INCOMPLETE_EVIDENCE",
                           evidence=("live resource unavailable",))
    if _canonical(desired) != application.desired_sha256:
        return GitOpsDrift(application=application, classification="STALE_DESIRED_REVISION",
                           evidence=("desired manifest does not match the reviewed revision",))
    normalized_desired, normalized_live = normalize(desired), normalize(live)
    if normalized_desired == normalized_live:
        return GitOpsDrift(application=application, classification="IN_SYNC")
    drift_fields = tuple(sorted({k for k in normalized_desired.keys() | normalized_live.keys()
                                 if normalized_desired.get(k) != normalized_live.get(k)}))
    return GitOpsDrift(application=application, classification="MATERIAL_DRIFT", drift_fields=drift_fields,
                       evidence=("desired and live manifests differ after server-field normalization",))


def _sha256_text(text: str) -> str:
    return sha256(text.encode()).hexdigest()


class GitOpsChangeProposal(Contract):
    application: GitOpsApplication
    manifest_path: str
    base_content: str
    proposed_content: str
    base_sha256: str
    proposed_sha256: str
    diff: str


def prepare_gitops_change(application: GitOpsApplication, *, base_content: str, proposed_content: str) -> GitOpsChangeProposal:
    if not isinstance(base_content, str) or not isinstance(proposed_content, str):
        raise ValueError("Desired and proposed manifest content must be text.")
    diff = "".join(difflib.unified_diff(
        base_content.splitlines(keepends=True), proposed_content.splitlines(keepends=True),
        fromfile=f"a/{application.manifest_path}", tofile=f"b/{application.manifest_path}",
    ))
    if not diff:
        raise ValueError("The proposed change is identical to the reviewed base revision.")
    return GitOpsChangeProposal(
        application=application, manifest_path=application.manifest_path, base_content=base_content,
        proposed_content=proposed_content, base_sha256=_sha256_text(base_content),
        proposed_sha256=_sha256_text(proposed_content), diff=diff,
    )


def register_gitops(registry):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="GitOps intelligence", technology="gitops",
        provider=PROVIDER, category="gitops",         mechanism="internal_service",
        description="Map a repository revision and manifest path to a workload and compare desired versus live state.",
        environments=("control_plane",), authentication_methods=("reviewed_gitops",),
        minimum_compatibility="GitOps manifest comparison", maturity="T3", trust="first_party",
    )
    inspect_op = RegisteredOperation(
        OperationContract(
            capability_id=MAP, connector_id=PROVIDER, name="Map a GitOps application", environment="control_plane",
            required_permissions=("repository:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=4096, verification="Repository, base commit and manifest path", maturity="T3",
        ), GitOpsApplication, GitOpsApplication,
        lambda arguments, _context: arguments,
    )
    drift_op = RegisteredOperation(
        OperationContract(
            capability_id=DRIFT, connector_id=PROVIDER, name="Compare desired versus live GitOps state",
            environment="control_plane", required_permissions=("repository:read",), risk="R0", max_autonomy="L0",
            mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=4096, verification="Normalized desired/live comparison", maturity="T3",
        ), GitOpsApplication, GitOpsDrift,
        lambda arguments, _context: compare_desired_live(arguments, desired=None, live=None),
    )
    change_op = RegisteredOperation(
        OperationContract(
            capability_id=CHANGE_PREPARE, connector_id=PROVIDER, name="Prepare a reviewed GitOps configuration change",
            environment="control_plane", required_permissions=("contents:write", "pull_requests:write"),
            risk="R1", max_autonomy="L1", mutates_state=False, supports_dry_run=False, approval="none",
            idempotency="read_only", timeout_seconds=40, max_response_bytes=8192,
            verification="Exact base revision and proposed diff", maturity="T3",
        ), GitOpsApplication, GitOpsChangeProposal,
        lambda arguments, _context: prepare_gitops_change(arguments, base_content="", proposed_content=""),
    )
    registry.register(definition, (inspect_op, drift_op, change_op))
