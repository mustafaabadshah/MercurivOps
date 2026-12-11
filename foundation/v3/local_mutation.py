"""Canonical request for the bounded Local Agent patch operation."""

import hashlib
from typing import Annotated, Literal

from pydantic import Field, model_validator

from foundation.path_safety import repository_relative_path
from foundation.plans import canonical, fingerprint
from foundation.v3.connector_contract import Contract

CAPABILITY = "local-agent.workspace.patch"
VERSION = "1.0.0"
MAX_FILES = 10
MAX_BYTES = 65_536
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PatchEdit(Contract):
    path: str = Field(min_length=1, max_length=240)
    operation: Literal["create", "modify"]
    content: str = Field(max_length=MAX_BYTES)
    expected_base_sha256: Sha256 | None

    @model_validator(mode="after")
    def validate_base(self):
        if repository_relative_path(self.path).as_posix() != self.path:
            raise ValueError("Patch paths must be normalized.")
        if (self.expected_base_sha256 is None) != (self.operation == "create"):
            raise ValueError("Modify requires a base hash. Create requires an absent base.")
        return self


class PatchProposal(Contract):
    workspace_operation_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    edits: list[PatchEdit] = Field(min_length=1, max_length=MAX_FILES)

    @model_validator(mode="after")
    def bounded_scope(self):
        if len({edit.path.casefold() for edit in self.edits}) != len(self.edits):
            raise ValueError("Patch paths must be unique.")
        if sum(len(edit.content.encode("utf-8")) for edit in self.edits) > MAX_BYTES:
            raise ValueError("Patch exceeds byte budget.")
        return self


class PatchIntent(Contract):
    operation_id: str
    workspace_id: str
    project_id: str | None
    actor_id: str
    device_id: str
    grant_id: str
    grant_revision: int
    capability_id: Literal["local-agent.workspace.patch"] = CAPABILITY
    capability_version: Literal["1.0.0"] = VERSION
    exec_workspace_id: str = Field(pattern=r"^ew_[a-f0-9]{12}$")
    source_snapshot: Sha256
    plan_revision: Literal[1] = 1
    max_files: Literal[10] = MAX_FILES
    max_bytes: Literal[65536] = MAX_BYTES
    deadline: int
    proposal: PatchProposal
    sdk_instance_id: str | None = None
    sdk_schema_version: Literal[1] | None = None
    sdk_mode: Literal["plan", "execute", "autopilot"] | None = None

    def digest(self):
        data = self.model_dump(mode="json")
        for name in ("sdk_instance_id", "sdk_schema_version", "sdk_mode"):
            if data[name] is None:
                del data[name]
        return fingerprint(canonical(data))

    def base_hashes(self):
        return {edit.path: edit.expected_base_sha256 for edit in self.proposal.edits}

    def post_hashes(self):
        return {edit.path: hashlib.sha256(edit.content.encode("utf-8")).hexdigest() for edit in self.proposal.edits}


class PatchApproval(Contract):
    operation_digest: Sha256
