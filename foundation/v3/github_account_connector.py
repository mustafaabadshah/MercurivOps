"""Typed progressive disclosure for account-bound GitHub reads."""
from typing import Literal

from pydantic import Field, model_validator

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

CONNECTOR_ID = "github-account"
VERSION = "1.0.0"
CAPABILITY_ID = "github.account.repository.read"
PERMISSION = "github:repository:read"


class ReadInput(Contract):
    kind: Literal["resources", "metadata", "branches", "commits", "pull_requests", "workflows", "runs", "checks", "file", "jobs", "job_log"]
    connection_id: str | None = Field(default=None, max_length=100)
    installation_id: int | None = Field(default=None, gt=0)
    repository_id: int | None = Field(default=None, gt=0)
    commit: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    path: str | None = Field(default=None, min_length=1, max_length=512)
    page: int = Field(default=1, ge=1, le=10)
    run_id: int | None = Field(default=None, gt=0)
    job_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def target(self):
        if self.kind != "resources" and not (self.connection_id and self.installation_id and self.repository_id):
            raise ValueError("Choose an authorized resource first")
        if self.kind in {"file", "checks", "jobs", "job_log"} and not self.commit:
            raise ValueError("Pinned commit required")
        if self.kind == "file" and not self.path:
            raise ValueError("Source path required")
        if self.kind == "job_log" and not (self.run_id and self.job_id):
            raise ValueError("Workflow run and job identity required")
        if self.kind == "jobs" and not self.run_id:
            raise ValueError("Workflow run identity required")
        return self


class ReadResult(Contract):
    evidence: dict


def register(registry):
    definition = ConnectorDefinition(connector_id=CONNECTOR_ID, version=VERSION, name="GitHub connected repositories",
        technology="github", category="source_control", provider="github", mechanism="native_api",
        description="Discover permitted account resources, then read metadata, revisions, source, pull requests and CI runs.",
        environments=("control_plane",), authentication_methods=("oauth2_pkce",),
        minimum_compatibility="MercurivOps P3", maturity="T3", trust="reviewed")
    contract = OperationContract(capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Read my authorized GitHub repositories",
        environment="control_plane", required_permissions=(PERMISSION,), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=90,
        max_response_bytes=100_000, verification="current_account_app_resource_intersection", maturity="T3")
    registry.register(definition, (RegisteredOperation(contract, ReadInput, ReadResult,
        lambda arguments, read: ReadResult(evidence=read(arguments))),))
