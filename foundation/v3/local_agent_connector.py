from pydantic import Field

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    RegisteredOperation,
)
from foundation.v3.local_mutation import CAPABILITY, PatchProposal

CONNECTOR_ID = "local-agent"
VERSION = "1.0.0"
CAPABILITY_ID = "local-agent.device.inventory"
SNAPSHOT_ID = "local-agent.project.snapshot"


class InventoryInput(Contract):
    include_capabilities: bool = True


class DeviceInventory(Contract):
    device_id: str
    name: str
    status: str
    os_family: str
    architecture: str
    agent_version: str
    last_seen_at: int | None
    capabilities: tuple[str, ...] = Field(max_length=32)


class SnapshotInput(Contract):
    pass


class SnapshotInventory(Contract):
    operation_id: str
    snapshot_at: int
    paths: tuple[str, ...] = Field(max_length=25)


class PatchReceipt(Contract):
    operation_id: str
    operation_digest: str
    status: str
    availability: str
    result: dict | None = None


def no_direct_patch(_arguments, _context):
    raise PermissionError("Patch execution requires the existing owner approval and Local Agent dispatch.")


def inventory(arguments: InventoryInput, device: DeviceInventory) -> DeviceInventory:
    if not arguments.include_capabilities:
        return device.model_copy(update={"capabilities": ()})
    return device


def snapshot_inventory(_arguments: SnapshotInput, snapshot: SnapshotInventory) -> SnapshotInventory:
    return snapshot


def register_local_agent(registry: ConnectorRegistry) -> None:
    definition = ConnectorDefinition(
        connector_id=CONNECTOR_ID, version=VERSION, name="Local Agent", technology="local_agent",
        category="device", provider="mercurivops", mechanism="external_agent",
        description="Read inventory recorded by an enrolled device's existing heartbeat.",
        environments=("control_plane",), authentication_methods=("workspace_session", "device_enrollment"),
        minimum_compatibility="MercurivOps M40.3", maturity="T4", trust="first_party",
    )
    contract = OperationContract(
        capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Read enrolled device inventory",
        environment="control_plane", required_permissions=("device:read",), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only",
        timeout_seconds=10, max_response_bytes=12_288, verification="enrollment_and_last_heartbeat", maturity="T4",
    )
    snapshot_contract = OperationContract(
        capability_id=SNAPSHOT_ID, connector_id=CONNECTOR_ID, name="Read authorized snapshot inventory",
        environment="control_plane", required_permissions=("directory:read",), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only",
        timeout_seconds=10, max_response_bytes=24_000, verification="recorded_operation_and_current_grant", maturity="T4",
    )
    registry.register(definition, (
        RegisteredOperation(contract, InventoryInput, DeviceInventory, inventory),
        RegisteredOperation(snapshot_contract, SnapshotInput, SnapshotInventory, snapshot_inventory),
        RegisteredOperation(OperationContract(
            capability_id=CAPABILITY, connector_id=CONNECTOR_ID, name="Propose disposable workspace patch",
            environment="control_plane", required_permissions=("WRITE_EXECUTION_WORKSPACE",), risk="R2", max_autonomy="L2",
            mutates_state=True, supports_dry_run=False, approval="step", idempotency="operation_digest",
            timeout_seconds=120, max_response_bytes=24_000, verification="verified_worker_result", maturity="T4",
        ), PatchProposal, PatchReceipt, no_direct_patch),
    ))
