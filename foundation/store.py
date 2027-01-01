import os

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(primary_key=True)
    identity: Mapped[str] = mapped_column(unique=True)
    label: Mapped[str]
    password: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="ACTIVE", server_default="ACTIVE")
    auth_version: Mapped[int] = mapped_column(default=0, server_default="0")


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    expires: Mapped[int]
    github_token: Mapped[str | None]
    auth_method: Mapped[str] = mapped_column(default="local", server_default="legacy")
    created_at: Mapped[int] = mapped_column(default=0, server_default="0")
    auth_version: Mapped[int] = mapped_column(default=0, server_default="0")


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    __table_args__ = (UniqueConstraint("issuer", "subject"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    issuer: Mapped[str]
    subject: Mapped[str]
    created_at: Mapped[int]


class IdentityLoginAttempt(Base):
    __tablename__ = "identity_login_attempts"
    id: Mapped[str] = mapped_column(primary_key=True)
    browser_hash: Mapped[str]
    nonce_hash: Mapped[str]
    verifier_ciphertext: Mapped[str]
    config_digest: Mapped[str]
    expires_at: Mapped[int]
    purpose: Mapped[str]
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    session_id: Mapped[str | None]


class IdentityAudit(Base):
    __tablename__ = "identity_audit"
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str]
    target: Mapped[str]
    created_at: Mapped[int]


class OAuthAttempt(Base):
    __tablename__ = "oauth_attempts"
    id: Mapped[str] = mapped_column(primary_key=True)
    expires: Mapped[int]


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str] = mapped_column(default="LEGACY", server_default="LEGACY")


class AccountOAuthAttempt(Base):
    __tablename__ = "account_oauth_attempts"
    id: Mapped[str] = mapped_column(primary_key=True)
    state_hash: Mapped[str] = mapped_column(unique=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    session_id: Mapped[str]
    provider_id: Mapped[str]
    callback_uri: Mapped[str]
    expires: Mapped[int] = mapped_column(index=True)
    status: Mapped[str]
    encrypted_payload: Mapped[str | None]


class OrganizationMember(Base):
    __tablename__ = "organization_members"
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str]
    status: Mapped[str] = mapped_column(default="ACTIVE", server_default="ACTIVE")


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(primary_key=True)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"))
    name: Mapped[str]
    model_key: Mapped[str | None]


class WorkspaceModel(Base):
    __tablename__ = "workspace_models"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    provider: Mapped[str]
    model: Mapped[str]


class WorkspaceProviderKey(Base):
    __tablename__ = "workspace_provider_keys"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    provider: Mapped[str] = mapped_column(primary_key=True)
    ciphertext: Mapped[str]


class WorkspaceCustomServer(Base):
    """The model server a workspace owner named. Its key is the workspace's "custom" provider key."""

    __tablename__ = "workspace_custom_servers"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    base_url: Mapped[str]
    model: Mapped[str]
    tools: Mapped[bool]
    checked_at: Mapped[int]


class ProjectSetting(Base):
    """One setting or key of a project's app. The value is encrypted and only the runner reads it."""

    __tablename__ = "project_settings"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    ciphertext: Mapped[str]
    updated_at: Mapped[int]


class WorkspaceRoute(Base):
    __tablename__ = "workspace_routes"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    task_type: Mapped[str] = mapped_column(primary_key=True)
    provider: Mapped[str]
    model: Mapped[str]
    fallback_provider: Mapped[str | None]
    fallback_model: Mapped[str | None]


class Member(Base):
    __tablename__ = "members"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str]
    status: Mapped[str] = mapped_column(default="ACTIVE", server_default="ACTIVE")


class Repository(Base):
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("workspace_id", "github_id"),
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(["workspace_id", "connected_by"], ["members.workspace_id", "members.user_id"]),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str]
    connected_by: Mapped[str]
    github_id: Mapped[int] = mapped_column(BigInteger)
    installation_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str]
    revoked: Mapped[bool] = mapped_column(default=False)
    commit: Mapped[str | None]
    head_epoch: Mapped[int] = mapped_column(default=0)
    needs_index: Mapped[bool] = mapped_column(default=True)
    partial_index: Mapped[bool] = mapped_column(default=False)


class ConnectorInstance(Base):
    __tablename__ = "connector_instances"
    __table_args__ = (
        UniqueConstraint("workspace_id", "connector_id", "repository_id"),
        ForeignKeyConstraint(["workspace_id", "repository_id"], ["repositories.workspace_id", "repositories.id"]),
        ForeignKeyConstraint(["workspace_id", "owner_id"], ["members.workspace_id", "members.user_id"]),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str]
    connector_id: Mapped[str]
    connector_version: Mapped[str]
    repository_id: Mapped[str]
    owner_id: Mapped[str]
    installation_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int]
    last_verified_at: Mapped[int]
    last_success_at: Mapped[int | None]
    revoked_at: Mapped[int | None]
    revision: Mapped[int] = mapped_column(default=1)


class WorkspaceConnectorSetting(Base):
    __tablename__ = "workspace_connector_settings"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    connector_id: Mapped[str] = mapped_column(primary_key=True)
    connector_version: Mapped[str]
    enabled: Mapped[bool]
    updated_at: Mapped[int]
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id"), default=None)
    configuration_json: Mapped[str | None] = mapped_column(default=None)
    revision: Mapped[int] = mapped_column(default=1)


class Document(Base):
    __tablename__ = "repository_documents"
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), primary_key=True)
    path: Mapped[str] = mapped_column(primary_key=True)
    blob_sha: Mapped[str]
    text: Mapped[str]


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "user_id"], ["members.workspace_id", "members.user_id"]),
        ForeignKeyConstraint(["workspace_id", "repository_id"], ["repositories.workspace_id", "repositories.id"]),
    )
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    workspace_id: Mapped[str]
    user_id: Mapped[str]
    repository_id: Mapped[str | None]
    project_id: Mapped[str | None] = mapped_column(default=None)
    conversation_id: Mapped[str | None] = mapped_column(default=None)
    role: Mapped[str]
    text: Mapped[str]
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), unique=True, default=None)
    commit_sha: Mapped[str | None] = mapped_column(default=None)
    provenance_json: Mapped[str | None] = mapped_column(default=None)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "user_id"], ["members.workspace_id", "members.user_id"]),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str]
    user_id: Mapped[str]
    repository_id: Mapped[str | None]
    project_id: Mapped[str | None]
    account_resource_id: Mapped[str | None] = mapped_column(default=None)
    title: Mapped[str]
    updated_at: Mapped[int]
    api_token_id: Mapped[str | None] = mapped_column(default=None)  # the key of another app that started it


class Delivery(Base):
    __tablename__ = "github_deliveries"
    id: Mapped[str] = mapped_column(primary_key=True)
    received_at: Mapped[int]

class ProviderWebhookDelivery(Base):
    __tablename__ = "provider_webhook_deliveries"
    provider: Mapped[str] = mapped_column(primary_key=True)
    delivery_id: Mapped[str] = mapped_column(primary_key=True)
    received_at: Mapped[int]


class Plan(Base):
    __tablename__ = "engineering_plans"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "author_id"], ["members.workspace_id", "members.user_id"]),
        ForeignKeyConstraint(["workspace_id", "repository_id"], ["repositories.workspace_id", "repositories.id"]),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str]
    author_id: Mapped[str]
    repository_id: Mapped[str]
    revision: Mapped[int]
    digest: Mapped[str]
    payload: Mapped[str]
    created_at: Mapped[int]
    status: Mapped[str]
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[int | None]
    next_step: Mapped[int] = mapped_column(default=0)


class PlanResult(Base):
    __tablename__ = "engineering_plan_results"
    plan_id: Mapped[str] = mapped_column(ForeignKey("engineering_plans.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    result: Mapped[str]
    recorded_at: Mapped[int]


class CloudConnection(Base):
    __tablename__ = "cloud_connections"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    provider: Mapped[str]
    name: Mapped[str]
    auth_mode: Mapped[str]
    identity_ref: Mapped[str]
    region: Mapped[str]
    created_at: Mapped[int]


class DeploymentRecord(Base):
    __tablename__ = "deployment_records"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    repository_id: Mapped[str | None]
    cloud_connection_id: Mapped[str] = mapped_column(ForeignKey("cloud_connections.id"))
    environment: Mapped[str]
    provider: Mapped[str]
    target_service: Mapped[str]
    artifact_ref: Mapped[str]
    status: Mapped[str]
    iac_preview: Mapped[str]
    created_at: Mapped[int]


class AutomationRule(Base):
    __tablename__ = "automation_rules"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    name: Mapped[str]
    trigger_type: Mapped[str]
    action: Mapped[str]
    cooldown_seconds: Mapped[int] = mapped_column(default=900)
    max_attempts: Mapped[int] = mapped_column(default=3)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[int]


class ChatGoalRecord(Base):
    """One request for several jobs, kept so it survives a closed tab. The ticks come from the other records."""
    __tablename__ = "chat_goals"
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    text: Mapped[str]
    trained: Mapped[str | None] = mapped_column(default=None)  # "" means training found nothing to change
    updated_at: Mapped[int]


class AutoJobRecord(Base):
    """Auto-approve of one chat. It works for the person who turned it on, and only while that sign-in lasts."""
    __tablename__ = "auto_jobs"
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    session_id: Mapped[str]
    state: Mapped[str]  # WORKING and YOU go on; DONE, STOPPED and OFF have ended
    said: Mapped[str]
    memory_json: Mapped[str]
    started_at: Mapped[int]
    updated_at: Mapped[int]


class IncidentRecord(Base):
    __tablename__ = "incident_records"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    title: Mapped[str]
    severity: Mapped[str]
    source: Mapped[str]
    status: Mapped[str]
    remediation_plan: Mapped[str]
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[int]


class UsageEvent(Base):
    __tablename__ = "usage_events"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    category: Mapped[str]
    units: Mapped[int]
    detail: Mapped[str]
    recorded_at: Mapped[int]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    actor_id: Mapped[str]
    action: Mapped[str]
    target: Mapped[str]
    decision: Mapped[str]
    detail: Mapped[str]
    recorded_at: Mapped[int]
    prev_hash: Mapped[str] = mapped_column(default="")
    event_hash: Mapped[str] = mapped_column(default="")
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), index=True, default=None)
    receipt_json: Mapped[str | None] = mapped_column(default=None)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    use_case_id: Mapped[str]
    agent_role: Mapped[str]
    autonomy_level: Mapped[str]
    status: Mapped[str]
    summary: Mapped[str]
    created_at: Mapped[int]
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), default=None)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), default=None)
    thread_id: Mapped[str | None] = mapped_column(default=None, index=True)
    result_json: Mapped[str | None] = mapped_column(default=None)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    allowance_root_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), default=None)


class GraphRunEvent(Base):
    __tablename__ = "graph_run_events"
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    timestamp_ms: Mapped[int] = mapped_column(BigInteger)
    payload_json: Mapped[str]


class GraphThread(Base):
    __tablename__ = "graph_threads"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "user_id"], ["members.workspace_id", "members.user_id"]),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id"), default=None)
    repository_id: Mapped[str | None] = mapped_column(ForeignKey("repositories.id"), default=None)
    active_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"))
    generation: Mapped[int]
    status: Mapped[str]
    allowance_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), default=None)


class RunAllowance(Base):
    __tablename__ = "run_allowances"
    root_run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), primary_key=True)
    limits_json: Mapped[str]
    consumed_units: Mapped[int] = mapped_column(default=0)
    reserved_units: Mapped[int] = mapped_column(default=0)
    model_calls: Mapped[int] = mapped_column(default=0)
    tool_calls: Mapped[int] = mapped_column(default=0)
    delegations: Mapped[int] = mapped_column(default=0)
    reserved_cost_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    estimated_cost_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    deadline_at: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(default="ACTIVE")


class ModelReservation(Base):
    __tablename__ = "model_reservations"
    id: Mapped[str] = mapped_column(primary_key=True)
    root_run_id: Mapped[str] = mapped_column(ForeignKey("run_allowances.root_run_id"))
    attempt_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"))
    generation: Mapped[int | None]
    state: Mapped[str]
    capacity_units: Mapped[int]
    capacity_cost_micros: Mapped[int] = mapped_column(BigInteger)
    actual_input: Mapped[int | None]
    actual_output: Mapped[int | None]
    identity_json: Mapped[str]
    created_at: Mapped[int] = mapped_column(BigInteger)


class GraphPlanConsumption(Base):
    __tablename__ = "graph_plan_consumptions"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    plan_digest: Mapped[str] = mapped_column(primary_key=True)
    thread_id: Mapped[str] = mapped_column(ForeignKey("graph_threads.id"))


class AgentStageState(Base):
    __tablename__ = "agent_stage_state"
    thread_id: Mapped[str] = mapped_column(ForeignKey("graph_threads.id"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    payload_json: Mapped[str]


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str]
    prefix: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    scopes: Mapped[str]
    created_at: Mapped[int]
    revoked: Mapped[bool] = mapped_column(default=False)
    expires_at: Mapped[int | None] = mapped_column(default=None)


class McpIntegration(Base):
    __tablename__ = "mcp_integrations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    name: Mapped[str]
    endpoint: Mapped[str]
    allowed_capabilities: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[int]


class WorkspaceControl(Base):
    __tablename__ = "workspace_controls"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    kill_switch_state: Mapped[str] = mapped_column(default="normal")
    max_autonomy: Mapped[str] = mapped_column(default="L2")
    updated_by: Mapped[str]
    updated_at: Mapped[int]


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    name: Mapped[str]
    constraints_json: Mapped[str] = mapped_column(default="{}")
    active_source_id: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ProjectSourceRecord(Base):
    __tablename__ = "project_sources"
    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    source_type: Mapped[str]
    label: Mapped[str]
    provider: Mapped[str | None] = mapped_column(default=None)
    commit_sha: Mapped[str | None] = mapped_column(default=None)
    connection_id: Mapped[str | None] = mapped_column(default=None)
    resource_id: Mapped[str | None] = mapped_column(default=None)
    local_grant_id: Mapped[str | None] = mapped_column(ForeignKey("local_directory_grants.id"), default=None)
    snapshot_json: Mapped[str] = mapped_column(default="[]")
    maturity: Mapped[str] = mapped_column(default="T3")
    stale: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[int]
    updated_at: Mapped[int]


class LocalEnrollmentToken(Base):
    __tablename__ = "local_enrollment_tokens"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    created_by: Mapped[str]
    device_name: Mapped[str]
    expires_at: Mapped[int]
    consumed_at: Mapped[int | None] = mapped_column(default=None)
    revoked: Mapped[bool] = mapped_column(default=False)


class EnrolledDevice(Base):
    __tablename__ = "enrolled_devices"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    enrolled_by: Mapped[str]
    display_name: Mapped[str]
    os_family: Mapped[str]
    arch: Mapped[str]
    agent_version: Mapped[str]
    session_hash: Mapped[str]
    session_expires_at: Mapped[int]
    capabilities_json: Mapped[str] = mapped_column(default="[]")
    environment_json: Mapped[str] = mapped_column(default="{}")
    status: Mapped[str] = mapped_column(default="online")
    last_seen_at: Mapped[int]
    created_at: Mapped[int]


class LocalDirectoryGrant(Base):
    __tablename__ = "local_directory_grants"
    id: Mapped[str] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("enrolled_devices.id"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str | None] = mapped_column(default=None)
    canonical_root: Mapped[str]
    allowed_ops_json: Mapped[str] = mapped_column(default='["list","read","hash","snapshot","env_inspect"]')
    grant_revision: Mapped[int] = mapped_column(default=1)
    expires_at: Mapped[int]
    revoked: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[int]


class LocalOperation(Base):
    __tablename__ = "local_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    device_id: Mapped[str] = mapped_column(ForeignKey("enrolled_devices.id"))
    grant_id: Mapped[str | None] = mapped_column(default=None)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), default=None)
    operation_type: Mapped[str]
    payload_json: Mapped[str] = mapped_column(default="{}")
    status: Mapped[str] = mapped_column(default="QUEUED")
    result_json: Mapped[str] = mapped_column(default="{}")
    lease_expires_at: Mapped[int]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ConnectorOperation(Base):
    __tablename__ = "connector_operations"
    __table_args__ = (UniqueConstraint("workspace_id", "idempotency_key"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    connector_id: Mapped[str]
    instance_id: Mapped[str]
    capability_id: Mapped[str]
    actor_id: Mapped[str]
    operation_digest: Mapped[str]
    idempotency_key: Mapped[str]
    payload_json: Mapped[str]
    result_json: Mapped[str] = mapped_column(default="{}")
    status: Mapped[str] = mapped_column(default="PENDING")
    deadline: Mapped[int]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class CloudOwnershipRecord(Base):
    __tablename__ = "cloud_ownership_records"
    canonical_id: Mapped[str] = mapped_column(primary_key=True)
    ownership_json: Mapped[str]
    connection_revision: Mapped[int]
    registration_grant_id: Mapped[str]
    registration_grant_revision: Mapped[int]
    registered_by: Mapped[str]


class CloudResourceReservation(Base):
    __tablename__ = "cloud_resource_reservations"
    canonical_id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str]
    project_id: Mapped[str]
    operation_id: Mapped[str]
    worker_id: Mapped[str]
    authority: Mapped[str]
    lease_expires_at: Mapped[int]


class RequirementsProfileRecord(Base):
    __tablename__ = "requirements_profiles"
    __table_args__ = (UniqueConstraint("workspace_id", "project_id", "revision"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    conversation_id: Mapped[str | None] = mapped_column(default=None)
    revision: Mapped[int]
    parent_revision: Mapped[int | None] = mapped_column(default=None)
    readiness_status: Mapped[str]
    revision_digest: Mapped[str]
    source_snapshot_id: Mapped[str | None] = mapped_column(default=None)
    source_revision: Mapped[str | None] = mapped_column(default=None)
    profile_json: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ArchitectureGenerationRecord(Base):
    __tablename__ = "architecture_generations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    requirements_profile_id: Mapped[str]
    requirements_revision: Mapped[int]
    source_revision: Mapped[str | None] = mapped_column(default=None)
    catalogue_version: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    result_json: Mapped[str]
    created_at: Mapped[int]


class PipelineGenerationRecord(Base):
    __tablename__ = "pipeline_generations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    architecture_generation_id: Mapped[str]
    requirements_revision: Mapped[int]
    source_revision: Mapped[str | None] = mapped_column(default=None)
    catalogue_version: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    result_json: Mapped[str]
    created_at: Mapped[int]


class CompatibilityEvaluationRecord(Base):
    __tablename__ = "compatibility_evaluations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    requirements_revision: Mapped[int]
    architecture_generation_id: Mapped[str]
    pipeline_generation_id: Mapped[str | None] = mapped_column(default=None)
    source_revision: Mapped[str | None] = mapped_column(default=None)
    preference_profile_name: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    result_json: Mapped[str]
    created_at: Mapped[int]


class ArtifactBundleRecord(Base):
    __tablename__ = "artifact_bundles"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    requirements_revision: Mapped[int]
    architecture_candidate_id: Mapped[str]
    pipeline_candidate_id: Mapped[str]
    evaluation_id: Mapped[str]
    source_revision: Mapped[str | None] = mapped_column(default=None)
    bundle_fingerprint: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    bundle_json: Mapped[str]
    created_at: Mapped[int]


class CostEstimateRecord(Base):
    __tablename__ = "cost_estimates"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    requirements_revision: Mapped[int]
    architecture_candidate_id: Mapped[str]
    pipeline_candidate_id: Mapped[str]
    evaluation_id: Mapped[str]
    artifact_bundle_id: Mapped[str | None] = mapped_column(default=None)
    source_revision: Mapped[str | None] = mapped_column(default=None)
    estimate_fingerprint: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    estimate_json: Mapped[str]
    created_at: Mapped[int]


class ComparisonSnapshotRecord(Base):
    __tablename__ = "comparison_snapshots"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    requirements_revision: Mapped[int]
    source_revision: Mapped[str]
    evaluation_id: Mapped[str]
    comparison_fingerprint: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    comparison_json: Mapped[str]
    created_at: Mapped[int]


class EngineeringDecisionRecordDB(Base):
    __tablename__ = "engineering_decisions"
    id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(default=1)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    comparison_id: Mapped[str]
    requirements_revision: Mapped[int]
    selected_candidate_id: Mapped[str]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    decision_json: Mapped[str]
    created_at: Mapped[int]


class EngineeringWorkflowRecord(Base):
    __tablename__ = "engineering_workflows"
    id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(default=1)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    conversation_id: Mapped[str | None] = mapped_column(default=None)
    thread_id: Mapped[str | None] = mapped_column(default=None)
    requirements_revision: Mapped[int]
    status: Mapped[str]
    stale: Mapped[bool] = mapped_column(default=False)
    workflow_json: Mapped[str]
    created_at: Mapped[int]


class EngineeringWorkflowRunRecord(Base):
    __tablename__ = "engineering_workflow_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "created_by", "idempotency_key"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    repository_record_id: Mapped[str]
    github_repository_id: Mapped[int] = mapped_column(BigInteger)
    installation_id: Mapped[int] = mapped_column(BigInteger)
    repository_full_name: Mapped[str]
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_by_role: Mapped[str]
    status: Mapped[str]
    objective: Mapped[str]
    request_json: Mapped[str] = mapped_column(default="{}")
    result_json: Mapped[str | None] = mapped_column(default=None)
    failure_json: Mapped[str | None] = mapped_column(default=None)
    proposal_id: Mapped[str | None] = mapped_column(default=None)
    proposal_digest: Mapped[str | None] = mapped_column(default=None)
    approval_digest: Mapped[str | None] = mapped_column(default=None)
    approval_json: Mapped[str | None] = mapped_column(default=None)
    idempotency_key: Mapped[str | None] = mapped_column(default=None)
    request_hash: Mapped[str] = mapped_column(default="")
    attempt: Mapped[int] = mapped_column(default=1)
    state_revision: Mapped[int] = mapped_column(default=1, server_default="1")
    lease_token: Mapped[str | None] = mapped_column(default=None)
    lease_owner: Mapped[str | None] = mapped_column(default=None)
    lease_expires_at: Mapped[int | None] = mapped_column(default=None)
    created_at: Mapped[int]
    updated_at: Mapped[int]
    resumed_at: Mapped[int | None] = mapped_column(default=None)


class EngineeringWorkflowAuditEventRecord(Base):
    __tablename__ = "engineering_workflow_audit_events"
    __table_args__ = (
        UniqueConstraint("workflow_id", "sequence"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    workflow_id: Mapped[str] = mapped_column(ForeignKey("engineering_workflow_runs.id"))
    sequence: Mapped[int]
    stage: Mapped[str]
    status: Mapped[str]
    recorded_at: Mapped[str]
    detail_json: Mapped[str] = mapped_column(default="{}")
    prev_digest: Mapped[str]
    event_digest: Mapped[str]


class ConversationWorkflowLink(Base):
    """Durable, tenant-scoped association between a conversation, messages, agent run, and workflow."""
    __tablename__ = "conversation_workflow_links"
    __table_args__ = (
        Index(
            "uq_conv_wf_link_with_msg",
            "workspace_id",
            "conversation_id",
            "user_message_id",
            "workflow_id",
            unique=True,
            sqlite_where=text("user_message_id IS NOT NULL"),
            postgresql_where=text("user_message_id IS NOT NULL"),
        ),
        Index(
            "uq_conv_wf_link_no_msg",
            "workspace_id",
            "conversation_id",
            "workflow_id",
            unique=True,
            sqlite_where=text("user_message_id IS NULL"),
            postgresql_where=text("user_message_id IS NULL"),
        ),
        Index("ix_conv_wf_links_conv_created", "workspace_id", "conversation_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    user_message_id: Mapped[int | None] = mapped_column(ForeignKey("chat_messages.id"), default=None)
    assistant_message_id: Mapped[int | None] = mapped_column(ForeignKey("chat_messages.id"), default=None)
    agent_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), default=None)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    workflow_id: Mapped[str] = mapped_column(ForeignKey("engineering_workflow_runs.id"))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ProjectOnboardingOperation(Base):
    """Idempotent project creation + repository attachment operation scoped by workspace and creator.

    ``source_id`` intentionally omits a hard foreign key to ``project_sources.id`` so that
    detaching or deleting a project source never blocks or erases historical onboarding records.
    """
    __tablename__ = "project_onboarding_operations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "created_by", "operation_key", name="uq_proj_onboard_op_key"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    operation_key: Mapped[str]
    request_hash: Mapped[str]
    status: Mapped[str]  # PROJECT_CREATED | SOURCE_ATTACHED
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id"), default=None)
    source_id: Mapped[str | None] = mapped_column(default=None)
    connection_id: Mapped[str | None] = mapped_column(default=None)
    resource_id: Mapped[str | None] = mapped_column(default=None)
    label: Mapped[str | None] = mapped_column(default=None)
    last_error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[int]
    updated_at: Mapped[int]


class EngineeringExecutionPlanRecord(Base):
    __tablename__ = "engineering_execution_plans"
    __table_args__ = (
        UniqueConstraint("workspace_id", "workflow_id", "revision"),
        UniqueConstraint("workflow_id", "content_digest"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    workflow_id: Mapped[str] = mapped_column(ForeignKey("engineering_workflow_runs.id"))
    repository_record_id: Mapped[str]
    github_repository_id: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[int]
    parent_revision_id: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str]
    base_commit: Mapped[str | None] = mapped_column(default=None)
    evidence_digest: Mapped[str]
    diagnosis_digest: Mapped[str]
    patch_digest: Mapped[str | None] = mapped_column(default=None)
    validation_contract_revision: Mapped[str]
    content_digest: Mapped[str]
    payload_json: Mapped[str]
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_by_role: Mapped[str]
    created_at: Mapped[int]


class GitHubProposalRecord(Base):
    __tablename__ = "github_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    repository_id: Mapped[int]
    installation_id: Mapped[int]
    base_commit: Mapped[str]
    target_branch: Mapped[str]
    proposal_digest: Mapped[str]
    approval_digest: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[int]


class GitHubOperationRecord(Base):
    __tablename__ = "github_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    repository_id: Mapped[int]
    operation_type: Mapped[str]
    params_digest: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class GitHubWebhookEventRecord(Base):
    __tablename__ = "github_webhook_events"
    delivery_id: Mapped[str] = mapped_column(primary_key=True)
    event_type: Mapped[str]
    repository_id: Mapped[int | None] = mapped_column(default=None)
    payload_digest: Mapped[str]
    event_json: Mapped[str]
    received_at: Mapped[int]


class JenkinsConnectionRecord(Base):
    __tablename__ = "jenkins_connections"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    controller_url: Mapped[str]
    allowed_job_prefix: Mapped[str] = mapped_column(default="")
    credential_ref: Mapped[str]
    revision: Mapped[int] = mapped_column(default=1)
    revoked: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[int]


class JenkinsProposalRecord(Base):
    __tablename__ = "jenkins_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    controller_url: Mapped[str]
    job_path: Mapped[str]
    config_fingerprint: Mapped[str]
    proposal_digest: Mapped[str]
    approval_digest: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[int]


class JenkinsOperationRecord(Base):
    __tablename__ = "jenkins_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    controller_url: Mapped[str]
    job_path: Mapped[str]
    operation_type: Mapped[str]
    params_digest: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class WorkingMemoryRecord(Base):
    __tablename__ = "agent_working_memory"
    __table_args__ = (UniqueConstraint("workspace_id", "project_id", "thread_id", "user_id"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    conversation_id: Mapped[str | None] = mapped_column(default=None)
    repository_id: Mapped[str | None] = mapped_column(default=None)
    thread_id: Mapped[str]
    revision: Mapped[int] = mapped_column(default=1)
    memory_json: Mapped[str]
    updated_at: Mapped[int]
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), default=None)


class SelfServiceConnectionRecord(Base):
    __tablename__ = "self_service_connections"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str | None] = mapped_column(default=None)
    owner_id: Mapped[str]
    provider_id: Mapped[str]
    ownership_scope: Mapped[str] = mapped_column(default="PERSONAL")
    route: Mapped[str] = mapped_column(default="DIRECT_PROVIDER")
    credential_ref: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="DRAFT")
    revision: Mapped[int] = mapped_column(default=1)
    connection_json: Mapped[str]
    updated_at: Mapped[int]


class ResourceGrantRecord(Base):
    __tablename__ = "resource_grants"
    id: Mapped[str] = mapped_column(primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("self_service_connections.id"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str | None] = mapped_column(default=None)
    actor_id: Mapped[str]
    resource_id: Mapped[str]
    status: Mapped[str] = mapped_column(default="ACTIVE")
    grant_json: Mapped[str]
    updated_at: Mapped[int]


class CustomMcpServerRecord(Base):
    __tablename__ = "custom_mcp_servers"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str | None] = mapped_column(default=None)
    owner_id: Mapped[str]
    name: Mapped[str]
    status: Mapped[str] = mapped_column(default="DISCOVERED")
    server_json: Mapped[str]
    updated_at: Mapped[int]


class TechKnowledgeEntry(Base):
    __tablename__ = "tech_knowledge_entries"
    id: Mapped[str] = mapped_column(primary_key=True)
    canonical_name: Mapped[str]
    category: Mapped[str]
    kind: Mapped[str] = mapped_column(default="product")
    aliases_json: Mapped[str] = mapped_column(default="[]")
    license_name: Mapped[str | None] = mapped_column(default=None)
    maturity: Mapped[str] = mapped_column(default="T0")
    updated_at: Mapped[int]


class TechKnowledgeSource(Base):
    __tablename__ = "tech_knowledge_sources"
    id: Mapped[str] = mapped_column(primary_key=True)
    technology_id: Mapped[str] = mapped_column(ForeignKey("tech_knowledge_entries.id"))
    canonical_url: Mapped[str]
    source_category: Mapped[str]
    authority: Mapped[str] = mapped_column(default="official")
    retrieval_method: Mapped[str] = mapped_column(default="direct_http")
    auth_required: Mapped[bool] = mapped_column(default=False)
    allowed_scope: Mapped[str] = mapped_column(default="")
    refresh_interval_seconds: Mapped[int] = mapped_column(default=604800)
    policy_state: Mapped[str] = mapped_column(default="enabled")
    last_attempted_at: Mapped[int | None] = mapped_column(default=None)
    last_succeeded_at: Mapped[int | None] = mapped_column(default=None)
    current_revision_hash: Mapped[str | None] = mapped_column(default=None)
    etag: Mapped[str | None] = mapped_column(default=None)
    last_modified: Mapped[str | None] = mapped_column(default=None)
    freshness_status: Mapped[str] = mapped_column(default="unverified")
    last_error: Mapped[str | None] = mapped_column(default=None)
    restrictions: Mapped[str] = mapped_column(default="")


class TechKnowledgeEvidence(Base):
    __tablename__ = "tech_knowledge_evidence"
    id: Mapped[str] = mapped_column(primary_key=True)
    technology_id: Mapped[str] = mapped_column(ForeignKey("tech_knowledge_entries.id"))
    source_id: Mapped[str | None] = mapped_column(default=None)
    workspace_id: Mapped[str | None] = mapped_column(default=None)
    source_url: Mapped[str]
    canonical_url: Mapped[str | None] = mapped_column(default=None)
    source_type: Mapped[str]
    trust_classification: Mapped[str] = mapped_column(default="official")
    source_version: Mapped[str | None] = mapped_column(default=None)
    document_title: Mapped[str] = mapped_column(default="")
    relevant_heading: Mapped[str] = mapped_column(default="")
    retrieved_at: Mapped[int]
    last_verified_at: Mapped[int]
    published_at: Mapped[str | None] = mapped_column(default=None)
    content_hash: Mapped[str]
    etag: Mapped[str | None] = mapped_column(default=None)
    last_modified: Mapped[str | None] = mapped_column(default=None)
    excerpt: Mapped[str] = mapped_column(default="")
    chunks_json: Mapped[str] = mapped_column(default="[]")
    freshness_ttl_seconds: Mapped[int] = mapped_column(default=604800)
    freshness_status: Mapped[str] = mapped_column(default="fresh")
    knowledge_state: Mapped[str] = mapped_column(default="VERIFIED_AT_RETRIEVAL")
    provider_used: Mapped[str] = mapped_column(default="direct_http")
    retrieval_outcome: Mapped[str] = mapped_column(default="ok")


class TechKnowledgeEdge(Base):
    __tablename__ = "tech_knowledge_edges"
    id: Mapped[str] = mapped_column(primary_key=True)
    source_tech: Mapped[str]
    relation: Mapped[str]
    target_tech: Mapped[str]
    evidence_id: Mapped[str | None] = mapped_column(default=None)
    provenance: Mapped[str] = mapped_column(default="officially_documented")
    created_at: Mapped[int]


class TechRefreshJob(Base):
    __tablename__ = "tech_refresh_jobs"
    id: Mapped[str] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("tech_knowledge_sources.id"))
    technology_id: Mapped[str]
    status: Mapped[str] = mapped_column(default="PENDING")
    priority: Mapped[int] = mapped_column(default=5)
    attempts: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int] = mapped_column(default=3)
    next_run_at: Mapped[int]
    lease_owner: Mapped[str | None] = mapped_column(default=None)
    lease_expires_at: Mapped[int | None] = mapped_column(default=None)
    last_error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[int]
    updated_at: Mapped[int]


class MageProposalRecord(Base):
    __tablename__ = "mage_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    connection_id: Mapped[str]
    pipeline_uuid: Mapped[str]
    schedule_id: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class MageOperationRecord(Base):
    __tablename__ = "mage_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    pipeline_uuid: Mapped[str]
    operation_type: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    proposal_id: Mapped[str | None] = mapped_column(default=None)
    credential_ref: Mapped[str | None] = mapped_column(default=None)
    credential_version: Mapped[int | None] = mapped_column(default=None)
    updated_at: Mapped[int]


class GitLabProposalRecord(Base):
    __tablename__ = "gitlab_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    instance_url: Mapped[str]
    project_path: Mapped[str]
    ref: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class GitLabOperationRecord(Base):
    __tablename__ = "gitlab_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    project_path: Mapped[str]
    operation_type: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class AzureDevOpsProposalRecord(Base):
    __tablename__ = "azure_devops_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    org_url: Mapped[str]
    az_project: Mapped[str]
    pipeline_id: Mapped[int]
    branch_ref: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class AzureDevOpsOperationRecord(Base):
    __tablename__ = "azure_devops_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    az_project: Mapped[str]
    pipeline_id: Mapped[int]
    operation_type: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class ContainerProposalRecord(Base):
    __tablename__ = "container_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    proposal_kind: Mapped[str]
    runtime_kind: Mapped[str]
    target_ref: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ContainerOperationRecord(Base):
    __tablename__ = "container_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    runtime_kind: Mapped[str]
    operation_type: Mapped[str]
    target_ref: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class ToolInstallProposalRecord(Base):
    __tablename__ = "tool_install_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    device_id: Mapped[str]
    tool_id: Mapped[str]
    exact_version: Mapped[str]
    strategy: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class ToolInstallOperationRecord(Base):
    __tablename__ = "tool_install_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    device_id: Mapped[str]
    tool_id: Mapped[str]
    exact_version: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class SshConnectionRecord(Base):
    __tablename__ = "ssh_connections"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    owner_id: Mapped[str]
    host: Mapped[str]
    port: Mapped[int] = mapped_column(default=22)
    username: Mapped[str]
    route: Mapped[str] = mapped_column(default="DIRECT_BACKEND")
    device_id: Mapped[str | None] = mapped_column(default=None)
    authorized_root: Mapped[str] = mapped_column(default="/srv/app")
    credential_ref: Mapped[str | None] = mapped_column(default=None)
    host_fingerprint: Mapped[str]
    host_verified: Mapped[bool] = mapped_column(default=True)
    revoked: Mapped[bool] = mapped_column(default=False)
    config_json: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class SshProposalRecord(Base):
    __tablename__ = "ssh_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    connection_id: Mapped[str]
    operation_id: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class SshOperationRecord(Base):
    __tablename__ = "ssh_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    connection_id: Mapped[str]
    ssh_operation_id: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class IacProposalRecord(Base):
    __tablename__ = "iac_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    engine: Mapped[str]
    saved_plan_sha256: Mapped[str]
    config_digest: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class IacOperationRecord(Base):
    __tablename__ = "iac_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    engine: Mapped[str]
    saved_plan_sha256: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


class AnsibleProposalRecord(Base):
    __tablename__ = "ansible_proposals"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    playbook_digest: Mapped[str]
    digest: Mapped[str]
    status: Mapped[str] = mapped_column(default="PROPOSED")
    playbook_yaml: Mapped[str]
    proposal_json: Mapped[str]
    approval_json: Mapped[str | None] = mapped_column(default=None)
    created_by: Mapped[str]
    created_at: Mapped[int]
    updated_at: Mapped[int]


class AnsibleOperationRecord(Base):
    __tablename__ = "ansible_operations"
    id: Mapped[str] = mapped_column(primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    project_id: Mapped[str]
    state: Mapped[str]
    receipt_json: Mapped[str]
    updated_at: Mapped[int]


def database(url=None):
    url = url or os.getenv("MERCURIVOPS_DATABASE", "sqlite:///phase1.sqlite3")
    options = {"connect_args": {"connect_timeout": 5}} if str(url).startswith("postgresql") else {}
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True, **options)
    if engine.dialect.name == "sqlite":
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    return engine, sessionmaker(engine)


def ensure_schema_columns(engine):
    """Add compatible schema columns while preserving existing rows."""
    from foundation.persistence import persistence_mode
    if persistence_mode() == "production":
        raise ValueError("Production schema changes require explicit versioned migrations.")
    with engine.begin() as conn:
        for table, fields in {
            "users": [("status", "VARCHAR NOT NULL DEFAULT 'ACTIVE'"), ("auth_version", "INTEGER NOT NULL DEFAULT 0")],
            "sessions": [("auth_method", "VARCHAR NOT NULL DEFAULT 'legacy'"), ("created_at", "INTEGER NOT NULL DEFAULT 0"),
                         ("auth_version", "INTEGER NOT NULL DEFAULT 0")],
            "organizations": [("kind", "VARCHAR NOT NULL DEFAULT 'LEGACY'")],
            "organization_members": [("status", "VARCHAR NOT NULL DEFAULT 'ACTIVE'")],
            "members": [("status", "VARCHAR NOT NULL DEFAULT 'ACTIVE'")],
            "api_tokens": [("expires_at", "INTEGER")],
            "agent_working_memory": [("user_id", "VARCHAR REFERENCES users(id)"), ("repository_id", "VARCHAR")],
            "conversations": [("account_resource_id", "VARCHAR"), ("api_token_id", "VARCHAR")],
            "chat_messages": [("commit_sha", "VARCHAR"), ("provenance_json", "VARCHAR")],
        }.items():
            if not inspect(conn).has_table(table):
                continue
            columns = {c["name"] for c in inspect(conn).get_columns(table)}
            for name, ddl in fields:
                if name not in columns:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        if inspect(conn).has_table("sessions") and inspect(conn).has_table("users"):
            for prefix, method in (("email:%", "local"), ("github:%", "github")):
                conn.execute(text(
                    "UPDATE sessions SET auth_method=:method WHERE auth_method='legacy' "
                    "AND user_id IN (SELECT id FROM users WHERE identity LIKE :prefix)"
                ), {"method": method, "prefix": prefix})
        if inspect(conn).has_table("agent_working_memory"):
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_working_memory_owner ON agent_working_memory(workspace_id,project_id,thread_id,user_id)")
        run_cols = (
            {column["name"] for column in inspect(conn).get_columns("agent_runs")}
            if inspect(conn).has_table("agent_runs") else None
        )
        for name, ddl in (
            ("user_id", "VARCHAR REFERENCES users(id)"),
            ("conversation_id", "VARCHAR REFERENCES conversations(id)"),
            ("thread_id", "VARCHAR"), ("result_json", "VARCHAR"),
            ("cancel_requested", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("allowance_root_id", "VARCHAR REFERENCES agent_runs(id)"),
        ):
            if run_cols is not None and name not in run_cols:
                conn.exec_driver_sql(f"ALTER TABLE agent_runs ADD COLUMN {name} {ddl}")
        inspector = inspect(conn)
        if inspector.has_table("graph_threads") and "allowance_run_id" not in {column["name"] for column in inspector.get_columns("graph_threads")}:
            conn.exec_driver_sql("ALTER TABLE graph_threads ADD COLUMN allowance_run_id VARCHAR REFERENCES agent_runs(id)")
        if inspector.has_table("chat_messages"):
            chat_cols = {column["name"] for column in inspector.get_columns("chat_messages")}
            if "run_id" not in chat_cols:
                conn.exec_driver_sql("ALTER TABLE chat_messages ADD COLUMN run_id VARCHAR REFERENCES agent_runs(id)")
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_message_run ON chat_messages(run_id)")
            if "conversation_id" not in chat_cols:
                conn.exec_driver_sql("ALTER TABLE chat_messages ADD COLUMN conversation_id VARCHAR(32)")
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_chat_messages_conversation_id ON chat_messages (conversation_id)"
            )
        if inspector.has_table("audit_events"):
            audit_cols = {column["name"] for column in inspector.get_columns("audit_events")}
            if "conversation_id" not in audit_cols:
                conn.exec_driver_sql("ALTER TABLE audit_events ADD COLUMN conversation_id VARCHAR REFERENCES conversations(id)")
            if "receipt_json" not in audit_cols:
                conn.exec_driver_sql("ALTER TABLE audit_events ADD COLUMN receipt_json VARCHAR")
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_audit_events_conversation_id ON audit_events (conversation_id)")
        if inspector.has_table("project_sources"):
            columns = {column["name"] for column in inspector.get_columns("project_sources")}
            if "connection_id" not in columns:
                conn.exec_driver_sql("ALTER TABLE project_sources ADD COLUMN connection_id VARCHAR")
            if "resource_id" not in columns:
                conn.exec_driver_sql("ALTER TABLE project_sources ADD COLUMN resource_id VARCHAR")
            if "local_grant_id" not in columns:
                local_grant_ddl = (
                    "VARCHAR REFERENCES local_directory_grants(id)"
                    if inspector.has_table("local_directory_grants")
                    else "VARCHAR"
                )
                conn.exec_driver_sql(f"ALTER TABLE project_sources ADD COLUMN local_grant_id {local_grant_ddl}")
        if inspector.has_table("local_operations"):
            columns = {column["name"] for column in inspector.get_columns("local_operations")}
            if "conversation_id" not in columns:
                conn.exec_driver_sql("ALTER TABLE local_operations ADD COLUMN conversation_id VARCHAR REFERENCES conversations(id)")
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_local_operations_conversation_id ON local_operations (conversation_id)")
        if inspector.has_table("mage_operations"):
            mage_cols = {column["name"] for column in inspector.get_columns("mage_operations")}
            for name, ddl in (
                ("proposal_id", "VARCHAR"),
                ("credential_ref", "VARCHAR"),
                ("credential_version", "INTEGER"),
            ):
                if name not in mage_cols:
                    conn.exec_driver_sql(f"ALTER TABLE mage_operations ADD COLUMN {name} {ddl}")
        if inspector.has_table("workspace_connector_settings"):
            settings = {column["name"] for column in inspector.get_columns("workspace_connector_settings")}
            for name, ddl in (("project_id", "VARCHAR REFERENCES projects(id)"), ("configuration_json", "VARCHAR"),
                              ("revision", "INTEGER NOT NULL DEFAULT 1")):
                if name not in settings:
                    conn.exec_driver_sql(f"ALTER TABLE workspace_connector_settings ADD COLUMN {name} {ddl}")
        if inspector.has_table("self_service_connections"):
            ssc_cols = {column["name"] for column in inspector.get_columns("self_service_connections")}
            for name, ddl in (
                ("project_id", "VARCHAR"),
                ("ownership_scope", "VARCHAR NOT NULL DEFAULT 'PERSONAL'"),
                ("route", "VARCHAR NOT NULL DEFAULT 'DIRECT_PROVIDER'"),
                ("credential_ref", "VARCHAR"),
                ("status", "VARCHAR NOT NULL DEFAULT 'DRAFT'"),
                ("revision", "INTEGER NOT NULL DEFAULT 1"),
                ("connection_json", "VARCHAR NOT NULL DEFAULT '{}'"),
            ):
                if name not in ssc_cols:
                    conn.exec_driver_sql(f"ALTER TABLE self_service_connections ADD COLUMN {name} {ddl}")
        if inspector.has_table("engineering_workflow_runs"):
            wf_cols = {column["name"] for column in inspector.get_columns("engineering_workflow_runs")}
            for name, ddl in (
                ("failure_json", "VARCHAR"),
                ("proposal_id", "VARCHAR"),
                ("proposal_digest", "VARCHAR"),
                ("approval_digest", "VARCHAR"),
                ("approval_json", "VARCHAR"),
                ("idempotency_key", "VARCHAR"),
                ("request_hash", "VARCHAR NOT NULL DEFAULT ''"),
                ("attempt", "INTEGER NOT NULL DEFAULT 1"),
                ("state_revision", "INTEGER NOT NULL DEFAULT 1"),
                ("lease_token", "VARCHAR"),
                ("lease_owner", "VARCHAR"),
                ("lease_expires_at", "INTEGER"),
                ("resumed_at", "INTEGER"),
            ):
                if name not in wf_cols:
                    conn.exec_driver_sql(f"ALTER TABLE engineering_workflow_runs ADD COLUMN {name} {ddl}")
        if inspector.has_table("conversation_workflow_links"):
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_conv_wf_link_with_msg "
                "ON conversation_workflow_links (workspace_id, conversation_id, user_message_id, workflow_id) "
                "WHERE user_message_id IS NOT NULL"
            )
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_conv_wf_link_no_msg "
                "ON conversation_workflow_links (workspace_id, conversation_id, workflow_id) "
                "WHERE user_message_id IS NULL"
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_conv_wf_links_conv_created "
                "ON conversation_workflow_links (conversation_id, created_at)"
            )
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(audit_events)").fetchall()}
        if cols and "prev_hash" not in cols:
            conn.exec_driver_sql("ALTER TABLE audit_events ADD COLUMN prev_hash VARCHAR NOT NULL DEFAULT ''")
        if cols and "event_hash" not in cols:
            conn.exec_driver_sql("ALTER TABLE audit_events ADD COLUMN event_hash VARCHAR NOT NULL DEFAULT ''")
        chat_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(chat_messages)").fetchall()}
        if chat_cols and "project_id" not in chat_cols:
            conn.exec_driver_sql("ALTER TABLE chat_messages ADD COLUMN project_id VARCHAR")
