"""Production workflow runtime composition for M40-A.

Normal application startup composes workflow configuration from validated
environment variables instead of relying on test-only ``app.state`` injection.
Missing or invalid configuration fails closed with ``WorkflowConfigurationError``.

The offline proposer modes are explicit and labelled; live provider execution
is disabled by default and requires separate authorization (see
``workflow_proposer.py``). Validation uses a server-owned trusted contract and
fails closed unless an approved isolation backend can prove network denial and
workspace filesystem containment.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from foundation.store import (
    EnrolledDevice,
    LocalDirectoryGrant,
    ProjectSourceRecord,
    Workspace,
    WorkspaceCustomServer,
    WorkspaceProviderKey,
)
from foundation.v3.validation_contract import (
    FailClosedIsolationBackend,
    ValidationContract,
    ValidationContractError,
    build_default_validation_contract,
)
from foundation.v3.workflow_proposer import (
    WorkflowConfigurationError,
    WorkflowProposerConfig,
    make_workflow_proposer_factory,
)

EVIDENCE_MODES = ("m50", "managed_only", "managed_investigation")
SOURCE_RESOLVER_MODES = ("disabled", "configured_roots", "local_directory_grants")
VALIDATION_ISOLATION_MODES = ("fail_closed",)
REPARSE_FLAG = 0x400


def _reject_link_or_reparse(path: str | Path, *, label: str, must_exist: bool = True) -> str:
    raw = str(path)
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise WorkflowConfigurationError(f"{label} must be an absolute path.")
    parts = candidate.parts
    if not parts:
        raise WorkflowConfigurationError(f"{label} is not accessible.")
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            component_stat = os.lstat(current)
        except OSError:
            if not must_exist:
                break
            raise WorkflowConfigurationError(f"{label} is not accessible.") from None
        attrs = int(getattr(component_stat, "st_file_attributes", 0) or 0)
        if current.is_symlink() or (os.name == "nt" and attrs & REPARSE_FLAG):
            raise WorkflowConfigurationError(f"{label} cannot traverse a symlink or reparse point.")
    try:
        st = os.lstat(candidate)
    except OSError:
        if not must_exist:
            return str(candidate)
        raise WorkflowConfigurationError(f"{label} is not accessible.") from None
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    if candidate.is_symlink() or (os.name == "nt" and attrs & REPARSE_FLAG):
        raise WorkflowConfigurationError(f"{label} cannot be a symlink or reparse point.")
    resolved = os.path.realpath(candidate)
    try:
        if not os.path.samefile(candidate, resolved):
            raise WorkflowConfigurationError(f"{label} resolves through a link or reparse point.")
    except OSError:
        raise WorkflowConfigurationError(f"{label} is not accessible.") from None
    return resolved


@dataclass(frozen=True)
class WorkflowRuntimeConfig:
    evidence_mode: str = "m50"
    lease_seconds: int = 300
    workspace_base_dir: str = ""
    proposer: WorkflowProposerConfig = field(default_factory=WorkflowProposerConfig)
    source_resolver_mode: str = "disabled"
    source_roots: dict[str, str] | None = None
    validation_tool_python: str | None = None
    validation_isolation_mode: str = "fail_closed"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> WorkflowRuntimeConfig:
        source = os.environ if env is None else env
        evidence_mode = str(source.get("MERCURIVOPS_WORKFLOW_EVIDENCE_MODE", "m50")).strip().lower() or "m50"
        if evidence_mode not in EVIDENCE_MODES:
            raise WorkflowConfigurationError(
                f"MERCURIVOPS_WORKFLOW_EVIDENCE_MODE must be one of {', '.join(EVIDENCE_MODES)}."
            )
        raw_lease = str(source.get("MERCURIVOPS_WORKFLOW_LEASE_SECONDS", "300")).strip() or "300"
        try:
            lease_seconds = int(raw_lease)
        except ValueError:
            raise WorkflowConfigurationError("MERCURIVOPS_WORKFLOW_LEASE_SECONDS must be an integer.") from None
        if lease_seconds < 1 or lease_seconds > 3600:
            raise WorkflowConfigurationError("MERCURIVOPS_WORKFLOW_LEASE_SECONDS must be between 1 and 3600.")
        raw_base = str(source.get("MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR", "") or "").strip()
        if raw_base:
            workspace_base_dir = raw_base
        else:
            workspace_base_dir = str(Path(tempfile.gettempdir()) / "mercurivops-workflow-workspaces")
        proposer = WorkflowProposerConfig.from_env(source)
        resolver_mode = str(source.get("MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE", "disabled")).strip().lower() or "disabled"
        if resolver_mode not in SOURCE_RESOLVER_MODES:
            raise WorkflowConfigurationError(
                f"MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE must be one of {', '.join(SOURCE_RESOLVER_MODES)}."
            )
        roots: dict[str, str] | None = None
        if resolver_mode == "configured_roots":
            raw_roots = str(source.get("MERCURIVOPS_WORKFLOW_SOURCE_ROOTS", "") or "").strip()
            if not raw_roots:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS is required when source resolver mode is configured_roots."
                )
            try:
                parsed = json.loads(raw_roots)
            except ValueError:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS must be a JSON object of repository keys to absolute paths."
                ) from None
            if not isinstance(parsed, dict) or not parsed or len(parsed) > 100:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS must be a non-empty JSON object (max 100 entries)."
                )
            roots = {}
            for raw_key, raw_value in parsed.items():
                if not isinstance(raw_key, str) or not isinstance(raw_value, str):
                    raise WorkflowConfigurationError("MERCURIVOPS_WORKFLOW_SOURCE_ROOTS keys and values must be strings.")
                key = raw_key.strip().lower()
                if not key or len(key) > 300:
                    raise WorkflowConfigurationError("MERCURIVOPS_WORKFLOW_SOURCE_ROOTS contains an invalid key.")
                resolved = _reject_link_or_reparse(raw_value.strip(), label="Configured source root")
                if not Path(resolved).is_dir():
                    raise WorkflowConfigurationError("Configured source root must be an existing directory.")
                roots[key] = resolved
        tool_python = str(source.get("MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON", "") or "").strip() or None
        isolation_mode = (
            str(source.get("MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION", "fail_closed")).strip().lower() or "fail_closed"
        )
        if isolation_mode not in VALIDATION_ISOLATION_MODES:
            raise WorkflowConfigurationError(
                f"MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION must be one of {', '.join(VALIDATION_ISOLATION_MODES)}; "
                "no approved isolation backend is available for other modes in this environment."
            )
        return cls(
            evidence_mode=evidence_mode,
            lease_seconds=lease_seconds,
            workspace_base_dir=workspace_base_dir,
            proposer=proposer,
            source_resolver_mode=resolver_mode,
            source_roots=roots,
            validation_tool_python=tool_python,
            validation_isolation_mode=isolation_mode,
        )


def build_workspace_credential_resolver(
    unseal_fn: Callable[[str], str],
) -> Callable[[Any, str, str], str | None]:
    """Server-side workspace BYOK resolver; never logs or returns credential material publicly."""

    def resolver(db, workspace_id: str, provider: str) -> str | None:
        # The key saved for a workspace's own server goes to that address only, never to a server setting's.
        if provider == "custom" and db.get(WorkspaceCustomServer, workspace_id) is not None:
            return None
        row = db.get(WorkspaceProviderKey, (workspace_id, provider))
        ciphertext = row.ciphertext if row is not None else None
        if ciphertext is None and provider == "openai":
            workspace = db.get(Workspace, workspace_id)
            ciphertext = workspace.model_key if workspace is not None else None
        if not ciphertext:
            return None
        raw = unseal_fn(str(ciphertext))
        return raw or None

    return resolver


def _configured_roots_resolver(roots: dict[str, str]) -> Callable[..., str | None]:
    def resolver(**kwargs: Any) -> str | None:
        workspace_id = str(kwargs.get("workspace_id") or "")
        project_id = str(kwargs.get("project_id") or "")
        repo = kwargs.get("repository")
        repo_record_id = str(kwargs.get("repository_record_id") or "")
        github_id = kwargs.get("github_repository_id")
        full_name = str(getattr(repo, "full_name", None) or getattr(repo, "name", "") or "").strip().lower()
        if repo is not None:
            if str(getattr(repo, "workspace_id", "")) != workspace_id:
                return None
            if github_id is not None and int(getattr(repo, "github_id", 0)) != int(github_id):
                return None
        if not workspace_id or not project_id or github_id is None:
            return None
        candidates = [
            f"github_repository_id:{int(github_id)}",
            f"repository_record_id:{repo_record_id.lower()}",
        ]
        if full_name:
            candidates.append(f"full_name:{full_name}")
        for key in candidates:
            resolved = roots.get(key.lower())
            if resolved:
                return resolved
        return None

    return resolver


def _local_directory_grants_resolver() -> Callable[..., str | None]:
    def resolver(**kwargs: Any) -> str | None:
        db = kwargs["db"]
        workspace_id = str(kwargs.get("workspace_id") or "")
        project_id = str(kwargs.get("project_id") or "")
        repo = kwargs.get("repository")
        github_id = kwargs.get("github_repository_id")
        if repo is None or str(getattr(repo, "workspace_id", "")) != workspace_id or github_id is None:
            return None
        if int(getattr(repo, "github_id", 0)) != int(github_id):
            return None
        sources = list(
            db.scalars(
                select(ProjectSourceRecord).where(
                    ProjectSourceRecord.workspace_id == workspace_id,
                    ProjectSourceRecord.project_id == project_id,
                    ProjectSourceRecord.source_type == "local_directory",
                    ProjectSourceRecord.stale == False,  # noqa: E712 - SQL comparison
                )
            ).all()
        )
        grant_id = None
        for source in sources:
            if source.local_grant_id:
                grant_id = source.local_grant_id
                break
        if not grant_id:
            return None
        grant = db.get(LocalDirectoryGrant, grant_id)
        ts = int(time.time())
        if (
            grant is None
            or grant.workspace_id != workspace_id
            or (grant.project_id is not None and grant.project_id != project_id)
            or bool(grant.revoked)
            or int(grant.expires_at or 0) <= ts
        ):
            return None
        try:
            allowed_ops = json.loads(grant.allowed_ops_json or "[]")
        except ValueError:
            return None
        if not isinstance(allowed_ops, list) or not allowed_ops:
            return None
        if not any(str(op).lower() in {"read", "read_project", "list"} for op in allowed_ops):
            return None
        device = db.get(EnrolledDevice, grant.device_id)
        if (
            device is None
            or device.workspace_id != workspace_id
            or str(device.status or "").lower() == "revoked"
            or int(device.session_expires_at or 0) <= ts
        ):
            return None
        try:
            canonical = _reject_link_or_reparse(grant.canonical_root, label="Local directory grant root")
        except WorkflowConfigurationError:
            return None
        if not Path(canonical).is_dir():
            return None
        return canonical

    return resolver


def _prepare_workspace_base(raw: str) -> str:
    base = Path(raw)
    if not base.is_absolute():
        raise WorkflowConfigurationError("Workspace base directory must be absolute.")
    try:
        _reject_link_or_reparse(base, label="Workflow workspace base directory", must_exist=False)
        base.mkdir(parents=True, exist_ok=True)
        resolved = _reject_link_or_reparse(base, label="Workflow workspace base directory")
    except WorkflowConfigurationError:
        raise
    except OSError:
        raise WorkflowConfigurationError("Workflow workspace base directory is not accessible.") from None
    if not Path(resolved).is_dir():
        raise WorkflowConfigurationError("Workflow workspace base directory must be a directory.")
    return resolved


def compose_workflow_runtime(
    app_state: Any,
    *,
    env: dict[str, str] | None = None,
    config: WorkflowRuntimeConfig | None = None,
    credential_resolver: Callable[[Any, str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Compose workflow dependencies on app.state from validated configuration."""
    resolved_config = config or WorkflowRuntimeConfig.from_env(env)
    workspace_base = _prepare_workspace_base(resolved_config.workspace_base_dir)
    try:
        contract: ValidationContract = build_default_validation_contract(
            executable_path=resolved_config.validation_tool_python
        )
    except ValidationContractError as exc:
        raise WorkflowConfigurationError(f"Validation contract configuration failed closed: {exc.code}") from None
    backend = FailClosedIsolationBackend()
    probe = dict(backend.probe())

    if resolved_config.source_resolver_mode == "configured_roots":
        source_resolver: Callable[..., str | None] | None = _configured_roots_resolver(
            dict(resolved_config.source_roots or {})
        )
    elif resolved_config.source_resolver_mode == "local_directory_grants":
        source_resolver = _local_directory_grants_resolver()
    else:
        source_resolver = None

    proposer_factory = make_workflow_proposer_factory(
        resolved_config.proposer, credential_resolver=credential_resolver
    )
    app_state.workflow_evidence_mode = resolved_config.evidence_mode
    app_state.workflow_lease_seconds = resolved_config.lease_seconds
    app_state.workflow_workspace_base_dir = workspace_base
    app_state.workflow_source_resolver = source_resolver
    app_state.workflow_proposer_factory = proposer_factory
    app_state.workflow_validation_contract = contract
    app_state.workflow_validation_isolation_backend = backend
    app_state.workflow_runtime_config = resolved_config
    composition = {
        "contract_version": "m40a.composition.v1",
        "evidence_mode": resolved_config.evidence_mode,
        "lease_seconds": resolved_config.lease_seconds,
        "workspace_base_dir": workspace_base,
        "proposer_mode": resolved_config.proposer.mode,
        "offline_proposer": resolved_config.proposer.mode in {"offline_deterministic", "offline_scripted_fixture"},
        "live_model_enabled": bool(
            resolved_config.proposer.mode == "live" and resolved_config.proposer.operator_live_enabled
        ),
        "live_model_authorization_requires_workspace_byok": True,
        "source_resolver_mode": resolved_config.source_resolver_mode,
        "validation_contract_revision": contract.contract_revision,
        "validation_tool_ids": sorted(contract.tools),
        "validation_isolation": {
            "mode": resolved_config.validation_isolation_mode,
            "backend_id": probe.get("backend_id"),
            "available": bool(probe.get("available")),
            "enforced_controls": list(probe.get("enforced_controls") or []),
            "reason": probe.get("reason"),
        },
        "write_execution_enabled": False,
        "github_writes_disabled": True,
    }
    app_state.workflow_composition = composition
    return composition
