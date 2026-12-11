from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from foundation.v3.capability_registry import MaturityLevel

Mechanism = Literal["native_api", "cli", "mcp", "ssh", "browser", "external_agent", "internal_service"]
Risk = Literal["R0", "R1", "R2", "R3", "R4"]
Autonomy = Literal["L0", "L1", "L2", "L3", "L4"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ProjectCredentialConfiguration(Contract):
    credential_ref: str = Field(pattern=r"^mvo-cred-[a-f0-9]{32}$")


class ConnectionView(Contract):
    id: str
    connector_id: str
    connector_version: str
    target_kind: Literal["workspace", "repository", "device", "project"]
    target_id: str
    label: str
    status: Literal["active", "revoked", "reconnect_required"]
    availability: Literal["available", "blocked", "verification_required"]
    capabilities: tuple[str, ...]
    last_verified_at: int | None = None
    updated_at: int | None = None
    permissions: tuple[str, ...] = ()
    maturity: MaturityLevel | None = None
    credential_required: bool = False
    approval_required_capabilities: tuple[str, ...] = ()


class ConnectorReadReceipt(Contract):
    operation_id: str
    status: Literal["ok"] = "ok"
    connector_id: str
    instance_id: str
    capability_id: str
    schema_version: Literal[1] = 1
    workspace_id: str
    project_id: str
    result: dict[str, Any]
    verification: Literal["verified"] = "verified"
    source_revision: str
    evidence: tuple[str, ...]
    duration_ms: float
    retryable: Literal[False] = False
    reconciliation_required: Literal[False] = False


class ConnectorHealth(Contract):
    instance_id: str
    connector_version: str
    checked_at: int
    last_success_at: int | None
    fresh_until: int
    state: Literal["CONNECTED", "DEGRADED", "RATE_LIMITED", "UNAVAILABLE", "STALE", "REVOKED", "AUTHENTICATION_REQUIRED"]
    error_category: str | None
    retryable: bool
    capabilities: tuple[str, ...]
    environment: Literal["control_plane", "provider"]
    evidence: str


class ReviewedMCPServer(Contract):
    server_identity: str
    server_version: str
    transport: Literal["stdio"]
    protocol_revision: str
    entrypoint_sha256: str
    tool_name: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


class ConnectorDefinition(Contract):
    manifest_version: Literal[1] = 1
    connector_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,63}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    name: str
    technology: str
    category: str
    provider: str
    mechanism: Mechanism
    description: str
    environments: tuple[str, ...] = Field(min_length=1)
    authentication_methods: tuple[str, ...] = Field(min_length=1)
    minimum_compatibility: str
    maturity: MaturityLevel
    dependencies: tuple[str, ...] = ()
    license: str | None = None
    trust: Literal["first_party", "reviewed", "unreviewed"]
    evidence: tuple[str, ...] = ()
    reviewed_mcp: ReviewedMCPServer | None = None


class OperationContract(Contract):
    schema_version: Literal[1] = 1
    capability_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,95}$")
    connector_id: str
    name: str
    environment: str
    required_permissions: tuple[str, ...] = Field(min_length=1)
    risk: Risk
    max_autonomy: Autonomy
    mutates_state: bool
    supports_dry_run: bool
    approval: Literal["none", "plan", "step"]
    idempotency: str
    timeout_seconds: float = Field(gt=0, le=300)
    max_response_bytes: int = Field(gt=0, le=4_000_000)
    verification: str
    compensation: str | None = None
    maturity: MaturityLevel
    evidence: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_mutation(self):
        if self.mutates_state and (self.approval == "none" or self.risk in {"R0", "R1"}):
            raise ValueError("Mutating operations require explicit approval and mutation risk.")
        if self.maturity in {"T5", "T6"} and not self.evidence:
            raise ValueError("Verified capability requires an evidence reference.")
        return self


@dataclass(frozen=True)
class RegisteredOperation:
    contract: OperationContract
    input_type: type[Contract]
    output_type: type[Contract]
    handler: Callable[[Any, Any], Contract]
    verify: Callable[[Any, Any], bool] | None = None

    def describe(self):
        return {
            **self.contract.model_dump(mode="json"),
            "input_schema": self.input_type.model_json_schema(),
            "output_schema": self.output_type.model_json_schema(),
        }


class ConnectorRegistry:
    """Server-owned connector definitions. Registration grants no execution privileges."""

    def __init__(self):
        self._definitions: dict[tuple[str, str], ConnectorDefinition] = {}
        self._operations: dict[tuple[str, str, str], RegisteredOperation] = {}
        self._project_adapters: dict[str, ProjectReadAdapter] = {}

    def register(self, definition: ConnectorDefinition, operations: tuple[RegisteredOperation, ...]) -> None:
        key = (definition.connector_id, definition.version)
        if key in self._definitions:
            raise ValueError("This connector version is already registered.")
        ids = {operation.contract.capability_id for operation in operations}
        existing_ids = {capability for connector, _, capability in self._operations if connector != definition.connector_id}
        if definition.trust == "unreviewed" or not ids or ids.intersection(existing_ids) or len(ids) != len(operations) or any(
            operation.contract.connector_id != definition.connector_id
            or operation.contract.environment not in definition.environments
            or not issubclass(operation.input_type, Contract) or not issubclass(operation.output_type, Contract)
            or not callable(operation.handler)
            for operation in operations
        ):
            raise ValueError("Connector operation identifiers or environments are inconsistent.")
        self._definitions[key] = definition
        for operation in operations:
            self._operations[*key, operation.contract.capability_id] = operation

    def describe(self, connector_id: str, version: str):
        key = (connector_id, version)
        definition = self._definitions[key]
        info = {
            **definition.model_dump(mode="json"),
            "operations": [
                operation.describe()
                for operation_key, operation in self._operations.items()
                if operation_key[:2] == key
            ],
        }
        adapter = self._project_adapters.get(connector_id)
        if adapter is not None and adapter.definition.version == version:
            info["provisioning"] = {"target_kind": "project", "configuration_schema": adapter.configuration_type.model_json_schema(),
                                    "credential_reference_required": adapter.requires_credential}
        return info

    def list_definitions(self):
        return [self.describe(*key) for key in sorted(self._definitions)]

    def operation(self, connector_id: str, version: str, capability_id: str) -> RegisteredOperation:
        return self._operations[connector_id, version, capability_id]

    def register_project_read(self, adapter: ProjectReadAdapter) -> None:
        definition = adapter.definition
        if (definition.connector_id in self._project_adapters or definition.mechanism not in {"internal_service", "mcp"}
                or (definition.mechanism == "mcp" and (definition.trust != "first_party" or adapter.health_check is None
                                                          or definition.reviewed_mcp is None))
                or definition.authentication_methods not in {("workspace_session",), ("workspace_session", "workspace_credential")}
                or not issubclass(adapter.configuration_type, Contract)
                or adapter.requires_credential != issubclass(adapter.configuration_type, ProjectCredentialConfiguration)
                or (adapter.requires_credential and not callable(adapter.health_check))
                or not callable(adapter.accepts_snapshot)
                or any(item.contract.risk != "R0" or item.contract.mutates_state
                       or item.contract.approval != "none" or item.contract.required_permissions != ("project:read",)
                       or not callable(item.verify) for item in adapter.operations)):
            raise ValueError("Project adapters must use the reviewed workspace read contract.")
        self.register(definition, adapter.operations)
        self._project_adapters[definition.connector_id] = adapter

    def register_project_operation(self, connector_id: str, version: str, operation: RegisteredOperation) -> None:
        key = (connector_id, version)
        definition = self._definitions.get(key)
        if definition is None or operation.contract.connector_id != connector_id:
            raise ValueError("Connector definition must be registered before adding operations.")
        if not operation.contract.mutates_state or operation.contract.approval == "none":
            raise ValueError("Only approval-required mutating operations may be added via register_project_operation.")
        self._operations[*key, operation.contract.capability_id] = operation

    def project_adapter(self, connector_id: str) -> ProjectReadAdapter | None:
        return self._project_adapters.get(connector_id)

    def invoke_read(self, connector_id: str, version: str, capability_id: str, arguments: dict, context):
        operation = self.operation(connector_id, version, capability_id)
        contract = operation.contract
        if contract.risk != "R0" or contract.mutates_state or contract.approval != "none":
            raise PermissionError("This entry point supports read-only operations.")
        inputs = operation.input_type.model_validate(arguments)
        result = operation.handler(inputs, context)
        validated = operation.output_type.model_validate(result.model_dump())
        if len(validated.model_dump_json().encode()) > contract.max_response_bytes:
            raise ValueError("Connector response exceeds the declared size limit.")
        if operation.verify is not None and not operation.verify(validated, context):
            raise ValueError("Connector result failed its verification hook.")
        return validated


@dataclass(frozen=True)
class ProjectSnapshot:
    source_id: str
    revision: str
    kind: str
    provider: str
    documents: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ProjectReadContext:
    snapshot: ProjectSnapshot
    configuration: Contract
    credential: str | None = field(default=None, repr=False)
    outer_deadline: float | None = None
    kill_switch_state: str = "normal"


@dataclass(frozen=True)
class ProjectReadAdapter:
    definition: ConnectorDefinition
    configuration_type: type[Contract]
    operations: tuple[RegisteredOperation, ...]
    accepts_snapshot: Callable[[ProjectSnapshot], bool]
    health_check: Callable[[ProjectReadContext], bool] | None = None

    @property
    def requires_credential(self) -> bool:
        return "workspace_credential" in self.definition.authentication_methods
