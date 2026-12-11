from collections.abc import Callable

from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

CONNECTOR_ID = "gitlab-account"
VERSION = "1.0.0"
CAPABILITY_ID = "gitlab.account.projects.list"
PERMISSION = "gitlab:read_api"


class ProjectsInput(Contract):
    limit: int = Field(default=15, ge=1, le=25)


class ProjectName(Contract):
    id: int
    name: str = Field(max_length=512)


class ProjectsResult(Contract):
    projects: tuple[ProjectName, ...]


def read_projects(arguments: ProjectsInput, read: Callable[[int], list[dict]]) -> ProjectsResult:
    return ProjectsResult(projects=tuple(ProjectName(**item) for item in read(arguments.limit)))


def register(registry):
    definition = ConnectorDefinition(connector_id=CONNECTOR_ID, version=VERSION, name="GitLab account projects",
        technology="gitlab", category="source_control", provider="gitlab", mechanism="native_api",
        description="List projects the signed-in GitLab.com account belongs to.", environments=("control_plane",),
        authentication_methods=("oauth2_pkce",), minimum_compatibility="MercurivOps M63.1", maturity="T3", trust="reviewed")
    operation = OperationContract(capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="List my GitLab projects",
        environment="control_plane", required_permissions=(PERMISSION,), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=25,
        max_response_bytes=18_000, verification="observed_provider_membership_projects", maturity="T3")
    registry.register(definition, (RegisteredOperation(operation, ProjectsInput, ProjectsResult, read_projects),))
