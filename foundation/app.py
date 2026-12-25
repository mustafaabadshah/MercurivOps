import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, SecretStr, ValidationError, model_validator
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from foundation import (
    agents,
    cloud,
    evals,
    extensions,
    github,
    intelligence,
    models,
    phase3_ops,
    phase4_operate,
    phase5_secure_opt,
    plans,
    policy,
    security_scan,
    tools,
    use_cases,
)
from foundation.account_routes import (
    account_access_token,
    account_key,
    authorize_gitlab_projects,
    install_account_oauth,
    read_gitlab_projects,
)
from foundation.agent_runtime import DEEPAGENTS_AVAILABLE, MercurivOpsAgentRuntime, chat_contract
from foundation.agent_runtime.adaptive_harness import AgentWorkingMemory
from foundation.agent_runtime.allowance import describe_allowance
from foundation.agent_runtime.capability_catalog import build_workspace_catalog
from foundation.agent_runtime.checkpointer import TenantCheckpointError
from foundation.agent_runtime.events import RunControl, stream_call
from foundation.agent_runtime.persistence import PostgresExecutionStore, RecoveryRequired, ThreadBusy
from foundation.agent_runtime.tool_adapter import ConnectorOffer, ToolRuntimeContext
from foundation.approval_binding import ApprovalBindingError, validate_plan_approval_binding
from foundation.authorization import Principal, authorize, connection_visible, current_membership
from foundation.document_review import DocumentReviewInput, advance_review, public_review, start_review
from foundation.env_loader import load_local_env
from foundation.github_account_routes import install_github_account_routes
from foundation.identity import active_user, allowed_methods, credential_current, resolve_authentication
from foundation.identity_routes import install_identity_routes
from foundation.integrations.broker import UnsupportedBrokerCapabilityError
from foundation.integrations.broker import get_active_integration_broker as active_integration_broker
from foundation.local_vault import windows_local_key
from foundation.login_throttle import LoginThrottle
from foundation.model_gateway import ModelConfigurationError, resolve_model
from foundation.observability.metrics import record_http_request
from foundation.path_safety import repository_relative_path
from foundation.persistence import (
    PersistenceUnavailable,
    persistence_mode,
    require_checkpoint_schema,
    require_revision,
    validate_schema,
)
from foundation.project_repository import select_project_repository
from foundation.routes.devices import serialize_enrolled_device
from foundation.routes.github_verification import install_github_verification_routes
from foundation.routes.health import install_health_routes
from foundation.routes.local_grants import (
    build_local_dir_preflight_payload,
    filter_grant_capabilities,
    format_grant_audit_label,
    normalize_canonical_root,
)
from foundation.store import (
    AgentRun,
    AnsibleOperationRecord,
    AnsibleProposalRecord,
    ApiToken,
    ArchitectureGenerationRecord,
    ArtifactBundleRecord,
    AuditEvent,
    AutomationRule,
    AzureDevOpsOperationRecord,
    AzureDevOpsProposalRecord,
    Base,
    ChatMessage,
    CloudConnection,
    CloudOwnershipRecord,
    CloudResourceReservation,
    ComparisonSnapshotRecord,
    CompatibilityEvaluationRecord,
    ConnectorInstance,
    ConnectorOperation,
    ContainerOperationRecord,
    ContainerProposalRecord,
    Conversation,
    ConversationWorkflowLink,
    CostEstimateRecord,
    CustomMcpServerRecord,
    Delivery,
    DeploymentRecord,
    Document,
    EngineeringDecisionRecordDB,
    EngineeringWorkflowRecord,
    EnrolledDevice,
    GitHubOperationRecord,
    GitHubProposalRecord,
    GitHubWebhookEventRecord,
    GitLabOperationRecord,
    GitLabProposalRecord,
    GraphRunEvent,
    GraphThread,
    IacOperationRecord,
    IacProposalRecord,
    IncidentRecord,
    JenkinsConnectionRecord,
    JenkinsOperationRecord,
    JenkinsProposalRecord,
    LocalDirectoryGrant,
    LocalEnrollmentToken,
    LocalOperation,
    MageOperationRecord,
    MageProposalRecord,
    McpIntegration,
    Member,
    OAuthAttempt,
    Organization,
    OrganizationMember,
    PipelineGenerationRecord,
    Plan,
    PlanResult,
    Project,
    ProjectOnboardingOperation,
    ProjectSourceRecord,
    ProviderWebhookDelivery,
    Repository,
    RequirementsProfileRecord,
    ResourceGrantRecord,
    RunAllowance,
    SelfServiceConnectionRecord,
    Session,
    SshConnectionRecord,
    SshOperationRecord,
    SshProposalRecord,
    TechKnowledgeSource,
    ToolInstallOperationRecord,
    ToolInstallProposalRecord,
    UsageEvent,
    User,
    WorkingMemoryRecord,
    Workspace,
    WorkspaceConnectorSetting,
    WorkspaceControl,
    WorkspaceModel,
    WorkspaceProviderKey,
    WorkspaceRoute,
    database,
    ensure_schema_columns,
)
from foundation.trusted_principal import PrincipalTrustError, verify_human_principal
from foundation.v3 import (
    CANONICAL_TOOL_CATALOGUE,
    GITHUB_PERMISSION_MATRIX,
    AnsibleApprovalEnvelope,
    AnsibleExecutionEngine,
    AnsibleExecutionProposal,
    ArchitectureGenerationRequest,
    ArchitectureGenerationResult,
    ArtifactBundle,
    ArtifactCompilationRequest,
    AzureApprovalEnvelope,
    AzureDevOpsExecutionEngine,
    AzurePipelineProposal,
    CompatibilityEvaluationRequest,
    CompatibilityEvaluationResult,
    ContainerApprovalEnvelope,
    ContainerBuildProposal,
    ContainerExecutionEngine,
    ContainerPushProposal,
    CostEstimationRequest,
    CostEstimationResult,
    CredentialRotationPending,
    CustomMcpServerView,
    EngineeringComparisonRequest,
    EngineeringComparisonSnapshot,
    EngineeringDecisionRecord,
    EngineeringRecommendationRequest,
    EngineeringRecommendationResult,
    EngineeringRequirementsProfile,
    GitHubApprovalEnvelope,
    GitHubChangeProposal,
    GitHubExecutionEngine,
    GitLabApprovalEnvelope,
    GitLabExecutionEngine,
    GitLabPipelineProposal,
    IacApplyProposal,
    IacApprovalEnvelope,
    IacExecutionEngine,
    IncrementalProjectIndexer,
    JenkinsApprovalEnvelope,
    JenkinsBuildProposal,
    JenkinsExecutionEngine,
    KnowledgeIngestionWorker,
    KnowledgeRefreshScheduler,
    LiveAzureDevOpsHttpClient,
    LiveContainerCliAdapter,
    LiveGitHubClient,
    LiveGitLabHttpClient,
    LiveJenkinsHttpClient,
    LiveOpenSSHAdapter,
    OfficialReleaseMetadataEvidence,
    PipelineGenerationRequest,
    PipelineGenerationResult,
    PipelineSynthesizer,
    ProjectConstraints,
    ResearchService,
    ResourceGrantView,
    SelfServiceConnectionView,
    SshApprovalEnvelope,
    SshConnectionConfig,
    SshExecutionEngine,
    SshHostIdentity,
    SshOperationProposal,
    StatefulToolInstallHarness,
    ToolApprovalEnvelope,
    ToolInstallationEngine,
    ToolInstallProposal,
    UniversalCredentialBroker,
    UsageScenario,
    apply_financial_evidence_to_evaluation,
    audit_compose_yaml,
    audit_dockerfile,
    audit_iac_configuration,
    build_comparison_snapshot,
    build_default_capability_registry,
    build_default_pricing_registry,
    build_engineering_graph,
    build_or_refine_requirements_profile,
    build_seed_knowledge_store,
    check_resource_authority,
    classify_repository_artifacts,
    compile_engineering_artifacts,
    detect_project_tool_requirements,
    enumerate_pipeline_candidates,
    estimate_candidate_cost,
    evaluate_and_rank_candidates,
    evaluate_environment_readiness,
    evaluate_tool_provenance,
    export_engineering_package_zip,
    export_m43_handoff,
    export_m44_handoff,
    export_m45_handoff,
    export_m46_handoff,
    export_m47_handoff,
    export_m48_handoff,
    export_m49_handoff,
    export_m50_handoff,
    export_m51_handoff,
    export_m52_handoff,
    export_safe_zip_bytes,
    fetch_official_pricing_status,
    generate_architecture_candidates,
    generic_provider_metadata,
    github_account_connector,
    github_connector,
    gitlab_account_connector,
    invalidate_architecture_generation,
    invalidate_artifact_bundle,
    invalidate_comparison_snapshot,
    invalidate_compatibility_evaluation,
    invalidate_cost_estimate,
    invalidate_engineering_decision,
    invalidate_on_source_change,
    invalidate_pipeline_generation,
    issue_ansible_approval,
    issue_azure_approval,
    issue_container_approval,
    issue_github_approval,
    issue_gitlab_approval,
    issue_iac_approval,
    issue_jenkins_approval,
    issue_ssh_approval,
    issue_tool_install_approval,
    knowledge_connector,
    local_agent_connector,
    mcp_manifest_connector,
    normalize_github_webhook,
    onboard_repository_from_url,
    orchestrate_engineering_workflow,
    prepare_ansible_proposal,
    prepare_azure_pipeline_proposal,
    prepare_container_build_proposal,
    prepare_container_push_proposal,
    prepare_github_change_proposal,
    prepare_gitlab_pipeline_proposal,
    prepare_iac_apply_proposal,
    prepare_jenkins_build_proposal,
    prepare_ssh_operation_proposal,
    prepare_tool_install_proposal,
    recompare_with_preferences,
    recompare_with_scenario,
    rerank_evaluation,
    select_engineering_alternative,
    triage_azure_build_failure,
    triage_container_build_failure,
    triage_gitlab_failure,
    triage_jenkins_failure,
    triage_workflow_failure,
    validate_generic_connection_contract,
    validate_jenkins_controller_url,
    validate_ssh_destination,
    verify_azure_service_hook,
    verify_gitlab_webhook,
)
from foundation.v3.aws_engineering import (
    AWS_READ_CAPABILITIES,
    AwsInstanceRequest,
    AwsReadAdapter,
    AwsRoleBinding,
    AwsRoleConfiguration,
    AwsSubnetRequest,
    AwsVpcRequest,
    aws_resource_prefix,
    is_canonical_instance_arn,
    register_aws_read,
)
from foundation.v3.azure_cloud import PROVIDER as AZURE_CLOUD
from foundation.v3.azure_cloud import READ_CAPABILITIES as AZURE_READS
from foundation.v3.azure_cloud import (
    AzureArmAdapter,
    AzureIdentity,
    AzureResourceRequest,
    register_azure_reads,
    resource_kind,
)
from foundation.v3.azure_governance import (
    DEALLOCATE as AZURE_DEALLOCATE,
)
from foundation.v3.azure_governance import PREPARE as AZURE_PREPARE
from foundation.v3.azure_governance import RECEIPT as AZURE_RECEIPT
from foundation.v3.azure_governance import (
    AzureDeallocationRequest,
    AzureMutationAuthority,
    AzureMutationSummary,
    azure_mutation_tools,
    is_azure_vm_key,
)
from foundation.v3.azure_mutations import AzureMutations
from foundation.v3.capability_registry import CapabilityManifest
from foundation.v3.cloud_governance import (
    PREPARE_STOP,
    REGISTER_MANAGEMENT,
    STOP_INSTANCE,
    STOP_RECEIPT,
    CloudOwnership,
    CloudResource,
    CloudStopIntent,
    CloudStopRequest,
    CloudStopToolResult,
    ControlledCloudAuthority,
    ProductionCloudAuthority,
    authorize_stop,
    conversation_cloud_operations,
    price_controlled_stop,
    price_reviewed_stop,
    require_native_ownership,
)
from foundation.v3.composio_adapter import (
    EXECUTION_MODE_DIRECT,
    ComposioDenied,
    create_composio_adapter_for_app,
    effective_execution_mode_label,
    get_app_composio_session_manager,
    managed_provider_available,
    resolve_managed_provider_config,
    validate_managed_execution_startup,
)
from foundation.v3.composio_routes import (
    READ_OP,
    canonical_managed_grant_identity,
    install_composio_routes,
    parse_managed_resource_id,
)
from foundation.v3.connection_broker import BROKER_ROTATION_AUTH_STRATEGIES
from foundation.v3.connector_contract import (
    ConnectionView,
    ConnectorHealth,
    ConnectorReadReceipt,
    Contract,
    ProjectReadContext,
    ProjectSnapshot,
)
from foundation.v3.connector_gateway import ConnectorDenied, ConnectorGateway, ReadAuthority
from foundation.v3.credential_http import configure_http_log_protection
from foundation.v3.execution_workspace import ExecutionWorkspaceManager
from foundation.v3.github_engineering import validate_safe_repo_path
from foundation.v3.github_mutation_gateway import (
    canonical_digest,
    issue_github_mutation_authorization,
    legacy_github_branch_pr_authorization,
    verify_github_approval,
    verify_proposal_integrity,
)
from foundation.v3.gitops_engineering import register_gitops
from foundation.v3.google_cloud import PROVIDER as GCP_CLOUD
from foundation.v3.google_cloud import READ_CAPABILITIES as GCP_READS
from foundation.v3.google_cloud import (
    GcpComputeAdapter,
    GcpIdentity,
    GcpResourceRequest,
    register_gcp_reads,
)
from foundation.v3.google_cloud import (
    resource_kind as gcp_resource_kind,
)
from foundation.v3.google_cloud import (
    resource_parts as gcp_resource_parts,
)
from foundation.v3.google_governance import PREPARE as GCP_PREPARE
from foundation.v3.google_governance import RECEIPT as GCP_RECEIPT
from foundation.v3.google_governance import STOP as GCP_STOP
from foundation.v3.google_governance import (
    GcpMutationAuthority,
    GcpMutationSummary,
    GcpStopRequest,
    gcp_mutation_tools,
)
from foundation.v3.google_mutations import GoogleMutations
from foundation.v3.helm_engineering import register_helm
from foundation.v3.kubernetes import DIAGNOSE as KUBE_DIAGNOSE
from foundation.v3.kubernetes import PROVIDER as KUBE_PROVIDER
from foundation.v3.kubernetes import READ_CAPABILITIES as KUBE_READS
from foundation.v3.kubernetes import (
    KubeAdapter,
    KubeIdentity,
    KubeResourceRequest,
    register_kube_reads,
)
from foundation.v3.kubernetes import (
    resource_kind as kube_resource_kind,
)
from foundation.v3.kubernetes import (
    resource_parts as kube_resource_parts,
)
from foundation.v3.kubernetes_governance import PREPARE as KUBE_PREPARE
from foundation.v3.kubernetes_governance import RECEIPT as KUBE_RECEIPT
from foundation.v3.kubernetes_governance import RESTART as KUBE_RESTART
from foundation.v3.kubernetes_governance import (
    KubeMutationAuthority,
    KubeMutationSummary,
    KubeRestartRequest,
    kube_mutation_tools,
)
from foundation.v3.kubernetes_mutations import KubernetesMutations
from foundation.v3.local_deployment import (
    LAUNCH,
    LocalDeploymentAdapter,
    LocalDeploymentAuthority,
    LocalDeploymentMutations,
    LocalProcessIdentity,
)
from foundation.v3.local_mutation import CAPABILITY as PATCH_CAPABILITY
from foundation.v3.local_mutation import PatchApproval, PatchIntent, PatchProposal
from foundation.v3.mage_engineering import (
    INSPECT_PIPELINE,
    LIST_PIPELINES,
    LIST_RUNS,
    MageAdapter,
    MageApiError,
    MageIdentity,
    register_mage,
)
from foundation.v3.mage_execution import (
    MAGE_EXECUTE_OP,
    MAGE_TRIGGER_PROVIDER,
    MageApprovalEnvelope,
    MageExecutionEngine,
    MageExecutionProposal,
    MageRunReceipt,
    authorize_mage_approver,
    authorize_mage_dispatch,
    issue_mage_approval,
    prepare_mage_execution_proposal,
)
from foundation.v3.managed_observability import get_app_managed_metrics
from foundation.v3.managed_readonly import ManagedComposioReadOnlyEngine as _ManagedComposioReadOnlyEngine
from foundation.v3.mcp_manifest_connector import (
    MCPMutationEvidence,
    MCPMutationIntent,
    compute_expected_post_bytes,
    mutate_exchange,
    register_mcp_manifest,
    schema_digest,
    validate_disposable_workspace_containment,
    verify_disposable_manifest_effect,
)
from foundation.v3.operational_workflow import (
    CLEANUP as OPERATIONAL_CLEANUP,
)
from foundation.v3.operational_workflow import (
    COMPOSE as OPERATIONAL_COMPOSE,
)
from foundation.v3.operational_workflow import (
    PREPARE as OPERATIONAL_PREPARE,
)
from foundation.v3.operational_workflow import (
    PROVIDER as OPERATIONAL_PROVIDER,
)
from foundation.v3.operational_workflow import (
    RECEIPT as OPERATIONAL_RECEIPT,
)
from foundation.v3.operational_workflow import (
    compose_operational_workflow,
    register_operational,
)
from foundation.v3.project_manifest_connector import register_project_manifest
from foundation.v3.project_proof_connector import register_project_proof
from foundation.v3.url_onboarding import extract_urls
from foundation.v3.workflow_composition import (
    WorkflowConfigurationError,
    build_workspace_credential_resolver,
    compose_workflow_runtime,
)
from foundation.v3.workflow_integration import (
    WorkflowDependencies,
    WorkflowIntegrationError,
    link_conversation_workflow,
    list_conversation_workflows,
    start_workflow,
)
from foundation.v3.workflow_routes import install_engineering_workflow_routes
from foundation.worker_authority import install_worker_boundaries
from services.local_agent.terminal_exec import (
    MAX_OUTPUT_BYTES,
    CommandRequest,
    bound_command_output,
    redact_command_text,
)

logger = logging.getLogger(__name__)
configure_http_log_protection()

COOKIE = "mercurivops_session"
_ORIG_STREAM_MODEL = models.stream_model
OAUTH_COOKIE = "mercurivops_oauth"
ORIGIN = os.getenv("MERCURIVOPS_WEB_ORIGIN", "http://127.0.0.1:3000")
SECURE_COOKIE = ORIGIN.startswith("https://")
DAY = 86400
SDK_ROUTE_SCOPES = {
    ("GET", "/workspaces/{workspace_id}/overview"): "read",
    ("GET", "/workspaces/{workspace_id}/chat"): "read",
    ("POST", "/workspaces/{workspace_id}/chat"): "chat",
    ("GET", "/workspaces/{workspace_id}/evaluations/run"): "evals",
}


def now():
    return int(time.time())


def identifier():
    return secrets.token_hex(16)


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def _documents_evidence_revision(documents):
    docs = list(documents or [])
    if not docs:
        return None
    tokens = []
    for doc_item in docs:
        path_val = str(getattr(doc_item, "path", "") or "")
        blob_val = getattr(doc_item, "blob_sha", None) or getattr(doc_item, "blob", None)
        if not blob_val:
            blob_val = digest(str(getattr(doc_item, "text", "") or ""))[:16]
        tokens.append(f"{path_val}:{blob_val}")
    return digest("|".join(sorted(tokens)))[:24]


def _workspace_has_managed_github_connection(db, workspace_id: str, project_id: str | None) -> bool:
    try:
        conditions = [
            SelfServiceConnectionRecord.project_id.is_(None),
            SelfServiceConnectionRecord.ownership_scope == "ORGANIZATION",
        ]
        if project_id:
            conditions.append(SelfServiceConnectionRecord.project_id == project_id)
        rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == "github",
                or_(*conditions),
            )
        ).all()
        for row in rows:
            try:
                view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            except (ValueError, ValidationError):
                return True
            if getattr(view, "auth_strategy", None) == "composio_managed":
                return True
        return False
    except Exception:
        logger.warning("m41.managed_connection_detection_failed workspace_id=%s", workspace_id)
        return True


def connection_allows_execution(row, *, actor_id, project_id):
    """Whether a stored connection may be used for a read by actor_id in project_id."""
    if row is None or row.status in {"REVOKED", "EXPIRED", "FAILED"}:
        return False
    if row.owner_id == actor_id:
        return row.project_id == project_id
    if row.ownership_scope == "PERSONAL":
        return False
    if row.ownership_scope == "ORGANIZATION":
        return True
    return row.project_id in (None, project_id)


def find_active_grant(db, *, connection_id, workspace_id, project_id, actor_id, resource_id, operation_id):
    """Return the active, unexpired, exact grant for actor/project/resource/operation."""
    rows = db.scalars(
        select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.actor_id == actor_id,
            ResourceGrantRecord.resource_id == resource_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).order_by(ResourceGrantRecord.updated_at.desc())
    ).all()
    ts = now()
    for row in rows:
        grant = ResourceGrantView.model_validate_json(row.grant_json)
        if (
            grant.status != "ACTIVE"
            or grant.connection_id != connection_id
            or grant.workspace_id != workspace_id
            or grant.actor_id != actor_id
            or grant.resource_id != resource_id
        ):
            continue
        if grant.project_id not in (None, project_id):
            continue
        if operation_id not in grant.permitted_operations:
            continue
        if grant.expires_at is not None and ts >= grant.expires_at:
            continue
        return grant, row
    return None, None


def vault():
    configured = os.getenv("MERCURIVOPS_ENCRYPTION_KEY")
    if not configured and os.name == "nt" and ORIGIN == "http://127.0.0.1:3000" and not os.getenv(
        "MERCURIVOPS_DATABASE"
    ):
        try:
            return Fernet(windows_local_key())
        except Exception:
            raise HTTPException(503, "The Windows local vault is unavailable. Check workspace access.") from None
    try:
        return Fernet((configured or "").encode())
    except ValueError:
        raise HTTPException(503, "Configure a valid MERCURIVOPS_ENCRYPTION_KEY on the server.") from None


def seal(raw):
    return vault().encrypt(raw.encode()).decode()


def unseal(value):
    try:
        return vault().decrypt(value.encode()).decode()
    except InvalidToken:
        raise HTTPException(503, "Stored credential could not be decrypted.") from None


def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                          n=16384, r=8, p=1).hex()


def native_session_id(token):
    return digest("native-session:" + token)


def sign_in(db, response, user, github_token=None):
    db.flush()
    if user.status != "ACTIVE":
        raise HTTPException(401, "Sign in to continue.")
    session = secrets.token_urlsafe(32)
    db.add(Session(id=digest(session), user_id=user.id, expires=now() + DAY,
                   github_token=seal(github_token) if github_token else None,
                   created_at=now(), auth_method="github" if github_token else "local", auth_version=user.auth_version))
    db.commit()
    response.set_cookie(COOKIE, session, max_age=DAY, httponly=True,
                        secure=SECURE_COOKIE or persistence_mode() == "production", samesite="lax")


class EmailAuth(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: SecretStr = Field(min_length=12, max_length=128)


class WorkspaceInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    organization_id: str | None = Field(default=None, max_length=32)


class RepositoryInput(BaseModel):
    installation_id: int = Field(gt=0)
    github_id: int = Field(gt=0)


class OpenConnectorRepositoryInput(BaseModel):
    full_name: str = Field(min_length=3, max_length=140)


class ChatInput(BaseModel):
    question: str = Field(min_length=1, max_length=3000)
    repository_id: str | None = Field(default=None, max_length=32)
    project_id: str | None = Field(default=None, max_length=64)
    account_resource_id: str | None = Field(default=None, max_length=200)
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    new_conversation: bool = False
    mode: str = Field(default="auto", pattern=r"^(auto|ask|plan|execute|autopilot)$")
    task_type: str = Field(default="auto", pattern=r"^(auto|chat|planning|coding|review)$")
    use_agent_runtime: bool = False
    thread_id: str | None = Field(default=None, max_length=64)
    aws_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    azure_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    gcp_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    kube_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # Per-request UI preference only. Connector grants and policy still authorize execution;
    # exclusions never grant access and are not persisted server-side.
    exclude_connection_ids: list[str] = Field(default_factory=list, max_length=32)


class AgentRunInput(BaseModel):
    question: str = Field(min_length=1, max_length=3000)
    repository_id: str | None = Field(default=None, max_length=32)
    project_id: str | None = Field(default=None, max_length=64)
    thread_id: str | None = Field(default=None, max_length=64)
    mode: Literal["ask", "plan", "execute", "autopilot"] = "ask"
    aws_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    azure_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    gcp_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    kube_connection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # Per-request UI preference only; see ChatInput.exclude_connection_ids.
    exclude_connection_ids: list[str] = Field(default_factory=list, max_length=32)


class ProjectConnectorInvoke(BaseModel):
    model_config = {"extra": "forbid"}

    connector_id: str = Field(max_length=64)
    instance_id: str = Field(max_length=160)
    project_id: str = Field(max_length=64)
    capability_id: str = Field(max_length=96)
    schema_version: Literal[1] = 1
    arguments: dict
    mode: Literal["ask", "plan", "execute", "autopilot"] = "ask"


class ConnectorCredentialInput(BaseModel):
    model_config = {"extra": "forbid"}

    secret: SecretStr | None = Field(default=None, min_length=12, max_length=512)


class AgentResumeInput(BaseModel):
    thread_id: str = Field(min_length=1, max_length=64)
    decision: str = Field(default="approve", pattern=r"^(approve|reject)$")
    plan_digest: str | None = Field(default=None, max_length=128)
    repository_id: str | None = Field(default=None, max_length=32)
    project_id: str | None = Field(default=None, max_length=64)
    exclude_connection_ids: list[str] = Field(default_factory=list, max_length=32)


class OnboardUrlInput(BaseModel):
    url: str = Field(min_length=10, max_length=400)


class PipelineSynthesizeInput(BaseModel):
    team_size: str = Field(default="small", max_length=32)
    budget_sensitivity: str = Field(default="cost_conscious", max_length=32)
    prefer_managed: bool = True
    require_kubernetes: bool = False
    allow_self_hosted: bool = True
    has_docker: bool = True


class DeviceEnrollStartInput(BaseModel):
    device_name: str = Field(default="developer-workstation", min_length=1, max_length=80)
    ttl_seconds: int = Field(default=300, ge=60, le=900)


class DeviceEnrollCompleteInput(BaseModel):
    enrollment_token: str = Field(min_length=16, max_length=200)
    display_name: str = Field(min_length=1, max_length=80)
    os_family: str = Field(min_length=1, max_length=32)
    arch: str = Field(min_length=1, max_length=32)
    agent_version: str = Field(min_length=1, max_length=32)
    capabilities: list[str] = Field(default_factory=list, max_length=16)


class DeviceGrantInput(BaseModel):
    canonical_root: str = Field(min_length=1, max_length=300)
    project_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    capabilities: list[str] = Field(default_factory=lambda: ["READ_PROJECT"], max_length=8)


class DeviceOperationCreateInput(BaseModel):
    operation_type: str = Field(pattern=r"^(list_files|read_file|snapshot|env_inventory|create_exec_workspace|apply_patch|run_command)$")
    grant_id: str | None = Field(default=None, max_length=64)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)
    payload: dict = Field(default_factory=dict)
    lease_seconds: int = Field(default=120, ge=15, le=600)


class DeviceHeartbeatInput(BaseModel):
    environment: dict | None = None


class DeviceOperationResultInput(BaseModel):
    status: str = Field(pattern=r"^(SUCCEEDED|FAILED|CANCELED|EXPIRED|BLOCKED|RECONCILIATION_REQUIRED)$")
    result: dict | None = None
    reason: str | None = Field(default=None, max_length=300)


class ModelKeyInput(BaseModel):
    key: SecretStr | None = Field(default=None, min_length=12, max_length=512)


class ModelSettingsInput(ModelKeyInput):
    provider: str = Field(max_length=32)
    model: str = Field(default="", max_length=200, pattern=r"^[A-Za-z0-9_./:@+-]*$")
    remove_key: bool = False


class ModelReadinessInput(BaseModel):
    question: str = Field(default="", max_length=3000)
    task_type: str = Field(default="auto", pattern=r"^(auto|chat|planning|coding|review)$")
    agent: bool = False
    mode: str = Field(default="auto", pattern=r"^(auto|ask|plan|execute|autopilot)$")


class RouteRuleInput(BaseModel):
    task_type: str = Field(pattern=r"^(chat|planning|coding|review)$")
    provider: str = Field(max_length=32)
    model: str = Field(default="", max_length=200, pattern=r"^[A-Za-z0-9_./:@+-]*$")
    fallback_provider: str | None = Field(default=None, max_length=32)
    fallback_model: str | None = Field(default=None, max_length=200, pattern=r"^[A-Za-z0-9_./:@+-]*$")


class RoutesUpdateInput(BaseModel):
    routes: list[RouteRuleInput] = Field(max_length=8)


class PlanDraftInput(BaseModel):
    repository_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    project_id: str | None = Field(default=None, max_length=64)
    objective: str = Field(min_length=1, max_length=1000)
    plan_type: str = Field(
        default="ci_review",
        pattern=r"^(ci_review|readiness_audit|ci_generate|security_audit|gitops_deploy|ci_autofix|iac_review|k8s_remediate)$",
    )


class DiagnoseInput(BaseModel):
    domain: str = Field(pattern=r"^(ci|iac|k8s)$")
    symptom: str = Field(default="", max_length=2000)


class WorkspaceControlInput(BaseModel):
    kill_switch_state: str = Field(pattern=r"^(normal|safe_mode|emergency_halt)$")
    max_autonomy: str = Field(default="L2", pattern=r"^(L0|L1|L2|L3|L4)$")


class PlanDecision(BaseModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class PlanPublishInput(PlanDecision):
    branch_name: str = Field(default="", max_length=120, pattern=r"^[A-Za-z0-9._/-]*$")
    title: str = Field(default="", max_length=200)


class CloudConnectionInput(BaseModel):
    provider: str = Field(pattern=r"^(aws|azure|gcp)$")
    name: str = Field(min_length=1, max_length=80)
    identity_ref: str = Field(min_length=3, max_length=300)
    region: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_-]*$")


class DeploymentCreateInput(BaseModel):
    cloud_connection_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    repository_id: str | None = Field(default=None, max_length=32)
    environment: str = Field(default="staging", pattern=r"^(staging|production)$")
    service_name: str = Field(min_length=1, max_length=64)
    artifact_ref: str = Field(min_length=1, max_length=200)


class AutomationRuleInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    trigger_type: str = Field(pattern=r"^(schedule|workflow_failed|deployment_failed|security_alert)$")
    action: str = Field(pattern=r"^(ci_review|security_audit|readiness_audit|health_check)$")
    cooldown_seconds: int = Field(default=900, ge=60, le=86400)
    max_attempts: int = Field(default=3, ge=1, le=10)


class IncidentCreateInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    severity: str = Field(default="MEDIUM", pattern=r"^(LOW|MEDIUM|HIGH|CRITICAL)$")
    source: str = Field(default="manual", pattern=r"^(manual|ci_failure|deployment_health|security_alert)$")


class ApiTokenInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    expires_at: int | None = Field(default=None, gt=0)
    scopes: list[Literal["read", "chat", "evals"]] = Field(
        default_factory=lambda: ["read", "chat", "evals"], min_length=1, max_length=3,
    )


class McpCreateInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    endpoint: str = Field(min_length=8, max_length=300)
    capabilities: list[str] = Field(default_factory=lambda: ["repository.read"], max_length=10)


class LogAnalyzeInput(BaseModel):
    logs: str = Field(min_length=1, max_length=10000)
    create_incident: bool = False


class RunbookExecuteInput(BaseModel):
    runbook: str = Field(pattern=r"^(collect_diagnostics|restart_staging_rollout|rollback_to_previous)$")


class ReleaseNotesInput(BaseModel):
    repository_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version_tag: str = Field(default="v1.0.0", min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")


class SmokeCheckInput(BaseModel):
    url: str = Field(min_length=8, max_length=300)


class PlanAdvance(PlanDecision):
    position: int = Field(ge=0, lt=3)


class MCPDisposableWorkspaceInput(Contract):
    project_id: str
    source_dir: str | None = None


class MCPMutationProposeInput(Contract):
    project_id: str
    connector_id: str
    instance_id: str
    exec_workspace_id: str = Field(pattern=r"^ew_[a-f0-9]{12}$")
    requires_python: str = Field(pattern=r"^[><=!~0-9.,* ]{2,40}$")
    expected_base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    conversation_id: str | None = None
    mode: Literal["ask", "plan", "execute", "autopilot"] = "execute"


class MCPMutationApproveInput(Contract):
    operation_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class RequirementsExtractInput(Contract):
    message: str = Field(default="", max_length=4000)
    conversation_id: str | None = None
    expected_revision: int | None = None
    clarification_answers: dict[str, str] = Field(default_factory=dict)


class RequirementsConfirmInput(Contract):
    confirm_req_ids: list[str] = Field(default_factory=list)
    reject_req_ids: list[str] = Field(default_factory=list)
    clarification_answers: dict[str, str] = Field(default_factory=dict)
    expected_revision: int | None = None


def create_app(database_url=None, *, aws_read_adapter: AwsReadAdapter | None = None,
               azure_arm: AzureArmAdapter | None = None,
               azure_authority: AzureMutationAuthority | None = None,
               gcp_adapter: GcpComputeAdapter | None = None,
               gcp_authority: GcpMutationAuthority | None = None,
               kube_adapter: KubeAdapter | None = None,
               kube_authority: KubeMutationAuthority | None = None,
               mage_adapter: MageAdapter | None = None,
               controlled_cloud: ControlledCloudAuthority | None = None,
               production_cloud: ProductionCloudAuthority | None = None):
    load_local_env(require_explicit_managed_mode_for_composio=True)
    if production_cloud is not None and (controlled_cloud is not None or aws_read_adapter is None):
        raise ValueError("Production cloud authority requires an explicit AWS adapter and excludes fixture authority.")
    if azure_authority is not None and azure_arm is None:
        raise ValueError("Azure mutation authority requires an explicit ARM adapter.")
    if gcp_authority is not None and gcp_adapter is None:
        raise ValueError("GCP mutation authority requires an explicit GCP adapter.")
    if kube_authority is not None and kube_adapter is None:
        raise ValueError("Kubernetes mutation authority requires an explicit Kubernetes adapter.")
    cloud_authority = production_cloud or controlled_cloud
    cloud_mode = "provider" if production_cloud else "controlled"
    production_persistence = persistence_mode() == "production"
    if production_persistence and not (database_url or os.getenv("MERCURIVOPS_DATABASE")):
        raise PersistenceUnavailable("Production database configuration is required.")
    live_managed_execution = resolve_managed_provider_config(
        environ=os.environ,
        production=production_persistence,
    ).requires_live_mode
    try:
        managed_startup_state = validate_managed_execution_startup(
            production=production_persistence,
            live=live_managed_execution,
        )
    except ComposioDenied:
        startup_reason = (
            "invalid_execution_mode"
            if effective_execution_mode_label() == "invalid"
            else "direct_execution_blocked"
        )
        scope_label = "production" if production_persistence else "live_execution"
        guard_code = (
            "managed_execution_production_guard"
            if production_persistence
            else "managed_execution_live_guard"
        )
        logger.critical(
            "managed_execution_startup_blocked %s",
            json.dumps({
                "event": "managed_execution_startup_blocked",
                "code": guard_code,
                "persistence": scope_label,
                "reason": startup_reason,
            }, sort_keys=True),
        )
        raise PersistenceUnavailable(
            f"Managed execution configuration is incompatible with {scope_label}: {startup_reason}."
        ) from None
    engine, factory = database(database_url)
    if engine.dialect.name == "postgresql" and not os.getenv("MERCURIVOPS_PERSISTENCE_MODE"):
        engine.dispose()
        raise PersistenceUnavailable("Select an explicit PostgreSQL persistence mode.")
    if production_persistence:
        if engine.dialect.name != "postgresql":
            engine.dispose()
            raise PersistenceUnavailable("Production persistence requires PostgreSQL.")
        try:
            with engine.connect() as connection:
                require_revision(connection)
                validate_schema(connection, Base.metadata)
                require_checkpoint_schema(connection)
        except Exception:
            engine.dispose()
            raise PersistenceUnavailable("Production persistence is unavailable or incompatible.") from None
    else:
        Base.metadata.create_all(engine)
        ensure_schema_columns(engine)
    checkpoint_path = engine.url.database if engine.url.get_backend_name() == "sqlite" else None
    authentication_methods = allowed_methods(production=production_persistence, origin=ORIGIN)
    if checkpoint_path == ":memory:" or engine.url.query.get("mode") == "memory":
        checkpoint_path = None
    deep_runtime = MercurivOpsAgentRuntime(
        checkpoint_db_path=checkpoint_path,
        execution_store=PostgresExecutionStore(engine, factory) if production_persistence else None,
    )
    active_graph_controls = {}

    def prepare_database():
        if production_persistence:
            with engine.connect() as connection:
                require_revision(connection)
                require_checkpoint_schema(connection)
        else:
            Base.metadata.create_all(engine)
            ensure_schema_columns(engine)

    @asynccontextmanager
    async def lifespan(_app):
        await run_in_threadpool(prepare_database)
        yield
        engine.dispose()

    app = FastAPI(title="MercurivOps Phase 1", lifespan=lifespan)
    @app.exception_handler(ThreadBusy)
    @app.exception_handler(RecoveryRequired)
    async def persistence_conflict(_request, error):
        return JSONResponse(status_code=409, content={"detail": str(error)})
    app.state.database = factory
    app.state.production_persistence = production_persistence
    app.state.prepare_database = prepare_database
    app.state.authentication_methods = authentication_methods
    app.state.aws_read_adapter = aws_read_adapter
    app.state.managed_execution_startup = managed_startup_state
    app.state.managed_execution_mode = managed_startup_state.execution_mode
    app.state.managed_execution_configured = managed_startup_state.composio_configured
    try:
        compose_workflow_runtime(
            app.state,
            credential_resolver=build_workspace_credential_resolver(unseal),
        )
    except WorkflowConfigurationError:
        engine.dispose()
        raise
    managed_startup_metrics = get_app_managed_metrics(app.state)
    logger.info(
        "managed_execution_startup %s",
        json.dumps({
            "event": "managed_execution_startup",
            "persistence": "production" if production_persistence else "local",
            "mode": managed_startup_state.execution_mode,
            "configured": managed_startup_state.composio_configured,
            "explicitly_configured": managed_startup_state.explicitly_configured,
            "production_guard_active": managed_startup_state.production_guard_active,
            "break_glass_direct": bool(managed_startup_state.break_glass_ack),
            "invalid_mode": managed_startup_state.invalid_mode,
        }, sort_keys=True),
    )
    if managed_startup_state.break_glass_ack:
        managed_startup_metrics.emit_alert(
            "managed_break_glass_direct_active",
            severity="critical",
            detail=f"break_glass_ack={managed_startup_state.break_glass_ack}",
            mode=managed_startup_state.execution_mode,
        )
    elif production_persistence and managed_startup_state.execution_mode == EXECUTION_MODE_DIRECT:
        logger.warning("managed_execution_disabled_in_production configured=false mode=direct")
    DESKTOP_ORIGIN = os.getenv("MERCURIVOPS_DESKTOP_ORIGIN", "http://tauri.localhost")
    if production_persistence and DESKTOP_ORIGIN not in {"http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"}:
        raise PersistenceUnavailable("Configure the exact supported desktop origin.")
    app.add_middleware(CORSMiddleware, allow_origins=[ORIGIN, DESKTOP_ORIGIN], allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type", "Authorization", "X-Request-ID", "Idempotency-Key"])

    @app.exception_handler(UnsupportedBrokerCapabilityError)
    async def unsupported_broker_capability(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=501)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({"detail": "One or more request fields are invalid."}, status_code=422)

    @app.exception_handler(WorkflowIntegrationError)
    async def workflow_integration_error(_request, error: WorkflowIntegrationError):
        content = {"detail": error.message, "code": error.code}
        if error.workflow_id:
            content["workflow_id"] = error.workflow_id
        if error.failure_stage:
            content["failure_stage"] = error.failure_stage
        for key, value in error.details.items():
            content.setdefault(key, value)
        return JSONResponse(status_code=error.status_code, content=content)

    router = APIRouter()

    @app.middleware("http")
    async def request_boundary(request, call_next):
        path = request.url.path.removeprefix("/api/v1")
        origin = request.headers.get("origin")
        native_entry = path in {"/auth/native-session", "/auth/native-session/register"} and request.method == "POST"
        if native_entry and origin not in {None, DESKTOP_ORIGIN, ORIGIN}:
            return Response("Invalid origin", status_code=403)
        provider_hook = path in {
            "/webhooks/github", "/webhooks/gitlab", "/webhooks/azure-devops",
        }
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and (request.cookies.get(COOKIE) or path in {"/auth/register", "/auth/login", "/auth/oidc/start"}
                 or not request.headers.get("authorization", "").startswith("Bearer "))
            and not provider_hook
            and not path.endswith("/devices/enroll/complete")
            and not native_entry
            and path != "/auth/oidc/callback"
        ):
            if origin != ORIGIN:
                return Response("Invalid origin", status_code=403)
        req_id = request.headers.get("x-request-id") or secrets.token_hex(8)
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            # Label by the matched route's first segment, never the raw path (bounded cardinality).
            template = getattr(request.scope.get("route"), "path", "").removeprefix("/api/v1")
            record_http_request(method=request.method, status_code=status_code,
                                route_group=template.strip("/").split("/")[0] or "unmatched")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Request-ID"] = req_id
        return response

    def get_db():
        with factory() as db:
            yield db

    def auth(request: Request, db=Depends(get_db)):
        return resolve_authentication(db, request, cookie_name=COOKIE, route_scopes=SDK_ROUTE_SCOPES,
                                      methods=authentication_methods, production=production_persistence)

    def membership(db, session, workspace_id, owner=False):
        principal = getattr(session, "principal", None)
        if type(principal) is not Principal or principal.user_id != getattr(session, "user_id", None):
            raise HTTPException(401, "Sign in to continue.")
        decision = authorize(db, principal, workspace_id=workspace_id,
                             action="workspace.admin" if owner else "workspace.read")
        member = current_membership(db, session.user_id, workspace_id) if decision.allowed else None
        if member is None or (owner and member.role != "owner"):
            raise HTTPException(404, "Workspace not found.")
        return member

    def runtime_authority(session, workspace_id, *, project_id=None, repository_id=None, expected_role=None):
        principal = session.principal
        def permitted():
            with factory() as current:
                if not credential_current(current, principal):
                    return False
                kind, resource = ("repository", repository_id) if repository_id else (("project", project_id) if project_id else ("workspace", workspace_id))
                decision = authorize(current, principal, workspace_id=workspace_id, action="chat.use",
                                     resource_type=kind, resource_id=resource, project_id=project_id)
                return decision.allowed and decision.role == expected_role
        return permitted

    def repository(db, session, workspace_id, repository_id):
        membership(db, session, workspace_id)
        repo = db.get(Repository, repository_id)
        if not repo or repo.workspace_id != workspace_id or repo.connected_by != session.user_id or repo.revoked:
            raise HTTPException(404, "Repository not found.")
        return repo

    def runtime_model_authority(session, workspace_id, task_type, provider, model, credential, **scope):
        principal_allowed = runtime_authority(session, workspace_id, **scope)
        def permitted():
            if not principal_allowed():
                return False
            with factory() as current:
                resolved, current_key = workspace_model_resolution(current, workspace_id, task_type, required=False)
                return (resolved.ready and resolved.effective_provider == provider and resolved.effective_model == model
                        and hmac.compare_digest((current_key or "").encode(), (credential or "").encode()))
        return permitted

    def github_user_token(session, db=None, workspace_id=None):
        if db is not None and workspace_id:
            row = db.get(SelfServiceConnectionRecord, account_key(workspace_id, session.user_id, "github"))
            if row is not None:
                return account_access_token(app, factory, credential_broker, row)
        if not session.github_token:
            raise HTTPException(409, "Connect GitHub in Connectors to continue.")
        return unseal(session.github_token)

    def current_grant(token, repo):
        try:
            items = github.paged(f"/user/installations/{repo.installation_id}/repositories", token, "repositories")
            allowed = any(item["id"] == repo.github_id for item in items)
        except (httpx.HTTPError, KeyError, ValueError):
            raise HTTPException(502, "Could not verify current repository access with GitHub.") from None
        if not allowed:
            raise HTTPException(404, "Repository access is unavailable.")

    install_health_routes(
        router, app=app, get_db=get_db, engine=engine, vault=vault,
        production_persistence=production_persistence,
    )

    def new_email_user(body, db):
        if "local" not in authentication_methods:
            raise HTTPException(403, "Password sign-in is unavailable.")
        salt = secrets.token_hex(16)
        user = User(id=identifier(), identity="email:" + body.email.lower(), label=body.email,
                    password=salt + ":" + password_digest(body.password.get_secret_value(), salt))
        db.add(user)
        return user

    @router.post("/auth/register", status_code=201)
    def register(body: EmailAuth, response: Response, db=Depends(get_db)):
        user = new_email_user(body, db)
        try:
            sign_in(db, response, user)
        except IntegrityError:
            raise HTTPException(409, "Account could not be created.") from None
        return {"name": user.label}

    login_throttle = LoginThrottle()

    def verify_email_user(body, db, request):
        if "local" not in authentication_methods:
            raise HTTPException(403, "Password sign-in is unavailable.")
        identity = body.email.lower()
        client = request.client.host if request.client else "unknown"
        login_throttle.check(identity, client)
        user = db.scalar(select(User).where(User.identity == "email:" + body.email.lower()))
        salt, expected = user.password.split(":") if user and user.password else ("00" * 16, "0" * 128)
        if not hmac.compare_digest(password_digest(body.password.get_secret_value(), salt), expected) or not user or not user.password:
            login_throttle.failed(identity, client)
            raise HTTPException(401, "Invalid email or password.")
        active_user(db, user.id)
        login_throttle.succeeded(identity, client)
        return user

    @router.post("/auth/login")
    def login(body: EmailAuth, request: Request, response: Response, db=Depends(get_db)):
        user = verify_email_user(body, db, request)
        sign_in(db, response, user)
        return {"name": user.label}

    def issue_native_session(user, db):
        raw = secrets.token_urlsafe(32)
        expires = now() + DAY
        try:
            db.flush()
            active_user(db, user.id)
            db.add(Session(id=native_session_id(raw), user_id=user.id, expires=expires, github_token=None,
                           created_at=now(), auth_method="local", auth_version=user.auth_version))
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Account could not be created.") from None
        return {"token": raw, "expires": expires, "name": user.label}

    @router.post("/auth/native-session")
    def create_native_session(body: EmailAuth, request: Request, db=Depends(get_db)):
        return issue_native_session(verify_email_user(body, db, request), db)

    @router.post("/auth/native-session/register", status_code=201)
    def register_native_session(body: EmailAuth, db=Depends(get_db)):
        return issue_native_session(new_email_user(body, db), db)

    @router.delete("/auth/native-session")
    def revoke_native_session(request: Request, session=Depends(auth), db=Depends(get_db)):
        header = request.headers.get("authorization", "")
        if not (isinstance(session, Session) and header.startswith("Bearer ")
                and session.id == native_session_id(header[7:].strip())):
            raise HTTPException(400, "Only native sessions can be revoked here.")
        db.delete(session)
        db.commit()
        return {"revoked": True}

    @router.post("/auth/logout")
    def logout(response: Response, session=Depends(auth), db=Depends(get_db)):
        db.delete(session)
        db.commit()
        response.delete_cookie(COOKIE)
        return {"signed_out": True}

    @router.get("/auth/github")
    def github_login(db=Depends(get_db)):
        if "github" not in authentication_methods:
            raise HTTPException(403, "This sign-in method is unavailable.")
        try:
            client = github.setting("GITHUB_APP_CLIENT_ID")
            callback = github.setting("MERCURIVOPS_PUBLIC_API") + "/auth/github/callback"
            github.setting("GITHUB_APP_CLIENT_SECRET")
        except RuntimeError:
            raise HTTPException(503, "Configure the GitHub App first.") from None
        vault()
        state = secrets.token_urlsafe(32)
        db.execute(delete(OAuthAttempt).where(OAuthAttempt.expires <= now()))
        db.add(OAuthAttempt(id=digest(state), expires=now() + 600))
        db.commit()
        url = github.WEB + "/login/oauth/authorize?" + urlencode({
            "client_id": client, "state": state, "redirect_uri": callback,
        })
        response = RedirectResponse(url)
        response.set_cookie(OAUTH_COOKIE, state, max_age=600, httponly=True, secure=SECURE_COOKIE, samesite="lax")
        return response

    @router.get("/auth/github/callback")
    def github_callback(request: Request, code: str = Query(max_length=2048),
                        state: str = Query(max_length=128), db=Depends(get_db)):
        if "github" not in authentication_methods:
            raise HTTPException(403, "This sign-in method is unavailable.")
        if not hmac.compare_digest(state, request.cookies.get(OAUTH_COOKIE, "")):
            raise HTTPException(400, "Invalid GitHub OAuth state.")
        consumed = db.execute(delete(OAuthAttempt).where(
            OAuthAttempt.id == digest(state), OAuthAttempt.expires > now(),
        )).rowcount
        db.commit()
        if not consumed:
            raise HTTPException(400, "Expired or used GitHub OAuth state.")
        try:
            token = github.oauth_exchange(code)
            profile = github.api("/user", token)
        except RuntimeError as error:
            detail = str(error) if str(error).startswith("GitHub OAuth error:") else "GitHub authorization failed."
            raise HTTPException(502, detail) from None
        except (httpx.HTTPError, KeyError, ValueError):
            raise HTTPException(502, "GitHub authorization failed.") from None
        identity = f"github:{profile['id']}"
        user = db.scalar(select(User).where(User.identity == identity))
        if not user:
            user = User(id=identifier(), identity=identity, label=profile["login"])
            db.add(user)
        response = RedirectResponse(ORIGIN)
        response.delete_cookie(OAUTH_COOKIE)
        sign_in(db, response, user, token)
        return response

    @router.get("/me")
    def me(session=Depends(auth), db=Depends(get_db)):
        configured = bool(
            os.getenv("GITHUB_APP_CLIENT_ID")
            and os.getenv("GITHUB_APP_CLIENT_SECRET")
            and os.getenv("GITHUB_APP_PRIVATE_KEY_FILE")
        )
        return {
            "id": session.user_id,
            "name": db.get(User, session.user_id).label,
            "github": bool(session.github_token),
            "github_configured": configured,
        }

    @router.post("/workspaces", status_code=201)
    def create_workspace(body: WorkspaceInput, session=Depends(auth), db=Depends(get_db)):
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "Enter a workspace name.")
        organization_id = body.organization_id
        if organization_id:
            member = db.get(OrganizationMember, (organization_id, session.user_id))
            if not member or member.role != "owner" or member.status != "ACTIVE":
                raise HTTPException(404, "Organization not found.")
        else:
            organization_id = identifier()
            db.add(Organization(id=organization_id, name=name, kind="PERSONAL"))
            db.flush()
            db.add(OrganizationMember(organization_id=organization_id, user_id=session.user_id, role="owner"))
        workspace = Workspace(id=identifier(), name=name, organization_id=organization_id)
        db.add(workspace)
        db.flush()
        db.add(Member(workspace_id=workspace.id, user_id=session.user_id, role="owner"))
        db.commit()
        return {"id": workspace.id, "name": workspace.name, "organization_id": organization_id}

    @router.get("/workspaces")
    def workspaces(session=Depends(auth), db=Depends(get_db)):
        rows = db.execute(select(Workspace, Member.role).join(Member).join(
            OrganizationMember, (OrganizationMember.organization_id == Workspace.organization_id)
            & (OrganizationMember.user_id == Member.user_id),
        ).where(Member.user_id == session.user_id, Member.status == "ACTIVE", OrganizationMember.status == "ACTIVE"))
        return [{"id": workspace.id, "name": workspace.name, "role": role,
                 "organization_id": workspace.organization_id} for workspace, role in rows]

    personal_workspace_lock = threading.Lock()  # SQLite development; PostgreSQL also locks the current user row.

    @router.patch("/workspaces/{workspace_id}")
    def rename_workspace(workspace_id: str, body: WorkspaceInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        name = body.name.strip()
        if not name or body.organization_id:
            raise HTTPException(422, "Enter a workspace name without changing organization ownership.")
        workspace = db.get(Workspace, workspace_id)
        workspace.name = name
        db.commit()
        return {"id": workspace.id, "name": workspace.name}

    @router.post("/workspaces/personal")
    def ensure_personal_workspace(session=Depends(auth), db=Depends(get_db)):
        with personal_workspace_lock:
            db.scalar(select(User).where(User.id == session.user_id).with_for_update())
            active_user(db, session.user_id)
            existing = workspaces(session, db)
            if existing:
                return existing[0]
            prior = db.scalar(select(OrganizationMember).join(Organization).where(
                OrganizationMember.user_id == session.user_id, Organization.kind == "PERSONAL",
            ))
            if prior:
                raise HTTPException(403, "Personal workspace access is unavailable. Review your membership.")
            return create_workspace(WorkspaceInput(name="Personal workspace"), session, db)

    @router.post("/workspaces/{workspace_id}/model")
    def save_model_key(workspace_id: str, body: ModelKeyInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        workspace = db.get(Workspace, workspace_id)
        workspace.model_key = seal(body.key.get_secret_value()) if body.key else None
        db.commit()
        return {"byok": bool(workspace.model_key)}

    def model_settings(db, workspace_id):
        workspace = db.get(Workspace, workspace_id)
        selected = db.get(WorkspaceModel, workspace_id)
        keys = set(db.scalars(select(WorkspaceProviderKey.provider).where(
            WorkspaceProviderKey.workspace_id == workspace_id,
        )))
        if workspace.model_key:
            keys.add("openai")
        catalog = [{
            "id": "local",
            "label": "Local evidence",
            "has_key": False,
            "server_key": False,
            "requires_key": False,
            "protocol": "local",
            "default_model": "",
            "models": [],
            "capabilities": ["offline", "evidence"],
        }]
        catalog.extend({
            "id": name,
            "label": adapter.label,
            "has_key": name in keys,
            "server_key": False,
            "requires_key": adapter.requires_key,
            "protocol": adapter.protocol,
            "default_model": os.getenv(adapter.model_env, adapter.default_model if name != "openai" else ""),
            "models": list(adapter.supported_models),
            "capabilities": list(adapter.capabilities),
        } for name, adapter in models.available_providers().items())
        return {
            "provider": selected.provider if selected else "openai",
            "model": selected.model if selected else os.getenv("MERCURIVOPS_OPENAI_MODEL", ""),
            "configured": bool(selected or workspace.model_key),
            "providers": catalog,
        }

    def route_settings(db, workspace_id):
        rows = db.scalars(select(WorkspaceRoute).where(WorkspaceRoute.workspace_id == workspace_id)).all()
        by_task = {row.task_type: row for row in rows}
        return [
            {
                "task_type": task,
                "provider": by_task[task].provider if task in by_task else "",
                "model": by_task[task].model if task in by_task else "",
                "fallback_provider": by_task[task].fallback_provider if task in by_task else "",
                "fallback_model": by_task[task].fallback_model if task in by_task else "",
            }
            for task in models.TASK_TYPES
        ]

    @router.get("/workspaces/{workspace_id}/model")
    def get_model_settings(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        return {**model_settings(db, workspace_id), "can_configure": member.role == "owner"}

    @router.get("/workspaces/{workspace_id}/model/readiness")
    def model_readiness(workspace_id: str, task_type: str = "chat", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if task_type not in models.TASK_TYPES:
            raise HTTPException(422, "Choose a supported task.")
        resolution, _key = workspace_model_resolution(db, workspace_id, task_type, required=False)
        return resolution.public()

    @router.post("/workspaces/{workspace_id}/model/readiness")
    def question_model_readiness(workspace_id: str, body: ModelReadinessInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        detected_mode, detected_task = models.classify_intent(body.question)
        task = detected_task if body.task_type == "auto" else body.task_type
        mode = detected_mode if body.mode == "auto" else body.mode
        resolution, _key = workspace_model_resolution(db, workspace_id, task, required=False)
        result = resolution.public()
        if (body.agent or mode in {"plan", "execute", "autopilot"}) and resolution.ready and not resolution.tool_calling:
            result.update(state="UNSUPPORTED_CONFIGURATION", ready_to_attempt=False,
                          reason="Tool calling is not qualified for this configuration. Choose a supported agent model or use general Q&A.")
        return result

    @router.put("/workspaces/{workspace_id}/model")
    def update_model_settings(workspace_id: str, body: ModelSettingsInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        adapters = models.available_providers()
        adapter = adapters.get(body.provider)
        if not adapter and (body.provider != "local" or body.model or body.key or body.remove_key):
            raise HTTPException(422, "Choose an available provider.")
        if body.key and body.remove_key:
            raise HTTPException(422, "Save or remove the key in separate requests.")
        if adapter and not (body.model or os.getenv(adapter.model_env) or adapter.default_model):
            raise HTTPException(422, "Enter the model ID from your provider.")
        if body.key:
            raw = body.key.get_secret_value().strip()
            if len(raw) < 12 or any(character.isspace() for character in raw):
                raise HTTPException(422, "Enter a valid API key without spaces.")
            db.merge(WorkspaceProviderKey(workspace_id=workspace_id, provider=body.provider, ciphertext=seal(raw)))
        elif body.remove_key:
            saved = db.get(WorkspaceProviderKey, (workspace_id, body.provider))
            if saved:
                db.delete(saved)
            if body.provider == "openai":
                db.get(Workspace, workspace_id).model_key = None
        db.merge(WorkspaceModel(workspace_id=workspace_id, provider=body.provider, model=body.model))
        try:
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Model settings changed. Reload and retry.") from None
        return model_settings(db, workspace_id)

    @router.get("/workspaces/{workspace_id}/routes")
    def get_routes(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return {"routes": route_settings(db, workspace_id)}

    @router.put("/workspaces/{workspace_id}/routes")
    def update_routes(workspace_id: str, body: RoutesUpdateInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        adapters = models.available_providers()
        db.execute(delete(WorkspaceRoute).where(WorkspaceRoute.workspace_id == workspace_id))
        for item in body.routes:
            if not item.provider:
                continue
            if item.provider != "local" and item.provider not in adapters:
                raise HTTPException(422, f"Unsupported provider for {item.task_type}: {item.provider}.")
            if item.fallback_provider and item.fallback_provider != "local" and item.fallback_provider not in adapters:
                raise HTTPException(422, f"Unsupported fallback provider for {item.task_type}.")
            db.add(WorkspaceRoute(
                workspace_id=workspace_id,
                task_type=item.task_type,
                provider=item.provider,
                model=item.model,
                fallback_provider=item.fallback_provider or None,
                fallback_model=item.fallback_model or None,
            ))
        db.commit()
        return {"routes": route_settings(db, workspace_id)}

    @router.get("/workspaces/{workspace_id}/overview")
    def workspace_overview(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        workspace = db.get(Workspace, workspace_id)
        repos = db.scalars(select(Repository).where(
            Repository.workspace_id == workspace_id,
            Repository.connected_by == session.user_id,
            ~Repository.revoked,
        )).all()
        recent_plans = db.scalars(select(Plan).where(
            Plan.workspace_id == workspace_id,
            Plan.author_id == session.user_id,
        ).order_by(Plan.created_at.desc(), Plan.id.desc()).limit(10)).all()
        return {
            "workspace": {"id": workspace.id, "name": workspace.name, "role": member.role, "organization_id": workspace.organization_id},
            "repositories": [{"id": r.id, "name": r.name, "commit": r.commit, "needs_index": r.needs_index, "partial": r.partial_index, "index_epoch": r.head_epoch} for r in repos],
            "plans": [plans.serialize(db, p) for p in recent_plans],
            "model": model_settings(db, workspace_id),
            "routes": route_settings(db, workspace_id),
        }

    @router.get("/github/repositories")
    def github_repositories(session=Depends(auth)):
        token = github_user_token(session)
        try:
            return list(github.available_repositories(token))
        except (httpx.HTTPError, KeyError, ValueError):
            raise HTTPException(502, "GitHub repositories could not be listed.") from None

    @router.get("/workspaces/{workspace_id}/github/repositories")
    def workspace_github_repositories(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        token = github_user_token(session, db, workspace_id)
        try:
            return list(github.available_repositories(token))
        except (httpx.HTTPError, KeyError, ValueError):
            raise HTTPException(502, "GitHub repositories could not be listed.") from None

    @router.post("/workspaces/{workspace_id}/repositories", status_code=201)
    def connect_repo(workspace_id: str, body: RepositoryInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        token = github_user_token(session, db, workspace_id)
        try:
            match = next((item for item in github.available_repositories(token)
                          if item["installation_id"] == body.installation_id and item["github_id"] == body.github_id), None)
        except (httpx.HTTPError, KeyError, ValueError):
            raise HTTPException(502, "Could not verify GitHub repository access.") from None
        if not match:
            raise HTTPException(404, "Repository not available to this GitHub user.")
        repo = db.scalar(select(Repository).where(Repository.workspace_id == workspace_id,
                                                  Repository.github_id == body.github_id))
        if not repo:
            repo = Repository(id=identifier(), workspace_id=workspace_id, connected_by=session.user_id, **match)
            db.add(repo)
        elif repo.connected_by != session.user_id:
            raise HTTPException(409, "Repository is already connected by another workspace member.")
        elif repo.revoked or repo.installation_id != body.installation_id:
            repo.installation_id = body.installation_id
            repo.revoked, repo.needs_index = False, True
            repo.head_epoch += 1
        try:
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Repository is already connected.") from None
        return {"id": repo.id, "name": repo.name}

    @router.get("/workspaces/{workspace_id}/repositories")
    def repositories(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(Repository).where(Repository.workspace_id == workspace_id,
                                                  Repository.connected_by == session.user_id, ~Repository.revoked))
        return [{"id": repo.id, "name": repo.name, "commit": repo.commit,
                 "needs_index": repo.needs_index, "index_epoch": repo.head_epoch,
                 "partial": repo.partial_index} for repo in rows]

    @router.post("/workspaces/{workspace_id}/repositories/{repository_id}/index")
    def index(workspace_id: str, repository_id: str, session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        cached = {doc.path: (doc.blob_sha, doc.text) for doc in db.scalars(
            select(Document).where(Document.repository_id == repo.id))}
        epoch, installation, github_id = repo.head_epoch, repo.installation_id, repo.github_id
        db.rollback()
        try:
            name, commit, documents, partial = github.snapshot(installation, github_id, cached)
        except (httpx.HTTPError, RuntimeError, OSError, KeyError, ValueError):
            raise HTTPException(502, "Repository indexing failed.") from None
        changed = db.execute(update(Repository).where(
            Repository.id == repository_id, Repository.workspace_id == workspace_id,
            Repository.head_epoch == epoch, ~Repository.revoked,
        ).values(name=name, commit=commit, partial_index=partial, needs_index=False, head_epoch=epoch + 1)).rowcount
        if not changed:
            raise HTTPException(409, "Repository changed during indexing. Retry the refresh.")
        db.execute(delete(Document).where(Document.repository_id == repository_id))
        db.add_all(Document(repository_id=repository_id, path=path, blob_sha=sha, text=text)
                   for path, sha, text in documents)
        db.commit()
        return {"commit": commit, "documents": len(documents), "partial": partial}

    @router.post("/webhooks/github")
    async def webhook(request: Request):
        secret = os.getenv("GITHUB_WEBHOOK_SECRET")
        if not secret:
            raise HTTPException(503, "Webhook integration is not configured.")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2_000_000:
                raise HTTPException(413, "Webhook body too large.")
        if not github.signature_valid(body, request.headers.get("x-hub-signature-256", ""), secret):
            raise HTTPException(403, "Invalid webhook signature.")
        delivery = request.headers.get("x-github-delivery", "")
        event = request.headers.get("x-github-event", "")
        if not 0 < len(delivery) <= 100:
            raise HTTPException(400, "Invalid delivery ID.")
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            raise HTTPException(400, "Invalid webhook payload.") from None
        return await run_in_threadpool(handle_delivery, delivery, event, payload)

    def handle_delivery(delivery, event, payload):
        normalized = normalize_github_webhook(delivery, event, payload)
        with factory() as db:
            existing_evt = db.get(GitHubWebhookEventRecord, delivery)
            if existing_evt is not None:
                if existing_evt.payload_digest != normalized.payload_digest:
                    raise HTTPException(409, "Duplicate webhook delivery ID with inconsistent payload.")
                return {"duplicate": True}
            db.add(Delivery(id=delivery, received_at=now()))
            db.add(GitHubWebhookEventRecord(
                delivery_id=delivery,
                event_type=event,
                repository_id=normalized.repository_id,
                payload_digest=normalized.payload_digest,
                event_json=normalized.model_dump_json(),
                received_at=now(),
            ))
            try:
                db.flush()
            except IntegrityError:
                return {"duplicate": True}
            installation = (payload.get("installation") or {}).get("id")
            if isinstance(installation, int):
                scoped = update(Repository).where(Repository.installation_id == installation)
                action = payload.get("action")
                changed = dict(needs_index=True, head_epoch=Repository.head_epoch + 1)
                if event == "installation" and action in {"deleted", "suspend"}:
                    db.execute(scoped.values(revoked=True, **changed))
                elif event == "installation_repositories" and action == "removed":
                    removed = [repo["id"] for repo in payload.get("repositories_removed", [])]
                    db.execute(scoped.where(Repository.github_id.in_(removed)).values(revoked=True, **changed))
                elif event == "push" and payload.get("repository", {}).get("id"):
                    db.execute(scoped.where(Repository.github_id == payload["repository"]["id"]).values(**changed))
            db.commit()
        return {"accepted": True}

    def project_in_workspace(db, workspace_id, project_id):
        project = db.get(Project, project_id)
        if not project or project.workspace_id != workspace_id:
            raise HTTPException(404, "Project not found.")
        return project

    def owned_conversation(db, session, workspace_id, conversation_id):
        row = db.get(Conversation, conversation_id)
        if not row or row.workspace_id != workspace_id or row.user_id != session.user_id:
            raise HTTPException(404, "Conversation not found.")
        return row

    def describe_conversation(row):
        return {"id": row.id, "title": row.title, "repository_id": row.repository_id,
                "project_id": row.project_id, "account_resource_id": row.account_resource_id,
                "updated_at": row.updated_at}

    class ConversationContextBody(BaseModel):
        repository_id: str | None = Field(default=None, max_length=32)
        project_id: str | None = Field(default=None, max_length=64)
        account_resource_id: str | None = Field(default=None, max_length=200)

    @router.put("/workspaces/{workspace_id}/conversations/{conversation_id}/context")
    def update_conversation_context(workspace_id: str, conversation_id: str, body: ConversationContextBody,
                                    session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = owned_conversation(db, session, workspace_id, conversation_id)
        chosen = sum(1 for item in (body.repository_id, body.project_id, body.account_resource_id) if item)
        if chosen > 1:
            raise HTTPException(422, "Select only one context (repository, project, or connected repository).")
        if body.repository_id:
            repository(db, session, workspace_id, body.repository_id)
        elif body.project_id:
            project_in_workspace(db, workspace_id, body.project_id)
        elif body.account_resource_id:
            if not any(item["context_key"] == body.account_resource_id
                       for item in github_accounts.resources(session, workspace_id)):
                raise HTTPException(403, "Selected repository access is unavailable.")
        row.repository_id = body.repository_id
        row.project_id = body.project_id
        row.account_resource_id = body.account_resource_id
        row.updated_at = now()
        db.commit()
        return describe_conversation(row)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}")
    def get_conversation(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return describe_conversation(owned_conversation(db, session, workspace_id, conversation_id))

    @router.get("/workspaces/{workspace_id}/conversations")
    def list_conversations(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(Conversation).where(
            Conversation.workspace_id == workspace_id, Conversation.user_id == session.user_id,
        ).order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(30))
        return [describe_conversation(row) for row in rows]

    def recorded_plan_summaries(events, saved_plans):
        # Start with the saved snapshot, then apply recorded events in sequence.
        # A stale snapshot must not overwrite a later recorded plan state.
        candidates = list(saved_plans) if isinstance(saved_plans, list) else []
        for event in events:
            try:
                payload = json.loads(event.payload_json)
            except (ValueError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            if event.kind == "plan_approval_required" and not payload.get("status"):
                payload["status"] = "APPROVAL_REQUESTED"
            elif event.kind == "plan_created" and payload.get("approval_required") is True and not payload.get("status"):
                payload["status"] = "APPROVAL_REQUIRED_AT_CREATION"
            candidates.append(payload)
        plans = {}
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            key = candidate.get("plan_id") or candidate.get("workflow_id") or candidate.get("digest")
            if not isinstance(key, str):
                continue
            previous_revision = plans.get(key, {}).get("revision")
            revision = candidate.get("revision")
            if isinstance(previous_revision, int) and isinstance(revision, int) and revision < previous_revision:
                continue
            fields = {k: candidate[k] for k in (
                "plan_id", "workflow_id", "revision", "digest", "summary", "status", "steps", "plan_type",
                "requested_risk_level", "objective", "dependencies", "acceptance_criteria", "source_references", "unknowns",
            ) if candidate.get(k) is not None}
            plans[key] = {**plans.get(key, {}), **fields}
        return chat_contract.sanitize_payload(list(plans.values())[-20:])

    def recent_plan_events(db, run_ids):
        if not run_ids:
            return []
        ranked = select(
            GraphRunEvent.run_id, GraphRunEvent.sequence,
            func.row_number().over(partition_by=GraphRunEvent.run_id,
                                   order_by=GraphRunEvent.sequence.desc()).label("position"),
        ).where(GraphRunEvent.run_id.in_(run_ids), GraphRunEvent.kind.in_(chat_contract.PLAN_EVENTS)).subquery()
        return list(db.scalars(select(GraphRunEvent).join(ranked, and_(
            GraphRunEvent.run_id == ranked.c.run_id, GraphRunEvent.sequence == ranked.c.sequence,
        )).where(ranked.c.position <= 100).order_by(GraphRunEvent.run_id, GraphRunEvent.sequence)))

    @router.get("/workspaces/{workspace_id}/runs")
    def workspace_runs(workspace_id: str, limit: int = Query(default=20, ge=1, le=100),
                       session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = list(db.scalars(select(AgentRun).where(
            AgentRun.workspace_id == workspace_id,
            AgentRun.user_id == session.user_id,
        ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(limit)))
        plan_events: dict[str, list] = {}
        if rows:
            events = recent_plan_events(db, [row.id for row in rows])
            for event in events:
                plan_events.setdefault(event.run_id, []).append(event)
        items = []
        for row in rows:
            summary = row.summary
            parsed = {}
            if row.result_json:
                try:
                    parsed = json.loads(row.result_json)
                    if isinstance(parsed, dict) and parsed.get("answer"):
                        summary = str(parsed["answer"])[:160]
                except Exception:
                    parsed = {}
            saved_plans = parsed.get("drafted_plans", []) if isinstance(parsed, dict) else []
            items.append({
                "id": row.id,
                "conversation_id": row.conversation_id,
                "thread_id": row.thread_id,
                "status": row.status,
                "summary": summary,
                "created_at": row.created_at,
                "cancel_requested": bool(row.cancel_requested),
                "drafted_plans": recorded_plan_summaries(plan_events.get(row.id, []), saved_plans),
            })
        return items

    def document_review_source(db, session, workspace_id, conversation_id, run_id):
        membership(db, session, workspace_id)
        owned_conversation(db, session, workspace_id, conversation_id)
        source = db.get(AgentRun, run_id)
        if source is None or (source.workspace_id, source.user_id, source.conversation_id) != (
            workspace_id, session.user_id, conversation_id,
        ) or source.use_case_id == "document_review":
            raise HTTPException(404, "Source run not found.")
        return source

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/document-review")
    def get_document_review(workspace_id: str, conversation_id: str, run_id: str, plan_id: str = Query(max_length=128),
                            session=Depends(auth), db=Depends(get_db)):
        document_review_source(db, session, workspace_id, conversation_id, run_id)
        rows = db.scalars(select(AgentRun).where(
            AgentRun.workspace_id == workspace_id, AgentRun.user_id == session.user_id,
            AgentRun.conversation_id == conversation_id, AgentRun.use_case_id == "document_review",
        ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(100))
        for row in rows:
            state = json.loads(row.result_json or "{}")
            if state.get("source_run_id") == run_id and state.get("plan_id") == plan_id:
                return public_review(state, row.id)
        return None

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/document-review")
    def create_document_review(workspace_id: str, conversation_id: str, run_id: str, body: DocumentReviewInput,
                               session=Depends(auth), db=Depends(get_db)):
        source = document_review_source(db, session, workspace_id, conversation_id, run_id)
        if source.status not in {"COMPLETED", "INTERRUPTED", "FAILED", "CANCELLED"}:
            raise HTTPException(409, "Wait for the source run to finish before reviewing its document.")
        saved = json.loads(source.result_json or "{}")
        plans = recorded_plan_summaries(recent_plan_events(db, [run_id]), saved.get("drafted_plans", []))
        if not any(plan.get("plan_id") == body.plan_id for plan in plans):
            raise HTTPException(404, "Recorded plan not found.")
        try:
            state = start_review(run_id, body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        review_id = identifier()
        db.add(AgentRun(id=review_id, workspace_id=workspace_id, user_id=session.user_id,
                        conversation_id=conversation_id, use_case_id="document_review", agent_role="document_reviewer",
                        autonomy_level="L0", status=state["status"], summary="Document review",
                        created_at=now(), result_json=json.dumps(state)))
        db.commit()
        return public_review(state, review_id)

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/document-review/{review_id}/continue")
    def continue_document_review(workspace_id: str, conversation_id: str, run_id: str, review_id: str,
                                 session=Depends(auth), db=Depends(get_db)):
        document_review_source(db, session, workspace_id, conversation_id, run_id)
        row = db.get(AgentRun, review_id)
        if row is None or (row.workspace_id, row.user_id, row.conversation_id, row.use_case_id) != (
            workspace_id, session.user_id, conversation_id, "document_review",
        ):
            raise HTTPException(404, "Document review not found.")
        previous = row.result_json
        state = json.loads(previous or "{}")
        if state.get("source_run_id") != run_id:
            raise HTTPException(404, "Document review not found.")
        if state.get("status") == "COMPLETED":
            return public_review(state, review_id)
        advanced = advance_review(state)
        changed = db.execute(update(AgentRun).where(AgentRun.id == review_id, AgentRun.result_json == previous)
                             .values(status=advanced["status"], result_json=json.dumps(advanced))
                             .execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Review changed. Refresh the saved review before continuing.")
        db.commit()
        return public_review(advanced, review_id)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/runs")
    def conversation_runs(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        owned_conversation(db, session, workspace_id, conversation_id)
        rows = db.scalars(select(AgentRun).where(
            AgentRun.workspace_id == workspace_id, AgentRun.user_id == session.user_id,
            AgentRun.conversation_id == conversation_id,
            AgentRun.use_case_id != "document_review",
        ).order_by(AgentRun.id.in_(select(GraphThread.active_run_id).where(GraphThread.workspace_id == workspace_id,
            GraphThread.user_id == session.user_id, GraphThread.conversation_id == conversation_id)).desc(),
            AgentRun.created_at.desc(), AgentRun.id.desc()).limit(30))
        return [{"id": row.id, "status": row.status, "created_at": row.created_at} for row in rows]

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/recover")
    def recover_conversation(workspace_id: str, conversation_id: str, run_id: str,
                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        row = db.get(AgentRun, run_id)
        if row is None or (row.workspace_id, row.user_id, row.conversation_id) != (
            workspace_id, session.user_id, conversation_id,
        ):
            raise HTTPException(404, "Run not found.")
        if not production_persistence and row.status != "COMPLETED":
            raise HTTPException(409, "Durable graph recovery is unavailable in development mode.")
        if production_persistence:
            if row.thread_id:
                deep_runtime.execution_store.reconcile(row.thread_id, workspace_id, session.user_id, conversation_id)
            else:
                deep_runtime.execution_store.reconcile_direct(row.id, workspace_id, session.user_id, conversation_id)
        db.refresh(row)
        if row.status == "COMPLETED" and row.result_json:
            answer = json.loads(row.result_json)["answer"]
            if not db.scalar(select(ChatMessage.id).where(ChatMessage.run_id == row.id)):
                db.add(ChatMessage(
                    workspace_id=workspace_id, user_id=session.user_id, conversation_id=conversation_id,
                    repository_id=conversation.repository_id, project_id=conversation.project_id,
                    role="assistant", text=answer, run_id=row.id,
                ))
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    if not db.scalar(select(ChatMessage.id).where(ChatMessage.run_id == run_id)):
                        raise HTTPException(409, "The saved reply could not be recovered.") from None
            return {"status": "COMPLETED", "reply_available": True}
        return {"status": row.status, "reply_available": False}

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/events")
    def run_events(workspace_id: str, conversation_id: str, run_id: str, after: int = Query(default=0, ge=0),
                   session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if conversation_id is not None:
            owned_conversation(db, session, workspace_id, conversation_id)
        row = db.get(AgentRun, run_id)
        if row is None or (row.workspace_id, row.user_id, row.conversation_id) != (workspace_id, session.user_id, conversation_id):
            raise HTTPException(404, "Run not found.")
        events = list(db.scalars(select(GraphRunEvent).where(GraphRunEvent.run_id == run_id,
                          GraphRunEvent.sequence > after).order_by(GraphRunEvent.sequence).limit(100)))
        parsed_result: dict = {}
        if row.result_json:
            try:
                candidate = json.loads(row.result_json)
                if isinstance(candidate, dict):
                    parsed_result = chat_contract.sanitize_payload(candidate)
            except Exception:
                parsed_result = {}
        events_payload = []
        for item in events:
            try:
                payload_val = json.loads(item.payload_json)
            except Exception:
                payload_val = {}
            events_payload.append({
                "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                "run_id": run_id,
                "sequence": item.sequence,
                "type": item.kind,
                "timestamp_ms": item.timestamp_ms,
                "payload": chat_contract.sanitize_payload(payload_val),
            })
        answer_val = parsed_result.get("answer") if isinstance(parsed_result, dict) else None
        result_obj = parsed_result if isinstance(parsed_result, dict) else {}
        return {
            "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
            "run_id": run_id,
            "conversation_id": conversation_id,
            "thread_id": row.thread_id,
            "status": row.status,
            "cancel_requested": row.cancel_requested,
            "events": events_payload,
            "next_sequence": events[-1].sequence if events else after,
            "response": answer_val if row.status == "COMPLETED" else None,
            "answer": answer_val,
            "interrupted": bool(result_obj.get("interrupted")),
            "resumed": bool(result_obj.get("resumed")),
            "runtime_engine": result_obj.get("runtime_engine"),
            "model_mode": result_obj.get("model_mode"),
            "model_resolution": result_obj.get("model_resolution"),
            "verification_status": result_obj.get("verification_status"),
            "verification_reasons": result_obj.get("verification_reasons") or [],
            "verification_checks": result_obj.get("verification_checks") or [],
            "unverified_claims": result_obj.get("unverified_claims") or [],
            "delegations": result_obj.get("delegations") or [],
            "delegation_records": result_obj.get("delegation_records") or [],
            "workflow_results": result_obj.get("workflow_results") or [],
            "drafted_plans": recorded_plan_summaries(recent_plan_events(db, [run_id]), result_obj.get("drafted_plans")),
            "tool_calls": result_obj.get("tool_calls") or [],
            "provenance": result_obj.get("provenance"),
            "re_grounding_applied": bool(result_obj.get("re_grounding_applied")),
            "result": result_obj,
        }

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/cancel")
    def cancel_run(workspace_id: str, conversation_id: str, run_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if conversation_id is not None:
            owned_conversation(db, session, workspace_id, conversation_id)
        live = active_graph_controls.get(run_id)
        row = db.get(AgentRun, run_id)
        if row is None:
            if live and live[:3] == (workspace_id, session.user_id, conversation_id):
                live[3].request_cancel()
                return {"status": "CANCELLATION_REQUESTED"}
            raise HTTPException(404, "Run not found.")
        if (row.workspace_id, row.user_id, row.conversation_id) != (workspace_id, session.user_id, conversation_id):
            raise HTTPException(404, "Run not found.")
        if row.status not in {"ACTIVE", "INTERRUPTED"}:
            return {"status": row.status}
        row.cancel_requested = True
        if row.status == "INTERRUPTED":
            thread = db.scalar(select(GraphThread).where(GraphThread.id == row.thread_id).with_for_update())
            if thread and thread.active_run_id == run_id and thread.status == "INTERRUPTED":
                thread.status = row.status = "CANCELLED"
            elif not production_persistence:
                row.status = "CANCELLED"
        db.commit()
        if live and live[:3] == (workspace_id, session.user_id, conversation_id):
            live[3].request_cancel()
        return {"status": "CANCELLED" if row.status == "CANCELLED" else "CANCELLATION_REQUESTED"}

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/runs/{run_id}/allowance")
    def run_allowance(workspace_id: str, conversation_id: str, run_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if conversation_id is not None:
            owned_conversation(db, session, workspace_id, conversation_id)
        attempt = db.get(AgentRun, run_id)
        if attempt is None or (attempt.workspace_id, attempt.user_id, attempt.conversation_id) != (workspace_id, session.user_id, conversation_id):
            raise HTTPException(404, "Run not found.")
        row = db.get(RunAllowance, attempt.allowance_root_id) if attempt.allowance_root_id else None
        if row is None:
            return {"state": "NOT_AVAILABLE", "reason": "Historical/development run has no qualified durable allowance."}
        return describe_allowance(row)

    def owned_agent_run(db, session, workspace_id, run_id):
        membership(db, session, workspace_id)
        row = db.get(AgentRun, run_id)
        if row is None or (row.workspace_id, row.user_id) != (workspace_id, session.user_id):
            raise HTTPException(404, "Run not found.")
        return row

    @router.get("/workspaces/{workspace_id}/agent/runs/{run_id}/events")
    def agent_events(workspace_id: str, run_id: str, after: int = Query(default=0, ge=0), session=Depends(auth), db=Depends(get_db)):
        row = owned_agent_run(db, session, workspace_id, run_id)
        return run_events(workspace_id, row.conversation_id, run_id, after, session, db)

    @router.get("/workspaces/{workspace_id}/agent/runs/{run_id}/allowance")
    def agent_allowance(workspace_id: str, run_id: str, session=Depends(auth), db=Depends(get_db)):
        row = owned_agent_run(db, session, workspace_id, run_id)
        return run_allowance(workspace_id, row.conversation_id, run_id, session, db)

    @router.post("/workspaces/{workspace_id}/agent/runs/{run_id}/cancel")
    def agent_cancel(workspace_id: str, run_id: str, session=Depends(auth), db=Depends(get_db)):
        row = owned_agent_run(db, session, workspace_id, run_id)
        return cancel_run(workspace_id, row.conversation_id, run_id, session, db)

    @router.get("/workspaces/{workspace_id}/conversation-history")
    def search_conversations(workspace_id: str, q: str = Query(default="", max_length=100),
                             cursor: str | None = Query(default=None, pattern=r"^\d{1,12}\.[0-9a-f]{32}$"),
                             limit: int = Query(default=30, ge=1, le=100), session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        query = select(Conversation).where(Conversation.workspace_id == workspace_id, Conversation.user_id == session.user_id)
        if q.strip():
            query = query.where(Conversation.title.icontains(q.strip(), autoescape=True))
        if cursor:
            stamp, last_id = cursor.split(".", 1)
            query = query.where(or_(
                Conversation.updated_at < int(stamp),
                and_(Conversation.updated_at == int(stamp), Conversation.id < last_id),
            ))
        rows = db.scalars(query.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(limit + 1)).all()
        page = rows[:limit]
        return {"items": [describe_conversation(row) for row in page],
                "next_cursor": f"{page[-1].updated_at}.{page[-1].id}" if len(rows) > limit else None}

    def chat_message_query(session, workspace_id, repo_id, project_id, conversation_id):
        return select(ChatMessage).where(
            ChatMessage.workspace_id == workspace_id, ChatMessage.user_id == session.user_id,
            ChatMessage.repository_id == repo_id,
            ChatMessage.project_id == project_id,
            ChatMessage.conversation_id == conversation_id,
        )

    def chat_rows(db, session, workspace_id, repo_id, project_id=None, conversation_id=None):
        query = chat_message_query(session, workspace_id, repo_id, project_id, conversation_id)
        return list(reversed(db.scalars(query.order_by(ChatMessage.id.desc()).limit(24)).all()))

    def authorize_chat_scope(db, session, workspace_id, repository_id, project_id):
        if repository_id and project_id:
            raise HTTPException(422, "Select either a repository or a project.")
        if repository_id:
            repo = repository(db, session, workspace_id, repository_id)
            current_grant(github_user_token(session, db, workspace_id), repo)
        if project_id:
            project_in_workspace(db, workspace_id, project_id)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/messages")
    def conversation_messages(workspace_id: str, conversation_id: str,
                              before: int | None = Query(default=None, gt=0, le=2**63 - 1),
                              limit: int = Query(default=24, ge=1, le=100), session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        authorize_chat_scope(db, session, workspace_id, conversation.repository_id, conversation.project_id)
        query = chat_message_query(session, workspace_id, conversation.repository_id, conversation.project_id, conversation.id)
        if before is not None:
            query = query.where(ChatMessage.id < before)
        rows = db.scalars(query.order_by(ChatMessage.id.desc()).limit(limit + 1)).all()
        page = list(reversed(rows[:limit]))
        msg_ids = [row.id for row in page]
        links_by_msg: dict[int, list[dict]] = {}
        if msg_ids:
            link_rows = db.scalars(
                select(ConversationWorkflowLink).where(
                    ConversationWorkflowLink.workspace_id == workspace_id,
                    ConversationWorkflowLink.conversation_id == conversation.id,
                    or_(
                        ConversationWorkflowLink.user_message_id.in_(msg_ids),
                        ConversationWorkflowLink.assistant_message_id.in_(msg_ids),
                    ),
                ).order_by(ConversationWorkflowLink.created_at.asc(), ConversationWorkflowLink.id.asc())
            ).all()
            for link in link_rows:
                entry = {
                    "link_id": link.id,
                    "workflow_id": link.workflow_id,
                    "project_id": link.project_id,
                    "agent_run_id": link.agent_run_id,
                    "user_message_id": link.user_message_id,
                    "assistant_message_id": link.assistant_message_id,
                }
                if link.user_message_id in msg_ids:
                    links_by_msg.setdefault(link.user_message_id, []).append(entry)
                if link.assistant_message_id in msg_ids and link.assistant_message_id != link.user_message_id:
                    links_by_msg.setdefault(link.assistant_message_id, []).append(entry)
        items = [
            {
                "id": row.id,
                "message_id": row.id,
                "role": row.role,
                "content": row.text,
                "run_id": row.run_id,
                "project_id": row.project_id,
                "workflow_links": links_by_msg.get(row.id, []),
            }
            for row in page
        ]
        return {"items": items,
                "next_cursor": rows[:limit][-1].id if len(rows) > limit else None}

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/workflows")
    def conversation_workflows(workspace_id: str, conversation_id: str,
                               before: str | None = Query(default=None, max_length=128),
                               limit: int = Query(default=50, ge=1, le=100),
                               session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        authorize_chat_scope(db, session, workspace_id, conversation.repository_id, conversation.project_id)
        try:
            return list_conversation_workflows(
                db,
                workspace_id=workspace_id,
                conversation_id=conversation.id,
                limit=limit,
                before_created_at=before,
            )
        except WorkflowIntegrationError as exc:
            raise HTTPException(exc.status_code, exc.message) from None

    @router.get("/workspaces/{workspace_id}/chat")
    def chat_history(workspace_id: str, repository_id: str | None = None, project_id: str | None = None,
                     conversation_id: str | None = Query(default=None, pattern=r"^[0-9a-f]{32}$"),
                     session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if conversation_id:
            conversation = owned_conversation(db, session, workspace_id, conversation_id)
            repository_id, project_id = conversation.repository_id, conversation.project_id
        authorize_chat_scope(db, session, workspace_id, repository_id, project_id)
        return [{"role": row.role, "content": row.text}
                for row in chat_rows(db, session, workspace_id, repository_id, project_id, conversation_id)]

    def resolve_provider_key(db, workspace_id, provider):
        adapter = models.available_providers().get(provider)
        if not adapter:
            return None, None
        saved = db.get(WorkspaceProviderKey, (workspace_id, provider))
        ciphertext = saved.ciphertext if saved else (
            db.get(Workspace, workspace_id).model_key if provider == "openai" else None
        )
        # Workspace BYOK only. A server environment key is not a customer entitlement.
        key = unseal(ciphertext) if ciphertext else None
        return adapter, key

    def workspace_model_resolution(db, workspace_id, task_type="chat", *, agent=False, required=True):
        route = db.get(WorkspaceRoute, (workspace_id, task_type))
        settings = db.get(WorkspaceModel, workspace_id)
        legacy_key = db.get(Workspace, workspace_id).model_key
        provider = route.provider if route else settings.provider if settings else "openai" if legacy_key else None
        requested_model = route.model if route else settings.model if settings else None
        adapter, key = resolve_provider_key(db, workspace_id, provider)
        if provider and provider != "local" and not requested_model:
            requested_model = os.getenv(adapter.model_env, "") if adapter else ""
            if legacy_key and not settings and not requested_model:
                requested_model = models.PROVIDERS["openai"].supported_models[0]
        resolution = resolve_model(provider, requested_model, api_key=key,
                                   credential_reference=f"workspace:{workspace_id}:{provider}" if key else None)
        if required:
            try:
                resolution.require(agent=agent)
            except ModelConfigurationError as exc:
                raise HTTPException(409, str(exc)) from None
        return resolution, key

    audit_chain_lock = threading.RLock()

    def record_audit(db, workspace_id, actor_id, action, target, decision, detail, *, receipt_json=None, conversation_id=None):
        with audit_chain_lock:
            ts = now()
            last = db.scalar(select(AuditEvent).where(
                AuditEvent.workspace_id == workspace_id,
            ).order_by(AuditEvent.id.desc()).limit(1))
            prev_hash = last.event_hash if last else ("0" * 64)
            payload = f"{prev_hash}|{workspace_id}|{actor_id}|{action}|{target}|{decision}|{detail}|{ts}"
            event_hash = digest(payload)
            db.add(AuditEvent(
                workspace_id=workspace_id,
                actor_id=actor_id,
                action=action,
                conversation_id=conversation_id,
                receipt_json=receipt_json,
                target=target,
                decision=decision,
                detail=detail,
                recorded_at=ts,
                prev_hash=prev_hash,
                event_hash=event_hash,
            ))

    def verify_audit_chain(db, workspace_id):
        rows = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id,
        ).order_by(AuditEvent.id.asc())).all()
        expected_prev = "0" * 64
        for row in rows:
            if row.prev_hash != expected_prev:
                return {"valid": False, "checked": len(rows), "broken_at_id": row.id}
            payload = (
                f"{row.prev_hash}|{row.workspace_id}|{row.actor_id}|{row.action}|"
                f"{row.target}|{row.decision}|{row.detail}|{row.recorded_at}"
            )
            if row.event_hash != digest(payload):
                return {"valid": False, "checked": len(rows), "broken_at_id": row.id}
            expected_prev = row.event_hash
        return {"valid": True, "checked": len(rows), "head_hash": expected_prev}

    def workspace_control(db, workspace_id):
        ctrl = db.get(WorkspaceControl, workspace_id)
        if not ctrl:
            return {"kill_switch_state": "normal", "max_autonomy": "L2"}
        return {"kill_switch_state": ctrl.kill_switch_state, "max_autonomy": ctrl.max_autonomy}

    def enforce_control(db, workspace_id, mutating=True):
        ctrl = workspace_control(db, workspace_id)
        if ctrl["kill_switch_state"] == "emergency_halt":
            raise HTTPException(423, "Global emergency halt is active; all agent and mutating actions are blocked.")
        if mutating and ctrl["kill_switch_state"] == "safe_mode":
            raise HTTPException(409, "Safe mode is active; mutating operations are blocked.")
        return ctrl

    @router.get("/workspaces/{workspace_id}/control")
    def get_control(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return workspace_control(db, workspace_id)

    @router.put("/workspaces/{workspace_id}/control")
    def update_control(workspace_id: str, body: WorkspaceControlInput,
                       session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        db.merge(WorkspaceControl(
            workspace_id=workspace_id,
            kill_switch_state=body.kill_switch_state,
            max_autonomy=body.max_autonomy,
            updated_by=session.user_id,
            updated_at=now(),
        ))
        record_audit(
            db, workspace_id, session.user_id, "control.update", workspace_id,
            "allowed", f"kill_switch={body.kill_switch_state},max_autonomy={body.max_autonomy}",
        )
        db.commit()
        if body.kill_switch_state == "emergency_halt":
            removed = get_app_composio_session_manager(app.state).invalidate(workspace_id=workspace_id)
            get_app_managed_metrics(app.state).increment(
                "mercurivops_managed_session_evictions_total",
                amount=removed, reason="emergency_halt",
            )
        return workspace_control(db, workspace_id)

    def build_mage_agent_tool_callbacks(db, session, workspace_id, project_id, *, _isolated=False):
        """Scoped Mage/engineering/artifact agent callbacks bound to one authorized project.
        Project-dependent operations fail closed when project identity is absent."""
        project_id = project_id or ""

        def mage_prepare(pipeline_uuid, schedule_id, variables, connection_id=None, artifact_bundle_id=None):
            if not project_id:
                return json.dumps({"status": "blocked", "reason": "Select a project before preparing a Mage run."})
            try:
                proposal = mage_prepare_proposal(
                    db, session, workspace_id, project_id, connection_id=connection_id,
                    pipeline_uuid=pipeline_uuid, schedule_id=schedule_id, variables=variables,
                    artifact_bundle_id=artifact_bundle_id,
                )
            except HTTPException as exc:
                return json.dumps({"status": "blocked", "reason": str(exc.detail)})
            except ValueError as exc:
                return json.dumps({"status": "blocked", "reason": str(exc)})
            return json.dumps({"status": "prepared", "proposal_id": proposal.proposal_id, "digest": proposal.digest,
                               "pipeline_uuid": proposal.pipeline_uuid})

        def mage_receipt(operation_id):
            membership(db, session, workspace_id)
            row = db.get(MageOperationRecord, operation_id)
            if row is None or row.workspace_id != workspace_id or (project_id and row.project_id != project_id):
                return json.dumps({"status": "not_found"})
            return row.receipt_json or "{}"

        def engineering(user_message=""):
            membership(db, session, workspace_id, owner=True)
            if not project_id:
                return json.dumps({"status": "blocked", "reason": "Select a project before running engineering."})
            project_in_workspace(db, workspace_id, project_id)
            _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
            raw_texts = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in docs_list if getattr(d, "path", "")}
            req_row = _latest_req_row(db, workspace_id, project_id)
            prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json) if req_row else None
            wf_req = EngineeringRecommendationRequest(
                workspace_id=workspace_id, project_id=project_id,
                intent="full_recommendation", user_message=str(user_message or ""),
            )
            try:
                wf_res, artifacts = orchestrate_engineering_workflow(snap, request=wf_req, profile=prof, raw_texts=raw_texts)
            except ValueError as exc:
                return json.dumps({"status": "blocked", "reason": str(exc)})
            ready_bundle = artifacts.get("bundle")
            if artifacts.get("profile"):
                _save_req_profile(db, artifacts["profile"])
            if artifacts.get("arch_result"):
                _save_arch_result(db, artifacts["arch_result"])
            if artifacts.get("pipe_result"):
                _save_pipe_result(db, artifacts["pipe_result"])
            if artifacts.get("eval_result"):
                _save_eval_result(db, artifacts["eval_result"])
            if artifacts.get("comparison"):
                _save_comparison(db, artifacts["comparison"])
            if artifacts.get("estimate"):
                _save_cost_estimate(db, artifacts["estimate"])
            if ready_bundle is not None:
                _save_bundle(db, ready_bundle)
            elif artifacts.get("eval_result") and artifacts.get("arch_result") and artifacts.get("pipe_result"):
                from foundation.v3.artifact_compiler import ArtifactCompilationRequest, compile_engineering_artifacts

                ev_res = artifacts["eval_result"]
                available_ids = ev_res.eligible_ranked + ev_res.conditional_opportunities
                if available_ids:
                    ready_bundle = compile_engineering_artifacts(
                        artifacts.get("profile") or prof, snap, artifacts["arch_result"], artifacts["pipe_result"], ev_res,
                        request=ArtifactCompilationRequest(
                            workspace_id=workspace_id, project_id=project_id, candidate_id=available_ids[0]
                        ), raw_texts=raw_texts,
                    )
                    _save_bundle(db, ready_bundle)
            db.add(EngineeringWorkflowRecord(
                id=wf_res.workflow_id, revision=wf_res.revision, workspace_id=workspace_id, project_id=project_id,
                conversation_id=wf_res.conversation_id, thread_id=wf_res.thread_id,
                requirements_revision=wf_res.requirements_revision, status=wf_res.status, stale=wf_res.stale,
                workflow_json=wf_res.model_dump_json(), created_at=time.time_ns() // 1000,
            ))
            db.commit()
            decision = artifacts.get("decision")
            return json.dumps({
                "status": "ok", "workflow_id": wf_res.workflow_id,
                "requirements_revision": wf_res.requirements_revision, "workflow_status": wf_res.status,
                "decision_id": getattr(decision, "decision_id", None),
                "bundle_id": getattr(ready_bundle, "bundle_id", None),
                "bundle_fingerprint": getattr(ready_bundle, "bundle_fingerprint", None),
                "artifact_count": len(getattr(ready_bundle, "artifacts", []) or []),
            })

        def artifact():
            membership(db, session, workspace_id)
            if not project_id:
                return json.dumps({"status": "blocked", "reason": "Select a project."})
            project_in_workspace(db, workspace_id, project_id)
            row = db.scalar(select(ArtifactBundleRecord).where(
                ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id,
            ).order_by(ArtifactBundleRecord.created_at.desc()))
            if row is None:
                return json.dumps({"status": "none"})
            bundle = ArtifactBundle.model_validate_json(row.bundle_json)
            req_row = _latest_req_row(db, workspace_id, project_id)
            req_rev = req_row.revision if req_row else 1
            applicable = (not bundle.stale) and bundle.requirements_revision == req_rev
            items = [{"target_path": a.target_path, "artifact_format": a.artifact_format,
                      "technology": a.technology, "proposed_sha256": a.proposed_sha256} for a in bundle.artifacts]
            validations = sum(1 for a in bundle.artifacts for v in a.validations if v.status in {"PASS", "NOT_APPLICABLE"})
            return json.dumps({
                "status": "ok", "bundle_id": bundle.bundle_id, "requirements_revision": bundle.requirements_revision,
                "stale": bundle.stale, "applicable": applicable, "artifacts": items, "validations": validations,
            })

        callbacks = {
            "mage_prepare_fn": mage_prepare, "mage_receipt_fn": mage_receipt,
            "eng_recommendation_fn": engineering, "artifact_evidence_fn": artifact,
        }
        if _isolated:
            return callbacks
        def scoped(name):
            def invoke(*args, **kwargs):
                with factory() as current:
                    return build_mage_agent_tool_callbacks(current, session, workspace_id, project_id, _isolated=True)[name](*args, **kwargs)
            return invoke
        return {name: scoped(name) for name in callbacks}

    def _fresh_workspace_control(workspace_id):
        try:
            with factory() as current:
                return workspace_control(current, workspace_id)
        except Exception:
            return {"kill_switch_state": "emergency_halt", "max_autonomy": "L0"}

    def _list_local_devices(workspace_id):
        try:
            with factory() as current:
                return [
                    {
                        "id": d.id,
                        "display_name": d.display_name,
                        "os_family": d.os_family,
                        "status": d.status,
                        "environment": json.loads(d.environment_json or "{}"),
                    }
                    for d in current.scalars(
                        select(EnrolledDevice).where(
                            EnrolledDevice.workspace_id == workspace_id,
                            EnrolledDevice.status != "revoked",
                        )
                    ).all()
                ]
        except Exception:
            return []

    def _working_memory_scope(project_id=None, repository_id=None):
        return project_id or repository_id or "workspace"

    def _load_working_memory(workspace_id, *, project_id=None, repository_id=None, thread_key="default", user_id=None):
        scope = _working_memory_scope(project_id, repository_id)
        try:
            with factory() as current:
                row = current.scalars(
                    select(WorkingMemoryRecord).where(
                        WorkingMemoryRecord.workspace_id == workspace_id,
                        WorkingMemoryRecord.project_id == scope,
                        WorkingMemoryRecord.thread_id == str(thread_key),
                        WorkingMemoryRecord.user_id == user_id,
                    ).order_by(WorkingMemoryRecord.updated_at.desc())
                ).first()
                if row is None:
                    return None
                return AgentWorkingMemory.model_validate_json(row.memory_json)
        except Exception:
            logger.warning("m41.working_memory.load_failed workspace_id=%s", workspace_id)
            return None

    def _save_working_memory(memory, *, workspace_id, project_id=None, repository_id=None, thread_key="default",
                             user_id=None, conversation_id=None):
        if memory is None or not hasattr(memory, "model_dump_json"):
            return
        scope = _working_memory_scope(project_id, repository_id)
        payload = memory.model_dump_json()
        try:
            with factory.begin() as writer:
                row = writer.scalars(
                    select(WorkingMemoryRecord).where(
                        WorkingMemoryRecord.workspace_id == workspace_id,
                        WorkingMemoryRecord.project_id == scope,
                        WorkingMemoryRecord.thread_id == str(thread_key),
                        WorkingMemoryRecord.user_id == user_id,
                    ).order_by(WorkingMemoryRecord.updated_at.desc())
                ).first()
                if row is None:
                    writer.add(WorkingMemoryRecord(
                        id=str(getattr(memory, "memory_id", None) or f"mem_{secrets.token_hex(6)}"),
                        workspace_id=workspace_id,
                        project_id=scope,
                        conversation_id=conversation_id,
                        repository_id=repository_id,
                        thread_id=str(thread_key),
                        revision=int(getattr(memory, "revision", 1) or 1),
                        memory_json=payload,
                        updated_at=now(),
                        user_id=user_id,
                    ))
                else:
                    row.revision = int(getattr(memory, "revision", row.revision) or row.revision)
                    row.memory_json = payload
                    if conversation_id:
                        row.conversation_id = conversation_id
                    if repository_id:
                        row.repository_id = repository_id
                    row.updated_at = now()
        except IntegrityError:
            logger.warning("m41.working_memory.concurrent_save workspace_id=%s", workspace_id)
        except Exception:
            logger.warning("m41.working_memory.save_failed workspace_id=%s", workspace_id)

    def _persist_graph_event(run_id, event_dict):
        if not run_id or not isinstance(event_dict, dict):
            return
        kind = str(event_dict.get("type") or "")
        if not kind or kind in chat_contract.UNPERSISTED_RUNTIME_EVENTS:
            return
        try:
            with factory.begin() as writer:
                writer.add(GraphRunEvent(
                    run_id=run_id,
                    sequence=int(event_dict.get("sequence") or 0),
                    kind=kind[:80],
                    timestamp_ms=int(event_dict.get("timestamp_ms") or int(time.time() * 1000)),
                    payload_json=json.dumps(chat_contract.sanitize_payload(event_dict.get("payload") or {})),
                ))
        except IntegrityError:
            pass
        except Exception:
            logger.warning("m41.graph_event.persist_failed run_id=%s", run_id)

    def _repository_for_project_source(db, session, workspace_id, project):
        if project is None or not getattr(project, "active_source_id", None):
            return None
        source = db.get(ProjectSourceRecord, project.active_source_id)
        if source is None or source.workspace_id != workspace_id:
            return None
        if source.source_type == "github_account_repository":
            resource_id = source.resource_id or ""
            prefix = "github-repository:managed:"
            if resource_id.startswith(prefix):
                raw = resource_id[len(prefix):]
                if raw.isdigit():
                    return db.scalars(
                        select(Repository).where(
                            Repository.workspace_id == workspace_id,
                            Repository.github_id == int(raw),
                            Repository.connected_by == session.user_id,
                        ).order_by(Repository.revoked.asc()).limit(1)
                    ).first()
            return None
        if source.source_type == "git_repository":
            label = (source.label or "").strip().lower()
            if not label:
                return None
            rows = db.scalars(
                select(Repository).where(
                    Repository.workspace_id == workspace_id,
                    Repository.connected_by == session.user_id,
                ).order_by(Repository.revoked.asc())
            ).all()
            return next((row for row in rows if (row.name or "").strip().lower() == label), None)
        return None

    def _managed_source_repo_binding(db, session, workspace_id, project):
        if project is None or project.workspace_id != workspace_id:
            return None
        if not getattr(project, "active_source_id", None):
            return None
        source = db.get(ProjectSourceRecord, project.active_source_id)
        if (
            source is None
            or source.workspace_id != workspace_id
            or source.project_id != project.id
            or source.source_type != "github_account_repository"
            or source.stale
            or not source.connection_id
            or not source.resource_id
        ):
            return None
        prefix = "github-repository:managed:"
        if not isinstance(source.resource_id, str) or not source.resource_id.startswith(prefix):
            return None
        raw_id = source.resource_id[len(prefix):]
        if not raw_id.isdigit() or int(raw_id) <= 0:
            return None
        repo = db.scalars(
            select(Repository).where(
                Repository.workspace_id == workspace_id,
                Repository.github_id == int(raw_id),
                Repository.connected_by == session.user_id,
            ).order_by(Repository.revoked.asc()).limit(1)
        ).first()
        if repo is None or repo.revoked:
            return None
        connection_row = db.get(SelfServiceConnectionRecord, source.connection_id, populate_existing=True)
        return {
            "project": project,
            "source": source,
            "repository": repo,
            "connection": connection_row,
        }

    def _managed_connection_valid(connection_row, workspace_id: str, actor_id: str) -> bool:
        if connection_row is None:
            return False
        if (
            connection_row.workspace_id != workspace_id
            or connection_row.owner_id != actor_id
            or connection_row.provider_id != "github"
            or connection_row.status != "CONNECTED"
        ):
            return False
        try:
            view = SelfServiceConnectionView.model_validate_json(connection_row.connection_json)
        except (ValueError, ValidationError):
            return False
        if (
            view.connection_id != connection_row.id
            or view.workspace_id != workspace_id
            or view.owner_id != actor_id
            or view.provider_id != "github"
            or view.auth_strategy != "composio_managed"
            or view.status != "CONNECTED"
            or view.health_status in {"revoked", "degraded"}
            or view.rotation_pending is not None
            or view.revocation_pending
        ):
            return False
        if not str(connection_row.credential_ref or "").strip() or not str(view.credential_ref or "").strip():
            return False
        return str(connection_row.credential_ref) == str(view.credential_ref)

    def _pending_managed_project_source(db, session, workspace_id: str, project) -> bool:
        """Allow chat context while a managed repository binding awaits OAuth connect or grant."""
        binding = _managed_source_repo_binding(db, session, workspace_id, project)
        if binding is None:
            return False
        source = binding["source"]
        connection_row = binding["connection"]
        if connection_row is None:
            return True
        if not _managed_connection_valid(connection_row, workspace_id, session.user_id):
            return False
        grants = db.scalars(
            select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.connection_id == source.connection_id,
                ResourceGrantRecord.resource_id == source.resource_id,
                ResourceGrantRecord.status == "ACTIVE",
            ).execution_options(populate_existing=True)
        ).all()
        return not bool(grants)

    def _workflow_managed_preflight(wf_db, session, *, workspace_id: str, project_id: str, repository_id: str | None):
        """Return a structured authorization requirement when managed connection or grant is missing."""
        try:
            project = project_in_workspace(wf_db, workspace_id, project_id)
        except HTTPException:
            return None
        binding = _managed_source_repo_binding(wf_db, session, workspace_id, project)
        if binding is None:
            return None
        source = binding["source"]
        repo = binding["repository"]
        if repository_id and str(repository_id) != str(repo.id):
            return None
        details = {
            "toolkit": "github",
            "resource_id": source.resource_id,
            "repository_name": source.label or repo.name,
            "repository_id": str(repo.github_id),
            "project_id": project_id,
        }
        connection_row = binding["connection"]
        if connection_row is None:
            return {
                "status": "blocked",
                "message": "Connect your GitHub account to continue this CI investigation.",
                "code": "AUTH_REQUIRED",
                "requirement": "AUTH_REQUIRED",
                "status_code": 403,
                "details": details,
            }
        if not _managed_connection_valid(connection_row, workspace_id, session.user_id):
            return {
                "status": "blocked",
                "message": "Managed connection is revoked or unavailable.",
                "code": "MANAGED_CONNECTION_REVOKED",
                "status_code": 403,
                "details": {**details, "connection_id": connection_row.id},
            }
        grants = wf_db.scalars(
            select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.connection_id == connection_row.id,
                ResourceGrantRecord.resource_id == source.resource_id,
                ResourceGrantRecord.status == "ACTIVE",
            ).execution_options(populate_existing=True)
        ).all()
        if not grants:
            return {
                "status": "blocked",
                "message": "Grant repository access to continue this CI investigation.",
                "code": "RESOURCE_GRANT_REQUIRED",
                "requirement": "RESOURCE_GRANT_REQUIRED",
                "status_code": 403,
                "details": {**details, "connection_id": connection_row.id},
            }
        return None

    def _resume_context_for_conversation(db, session, workspace_id, conversation):
        result = {
            "project": None,
            "repo": None,
            "repo_record": None,
            "source_record": None,
            "docs_list": [],
            "repo_revoked": False,
            "needs_index": False,
            "commit_raw": "HEAD",
            "commit_sha": None,
            "repository_name": None,
            "context_kind": "workspace",
            "resource_grant_id": None,
        }
        if conversation.account_resource_id:
            matched = next(
                (item for item in github_accounts.resources(session, workspace_id)
                 if item.get("context_key") == conversation.account_resource_id),
                None,
            )
            if matched is None:
                raise HTTPException(403, "Selected connected repository access is unavailable or revoked.")
            result["repo"] = SimpleNamespace(
                name=matched["repository_name"],
                commit="HEAD",
                connection_id=matched["connection_id"],
                installation_id=matched["installation_id"],
                repository_id=matched["repository_id"],
            )
            result["repository_name"] = matched["repository_name"]
            result["context_kind"] = "account_repository"
            return result
        if conversation.repository_id:
            repo_row = db.get(Repository, conversation.repository_id)
            if (repo_row is None or repo_row.workspace_id != workspace_id
                    or (repo_row.connected_by and repo_row.connected_by != session.user_id)):
                raise HTTPException(403, "Repository is unavailable.")
            commit_raw = repo_row.commit or "HEAD"
            result.update({
                "repo": SimpleNamespace(name=repo_row.name, commit=commit_raw),
                "repo_record": repo_row,
                "repo_revoked": bool(repo_row.revoked),
                "needs_index": bool(not repo_row.commit or repo_row.needs_index),
                "commit_raw": commit_raw,
                "commit_sha": commit_raw if commit_raw != "HEAD" else None,
                "repository_name": repo_row.name,
                "context_kind": "repository",
            })
            if not repo_row.revoked:
                result["docs_list"] = list(db.scalars(select(Document).where(Document.repository_id == repo_row.id)))
            return result
        if conversation.project_id:
            project = project_in_workspace(db, workspace_id, conversation.project_id)
            source = db.get(ProjectSourceRecord, project.active_source_id) if project.active_source_id else None
            result["project"] = project
            result["source_record"] = source
            result["context_kind"] = "project"
            if source and source.source_type == "github_account_repository":
                if not (
                    project_source_access(db, source, workspace_id, project.id, actor_id=session.user_id)
                    or _pending_managed_project_source(db, session, workspace_id, project)
                ):
                    raise HTTPException(403, "Project repository access is unavailable or revoked.")
                commit_raw = source.commit_sha or "HEAD"
                repo_record = _repository_for_project_source(db, session, workspace_id, project)
                result.update({
                    "repo": SimpleNamespace(name=source.label, commit=commit_raw),
                    "repo_record": repo_record,
                    "repo_revoked": bool(repo_record.revoked) if repo_record is not None else False,
                    "needs_index": bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False,
                    "commit_raw": commit_raw,
                    "commit_sha": source.commit_sha,
                    "repository_name": source.label,
                })
                return result
            if source and project_source_access(db, source, workspace_id, project.id, actor_id=session.user_id):
                snapshot = json.loads(source.snapshot_json or "[]")
                result["docs_list"] = [
                    SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                    for item in snapshot if isinstance(item, dict) and item.get("path")
                ]
                commit_raw = source.commit_sha or "HEAD"
                repo_record = _repository_for_project_source(db, session, workspace_id, project)
                result.update({
                    "repo": SimpleNamespace(name=source.label, commit=commit_raw),
                    "repo_record": repo_record,
                    "repo_revoked": bool(repo_record.revoked) if repo_record is not None else False,
                    "needs_index": bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False,
                    "commit_raw": commit_raw,
                    "commit_sha": source.commit_sha,
                    "repository_name": source.label,
                })
            return result
        return result

    def _build_runtime_tool_context(
        *,
        db,
        session,
        workspace_id,
        actor_id,
        actor_role,
        conversation_id,
        thread_id,
        run_id,
        project_id,
        explicit_repository_id,
        repo_record_id,
        repository_name,
        commit_sha,
        documents,
        effective_task,
        provider,
        model,
        credential,
        resolution,
        control,
        allow_mutation,
        managed_available,
        connector_reads,
        excluded_tool_keys,
        sdk_chat=False,
        repo_revoked=False,
        needs_index=False,
        evidence_revision=None,
        approved_plan_filter: set[str] | None = None,
    ):
        ctrl = _fresh_workspace_control(workspace_id)
        context_repo_id = repo_record_id or explicit_repository_id
        effective_evidence_revision = (
            evidence_revision if evidence_revision is not None
            else _documents_evidence_revision(documents)
        )
        managed_read_only = False
        if not sdk_chat:
            try:
                with factory() as managed_db:
                    managed_read_only = _workspace_has_managed_github_connection(
                        managed_db, workspace_id, project_id,
                    )
            except Exception:
                logger.warning("m41.managed_profile_detection_failed workspace_id=%s", workspace_id)
                managed_read_only = True
        execution_profile = "managed_read_only" if managed_read_only else None
        authority_fn = runtime_model_authority(
            session, workspace_id, effective_task, provider, model, credential,
            project_id=project_id, repository_id=explicit_repository_id, expected_role=actor_role,
        )

        def kill_switch_fn():
            return _fresh_workspace_control(workspace_id)["kill_switch_state"]

        def audit_fn(tool_name, entry):
            try:
                entry = entry if isinstance(entry, dict) else {}
                allowed = bool(entry.get("allowed", True))
                payload = {
                    "tool": str(tool_name)[:160],
                    "allowed": allowed,
                    "reason": str(entry.get("reason") or "")[:300],
                    "policy_decision": entry.get("policy_decision"),
                    "risk_level": entry.get("risk_level"),
                    "specialist": entry.get("specialist"),
                    "delegation_id": entry.get("delegation_id"),
                    "child_task_id": entry.get("child_task_id"),
                    "run_id": run_id,
                }
                detail = chat_contract.safe_text(
                    json.dumps(chat_contract.sanitize_payload(payload), sort_keys=True), limit=900,
                )
                with factory.begin() as writer:
                    record_audit(
                        writer, workspace_id, actor_id, "orchestrator.tool",
                        str(tool_name)[:160], "allowed" if allowed else "denied", detail,
                        conversation_id=conversation_id,
                    )
            except Exception:
                logger.warning("m41.audit.tool_record_failed workspace_id=%s tool=%s",
                               workspace_id, str(tool_name)[:80])

        wm_thread_key = str(conversation_id or thread_id or "default")
        working_memory = None
        wm_save_fn = None
        if not sdk_chat:
            scope_project = _working_memory_scope(project_id, repo_record_id or explicit_repository_id)
            loaded_memory = _load_working_memory(
                workspace_id, project_id=project_id,
                repository_id=repo_record_id or explicit_repository_id,
                thread_key=wm_thread_key, user_id=actor_id,
            )
            working_memory = loaded_memory or AgentWorkingMemory(
                memory_id=f"mem_{secrets.token_hex(6)}",
                workspace_id=workspace_id,
                project_id=scope_project,
                conversation_id=conversation_id,
                thread_id=wm_thread_key,
            )
            initial_memory_json = working_memory.model_dump_json()

            def wm_save(memory):
                if memory is None or not hasattr(memory, "model_dump_json"):
                    return
                try:
                    payload = memory.model_dump_json()
                except Exception:
                    return
                if payload == initial_memory_json:
                    return
                _save_working_memory(
                    memory, workspace_id=workspace_id, project_id=project_id,
                    repository_id=repo_record_id or explicit_repository_id,
                    thread_key=wm_thread_key, user_id=actor_id, conversation_id=conversation_id,
                )

            wm_save_fn = wm_save

        approved_digests: set[str] = set()
        consume_plan_fn = None
        if not sdk_chat:
            if context_repo_id:
                try:
                    with factory() as current:
                        repo_row = current.get(Repository, context_repo_id)
                        if repo_row is not None and repo_row.workspace_id == workspace_id:
                            plan_rows = current.scalars(
                                select(Plan).where(
                                    Plan.workspace_id == workspace_id,
                                    Plan.repository_id == context_repo_id,
                                    Plan.status == "approved",
                                )
                            ).all()
                            effective_commit = commit_sha or repo_row.commit
                            effective_repo_name = repository_name or repo_row.name
                            for plan_row in plan_rows:
                                if approved_plan_filter is not None and plan_row.digest not in approved_plan_filter:
                                    continue
                                try:
                                    binding = validate_plan_approval_binding(
                                        plan_row,
                                        workspace_id=workspace_id,
                                        repository_record_id=context_repo_id,
                                        repository_name=effective_repo_name,
                                        project_id=project_id,
                                        actor_id=actor_id,
                                        actor_role=actor_role,
                                        commit_sha=effective_commit,
                                        evidence_revision=effective_evidence_revision,
                                        repo=repo_row,
                                        now_ts=int(time.time()),
                                    )
                                    approved_digests.add(str(binding["plan_digest"]))
                                except ApprovalBindingError as exc:
                                    logger.warning(
                                        "m41.plan_binding_rejected workspace_id=%s code=%s",
                                        workspace_id, exc.code,
                                    )
                                except Exception:
                                    logger.warning("m41.plan_binding_failed workspace_id=%s", workspace_id)
                except Exception:
                    approved_digests = set()

            def consume_plan_fn(digest_value):
                if not digest_value:
                    return False
                try:
                    return bool(deep_runtime.checkpointer.try_consume_plan_digest(
                        workspace_id, str(digest_value), thread_id,
                    ))
                except Exception:
                    return False

        github_engine = None
        github_installation_id = None
        github_repo_numeric_id = None
        if context_repo_id and not sdk_chat:
            try:
                with factory() as current:
                    repo_row = current.get(Repository, context_repo_id)
                    if (repo_row is not None and not repo_row.revoked and repo_row.commit
                            and not repo_row.needs_index):
                        gh_ctrl = workspace_control(current, workspace_id)
                        if gh_ctrl["kill_switch_state"] != "emergency_halt":
                            if managed_read_only:
                                managed_res = _resolve_v31_managed_github_engine(
                                    current,
                                    workspace_id=workspace_id,
                                    project_id=project_id,
                                    actor_id=actor_id,
                                    actor_role=actor_role,
                                    operation_id=READ_OP,
                                    kill_switch_state=gh_ctrl["kill_switch_state"],
                                    repo_row=repo_row,
                                )
                                if managed_res is not None:
                                    engine, inst_id, rid, _full_name, _head = managed_res
                                    github_engine = engine
                                    github_installation_id = inst_id
                                    github_repo_numeric_id = rid
                            else:
                                engine, inst_id, rid, _full_name, _head = _github_engine_for(
                                    repo_row, db=current, workspace_id=workspace_id, project_id=project_id,
                                    actor_id=actor_id, actor_role=actor_role, operation_id="chat.read",
                                )
                                if (getattr(engine, "managed_read_only", False)
                                        or getattr(engine, "provider", None) == "composio_managed"):
                                    managed_read_only = True
                                    execution_profile = "managed_read_only"
                                    github_engine = engine
                                    github_installation_id = inst_id
                                    github_repo_numeric_id = rid
                                elif engine is not None and hasattr(engine, "inspect_repo"):
                                    github_engine = engine
                                    github_installation_id = inst_id
                                    github_repo_numeric_id = rid
            except HTTPException:
                github_engine = None
            except Exception:
                logger.warning("m41.github_engine_unavailable workspace_id=%s", workspace_id)
                github_engine = None

        managed_cbs = {}
        if managed_available and not sdk_chat:
            try:
                managed_cbs = _managed_callbacks(
                    session, workspace_id, thread_id, conversation_id,
                    run_id=run_id, repository_name=repository_name,
                    project_id=project_id,
                )
            except Exception:
                logger.warning("m41.managed_callbacks_unavailable workspace_id=%s", workspace_id)
                managed_cbs = {}

        ci_investigation_fn = None
        workflow_project_id = None
        workflow_repository_id = None
        if not sdk_chat and project_id and not (
            managed_read_only and managed_cbs.get("managed_execute_fn") is None
        ):
            workflow_project_id = project_id
            workflow_repository_id = repo_record_id

            def ci_investigation_fn(callback_payload):
                if not isinstance(callback_payload, dict):
                    callback_payload = {}
                workflow_payload = {"objective": callback_payload.get("objective")}
                for key_name in ("run_id", "base_branch"):
                    if callback_payload.get(key_name) is not None:
                        workflow_payload[key_name] = callback_payload.get(key_name)
                if callback_payload.get("evidence_paths"):
                    workflow_payload["evidence_paths"] = callback_payload.get("evidence_paths")
                if workflow_repository_id:
                    workflow_payload["repository_id"] = workflow_repository_id
                deps = WorkflowDependencies(
                    github_engine_for=_github_engine_for,
                    audit_recorder=getattr(app.state, "workflow_audit_recorder", None) or record_audit,
                    verify_workspace_chain=verify_audit_chain,
                    app_state=app.state,
                )
                try:
                    with factory() as wf_db:
                        preflight = _workflow_managed_preflight(
                            wf_db, session,
                            workspace_id=workspace_id,
                            project_id=workflow_project_id,
                            repository_id=workflow_repository_id,
                        )
                        if preflight is not None:
                            return {"error": preflight}
                        view, status_code = start_workflow(
                            wf_db, app.state, deps,
                            workspace_id=workspace_id,
                            project_id=workflow_project_id,
                            actor_id=actor_id,
                            actor_role=actor_role,
                            payload=workflow_payload,
                            idempotency_key=callback_payload.get("idempotency_key"),
                        )
                    return {"status_code": status_code, "view": view}
                except WorkflowIntegrationError as exc:
                    return {"error": {
                        "status": "failed" if exc.status_code >= 500 else "blocked",
                        "message": chat_contract.safe_text(exc.message, limit=500),
                        "code": exc.code,
                        "status_code": exc.status_code,
                        "details": chat_contract.sanitize_payload(exc.details or {}),
                    }}
                except HTTPException as exc:
                    return {"error": {
                        "status": "blocked",
                        "message": chat_contract.safe_text(str(exc.detail), limit=500),
                        "code": "HTTP_ERROR",
                        "status_code": exc.status_code,
                    }}
                except Exception as exc:
                    logger.warning("m41.ci_workflow_error workspace_id=%s error=%s",
                                   workspace_id, type(exc).__name__)
                    return {"error": {
                        "status": "failed",
                        "message": "CI investigation workflow failed.",
                        "code": "WORKFLOW_ERROR",
                    }}

        # Repository rows record truncation; project-source snapshots are bounded samples.
        partial_index = bool(documents) and bool(project_id) and not context_repo_id
        if context_repo_id:
            with factory() as current:
                coverage_row = current.get(Repository, context_repo_id)
                partial_index = bool(coverage_row and coverage_row.partial_index)

        ctx = ToolRuntimeContext(
            partial_index=partial_index,
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_role=actor_role,
            authority_fn=authority_fn,
            model_identity=resolution.public(),
            run_control=control,
            conversation_id=conversation_id,
            project_id=project_id,
            repository_id=explicit_repository_id,
            repository_record_id=context_repo_id,
            repository_name=repository_name,
            commit_sha=commit_sha,
            evidence_revision=effective_evidence_revision,
            execution_profile=execution_profile,
            managed_read_only=managed_read_only,
            documents=list(documents or []),
            kill_switch_state=ctrl["kill_switch_state"],
            max_autonomy=ctrl["max_autonomy"],
            kill_switch_fn=kill_switch_fn,
            allow_mutation=allow_mutation,
            repo_revoked=bool(repo_revoked),
            needs_index=bool(needs_index),
            approved_plan_digests=approved_digests,
            consume_plan_fn=consume_plan_fn,
            audit_fn=audit_fn,
            local_devices=_list_local_devices(workspace_id),
            connector_reads=connector_reads or {},
            excluded_tool_keys=set(excluded_tool_keys or set()),
            github_engine=github_engine,
            github_installation_id=github_installation_id,
            github_repo_numeric_id=github_repo_numeric_id,
            working_memory=working_memory,
            working_memory_save_fn=wm_save_fn,
            working_memory_thread_id=wm_thread_key,
            harness_profile="STRUCTURED",
            model_mode="local_evidence" if provider == "local" else "live_model",
            ci_investigation_fn=ci_investigation_fn,
            workflow_project_id=workflow_project_id,
            workflow_repository_id=workflow_repository_id,
            workflow_repository_name=repository_name if ci_investigation_fn else None,
            **managed_cbs,
            **build_mage_agent_tool_callbacks(db, session, workspace_id, project_id or ""),
        )
        if control is not None and authority_fn is not None:
            control.authority_check = authority_fn
        return ctx

    @router.post("/workspaces/{workspace_id}/chat")
    def chat(workspace_id: str, body: ChatInput, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        sdk_chat = bool(getattr(session, "scoped_workspace_id", None))
        if sdk_chat and (body.mode not in {"auto", "ask"} or body.use_agent_runtime or body.thread_id
                         or body.new_conversation or body.conversation_id):
            raise HTTPException(403, "API tokens support question-and-answer chat only.")
        if body.conversation_id:
            if body.new_conversation or body.repository_id or body.project_id or body.account_resource_id:
                raise HTTPException(422, "An existing conversation already has a chat context.")
            conversation = owned_conversation(db, session, workspace_id, body.conversation_id)
            body = body.model_copy(update={
                "repository_id": conversation.repository_id,
                "project_id": conversation.project_id,
                "account_resource_id": conversation.account_resource_id,
            })
        ctrl = workspace_control(db, workspace_id)
        if ctrl["kill_switch_state"] == "emergency_halt":
            raise HTTPException(423, "Global emergency halt is active; all agent actions are blocked.")
        question = body.question.strip()
        if not question or not github.safe_text(question):
            raise HTTPException(422, "Enter a question without credential-like text.")
        detected_mode, detected_task = models.classify_intent(question)
        effective_mode = "ask" if sdk_chat else (detected_mode if body.mode == "auto" else body.mode)
        effective_task = detected_task if body.task_type == "auto" else body.task_type
        resolution, key = workspace_model_resolution(db, workspace_id, effective_task, agent=True, required=False)
        readiness = resolution.public()
        if not resolution.ready or not resolution.tool_calling:
            if resolution.ready and not resolution.tool_calling:
                readiness = {**readiness, "state": "UNSUPPORTED_CONFIGURATION", "ready_to_attempt": False,
                             "reason": "Tool calling is not qualified for this configuration. Choose a supported agent model or use general Q&A."}
            raise HTTPException(409, {
                "state": readiness.get("state"),
                "reason": readiness.get("reason") or "Configure a tool-calling model before using workspace chat.",
                "ready_to_attempt": False,
                "agent_ready": False,
                "tool_calling": bool(readiness.get("tool_calling")),
                "model_resolution": readiness,
            })
        provider = resolution.effective_provider or "local"
        model = resolution.effective_model or "mercurivops-local-evidence"
        resolved_model = model
        route = db.get(WorkspaceRoute, (workspace_id, effective_task))
        fallback_provider = route.fallback_provider if route else None
        fallback_model = route.fallback_model if route else None
        fallback_key = None
        fallback_resolution = None
        if fallback_provider:
            try:
                _fb_adapter, fb_key = resolve_provider_key(db, workspace_id, fallback_provider)
                fb_resolution = resolve_model(fallback_provider, fallback_model, api_key=fb_key)
                if fb_resolution.ready and fb_resolution.tool_calling:
                    fallback_key = fb_key
                    fallback_model = fb_resolution.effective_model
                    fallback_resolution = fb_resolution.public()
                else:
                    fallback_provider = None
                    fallback_model = None
            except Exception:
                fallback_provider = None
                fallback_model = None
        if not DEEPAGENTS_AVAILABLE:
            raise HTTPException(503, "Agent runtime is unavailable in this environment.")
        evidence = []
        repo = None
        docs_list = []
        active_project_id = body.project_id
        active_account_resource_id = body.account_resource_id
        context_kind = "workspace"
        repo_record = None
        project_record = None
        repo_revoked = False
        needs_index = False
        if sum(1 for item in (body.repository_id, active_project_id, active_account_resource_id) if item) > 1:
            raise HTTPException(422, "Select either a repository, a project, or a connected account repository.")
        if active_account_resource_id:
            matched_resource = next(
                (item for item in github_accounts.resources(session, workspace_id)
                 if item["context_key"] == active_account_resource_id),
                None,
            )
            if matched_resource is None:
                raise HTTPException(403, "Selected connected repository access is unavailable or revoked.")
            repo = SimpleNamespace(
                name=matched_resource["repository_name"],
                commit="HEAD",
                connection_id=matched_resource["connection_id"],
                installation_id=matched_resource["installation_id"],
                repository_id=matched_resource["repository_id"],
            )
            context_kind = "account_repository"
        elif body.repository_id:
            repo_row = db.get(Repository, body.repository_id)
            if (repo_row is None or repo_row.workspace_id != workspace_id
                    or repo_row.connected_by != session.user_id or repo_row.revoked):
                raise HTTPException(404, "Repository not found.")
            repo_record = repo_row
            repo_revoked = bool(repo_row.revoked)
            needs_index = bool(not repo_row.commit or repo_row.needs_index)
            context_kind = "repository"
            repo = SimpleNamespace(name=repo_row.name, commit=repo_row.commit or "HEAD")
            current_grant(github_user_token(session, db, workspace_id), repo_row)
            if needs_index:
                raise HTTPException(409, "Index or refresh the selected repository first.")
            repo = repo_row
            docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo_row.id)))
            evidence = models.retrieve(question, docs_list)
            for item in evidence:
                item["commit"] = repo_row.commit
                item["url"] = f"{github.WEB}/{repo_row.name}/blob/{repo_row.commit}/{github.quote(item['path'])}"
        elif active_project_id:
            project = project_in_workspace(db, workspace_id, active_project_id)
            project_record = project
            source = db.get(ProjectSourceRecord, project.active_source_id) if project.active_source_id else None
            context_kind = "project"
            if source and source.source_type == "github_account_repository":
                if not (
                    project_source_access(db, source, workspace_id, project.id, actor_id=session.user_id)
                    or _pending_managed_project_source(db, session, workspace_id, project)
                ):
                    raise HTTPException(403, "Project repository access is unavailable or revoked.")
                repo = SimpleNamespace(name=source.label, commit=source.commit_sha or "HEAD")
                repo_record = _repository_for_project_source(db, session, workspace_id, project)
                repo_revoked = bool(repo_record.revoked) if repo_record is not None else False
                needs_index = bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False
            elif source and project_source_access(db, source, workspace_id, project.id, actor_id=session.user_id):
                snapshot = json.loads(source.snapshot_json or "[]")
                docs_list = [SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                             for item in snapshot if isinstance(item, dict) and item.get("path")]
                repo = SimpleNamespace(name=source.label, commit=source.commit_sha or "HEAD")
                repo_record = _repository_for_project_source(db, session, workspace_id, project)
                repo_revoked = bool(repo_record.revoked) if repo_record is not None else False
                needs_index = bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False
                evidence = models.retrieve(question, docs_list)
                for item in evidence:
                    item["commit"] = source.commit_sha or ""
                    if source.provider == "github" and source.commit_sha:
                        item["url"] = (
                            f"{github.WEB}/{github.quote(source.label, safe='/')}/blob/"
                            f"{github.quote(source.commit_sha, safe='')}/{github.quote(item['path'])}"
                        )
        github_auth_required = None
        repo_intent_for_turn = None
        onboarded_selection_meta = None
        onboarded_url_status = None
        if not sdk_chat:
            from foundation.agent_runtime.repository_intent import (
                build_github_auth_required_payload,
                classify_repository_intent,
            )

            prior_texts: list[str] = []
            if body.conversation_id:
                prior_rows = db.scalars(
                    select(ChatMessage.text)
                    .where(
                        ChatMessage.workspace_id == workspace_id,
                        ChatMessage.conversation_id == body.conversation_id,
                    )
                    .order_by(ChatMessage.id.desc())
                    .limit(12)
                ).all()
                prior_texts = list(reversed(prior_rows))
            repo_intent_for_turn = classify_repository_intent(
                question,
                prior_messages=prior_texts,
                has_attached_repo=bool(repo),
            )
            urls = (
                ([repo_intent_for_turn.normalized_url] if repo_intent_for_turn.normalized_url else extract_urls(question))
                if (not docs_list and not repo)
                else []
            )
            if urls:
                try:
                    proj_ctx, fetched_docs, onboarded_url_info = onboard_repository_from_url(
                        urls[0], workspace_id=workspace_id,
                    )
                    onboarded_url_status = (
                        onboarded_url_info.get("status") if isinstance(onboarded_url_info, dict) else None
                    )
                    if isinstance(onboarded_url_info, dict) and isinstance(onboarded_url_info.get("selection"), dict):
                        onboarded_selection_meta = onboarded_url_info["selection"]
                    if (
                        not fetched_docs
                        and isinstance(onboarded_url_info, dict)
                        and onboarded_url_info.get("status") in {
                            "authorization_required",
                            "inaccessible",
                            "not_found_or_inaccessible",
                        }
                    ):
                        github_auth_required = build_github_auth_required_payload(
                            repository_full_name=str(onboarded_url_info.get("repository") or repo_intent_for_turn.full_name or ""),
                            normalized_url=str(urls[0]),
                            workspace_id=workspace_id,
                            connection_state="disconnected",
                            http_status=onboarded_url_info.get("http_status"),
                            reason=str(onboarded_url_info.get("reason") or ""),
                        )
                    if fetched_docs:
                        docs_list = fetched_docs
                        repo_rev = proj_ctx.sources[0].revision
                        commit_val = repo_rev.commit_sha if repo_rev else "HEAD"
                        repo = SimpleNamespace(name=proj_ctx.name, commit=commit_val)
                        existing_proj = db.scalar(
                            select(Project).where(Project.workspace_id == workspace_id, Project.name == proj_ctx.name)
                        )
                        ts_now = now()
                        if not existing_proj:
                            existing_proj = Project(
                                id=identifier(),
                                workspace_id=workspace_id,
                                name=proj_ctx.name,
                                constraints_json=proj_ctx.constraints.model_dump_json(),
                                created_at=ts_now,
                                updated_at=ts_now,
                            )
                            db.add(existing_proj)
                            db.flush()
                        existing_src = db.scalar(
                            select(ProjectSourceRecord).where(
                                ProjectSourceRecord.workspace_id == workspace_id,
                                ProjectSourceRecord.project_id == existing_proj.id,
                                ProjectSourceRecord.source_type == "git_repository",
                                ProjectSourceRecord.label == proj_ctx.name,
                            )
                        )
                        snap_payload = json.dumps([
                            {"path": d.path, "blob": getattr(d, "blob", ""), "text": d.text}
                            for d in fetched_docs
                        ])
                        if existing_src is not None:
                            existing_src.commit_sha = commit_val
                            existing_src.snapshot_json = snap_payload
                            existing_src.stale = False
                            existing_src.updated_at = ts_now
                            src_id = existing_src.id
                        else:
                            src_id = identifier()
                            db.add(ProjectSourceRecord(
                                id=src_id,
                                project_id=existing_proj.id,
                                workspace_id=workspace_id,
                                source_type="git_repository",
                                label=proj_ctx.name,
                                provider="github",
                                commit_sha=commit_val,
                                snapshot_json=snap_payload,
                                maturity="T3",
                                stale=False,
                                created_at=ts_now,
                                updated_at=ts_now,
                            ))
                        existing_proj.active_source_id = src_id
                        existing_proj.updated_at = ts_now
                        db.commit()
                        active_project_id = existing_proj.id
                        project_record = existing_proj
                        context_kind = "project"
                        repo_record = _repository_for_project_source(db, session, workspace_id, existing_proj)
                        repo_revoked = bool(repo_record.revoked) if repo_record is not None else False
                        needs_index = bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False
                        evidence = models.retrieve(question, docs_list)
                        for item in evidence:
                            item["commit"] = commit_val
                            item["url"] = f"{github.WEB}/{repo.name}/blob/{commit_val}/{github.quote(item['path'])}"
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
        repository_name = getattr(repo, "name", None) if repo is not None else None
        commit_raw = getattr(repo, "commit", None) if repo is not None else None
        if not isinstance(commit_raw, str) or not commit_raw:
            commit_raw = None
        commit_sha = commit_raw if commit_raw and commit_raw != "HEAD" else None
        evidence_revision = _documents_evidence_revision(docs_list)
        conversation_id = identifier() if body.new_conversation else body.conversation_id
        if (production_persistence and conversation_id and body.thread_id
                and body.thread_id != digest(f"{workspace_id}:{session.user_id}:{conversation_id}")):
            raise HTTPException(422, "This conversation manages its own agent thread.")
        deterministic_thread_id = (
            digest(f"{workspace_id}:{session.user_id}:{conversation_id}") if conversation_id else None
        )
        thread_id = body.thread_id or deterministic_thread_id or (
            f"{workspace_id}:{body.repository_id or active_project_id or 'ws'}:{identifier()[:12]}"
        )
        history = []
        re_grounding_note = None
        if not body.new_conversation and conversation_id:
            current_commit_key = commit_sha or ""
            current_evidence_key = evidence_revision or ""
            prior_rows = chat_rows(db, session, workspace_id, body.repository_id, active_project_id, conversation_id)
            for row in prior_rows[-12:]:
                raw_content = row.text if isinstance(row.text, str) else ""
                if not raw_content:
                    continue
                content = chat_contract.safe_text(raw_content, limit=4000)
                if content == "[Sensitive content withheld]":
                    continue
                prov = {}
                try:
                    if getattr(row, "provenance_json", None):
                        parsed = json.loads(row.provenance_json)
                        if isinstance(parsed, dict):
                            prov = parsed
                except Exception:
                    prov = {}
                row_commit = getattr(row, "commit_sha", None) or prov.get("commit_sha") or ""
                row_rev = prov.get("evidence_revision") or ""
                stale = False
                if current_commit_key or current_evidence_key:
                    if row_commit and current_commit_key and row_commit != current_commit_key:
                        stale = True
                    if row_rev and current_evidence_key and row_rev != current_evidence_key:
                        stale = True
                    if not row_commit and not row_rev:
                        stale = True
                if stale:
                    stale_label = row_commit or "unknown commit"
                    content = (
                        f"[Prior turn evidence was captured at {stale_label} and may be stale; "
                        f"current evidence is {current_commit_key or 'unindexed'} / {current_evidence_key or 'unknown'}. "
                        f"Re-verify against current repository evidence.]\n{content}"
                    )
                    if not re_grounding_note:
                        re_grounding_note = (
                            f"Repository evidence changed since the earlier turn (prior commit {stale_label}; "
                            f"current commit {current_commit_key or 'unknown'}, evidence revision {current_evidence_key or 'unknown'}). "
                            "Treat earlier claims as stale and re-ground the answer on the current repository evidence."
                        )
                history.append({
                    "role": row.role if row.role in {"user", "assistant"} else "user",
                    "content": content,
                })
            history = history[-8:]
        runtime_question = f"{re_grounding_note}\n\n{question}" if re_grounding_note else question
        provenance = {
            "workspace_id": workspace_id,
            "conversation_id": conversation_id,
            "project_id": active_project_id,
            "repository_id": body.repository_id,
            "internal_repository_id": repo_record.id if repo_record is not None else None,
            "repository_name": repository_name,
            "commit_sha": commit_sha,
            "commit_label": commit_raw,
            "account_resource_id": active_account_resource_id,
            "source": context_kind,
            "evidence_revision": evidence_revision,
            "retrieved_at": now(),
            "grounded": bool(docs_list or repo_record is not None or active_account_resource_id),
        }
        provenance_json = json.dumps(chat_contract.sanitize_payload(provenance), sort_keys=True)
        fields = {
            "workspace_id": workspace_id,
            "user_id": session.user_id,
            "repository_id": body.repository_id,
            "project_id": active_project_id,
            "conversation_id": conversation_id,
            "commit_sha": commit_sha,
            "provenance_json": provenance_json,
        }
        patch_ids: set[str] = set()
        connector_receipt_ids: set[str] = set()
        if body.aws_connection_id:
            if not active_project_id or sdk_chat:
                raise HTTPException(403, "Select an authorized AWS project connection.")
            aws_connection(db, session, workspace_id, active_project_id, body.aws_connection_id, connected=True, for_execution=True)
        if body.azure_connection_id:
            if not active_project_id or sdk_chat:
                raise HTTPException(403, "Select an authorized Azure project connection.")
            azure_connection(db, session, workspace_id, active_project_id, body.azure_connection_id, connected=True, for_execution=True)
        if body.gcp_connection_id:
            if not active_project_id or sdk_chat:
                raise HTTPException(403, "Select an authorized GCP project connection.")
            gcp_connection(db, session, workspace_id, active_project_id, body.gcp_connection_id, connected=True, for_execution=True)
        if body.kube_connection_id:
            if not active_project_id or sdk_chat:
                raise HTTPException(403, "Select an authorized Kubernetes connection.")
            kube_connection(db, session, workspace_id, active_project_id, body.kube_connection_id, connected=True, for_execution=True)
        if sdk_chat:
            connector_reads, excluded_connectors = {}, set()
        else:
            connector_reads, excluded_connectors = agent_connector_reads(
                session.id, workspace_id, body.repository_id, active_project_id,
                proposal_mode=effective_mode if effective_mode in {"plan", "execute", "autopilot"} else "ask",
                on_patch=patch_ids.add,
                on_receipt=connector_receipt_ids.add,
                aws_connection_id=body.aws_connection_id,
                azure_connection_id=body.azure_connection_id,
                gcp_connection_id=body.gcp_connection_id,
                kube_connection_id=body.kube_connection_id,
                cloud_conversation_id=conversation_id,
                exclude_connection_ids=body.exclude_connection_ids,
            )
        db.rollback()

        user_message_id = None
        if conversation_id:
            with factory.begin() as writer:
                if body.new_conversation:
                    writer.add(Conversation(
                        id=conversation_id, workspace_id=workspace_id, user_id=fields["user_id"],
                        repository_id=body.repository_id, project_id=active_project_id,
                        account_resource_id=active_account_resource_id,
                        title=" ".join(question.split())[:100], updated_at=now(),
                    ))
                else:
                    conv_values = {"updated_at": now()}
                    if active_project_id and not body.repository_id:
                        conv_values["project_id"] = active_project_id
                    writer.execute(update(Conversation).where(
                        Conversation.id == conversation_id, Conversation.workspace_id == workspace_id,
                        Conversation.user_id == fields["user_id"],
                    ).values(**conv_values))
                user_msg_row = ChatMessage(**fields, role="user", text=question)
                writer.add(user_msg_row)
                writer.flush()
                user_message_id = user_msg_row.id

        def persist_reply(writer, answer, run_id=None):
            nonlocal user_message_id
            if not conversation_id:
                user_msg_row = ChatMessage(**fields, role="user", text=question)
                writer.add(user_msg_row)
                writer.flush()
                user_message_id = user_msg_row.id
            assistant_msg_row = ChatMessage(**fields, role="assistant", text=answer, run_id=run_id)
            writer.add(assistant_msg_row)
            writer.flush()
            return assistant_msg_row.id

        def event(label, data):
            return f"event: {label}\ndata: {json.dumps(data)}\n\n"

        managed_available = managed_provider_available(app.state)
        allow_mutation = (
            member.role == "owner"
            and effective_mode in {"execute", "autopilot"}
            and ctrl["kill_switch_state"] == "normal"
        )
        requirement_tokens = (
            "AUTH_REQUIRED",
            "REAUTH_REQUIRED",
            "ACCOUNT_SELECTION_REQUIRED",
            "RESOURCE_GRANT_REQUIRED",
            "ACTION_APPROVAL_REQUIRED",
        )
        interrupt_phase_types = {
            "auth_required", "auth_pending", "account_selection_required", "grant_required",
            "granted", "approval_required", "interrupt", "connected", "resumed", "completed",
            "cancelled", "failed",
        }

        def is_sensitive_runtime_event(item):
            if not isinstance(item, dict):
                return False
            if str(item.get("type") or "") in interrupt_phase_types:
                return True
            try:
                blob = json.dumps(item, default=str)
            except Exception:
                blob = str(item)
            return any(token in blob for token in requirement_tokens)

        def stream():
            if active_project_id:
                yield event("project", {
                    "project_id": active_project_id,
                    "name": repository_name or (project_record.name if project_record is not None else "project"),
                })
            if conversation_id:
                yield event("conversation_saved", {"conversation_id": conversation_id})
            yield event("status", {"stage": "Agent run requested", "engine": "deepagents"})
            if not DEEPAGENTS_AVAILABLE:
                yield event("error", "Agent runtime is unavailable in this environment.")
                return
            control = RunControl()
            is_pg = getattr(deep_runtime, "execution_store", None) is not None
            try:
                ctx = _build_runtime_tool_context(
                    db=db,
                    session=session,
                    workspace_id=workspace_id,
                    actor_id=fields["user_id"],
                    actor_role=member.role,
                    conversation_id=conversation_id,
                    thread_id=thread_id,
                    run_id=control.run_id,
                    project_id=active_project_id,
                    explicit_repository_id=body.repository_id,
                    repo_record_id=repo_record.id if repo_record is not None else None,
                    repository_name=repository_name,
                    commit_sha=commit_sha,
                    documents=docs_list,
                    evidence_revision=evidence_revision,
                    effective_task=effective_task,
                    provider=provider,
                    model=resolved_model,
                    credential=key,
                    resolution=resolution,
                    control=control,
                    allow_mutation=allow_mutation,
                    managed_available=managed_available,
                    connector_reads=connector_reads,
                    excluded_tool_keys={item for item in body.exclude_connection_ids if item} | excluded_connectors,
                    sdk_chat=sdk_chat,
                    repo_revoked=repo_revoked,
                    needs_index=needs_index,
                )
            except HTTPException as exc:
                yield event("error", chat_contract.safe_text(str(exc.detail), limit=500))
                return
            except Exception as exc:
                logger.warning("m41.chat.context_failed workspace_id=%s error=%s detail=%s", workspace_id, type(exc).__name__, chat_contract.safe_text(str(exc), limit=160))
                yield event("error", "Could not prepare the agent context.")
                return
            emitted_types = set()
            original_emit = control.emit

            def tracked_emit(kind, payload):
                try:
                    emitted_types.add(str(kind))
                except Exception:
                    pass
                return original_emit(kind, payload)

            control.emit = tracked_emit
            if not is_pg:
                try:
                    with factory.begin() as writer:
                        if writer.get(AgentRun, control.run_id) is None:
                            writer.add(AgentRun(
                                id=control.run_id,
                                workspace_id=workspace_id,
                                user_id=fields["user_id"],
                                conversation_id=conversation_id,
                                thread_id=thread_id,
                                use_case_id="DX-01",
                                agent_role=agents.role_for_task(effective_task),
                                autonomy_level=ctrl["max_autonomy"],
                                status="ACTIVE",
                                summary="deepagents active",
                                created_at=now(),
                            ))
                except Exception:
                    logger.warning("m41.chat.run_preinsert_failed workspace_id=%s", workspace_id)
                control.persist = lambda evt, _rid=control.run_id: _persist_graph_event(_rid, evt)

                def cancel_requested(_rid=control.run_id):
                    try:
                        with factory() as current:
                            row = current.get(AgentRun, _rid)
                            return bool(row.cancel_requested) if row is not None else False
                    except Exception:
                        return False

                control.cancel_check = cancel_requested
            active_graph_controls[control.run_id] = (workspace_id, fields["user_id"], conversation_id, control)

            fallback_authority = None
            if fallback_provider:
                def fallback_authority():
                    try:
                        with factory() as current:
                            saved = current.get(WorkspaceRoute, (workspace_id, effective_task))
                            if saved is None or saved.fallback_provider != fallback_provider:
                                return False
                            _adapter, saved_key = resolve_provider_key(current, workspace_id, fallback_provider)
                            selected = resolve_model(fallback_provider, saved.fallback_model, api_key=saved_key)
                            return (
                                selected.ready
                                and selected.tool_calling
                                and selected.effective_model == fallback_model
                                and hmac.compare_digest(
                                    (saved_key or "").encode(), (fallback_key or "").encode()
                                )
                            )
                    except Exception:
                        return False

            # WP-B/WP-C/D-02: execute real runtime capability & integration preflight before invoking
            # the supervisor graph whenever the turn is a repository OR platform/integration task.
            capability_preflight_result = None
            turn_preflight_note: str | None = None
            if repo_intent_for_turn is not None and repo_intent_for_turn.should_run_preflight:
                from foundation.agent_runtime.capability_catalog import build_runtime_catalog
                from foundation.agent_runtime.repository_intent import (
                    build_capability_preflight,
                    resolve_integration_state,
                )
                from foundation.env_loader import dotenv_key_presence
                from foundation.v3.composio_adapter import resolve_managed_provider_config

                catalog_tech = repo_intent_for_turn.target_provider or (
                    "github" if repo_intent_for_turn.is_repository_task else ""
                )
                catalog_lookup_error = None
                try:
                    runtime_caps = build_runtime_catalog(ctx, technology=catalog_tech, limit=20)
                except Exception as exc:
                    runtime_caps = []
                    catalog_lookup_error = type(exc).__name__

                from foundation.integrations.openconnector_adapter import resolve_integration_broker_config

                broker_cfg = resolve_integration_broker_config()
                managed_cfg = resolve_managed_provider_config(app_state=app.state)
                dotenv_composio = dotenv_key_presence("COMPOSIO_API_KEY")
                conn_records: list[dict[str, Any]] = []
                conn_lookup_error = catalog_lookup_error
                try:
                    with factory() as conn_db:
                        rows = conn_db.scalars(
                            select(SelfServiceConnectionRecord).where(
                                SelfServiceConnectionRecord.workspace_id == workspace_id,
                                SelfServiceConnectionRecord.owner_id == fields["user_id"],
                            )
                        ).all()
                        for r in rows:
                            conn_records.append({
                                "connection_id": getattr(r, "id", None),
                                "provider_id": getattr(r, "provider_id", None) or getattr(r, "provider", None),
                                "status": getattr(r, "status", None),
                                "account_label": getattr(r, "account_label", None),
                            })
                except Exception as exc:
                    conn_lookup_error = conn_lookup_error or type(exc).__name__

                oc_live_repos: list[dict[str, Any]] = []
                oc_repo_snapshot: dict[str, Any] | None = None
                if broker_cfg.provider == "openconnector":
                    if broker_cfg.status == "configured":
                        from foundation.integrations.openconnector_adapter import (
                            fetch_github_repo_snapshot_via_openconnector,
                            list_github_repos_via_openconnector,
                            list_openconnector_connections,
                        )

                        scoped_oc_user = f"{workspace_id}:{fields['user_id']}"
                        try:
                            oc_conns = list_openconnector_connections(toolkit="github", user_id=scoped_oc_user)
                            for c in (oc_conns.get("items") or []):
                                conn_records.append({
                                    "connection_id": c.get("id"),
                                    "provider_id": "github",
                                    "status": str(c.get("status") or "unknown").upper(),
                                    "account_label": c.get("label") or "Open Connector GitHub",
                                })
                            active_oc = [
                                c for c in (oc_conns.get("items") or [])
                                if str(c.get("status") or "").lower() in {"active", "connected"} and c.get("id")
                            ]
                            if len(active_oc) == 1:
                                oc_conn_id = str(active_oc[0]["id"])
                                repo_res = list_github_repos_via_openconnector(
                                    connection_id=oc_conn_id,
                                    per_page=30,
                                )
                                if repo_res.get("ok"):
                                    oc_live_repos = repo_res.get("repos") or []
                                target_slug = (
                                    getattr(repo_intent_for_turn, "full_name", None)
                                    or (repository_name if repository_name and "/" in repository_name else None)
                                )
                                if target_slug and repo_intent_for_turn.intent in {
                                    "repository_investigation", "deployment_analysis", "cicd_audit", "dependency_review",
                                }:
                                    snap_res = fetch_github_repo_snapshot_via_openconnector(
                                        connection_id=oc_conn_id,
                                        full_name=str(target_slug),
                                        max_files=12,
                                        max_chars_per_file=1800,
                                    )
                                    if snap_res.get("ok"):
                                        oc_docs = [
                                            SimpleNamespace(
                                                path=str(f.get("path") or ""),
                                                blob=str(snap_res.get("commit_sha") or ""),
                                                text=str(f.get("content") or ""),
                                            )
                                            for f in (snap_res.get("files") or [])
                                            if f.get("path") and f.get("content")
                                        ]
                                        snap_sha = str(snap_res.get("commit_sha") or "")
                                        existing_sha = str(getattr(ctx, "commit_sha", None) or "")
                                        actually_shared = False
                                        if oc_docs and (
                                            not getattr(ctx, "documents", None)
                                            or (snap_sha and existing_sha and snap_sha != existing_sha)
                                        ):
                                            ctx.documents = oc_docs
                                            ctx.repository_name = str(snap_res.get("repository") or ctx.repository_name or "")
                                            ctx.commit_sha = snap_sha or existing_sha
                                            ctx.needs_index = False
                                            actually_shared = True
                                        oc_repo_snapshot = {
                                            "provider": "openconnector",
                                            "repository": snap_res.get("repository"),
                                            "default_branch": snap_res.get("default_branch"),
                                            "commit_sha": snap_res.get("commit_sha"),
                                            "private": snap_res.get("private"),
                                            "total_blobs": snap_res.get("total_blobs"),
                                            "selected_files": snap_res.get("selected_files"),
                                            "excluded_count": snap_res.get("excluded_count"),
                                            "shared_with_specialist_index": actually_shared,
                                            "has_github_workflows": snap_res.get("has_github_workflows"),
                                            "has_dockerfile": snap_res.get("has_dockerfile"),
                                            "has_compose": snap_res.get("has_compose"),
                                            "has_alembic": snap_res.get("has_alembic"),
                                            "has_k8s": snap_res.get("has_k8s"),
                                            "has_terraform": snap_res.get("has_terraform"),
                                            "files": [
                                                {"path": f.get("path"), "excerpt": str(f.get("content") or "")[:900]}
                                                for f in (snap_res.get("files") or [])[:8]
                                            ],
                                        }
                        except Exception as exc:
                            conn_lookup_error = conn_lookup_error or type(exc).__name__
                    exec_mode = "self_hosted_openconnector" if broker_cfg.self_hosted else "openconnector_cloud"
                    integration_state = resolve_integration_state(
                        provider=repo_intent_for_turn.target_provider or "openconnector",
                        process_key_configured=bool(broker_cfg.credential_configured),
                        dotenv_key_present=False,
                        connection_records=conn_records,
                        capability_entries=runtime_caps,
                        lookup_error=conn_lookup_error,
                        execution_mode=exec_mode,
                        kill_switch_state=ctrl["kill_switch_state"],
                    )
                    integration_state["provider_configuration"].update({
                        "state": broker_cfg.status,
                        "base_url": broker_cfg.base_url or None,
                        "self_hosted": broker_cfg.self_hosted,
                        "reason": broker_cfg.reason,
                    })
                else:
                    integration_state = resolve_integration_state(
                        provider=repo_intent_for_turn.target_provider or "composio",
                        process_key_configured=bool(managed_cfg.credential_configured),
                        dotenv_key_present=dotenv_composio,
                        connection_records=conn_records,
                        capability_entries=runtime_caps,
                        lookup_error=conn_lookup_error,
                        execution_mode=getattr(managed_cfg, "execution_mode", None),
                        kill_switch_state=ctrl["kill_switch_state"],
                    )
                has_gh_conn = any(
                    str(r.get("provider_id") or "").lower() == "github"
                    and str(r.get("status") or "").upper() in {"CONNECTED", "ACTIVE"}
                    for r in conn_records
                )
                flow_route = (
                    "Click the inline 'Connect GitHub' button directly below this message (never combine base_url with internal workspace routes)."
                    if broker_cfg.provider == "openconnector"
                    else f"/workspaces/{workspace_id}/managed-integrations/{(repo_intent_for_turn.target_provider or 'github')}/connect-link"
                )
                capability_preflight_result = {
                    "intent": repo_intent_for_turn.intent,
                    "active_broker": broker_cfg.public(),
                    "repository_preflight": build_capability_preflight(
                        intent=repo_intent_for_turn,
                        has_github_connection=has_gh_conn,
                        has_attached_repo=bool(repository_name),
                        has_documents=bool(docs_list),
                        public_read_status="ok" if (onboarded_url_status == "onboarded" and docs_list) else onboarded_url_status,
                    ),
                    "integration_state": integration_state,
                    "catalog_capabilities_checked": len(runtime_caps),
                    "connection_flow_route": flow_route,
                    "connection_url_rule": "Never output a fabricated URL combining https://api.openconnector.dev with /workspaces/...; direct the user to the inline Connect GitHub button below your message.",
                }
                if oc_live_repos:
                    capability_preflight_result["connected_github_repositories"] = oc_live_repos
                if oc_repo_snapshot:
                    capability_preflight_result["openconnector_repo_snapshot"] = oc_repo_snapshot
                if onboarded_selection_meta:
                    capability_preflight_result["file_selection"] = {
                        "selected_count": onboarded_selection_meta.get("selected_count"),
                        "excluded_count": onboarded_selection_meta.get("excluded_count"),
                        "truncated": onboarded_selection_meta.get("truncated"),
                    }
                if repo_intent_for_turn.intent == "local_directory_task":
                    active_device_count = 0
                    try:
                        with factory() as dev_db:
                            active_device_count = int(dev_db.scalar(
                                select(func.count(EnrolledDevice.id)).where(
                                    EnrolledDevice.workspace_id == workspace_id,
                                    EnrolledDevice.status != "revoked",
                                    EnrolledDevice.session_expires_at > now(),
                                )
                            ) or 0)
                    except Exception:
                        active_device_count = 0
                    capability_preflight_result["local_directory_grant_required"] = build_local_dir_preflight_payload(
                        workspace_id=workspace_id,
                        detected_path=repo_intent_for_turn.local_directory_path,
                        active_device_count=active_device_count,
                    )
                turn_preflight_note = (
                    "[Runtime capability & integration preflight (authoritative, read-only)]\n"
                    f"{json.dumps(capability_preflight_result, sort_keys=True)}"
                )

            def invoke_agent():
                from foundation.observability.metrics import record_agent_run

                turn_started = time.monotonic()
                terminal_outcome = "failed"
                repo_read_receipts = 0
                has_plan = False
                try:
                    res = deep_runtime.run_turn(
                        question=runtime_question,
                        thread_id=thread_id,
                        ctx=ctx,
                        provider=provider,
                        model=resolved_model,
                        api_key=key,
                        history=history,
                        task_type=effective_task,
                        harness_profile="STRUCTURED",
                        turn_preflight_note=turn_preflight_note,
                        fallback_provider=fallback_provider,
                        fallback_model=fallback_model,
                        fallback_api_key=fallback_key,
                        fallback_resolution=fallback_resolution,
                        fallback_authority_fn=fallback_authority,
                    )
                    if res is not None:
                        if getattr(res, "cancelled", False):
                            terminal_outcome = "cancelled"
                        elif getattr(res, "rate_limited", False):
                            terminal_outcome = "rate_limited"
                        elif getattr(res, "interrupted", False):
                            terminal_outcome = "interrupted"
                        else:
                            vs = str(getattr(res, "verification_status", "") or "").lower()
                            terminal_outcome = vs if vs in {
                                "partial_completion", "insufficient_evidence", "failed", "verified_success",
                            } else "failed" if vs in {"verified_failure", "rejected_invalid"} else "completed"
                            if terminal_outcome == "verified_success":
                                terminal_outcome = "completed"
                        raw_calls = getattr(res, "tool_calls", None) or ()
                        repo_read_receipts = sum(
                            1 for ev in raw_calls
                            if isinstance(ev, dict)
                            and ev.get("allowed") is True
                            and str(ev.get("capability_id") or ev.get("capability") or "") == "mercurivops.repository.read"
                            and str(ev.get("outcome") or ev.get("status") or "ok").lower() not in {"blocked", "denied", "error", "inaccessible", "disconnected", "missing_index"}
                        )
                        has_plan = bool(getattr(res, "drafted_plans", None))
                    if res is not None and getattr(res, "answer", None):
                        from foundation.agent_runtime.repository_intent import (
                            annotate_planning_evidence_status,
                            enforce_managed_connection_response,
                            strip_ascii_progress_bars,
                        )

                        res.answer = strip_ascii_progress_bars(res.answer)
                        if capability_preflight_result is not None:
                            res.answer = enforce_managed_connection_response(
                                res.answer,
                                intent=str(capability_preflight_result.get("intent") or ""),
                                integration_state=capability_preflight_result.get("integration_state"),
                                connection_flow_route=str(
                                    capability_preflight_result.get("connection_flow_route")
                                    or f"/workspaces/{workspace_id}/managed-integrations/github/connect-link"
                                ),
                            )
                            res.answer = annotate_planning_evidence_status(
                                res.answer,
                                intent=str(capability_preflight_result.get("intent") or ""),
                                has_snapshot_evidence=bool(
                                    capability_preflight_result.get("openconnector_repo_snapshot")
                                    or (ctx.commit_sha and ctx.documents)
                                ),
                                has_tool_receipts=repo_read_receipts > 0,
                                has_drafted_plan=has_plan,
                                documents=ctx.documents,
                                partial_index=ctx.partial_index,
                            )
                    return res
                except TimeoutError:
                    terminal_outcome = "timed_out"
                    raise
                finally:
                    duration_ms = round((time.monotonic() - turn_started) * 1000)
                    record_agent_run(outcome=terminal_outcome)
                    logger.info(
                        "turn_telemetry run_id=%s intent=%s outcome=%s duration_ms=%s has_oc_snapshot=%s repo_read_receipts=%s drafted_plan=%s commit_sha=%s",
                        control.run_id,
                        capability_preflight_result.get("intent") if capability_preflight_result else "none",
                        terminal_outcome,
                        duration_ms,
                        bool(capability_preflight_result.get("openconnector_repo_snapshot")) if capability_preflight_result else False,
                        repo_read_receipts,
                        has_plan,
                        getattr(ctx, "commit_sha", None) or "none",
                    )
                    active_graph_controls.pop(control.run_id, None)

            def mark_dev_failed(error_type):
                if is_pg:
                    return
                try:
                    with factory.begin() as writer:
                        row = writer.get(AgentRun, control.run_id)
                        if row is not None and row.status == "ACTIVE":
                            row.status = "FAILED"
                            row.summary = "deepagents failed"
                            row.result_json = json.dumps({
                                "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                                "run_id": control.run_id,
                                "thread_id": thread_id,
                                "conversation_id": conversation_id,
                                "status": "FAILED",
                                "error_type": error_type,
                            }, sort_keys=True)
                except Exception:
                    pass

            def persist_failure_event(error_type):
                if "run_failed" in emitted_types:
                    return
                try:
                    control.emit("run_failed", {"error_type": error_type})
                    emitted_types.add("run_failed")
                except Exception:
                    pass

            deferred_sse = []
            agent_res = None
            try:
                iterator = stream_call(invoke_agent, control, lambda item: item, max_wait_seconds=160.0)
                while True:
                    try:
                        item = next(iterator)
                    except StopIteration as stop:
                        agent_res = stop.value
                        break
                    if is_sensitive_runtime_event(item):
                        deferred_sse.append(event("runtime", item))
                    else:
                        yield event("runtime", item)
            except TenantCheckpointError:
                persist_failure_event("TenantCheckpointError")
                mark_dev_failed("TenantCheckpointError")
                yield event("error", "Thread not found.")
                return
            except (ThreadBusy, RecoveryRequired) as exc:
                persist_failure_event(type(exc).__name__)
                mark_dev_failed(type(exc).__name__)
                yield event("error", str(exc))
                return
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                logger.warning(
                    "m41.chat.runtime_error workspace_id=%s provider=%s model=%s error=%s status=%s",
                    workspace_id,
                    provider,
                    resolved_model,
                    type(exc).__name__,
                    status_code,
                )
                persist_failure_event(type(exc).__name__)
                mark_dev_failed(type(exc).__name__)
                suffix = f" (HTTP {status_code})" if status_code is not None else ""
                yield event("error", f"Deep Agents runtime error: {type(exc).__name__}{suffix}")
                return
            if agent_res is None:
                yield event("error", "Deep Agents runtime returned no result.")
                return

            final_status = "CANCELLED" if agent_res.cancelled else "INTERRUPTED" if agent_res.interrupted else "COMPLETED"
            run_id_for_msg = agent_res.run_id or control.run_id
            try:
                agent_res.provenance = provenance
            except Exception:
                pass
            serialized = chat_contract.serialize_turn_result(agent_res, extra={
                "run_id": run_id_for_msg,
                "interrupted": bool(agent_res.interrupted),
                "thread_id": agent_res.thread_id,
                "runtime_engine": agent_res.runtime_engine,
                "conversation_id": conversation_id,
                "provenance": provenance,
                "re_grounding_applied": bool(re_grounding_note),
                "model_resolution": resolution.public(),
                "resumed": False,
                "status": final_status,
            })
            verification_status = getattr(agent_res, "verification_status", None)
            yield event("meta", chat_contract.sanitize_payload({
                "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                "model_resolution": resolution.public(),
                "provider": provider,
                "model": resolved_model or "mercurivops-local-evidence",
                "model_mode": getattr(agent_res, "model_mode", None),
                "mode": effective_mode,
                "task_type": effective_task,
                "specialist": agents.role_for_task(effective_task),
                "fallback_used": bool(getattr(ctx, "fallback_used", False)),
                "fallback_model_resolution": getattr(ctx, "fallback_resolution", None),
                "runtime_engine": agent_res.runtime_engine,
                "thread_id": agent_res.thread_id,
                "conversation_id": conversation_id,
                "run_id": run_id_for_msg,
                "status": final_status,
                "delegations": list(agent_res.delegations or []),
                "delegation_records": list(agent_res.delegation_records or []),
                "verification_status": verification_status,
                "verification_reasons": list(agent_res.verification_reasons or []),
                "verification_checks": list(agent_res.verification_checks or []),
                "unverified_claims": list(agent_res.unverified_claims or []),
                "workflow_results": list(agent_res.workflow_results or []),
                "drafted_plans": list(agent_res.drafted_plans or []),
                "re_grounding_applied": bool(re_grounding_note),
                "local_directory_grant_required": (
                    capability_preflight_result.get("local_directory_grant_required")
                    if isinstance(capability_preflight_result, dict)
                    else None
                ),
                "provenance": provenance,
            }))
            evidence_payload = []
            for item in evidence:
                if isinstance(item, dict):
                    redacted = {key: value for key, value in item.items() if key != "excerpt"}
                    raw_excerpt = item.get("excerpt")
                    if isinstance(raw_excerpt, str):
                        redacted["excerpt"] = chat_contract.safe_text(raw_excerpt, limit=400)
                    evidence_payload.append(redacted)
                else:
                    evidence_payload.append(item)
            yield event("evidence", chat_contract.sanitize_payload(evidence_payload))

            def maybe_defer_sse(label, payload_obj):
                try:
                    blob = json.dumps(payload_obj, default=str)
                except Exception:
                    blob = str(payload_obj)
                if any(token in blob for token in requirement_tokens):
                    deferred_sse.append(event(label, payload_obj))
                    return None
                return event(label, payload_obj)

            for tool_call in agent_res.tool_calls or []:
                if not isinstance(tool_call, dict):
                    continue
                name = tool_call.get("tool_name") or tool_call.get("name")
                if not (isinstance(name, str) and 0 < len(name) <= 120 and github.safe_text(name)):
                    continue
                tool_payload = {
                    "name": name[:100],
                    "allowed": bool(tool_call.get("allowed")),
                    "retrospective": True,
                }
                detail = tool_call.get("detail") if isinstance(tool_call.get("detail"), dict) else {}
                for field_name in (
                    "call_id", "kind", "specialist", "delegation_id", "child_task_id",
                    "policy_decision", "risk_level", "status", "duration_ms", "evidence_ref",
                    "summary", "reason", "tool", "tool_slug", "toolkit",
                ):
                    value = tool_call.get(field_name)
                    if value is None:
                        value = detail.get(field_name)
                    if value is not None:
                        tool_payload[field_name] = value
                encoded = maybe_defer_sse("tool", chat_contract.sanitize_payload(tool_payload))
                if encoded is not None:
                    yield encoded
            for drafted in agent_res.drafted_plans or []:
                if isinstance(drafted, dict):
                    yield event("plan", chat_contract.sanitize_payload(dict(drafted)))
            if verification_status and verification_status != "NOT_APPLICABLE":
                yield event("verification", chat_contract.sanitize_payload({
                    "status": verification_status,
                    "reasons": list(agent_res.verification_reasons or []),
                    "checks": list(agent_res.verification_checks or []),
                    "unverified_claims": list(agent_res.unverified_claims or []),
                }))
            # WP-10: persist durable workflow links server-side BEFORE streaming workflow SSE events
            # so client disconnects cannot lose conversation-to-workflow associations.
            if conversation_id and agent_res.workflow_results:
                with factory.begin() as link_writer:
                    for wf_result in agent_res.workflow_results or []:
                        if not isinstance(wf_result, dict):
                            continue
                        wf_id = wf_result.get("workflow_id")
                        wf_proj = wf_result.get("project_id") or active_project_id
                        if not wf_id or not wf_proj:
                            continue
                        try:
                            link_conversation_workflow(
                                link_writer,
                                workspace_id=workspace_id,
                                conversation_id=conversation_id,
                                workflow_id=str(wf_id),
                                project_id=str(wf_proj),
                                created_by=fields["user_id"],
                                user_message_id=user_message_id,
                            )
                        except WorkflowIntegrationError:
                            logger.warning(
                                "Skipping conversation workflow link for workspace=%s conversation=%s workflow=%s",
                                workspace_id,
                                conversation_id,
                                wf_id,
                            )
            for wf_result in agent_res.workflow_results or []:
                yield event("workflow", chat_contract.sanitize_payload(wf_result))
            if agent_res.interrupted:
                yield event("interrupt", {
                    "thread_id": agent_res.thread_id,
                    "payload": chat_contract.sanitize_payload(agent_res.interrupt_payload),
                })
            elif github_auth_required is not None:
                yield event("interrupt", {
                    "thread_id": agent_res.thread_id,
                    "payload": chat_contract.sanitize_payload({
                        **github_auth_required,
                        "run_id": run_id_for_msg,
                    }),
                })
            for encoded in deferred_sse:
                yield encoded
            with factory.begin() as writer:
                row = writer.get(AgentRun, run_id_for_msg)
                if row is None:
                    row = AgentRun(
                        id=run_id_for_msg,
                        workspace_id=workspace_id,
                        user_id=fields["user_id"],
                        conversation_id=conversation_id,
                        thread_id=thread_id,
                        use_case_id="DX-01",
                        agent_role=agents.role_for_task(effective_task),
                        autonomy_level=ctrl["max_autonomy"],
                        status=final_status,
                        summary=f"deepagents {effective_mode}/{effective_task} ({len(agent_res.tool_calls or [])} tools)"[:200],
                        result_json=json.dumps(serialized, sort_keys=True),
                        created_at=now(),
                    )
                    writer.add(row)
                    writer.flush()
                else:
                    merged = dict(serialized)
                    if row.result_json:
                        try:
                            existing = json.loads(row.result_json)
                            if isinstance(existing, dict):
                                merged = {**existing, **serialized}
                        except Exception:
                            pass
                    row.status = final_status
                    row.result_json = json.dumps(merged, sort_keys=True)
                    row.summary = f"deepagents {effective_mode}/{effective_task} ({len(agent_res.tool_calls or [])} tools)"[:200]
                    if not row.thread_id:
                        row.thread_id = thread_id
                assistant_message_id = persist_reply(writer, agent_res.answer, run_id_for_msg)
                if conversation_id and agent_res.workflow_results:
                    for wf_result in agent_res.workflow_results or []:
                        if not isinstance(wf_result, dict):
                            continue
                        wf_id = wf_result.get("workflow_id")
                        wf_proj = wf_result.get("project_id") or active_project_id
                        if not wf_id or not wf_proj:
                            continue
                        try:
                            link_conversation_workflow(
                                writer,
                                workspace_id=workspace_id,
                                conversation_id=conversation_id,
                                workflow_id=str(wf_id),
                                project_id=str(wf_proj),
                                created_by=fields["user_id"],
                                user_message_id=user_message_id,
                                assistant_message_id=assistant_message_id,
                                agent_run_id=run_id_for_msg,
                            )
                        except WorkflowIntegrationError:
                            pass
                if conversation_id and connector_receipt_ids:
                    writer.flush()
                    writer.execute(update(AuditEvent).where(
                        AuditEvent.workspace_id == workspace_id,
                        AuditEvent.actor_id == fields["user_id"],
                        AuditEvent.target.in_(connector_receipt_ids),
                        AuditEvent.receipt_json.is_not(None),
                        AuditEvent.conversation_id.is_(None),
                    ).values(conversation_id=conversation_id))
                if conversation_id and patch_ids:
                    writer.flush()
                    writer.execute(update(LocalOperation).where(
                        LocalOperation.workspace_id == workspace_id,
                        LocalOperation.id.in_(patch_ids),
                        LocalOperation.operation_type == "apply_patch",
                        LocalOperation.conversation_id.is_(None),
                    ).values(conversation_id=conversation_id))
                writer.add(UsageEvent(
                    workspace_id=workspace_id,
                    category="agent_turn",
                    units=max(1, len(agent_res.answer or "") // 4),
                    detail=f"deepagents:{provider}:{effective_task}",
                    recorded_at=now(),
                ))
            if agent_res.answer:
                yield event("delta", agent_res.answer)
            yield event("done", {
                "thread_id": agent_res.thread_id,
                "runtime_engine": "deepagents",
                "conversation_id": conversation_id,
                "run_id": run_id_for_msg,
                "status": final_status,
                "verification_status": verification_status,
            })

        return StreamingResponse(stream(), media_type="text/event-stream")

    @router.post("/workspaces/{workspace_id}/agent/run")
    def run_deep_agent(workspace_id: str, body: AgentRunInput, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        ctrl = enforce_control(db, workspace_id, mutating=False)
        if body.aws_connection_id:
            if not body.project_id:
                raise HTTPException(403, "Select an authorized AWS project connection.")
            aws_connection(db, session, workspace_id, body.project_id, body.aws_connection_id, connected=True, for_execution=True)
        if body.azure_connection_id:
            if not body.project_id:
                raise HTTPException(403, "Select an authorized Azure project connection.")
            azure_connection(db, session, workspace_id, body.project_id, body.azure_connection_id, connected=True, for_execution=True)
        if body.gcp_connection_id:
            if not body.project_id:
                raise HTTPException(403, "Select an authorized GCP project connection.")
            gcp_connection(db, session, workspace_id, body.project_id, body.gcp_connection_id, connected=True, for_execution=True)
        if body.kube_connection_id:
            if not body.project_id:
                raise HTTPException(403, "Select an authorized Kubernetes connection.")
            kube_connection(db, session, workspace_id, body.project_id, body.kube_connection_id, connected=True, for_execution=True)
        if not DEEPAGENTS_AVAILABLE:
            raise HTTPException(503, "Deep Agents runtime is not installed in this Python environment.")
        question = body.question.strip()
        if not question or not github.safe_text(question):
            raise HTTPException(422, "Enter a question without credential-like text.")
        if body.project_id:
            if body.repository_id:
                raise HTTPException(422, "Select either a repository or a project.")
            project_in_workspace(db, workspace_id, body.project_id)
        project_record = None
        repo_record = None
        repo = None
        docs_list = []
        if body.project_id:
            project_record = project_in_workspace(db, workspace_id, body.project_id)
        if body.repository_id:
            repo = repository(db, session, workspace_id, body.repository_id)
            current_grant(github_user_token(session, db, workspace_id), repo)
            if not repo.commit or repo.needs_index:
                raise HTTPException(409, "Index or refresh the selected repository first.")
            docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo.id)))
            repo_record = repo
        elif project_record is not None:
            source = db.get(ProjectSourceRecord, project_record.active_source_id) if project_record.active_source_id else None
            if source and source.source_type == "github_account_repository":
                if not (
                    project_source_access(db, source, workspace_id, project_record.id, actor_id=session.user_id)
                    or _pending_managed_project_source(db, session, workspace_id, project_record)
                ):
                    raise HTTPException(403, "Project repository access is unavailable or revoked.")
                repo_record = _repository_for_project_source(db, session, workspace_id, project_record)
                if repo_record is not None and not repo_record.revoked:
                    docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo_record.id)))
            elif source and project_source_access(db, source, workspace_id, project_record.id, actor_id=session.user_id):
                snapshot = json.loads(source.snapshot_json or "[]")
                docs_list = [
                    SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                    for item in snapshot if isinstance(item, dict) and item.get("path")
                ]
                repo_record = _repository_for_project_source(db, session, workspace_id, project_record)
        repo_record_id = repo_record.id if repo_record is not None else None
        repo_revoked = bool(repo_record.revoked) if repo_record is not None else False
        needs_index = bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False
        if repo_record is not None:
            repository_name = repo_record.name
            commit_sha = repo_record.commit if repo_record.commit and repo_record.commit != "HEAD" else None
        else:
            source = db.get(ProjectSourceRecord, project_record.active_source_id) if project_record is not None and project_record.active_source_id else None
            repository_name = source.label if source is not None else None
            commit_sha = source.commit_sha if source is not None and source.commit_sha else None
        evidence_revision = _documents_evidence_revision(docs_list)
        resolution, key = workspace_model_resolution(db, workspace_id, agent=True)
        provider, model = resolution.effective_provider, resolution.effective_model
        thread_id = body.thread_id or f"{workspace_id}:{body.repository_id or 'ws'}:{identifier()[:8]}"

        connector_reads, excluded_connectors = agent_connector_reads(
            session.id, workspace_id, body.repository_id, body.project_id,
            proposal_mode=body.mode, aws_connection_id=body.aws_connection_id,
            azure_connection_id=body.azure_connection_id,
            gcp_connection_id=body.gcp_connection_id,
            kube_connection_id=body.kube_connection_id,
            exclude_connection_ids=body.exclude_connection_ids,
        )
        actor_id = session.user_id
        actor_role = member.role
        kill_switch_state = ctrl["kill_switch_state"]
        max_autonomy = ctrl["max_autonomy"]
        db.rollback()
        # Legacy JSON execution routes intentionally exclude managed Composio
        # callbacks (P6.7L F3 fail-closed contract): managed capabilities are
        # exposed only by the canonical chat-first route, never bypassed here.
        managed_available = False
        allow_mutation = (
            actor_role == "owner"
            and body.mode in {"execute", "autopilot"}
            and kill_switch_state == "normal"
        )
        is_pg = getattr(deep_runtime, "execution_store", None) is not None
        control = RunControl()
        if not is_pg:
            try:
                with factory.begin() as writer:
                    if writer.get(AgentRun, control.run_id) is None:
                        writer.add(AgentRun(
                            id=control.run_id,
                            workspace_id=workspace_id,
                            user_id=actor_id,
                            conversation_id=None,
                            thread_id=thread_id,
                            use_case_id="DX-01",
                            agent_role=agents.role_for_task("chat"),
                            autonomy_level=max_autonomy,
                            status="ACTIVE",
                            summary="deepagents active",
                            created_at=now(),
                        ))
            except Exception:
                logger.warning("m31.agent_run.preinsert_failed workspace_id=%s", workspace_id)
            control.persist = lambda evt, _rid=control.run_id: _persist_graph_event(_rid, evt)
            def cancel_requested(_rid=control.run_id):
                try:
                    with factory() as current:
                        row = current.get(AgentRun, _rid)
                        return bool(row.cancel_requested) if row is not None else False
                except Exception:
                    return False
            control.cancel_check = cancel_requested
        ctx = _build_runtime_tool_context(
            db=db,
            session=session,
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_role=actor_role,
            conversation_id=None,
            thread_id=thread_id,
            run_id=control.run_id,
            project_id=body.project_id,
            explicit_repository_id=body.repository_id,
            repo_record_id=repo_record_id,
            repository_name=repository_name,
            commit_sha=commit_sha,
            documents=docs_list,
            evidence_revision=evidence_revision,
            effective_task="chat",
            provider=provider,
            model=model,
            credential=key,
            resolution=resolution,
            control=control,
            allow_mutation=allow_mutation,
            managed_available=managed_available,
            connector_reads=connector_reads,
            excluded_tool_keys={item for item in body.exclude_connection_ids if item} | excluded_connectors,
            sdk_chat=False,
            repo_revoked=repo_revoked,
            needs_index=needs_index,
        )
        def mark_run_failed(error_type):
            if is_pg:
                return
            try:
                with factory.begin() as writer:
                    row = writer.get(AgentRun, control.run_id)
                    if row is not None and row.status == "ACTIVE":
                        row.status = "FAILED"
                        row.summary = "deepagents failed"
                        row.result_json = json.dumps({
                            "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                            "run_id": control.run_id,
                            "thread_id": thread_id,
                            "conversation_id": None,
                            "status": "FAILED",
                            "error_type": error_type,
                        }, sort_keys=True)
            except Exception:
                pass

        active_graph_controls[control.run_id] = (workspace_id, actor_id, None, control)
        try:
            res = deep_runtime.run_turn(
                question=question,
                thread_id=thread_id,
                ctx=ctx,
                provider=provider,
                model=model,
                api_key=key,
                task_type="chat",
                harness_profile="STRUCTURED",
            )
        except TenantCheckpointError:
            mark_run_failed("TenantCheckpointError")
            raise HTTPException(404, "Thread not found.") from None
        except Exception as exc:
            mark_run_failed(type(exc).__name__)
            raise
        finally:
            active_graph_controls.pop(control.run_id, None)
        final_status = "CANCELLED" if res.cancelled else "INTERRUPTED" if res.interrupted else "COMPLETED"
        run_id_for_msg = getattr(res, "run_id", None) or control.run_id
        if not is_pg:
            try:
                serialized = chat_contract.serialize_turn_result(res, extra={
                    "run_id": run_id_for_msg,
                    "thread_id": res.thread_id,
                    "runtime_engine": res.runtime_engine,
                    "conversation_id": None,
                    "resumed": False,
                    "status": final_status,
                    "model_resolution": resolution.public(),
                })
            except Exception:
                serialized = {
                    "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                    "run_id": run_id_for_msg,
                    "thread_id": res.thread_id,
                    "status": final_status,
                }
            try:
                with factory.begin() as writer:
                    row = writer.get(AgentRun, control.run_id)
                    if row is not None:
                        row.status = final_status
                        row.summary = f"deepagents {body.mode}/chat ({len(res.tool_calls or [])} tools)"[:200]
                        row.result_json = json.dumps(serialized, sort_keys=True)
            except Exception:
                pass
        record_audit(
            db,
            workspace_id,
            session.user_id,
            "agent.run",
            res.thread_id,
            "allow",
            f"Deep Agents run on thread {res.thread_id} ({len(res.tool_calls)} tool calls)",
        )
        db.commit()
        return {
            "thread_id": res.thread_id,
            "runtime_engine": res.runtime_engine,
            "run_id": res.run_id, "cancelled": res.cancelled,
            "model_resolution": resolution.public(),
            "answer": res.answer,
            "interrupted": res.interrupted,
            "interrupt_payload": res.interrupt_payload,
            "tool_calls": res.tool_calls,
            "delegations": res.delegations,
            "drafted_plans": res.drafted_plans,
            "status_events": res.status_events,
        }

    @router.post("/workspaces/{workspace_id}/agent/resume")
    def resume_deep_agent(workspace_id: str, body: AgentResumeInput, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id, owner=True)
        cancelled = db.scalar(select(AgentRun.id).where(AgentRun.workspace_id == workspace_id,
            AgentRun.user_id == session.user_id, AgentRun.thread_id == body.thread_id, AgentRun.status == "CANCELLED").limit(1))
        if cancelled:
            raise HTTPException(409, "This run was cancelled and cannot be resumed.")
        conversation_id = None
        if production_persistence:
            thread = db.get(GraphThread, body.thread_id)
            if thread is None or (thread.workspace_id, thread.user_id) != (workspace_id, session.user_id):
                raise HTTPException(404, "Thread not found.")
            if ((body.repository_id and body.repository_id != thread.repository_id)
                    or (body.project_id and body.project_id != thread.project_id)):
                raise HTTPException(404, "Thread not found.")
            conversation_id = thread.conversation_id
            body = body.model_copy(update={"repository_id": thread.repository_id, "project_id": thread.project_id})
        ctrl = enforce_control(db, workspace_id, mutating=True)
        if not DEEPAGENTS_AVAILABLE:
            raise HTTPException(503, "Deep Agents runtime is not installed in this Python environment.")
        if body.project_id and body.repository_id:
            raise HTTPException(422, "Select either a repository or a project.")
        if body.project_id:
            project_in_workspace(db, workspace_id, body.project_id)
        project_record = None
        repo_record = None
        docs_list = []
        if body.project_id:
            project_record = project_in_workspace(db, workspace_id, body.project_id)
        if body.repository_id:
            repo_record = repository(db, session, workspace_id, body.repository_id)
            current_grant(github_user_token(session, db, workspace_id), repo_record)
            if not repo_record.commit or repo_record.needs_index:
                raise HTTPException(409, "Index or refresh the selected repository first.")
            docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo_record.id)))
        elif project_record is not None:
            source = db.get(ProjectSourceRecord, project_record.active_source_id) if project_record.active_source_id else None
            if source and source.source_type == "github_account_repository":
                if not (
                    project_source_access(db, source, workspace_id, project_record.id, actor_id=session.user_id)
                    or _pending_managed_project_source(db, session, workspace_id, project_record)
                ):
                    raise HTTPException(403, "Project repository access is unavailable or revoked.")
                repo_record = _repository_for_project_source(db, session, workspace_id, project_record)
                if repo_record is not None and not repo_record.revoked:
                    docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo_record.id)))
            elif source and project_source_access(db, source, workspace_id, project_record.id, actor_id=session.user_id):
                snapshot = json.loads(source.snapshot_json or "[]")
                docs_list = [
                    SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                    for item in snapshot if isinstance(item, dict) and item.get("path")
                ]
                repo_record = _repository_for_project_source(db, session, workspace_id, project_record)
        repo_record_id = repo_record.id if repo_record is not None else None
        repo_revoked = bool(repo_record.revoked) if repo_record is not None else False
        needs_index = bool(not repo_record.commit or repo_record.needs_index) if repo_record is not None else False
        if repo_record is not None:
            repository_name = repo_record.name
            commit_sha = repo_record.commit if repo_record.commit and repo_record.commit != "HEAD" else None
        else:
            source = db.get(ProjectSourceRecord, project_record.active_source_id) if project_record is not None and project_record.active_source_id else None
            repository_name = source.label if source is not None else None
            commit_sha = source.commit_sha if source is not None and source.commit_sha else None
        evidence_revision = _documents_evidence_revision(docs_list)
        approved_digests: set[str] = set()
        if body.plan_digest:
            plan_row = db.scalar(
                select(Plan).where(Plan.workspace_id == workspace_id, Plan.digest == body.plan_digest)
            )
            if not plan_row:
                raise HTTPException(404, "Approved plan digest not found in this workspace.")
            try:
                binding = validate_plan_approval_binding(
                    plan_row,
                    workspace_id=workspace_id,
                    repository_record_id=repo_record_id or body.repository_id,
                    repository_name=repository_name,
                    project_id=body.project_id,
                    actor_id=session.user_id,
                    actor_role=member.role,
                    commit_sha=commit_sha or (repo_record.commit if repo_record is not None else None),
                    evidence_revision=evidence_revision,
                    repo=repo_record,
                    now_ts=int(time.time()),
                )
            except ApprovalBindingError as exc:
                raise HTTPException(exc.status_code, exc.message) from None
            approved_digests.add(str(binding["plan_digest"]))

        resolution, key = workspace_model_resolution(db, workspace_id, agent=True)
        provider, model = resolution.effective_provider, resolution.effective_model
        connector_reads, excluded_connectors = agent_connector_reads(
            session.id, workspace_id, body.repository_id, body.project_id,
            proposal_mode="execute" if body.decision == "approve" else "ask",
            exclude_connection_ids=body.exclude_connection_ids,
        )
        db.rollback()
        allow_mutation = (
            member.role == "owner"
            and body.decision == "approve"
            and bool(approved_digests)
            and ctrl["kill_switch_state"] == "normal"
        )
        # Legacy JSON execution routes intentionally exclude managed Composio
        # callbacks (P6.7L F3 fail-closed contract): managed capabilities are
        # exposed only by the canonical chat-first route, never bypassed here.
        managed_available = False
        is_pg = getattr(deep_runtime, "execution_store", None) is not None
        control = RunControl()
        if not is_pg:
            try:
                with factory.begin() as writer:
                    if writer.get(AgentRun, control.run_id) is None:
                        writer.add(AgentRun(
                            id=control.run_id,
                            workspace_id=workspace_id,
                            user_id=session.user_id,
                            conversation_id=conversation_id,
                            thread_id=body.thread_id,
                            use_case_id="DX-01",
                            agent_role=agents.role_for_task("chat"),
                            autonomy_level=ctrl["max_autonomy"],
                            status="ACTIVE",
                            summary="deepagents active",
                            created_at=now(),
                        ))
            except Exception:
                logger.warning("m41.agent_resume.preinsert_failed workspace_id=%s", workspace_id)
            control.persist = lambda evt, _rid=control.run_id: _persist_graph_event(_rid, evt)
            def cancel_requested(_rid=control.run_id):
                try:
                    with factory() as current:
                        row = current.get(AgentRun, _rid)
                        return bool(row.cancel_requested) if row is not None else False
                except Exception:
                    return False
            control.cancel_check = cancel_requested
        ctx = _build_runtime_tool_context(
            db=db,
            session=session,
            workspace_id=workspace_id,
            actor_id=session.user_id,
            actor_role=member.role,
            conversation_id=conversation_id,
            thread_id=body.thread_id,
            run_id=control.run_id,
            project_id=body.project_id,
            explicit_repository_id=body.repository_id,
            repo_record_id=repo_record_id,
            repository_name=repository_name,
            commit_sha=commit_sha,
            documents=docs_list,
            evidence_revision=evidence_revision,
            effective_task="chat",
            provider=provider,
            model=model,
            credential=key,
            resolution=resolution,
            control=control,
            allow_mutation=allow_mutation,
            managed_available=managed_available,
            connector_reads=connector_reads,
            excluded_tool_keys={item for item in body.exclude_connection_ids if item} | excluded_connectors,
            sdk_chat=False,
            repo_revoked=repo_revoked,
            needs_index=needs_index,
            approved_plan_filter=set(approved_digests),
        )
        try:
            res = deep_runtime.resume_turn(
                thread_id=body.thread_id,
                ctx=ctx,
                decision=body.decision,
                provider=provider,
                model=model,
                api_key=key,
                harness_profile="STRUCTURED",
            )
        except TenantCheckpointError:
            if not is_pg:
                try:
                    with factory.begin() as writer:
                        row = writer.get(AgentRun, control.run_id)
                        if row is not None and row.status == "ACTIVE":
                            row.status = "FAILED"
                            row.summary = "deepagents failed"
                except Exception:
                    pass
            raise HTTPException(404, "Thread not found.") from None
        except Exception:
            if not is_pg:
                try:
                    with factory.begin() as writer:
                        row = writer.get(AgentRun, control.run_id)
                        if row is not None and row.status == "ACTIVE":
                            row.status = "FAILED"
                            row.summary = "deepagents failed"
                except Exception:
                    pass
            raise
        if not is_pg:
            final_status = "CANCELLED" if res.cancelled else "INTERRUPTED" if res.interrupted else "COMPLETED"
            try:
                with factory.begin() as writer:
                    row = writer.get(AgentRun, control.run_id)
                    if row is not None:
                        row.status = final_status
                        row.summary = f"deepagents resume/{body.decision}"[:200]
                        row.result_json = json.dumps({
                            "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                            "run_id": getattr(res, "run_id", None) or control.run_id,
                            "thread_id": res.thread_id,
                            "conversation_id": conversation_id,
                            "resumed": True,
                            "status": final_status,
                        }, sort_keys=True)
            except Exception:
                pass
        record_audit(
            db,
            workspace_id,
            session.user_id,
            "agent.resume",
            res.thread_id,
            body.decision,
            f"Deep Agents resume ({body.decision}) on thread {res.thread_id}",
        )
        db.commit()
        return {
            "thread_id": res.thread_id,
            "runtime_engine": res.runtime_engine,
            "run_id": res.run_id, "cancelled": res.cancelled,
            "model_resolution": resolution.public(),
            "answer": res.answer,
            "interrupted": res.interrupted,
            "tool_calls": res.tool_calls,
            "status_events": res.status_events,
        }

    connector_registry = github_connector.built_in_connectors()
    gitlab_account_connector.register(connector_registry)
    github_account_connector.register(connector_registry)
    knowledge_connector.register_knowledge(connector_registry)
    local_agent_connector.register_local_agent(connector_registry)
    register_project_manifest(connector_registry)
    register_project_proof(connector_registry)
    register_mcp_manifest(connector_registry)
    register_aws_read(connector_registry, conversation_cloud_operations() if cloud_authority is not None else ())
    if azure_arm is not None:
        register_azure_reads(connector_registry, azure_mutation_tools() if azure_authority is not None else ())
    if gcp_adapter is not None:
        register_gcp_reads(connector_registry, gcp_mutation_tools() if gcp_authority is not None else ())
    if kube_adapter is not None:
        register_kube_reads(connector_registry, kube_mutation_tools() if kube_authority is not None else ())
    # A production Mage adapter is always constructed when none is injected, so the
    # Mage read capabilities are always registrable for scoped discovery.
    register_mage(connector_registry)
    register_helm(connector_registry)
    register_gitops(connector_registry)
    register_operational(connector_registry)
    connector_gateway = ConnectorGateway(connector_registry)
    v3_capabilities = build_default_capability_registry()
    for definition in connector_registry.list_definitions():
        for operation in definition["operations"]:
            v3_capabilities.register(CapabilityManifest(
                capability_id=operation["capability_id"], technology=definition["technology"],
                mechanism=definition["mechanism"] if definition["mechanism"] in {"native_api", "mcp", "cli", "ssh", "browser"} else "agent_sdk",
                maturity=operation["maturity"], mutates_state=operation["mutates_state"], risk_level=operation["risk"],
                max_autonomy=operation["max_autonomy"], required_permissions=operation["required_permissions"],
                supports_dry_run=operation["supports_dry_run"], verification_strategy=operation["verification"],
            ))
    v3_knowledge = build_seed_knowledge_store(session_factory=factory)
    v3_synthesizer = PipelineSynthesizer()
    connector_health_cache: dict[tuple, ConnectorHealth] = {}

    def run_connector_read(adapter, arguments, *, role, action, permission, control, context, revalidate, capability=None):
        try:
            return connector_gateway.read(
                adapter.CONNECTOR_ID, adapter.VERSION, capability or adapter.CAPABILITY_ID, arguments,
                authority=ReadAuthority(role, action, frozenset({permission}), control["kill_switch_state"]),
                context=context, revalidate=revalidate,
            )
        except ConnectorDenied as exc:
            raise HTTPException(403, str(exc)) from None
        except TimeoutError as exc:
            raise HTTPException(504, str(exc)) from None
        except ValueError:
            raise HTTPException(422, "Connector input or output did not satisfy its contract.") from None

    def agent_connector_reads(session_id, workspace_id, repo_id=None, project_id=None, *, proposal_mode="ask",
                              on_patch=None, on_receipt=None, aws_connection_id=None, azure_connection_id=None,
                              gcp_connection_id=None, kube_connection_id=None, cloud_conversation_id=None,
                              exclude_connection_ids=None):
        excluded = {item for item in (exclude_connection_ids or ()) if item}
        excluded_connector_ids: set[str] = set()
        def current_session(db):
            row = db.get(Session, session_id, populate_existing=True)
            if not row or row.expires <= now():
                raise ConnectorDenied("Session is no longer authorized.")
            return row

        def scoped_read(execute):
            def handle(inputs):
                with factory() as read_db:
                    try:
                        result = execute(inputs, current_session(read_db), read_db)
                        current_session(read_db)
                    except HTTPException as exc:
                        raise ConnectorDenied("Connector state or authorization changed.") from exc
                    return result.model_dump(mode="json") if isinstance(result, BaseModel) else result
            return handle

        def available(check_resource):
            with factory() as db:
                try:
                    actor = current_session(db)
                    membership(db, actor, workspace_id)
                    enforce_control(db, workspace_id, mutating=False)
                    return check_resource(actor, db)
                except (HTTPException, ConnectorDenied):
                    return False

        def can_discover_github(actor, db):
            repo = repository(db, actor, workspace_id, repo_id)
            instance = github_instance(db, workspace_id, repo_id, actor.user_id)
            account = db.get(SelfServiceConnectionRecord, account_key(workspace_id, actor.user_id, "github"))
            linked = account.status == "CONNECTED" and bool(account.credential_ref) if account else bool(actor.github_token)
            return (linked and bool(repo.commit) and not repo.needs_index
                    and (instance is None or (instance.revoked_at is None and connector_matches_grant(instance, repo))))

        def offer(adapter, execute, check_resource, tool_key=None):
            operation = connector_registry.operation(adapter.CONNECTOR_ID, adapter.VERSION, adapter.CAPABILITY_ID)
            return ConnectorOffer(operation, scoped_read(execute), lambda: available(check_resource), tool_key=tool_key)

        def connection_candidates(db, actor, provider_id, connection_id=None):
            """Owner connections plus non-personal connections with an active actor grant."""
            rows = db.scalars(select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == provider_id,
                SelfServiceConnectionRecord.status == "CONNECTED",
            ).order_by(SelfServiceConnectionRecord.updated_at.desc())).all()
            shared_ids = set(db.scalars(select(ResourceGrantRecord.connection_id).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.actor_id == actor.user_id,
                ResourceGrantRecord.status == "ACTIVE",
                or_(ResourceGrantRecord.project_id == project_id, ResourceGrantRecord.project_id.is_(None)),
            )))
            out = []
            for row in rows:
                if connection_id and row.id != connection_id:
                    continue
                if row.id in excluded:
                    excluded_connector_ids.add(provider_id)
                    continue
                if row.owner_id == actor.user_id:
                    if row.project_id != project_id:
                        continue
                else:
                    if not connection_allows_execution(row, actor_id=actor.user_id, project_id=project_id):
                        continue
                    if row.id not in shared_ids:
                        continue
                out.append(row.id)
                if len(out) >= 2:
                    break
            return out

        offers = {}
        def github_actor(actor):
            actor.principal = Principal(actor.user_id, actor.user_id, credential_id=actor.id,
                authentication_method=actor.auth_method, expires_at=actor.expires)
            return actor

        def has_github_account(actor, _db):
            return bool(github_accounts.resources(github_actor(actor), workspace_id, project_id))

        def read_github_account(inputs, actor, _db, run_control=None):
            try:
                actor = github_actor(actor)
                member = membership(_db, actor, workspace_id)
                control = enforce_control(_db, workspace_id, mutating=False)
                return run_connector_read(github_account_connector, inputs.model_dump(), role=member.role,
                    action="mercurivops.repository.read", permission=github_account_connector.PERMISSION,
                    control=control, context=lambda arguments: github_accounts.read(actor, workspace_id, arguments, run_control, project_id),
                    revalidate=lambda: has_github_account(actor, _db))
            except HTTPException as exc:
                raise ConnectorDenied("GitHub read authority or provider state changed.") from exc

        if "github-account" not in excluded and available(has_github_account):
            github_offer = offer(github_account_connector, read_github_account, has_github_account, tool_key="github-account")
            def controlled_github(inputs, run_control):
                with factory() as read_db:
                    result = read_github_account(inputs, current_session(read_db), read_db, run_control)
                    return result.model_dump(mode="json") if isinstance(result, BaseModel) else result
            offers[github_account_connector.CAPABILITY_ID] = ConnectorOffer(
                github_offer.operation, github_offer.invoke, github_offer.available,
                tool_key="github-account", invoke_with_control=controlled_github)
        def gitlab_account(actor, db):
            member = membership(db, actor, workspace_id)
            control = enforce_control(db, workspace_id, mutating=False)
            row = authorize_gitlab_projects(db, workspace_id, actor, member.role, control)
            return row, member.role, control

        def gitlab_projects(arguments, actor, db):
            row, role, control = gitlab_account(actor, db)
            return run_connector_read(gitlab_account_connector, arguments.model_dump(), role=role, action="mercurivops.repository.read",
                permission=gitlab_account_connector.PERMISSION, control=control,
                context=lambda limit: read_gitlab_projects(app, factory, credential_broker, row, limit),
                revalidate=lambda: bool(gitlab_account(actor, db)))

        def has_gitlab_account(actor, db):
            return bool(gitlab_account(actor, db))

        if available(has_gitlab_account):
            offers[gitlab_account_connector.CAPABILITY_ID] = offer(gitlab_account_connector, gitlab_projects,
                has_gitlab_account, tool_key=gitlab_account_connector.CONNECTOR_ID)
        if {knowledge_connector.CONNECTOR_ID, knowledge_connector.CAPABILITY_ID, "knowledge"} & excluded:
            excluded_connector_ids.add(knowledge_connector.CONNECTOR_ID)
        else:
            offers[knowledge_connector.CAPABILITY_ID] = offer(
                knowledge_connector, lambda inputs, actor, db: read_knowledge_connector(workspace_id, inputs.query, actor, db, inputs.limit),
                lambda _actor, db: knowledge_enabled(db, workspace_id), tool_key="knowledge",
            )
        if repo_id and ({f"github:{repo_id}", "github"} & excluded):
            excluded_connector_ids.add(github_connector.CONNECTOR_ID)
        elif repo_id:
            offers[github_connector.CAPABILITY_ID] = offer(
                github_connector,
                lambda inputs, actor, db: github_connector_inventory(workspace_id, repo_id, inputs.limit, actor, db),
                can_discover_github, tool_key=f"github:{repo_id}",
            )
        if project_id:
            with factory() as db:
                rows = db.scalars(select(WorkspaceConnectorSetting).where(
                    WorkspaceConnectorSetting.workspace_id == workspace_id,
                    WorkspaceConnectorSetting.project_id == project_id,
                    WorkspaceConnectorSetting.enabled,
                )).all()
                for row in rows:
                    if row.connector_id in excluded:
                        excluded_connector_ids.add(row.connector_id)
                        continue
                    adapter = connector_registry.project_adapter(row.connector_id)
                    if adapter is None or adapter.definition.version != row.connector_version:
                        continue
                    instance_id = project_instance_id(row)
                    for operation in adapter.operations:
                        bind_project_offer(offers, operation, row.connector_id, instance_id, workspace_id, project_id,
                                           scoped_read, available, on_receipt if adapter.definition.mechanism == "mcp" else None)
                if azure_arm is not None:
                    actor = current_session(db)
                    azure_ids = connection_candidates(db, actor, AZURE_CLOUD, azure_connection_id)
                    if len(azure_ids) == 1:
                        azure_id = azure_ids[0]

                        def azure_available(actor, db, capability):
                            _row, connection = azure_connection(db, actor, workspace_id, project_id, azure_id,
                                                                 connected=True, for_execution=True)
                            actor_role = membership(db, actor, workspace_id).role
                            rows = db.scalars(select(ResourceGrantRecord).where(
                                ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
                                ResourceGrantRecord.connection_id == azure_id, ResourceGrantRecord.actor_id == actor.user_id,
                                ResourceGrantRecord.status == "ACTIVE",
                            ))
                            return any(check_resource_authority(db,
                                actor_id=actor.user_id, actor_role=actor_role, workspace_id=workspace_id,
                                connection=connection, grant=ResourceGrantView.model_validate_json(row.grant_json),
                                operation_id=capability,
                            )[0] for row in rows)

                        def azure_read(inputs, actor, db, capability):
                            if AZURE_READS[resource_kind(inputs.resource_id)] != capability:
                                raise ConnectorDenied("Azure resource type does not match this operation.")
                            receipt = inspect_azure_resource(db, actor, workspace_id, project_id, azure_id, inputs)
                            return {"status": "ok", "operation_id": receipt["operation_id"],
                                    "result": receipt["evidence"].model_dump(mode="json")}

                        for capability in AZURE_READS.values():
                            def execute_azure(inputs, actor, db, capability=capability):
                                return azure_read(inputs, actor, db, capability)

                            def check_azure(actor, db, capability=capability):
                                return azure_available(actor, db, capability)

                            offers[capability] = ConnectorOffer(
                                connector_registry.operation(AZURE_CLOUD, "1.0.0", capability),
                                scoped_read(execute_azure), lambda check=check_azure: available(check),
                                instance_id=azure_id, normalized=True, tool_key=azure_id,
                            )
                        if azure_mutations is not None and cloud_conversation_id:
                            def prepare_azure(inputs, actor, db):
                                result = azure_mutations.prepare(
                                    db, actor, workspace_id, project_id, azure_id, inputs, cloud_conversation_id,
                                )
                                return AzureMutationSummary(operation_id=result["operation_id"],
                                                            status=result["status"]).model_dump(mode="json")

                            def receipt_azure(inputs, actor, db):
                                row = azure_mutations.operation(db, actor, workspace_id, project_id, inputs.operation_id)
                                if row.instance_id != azure_id or json.loads(row.payload_json).get("conversation_id") != cloud_conversation_id:
                                    raise ConnectorDenied("Azure receipt is unavailable in this conversation.")
                                evidence = azure_mutations.details(row)["receipt"]
                                return {"status": "ok", "result": AzureMutationSummary(
                                    operation_id=row.id, status=row.status, observed_state=evidence.get("observed_state"),
                                    attribution=evidence.get("attribution"),
                                ).model_dump(mode="json")}

                            def azure_mutation_available():
                                return available(lambda actor, db: membership(db, actor, workspace_id).role == "owner"
                                                 and azure_available(actor, db, AZURE_DEALLOCATE))

                            offers[AZURE_RECEIPT] = ConnectorOffer(
                                connector_registry.operation(AZURE_CLOUD, "1.0.0", AZURE_RECEIPT), scoped_read(receipt_azure),
                                azure_mutation_available, instance_id=azure_id, normalized=True, tool_key=azure_id,
                            )
                            if proposal_mode in {"plan", "execute", "autopilot"}:
                                offers[AZURE_PREPARE] = ConnectorOffer(
                                    connector_registry.operation(AZURE_CLOUD, "1.0.0", AZURE_PREPARE),
                                    scoped_read(prepare_azure), azure_mutation_available, instance_id=azure_id, normalized=True,
                                    tool_key=azure_id,
                                )
                if gcp_adapter is not None:
                    actor = current_session(db)
                    gcp_ids = connection_candidates(db, actor, GCP_CLOUD, gcp_connection_id)
                    if len(gcp_ids) == 1:
                        gcp_id = gcp_ids[0]

                        def gcp_available(actor, db, capability):
                            _row, connection = gcp_connection(db, actor, workspace_id, project_id, gcp_id,
                                                              connected=True, for_execution=True)
                            actor_role = membership(db, actor, workspace_id).role
                            rows = db.scalars(select(ResourceGrantRecord).where(
                                ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
                                ResourceGrantRecord.connection_id == gcp_id, ResourceGrantRecord.actor_id == actor.user_id,
                                ResourceGrantRecord.status == "ACTIVE",
                            ))
                            return any(check_resource_authority(db,
                                actor_id=actor.user_id, actor_role=actor_role, workspace_id=workspace_id,
                                connection=connection, grant=ResourceGrantView.model_validate_json(row.grant_json),
                                operation_id=capability,
                            )[0] for row in rows)

                        def gcp_read(inputs, actor, db, capability):
                            if GCP_READS[gcp_resource_kind(inputs.resource_path)] != capability:
                                raise ConnectorDenied("GCP resource type does not match this operation.")
                            receipt = inspect_gcp_resource(db, actor, workspace_id, project_id, gcp_id, inputs)
                            return {"status": "ok", "operation_id": receipt["operation_id"],
                                    "result": receipt["evidence"].model_dump(mode="json")}

                        for capability in GCP_READS.values():
                            def execute_gcp(inputs, actor, db, capability=capability):
                                return gcp_read(inputs, actor, db, capability)

                            def check_gcp(actor, db, capability=capability):
                                return gcp_available(actor, db, capability)

                            offers[capability] = ConnectorOffer(
                                connector_registry.operation(GCP_CLOUD, "1.0.0", capability),
                                scoped_read(execute_gcp), lambda check=check_gcp: available(check),
                                instance_id=gcp_id, normalized=True, tool_key=gcp_id,
                            )
                        if gcp_mutations is not None and cloud_conversation_id:
                            def prepare_gcp(inputs, actor, db):
                                result = gcp_mutations.prepare(
                                    db, actor, workspace_id, project_id, gcp_id, inputs, cloud_conversation_id,
                                )
                                return GcpMutationSummary(operation_id=result["operation_id"],
                                                          status=result["status"]).model_dump(mode="json")

                            def receipt_gcp(inputs, actor, db):
                                row = gcp_mutations.operation(db, actor, workspace_id, project_id, inputs.operation_id)
                                if row.instance_id != gcp_id or json.loads(row.payload_json).get("conversation_id") != cloud_conversation_id:
                                    raise ConnectorDenied("GCP receipt is unavailable in this conversation.")
                                evidence = gcp_mutations.details(row)["receipt"]
                                return {"status": "ok", "result": GcpMutationSummary(
                                    operation_id=row.id, status=row.status, observed_state=evidence.get("observed_state"),
                                    attribution=evidence.get("attribution"),
                                ).model_dump(mode="json")}

                            def gcp_mutation_available():
                                return available(lambda actor, db: membership(db, actor, workspace_id).role == "owner"
                                                 and gcp_available(actor, db, GCP_STOP))

                            offers[GCP_RECEIPT] = ConnectorOffer(
                                connector_registry.operation(GCP_CLOUD, "1.0.0", GCP_RECEIPT), scoped_read(receipt_gcp),
                                gcp_mutation_available, instance_id=gcp_id, normalized=True, tool_key=gcp_id,
                            )
                            if proposal_mode in {"plan", "execute", "autopilot"}:
                                offers[GCP_PREPARE] = ConnectorOffer(
                                    connector_registry.operation(GCP_CLOUD, "1.0.0", GCP_PREPARE),
                                    scoped_read(prepare_gcp), gcp_mutation_available, instance_id=gcp_id, normalized=True,
                                    tool_key=gcp_id,
                                )
                if kube_adapter is not None:
                    actor = current_session(db)
                    kube_ids = connection_candidates(db, actor, KUBE_PROVIDER, kube_connection_id)
                    if len(kube_ids) == 1:
                        kube_id = kube_ids[0]

                        def kube_available(actor, db, capability):
                            _row, connection = kube_connection(db, actor, workspace_id, project_id, kube_id,
                                                               connected=True, for_execution=True)
                            actor_role = membership(db, actor, workspace_id).role
                            rows = db.scalars(select(ResourceGrantRecord).where(
                                ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
                                ResourceGrantRecord.connection_id == kube_id, ResourceGrantRecord.actor_id == actor.user_id,
                                ResourceGrantRecord.status == "ACTIVE",
                            ))
                            return any(check_resource_authority(db,
                                actor_id=actor.user_id, actor_role=actor_role, workspace_id=workspace_id,
                                connection=connection, grant=ResourceGrantView.model_validate_json(row.grant_json),
                                operation_id=capability,
                            )[0] for row in rows)

                        def kube_read(inputs, actor, db, capability):
                            if KUBE_READS[kube_resource_kind(inputs.resource_path)] != capability:
                                raise ConnectorDenied("Kubernetes resource type does not match this operation.")
                            receipt = inspect_kube_resource(db, actor, workspace_id, project_id, kube_id, inputs)
                            return {"status": "ok", "operation_id": receipt["operation_id"],
                                    "result": receipt["evidence"].model_dump(mode="json")}

                        for capability in KUBE_READS.values():
                            def execute_kube(inputs, actor, db, capability=capability):
                                return kube_read(inputs, actor, db, capability)

                            def check_kube(actor, db, capability=capability):
                                return kube_available(actor, db, capability)

                            offers[capability] = ConnectorOffer(
                                connector_registry.operation(KUBE_PROVIDER, "1.0.0", capability),
                                scoped_read(execute_kube), lambda check=check_kube: available(check),
                                instance_id=kube_id, normalized=True, tool_key=kube_id,
                            )
                        if kube_mutations is not None and cloud_conversation_id:
                            def prepare_kube(inputs, actor, db):
                                result = kube_mutations.prepare(
                                    db, actor, workspace_id, project_id, kube_id, inputs, cloud_conversation_id,
                                )
                                return KubeMutationSummary(operation_id=result["operation_id"],
                                                           status=result["status"]).model_dump(mode="json")

                            def receipt_kube(inputs, actor, db):
                                row = kube_mutations.operation(db, actor, workspace_id, project_id, inputs.operation_id)
                                if row.instance_id != kube_id or json.loads(row.payload_json).get("conversation_id") != cloud_conversation_id:
                                    raise ConnectorDenied("Kubernetes receipt is unavailable in this conversation.")
                                evidence = kube_mutations.details(row)["receipt"]
                                return {"status": "ok", "result": KubeMutationSummary(
                                    operation_id=row.id, status=row.status, observed_marker=evidence.get("observed_marker"),
                                    observed_generation=evidence.get("observed_generation"),
                                    attribution=evidence.get("attribution"),
                                ).model_dump(mode="json")}

                            def kube_mutation_available():
                                return available(lambda actor, db: membership(db, actor, workspace_id).role == "owner"
                                                 and kube_available(actor, db, KUBE_RESTART))

                            offers[KUBE_RECEIPT] = ConnectorOffer(
                                connector_registry.operation(KUBE_PROVIDER, "1.0.0", KUBE_RECEIPT), scoped_read(receipt_kube),
                                kube_mutation_available, instance_id=kube_id, normalized=True, tool_key=kube_id,
                            )
                            if proposal_mode in {"plan", "execute", "autopilot"}:
                                offers[KUBE_PREPARE] = ConnectorOffer(
                                    connector_registry.operation(KUBE_PROVIDER, "1.0.0", KUBE_PREPARE),
                                    scoped_read(prepare_kube), kube_mutation_available, instance_id=kube_id, normalized=True,
                                    tool_key=kube_id,
                                )
                if mage_adapter is not None:
                    actor = current_session(db)
                    mage_ids = connection_candidates(db, actor, "mage")
                    if len(mage_ids) == 1:
                        mage_id = mage_ids[0]

                        def mage_connected(actor, db):
                            try:
                                _row, view, _identity = mage_connection(db, actor, workspace_id, project_id, mage_id,
                                                                       for_execution=True)
                            except HTTPException:
                                return False
                            return view.status == "CONNECTED"

                        def mage_capability_available(actor, db, capability):
                            if not mage_connected(actor, db):
                                return False
                            control = workspace_control(db, workspace_id)
                            actor_role = membership(db, actor, workspace_id).role
                            rows = db.scalars(select(ResourceGrantRecord).where(
                                ResourceGrantRecord.workspace_id == workspace_id,
                                ResourceGrantRecord.project_id == project_id,
                                ResourceGrantRecord.connection_id == mage_id,
                                ResourceGrantRecord.actor_id == actor.user_id,
                                ResourceGrantRecord.status == "ACTIVE",
                            ))
                            _row, view, _identity = mage_connection(db, actor, workspace_id, project_id, mage_id,
                                                                    for_execution=True)
                            return any(check_resource_authority(db,
                                actor_id=actor.user_id, actor_role=actor_role, workspace_id=workspace_id,
                                connection=view, grant=ResourceGrantView.model_validate_json(grow.grant_json),
                                operation_id=capability, kill_switch_state=control["kill_switch_state"],
                            )[0] for grow in rows)

                        def mage_read(inputs, actor, db, capability):
                            if capability == LIST_PIPELINES:
                                _row, _view, identity = mage_connection(db, actor, workspace_id, project_id, mage_id,
                                                                       for_execution=True)
                                all_pipelines = mage_adapter.list_pipelines(mage_id, identity)
                                granted = set(db.scalars(select(ResourceGrantRecord.resource_id).where(
                                    ResourceGrantRecord.workspace_id == workspace_id,
                                    ResourceGrantRecord.project_id == project_id,
                                    ResourceGrantRecord.connection_id == mage_id,
                                    ResourceGrantRecord.actor_id == actor.user_id,
                                    ResourceGrantRecord.status == "ACTIVE",
                                )))
                                evidence = tuple(p for p in all_pipelines if p.uuid in granted)
                            else:
                                _view, identity = mage_grant_scope(
                                    db, actor, workspace_id, project_id, mage_id, inputs.pipeline_uuid, capability,
                                    for_execution=True,
                                )
                                if capability == INSPECT_PIPELINE:
                                    evidence = (mage_adapter.inspect_pipeline(mage_id, identity, inputs.pipeline_uuid),)
                                else:
                                    evidence = mage_adapter.pipeline_runs(mage_id, identity, inputs.pipeline_uuid)
                            return {"status": "ok", "result": [e.model_dump(mode="json") for e in evidence]}

                        offers[LIST_PIPELINES] = ConnectorOffer(
                            connector_registry.operation("mage", "1.0.0", LIST_PIPELINES),
                            scoped_read(lambda inputs, actor, db: mage_read(inputs, actor, db, LIST_PIPELINES)),
                            lambda: available(mage_connected), instance_id=mage_id, normalized=True, tool_key=mage_id,
                        )
                        for capability in (INSPECT_PIPELINE, LIST_RUNS):
                            def check_mage(actor, db, capability=capability):
                                return mage_capability_available(actor, db, capability)

                            def execute_mage(inputs, actor, db, capability=capability):
                                return mage_read(inputs, actor, db, capability)

                            offers[capability] = ConnectorOffer(
                                connector_registry.operation("mage", "1.0.0", capability),
                                scoped_read(execute_mage), lambda check=check_mage: available(check),
                                instance_id=mage_id, normalized=True, tool_key=mage_id,
                            )
                if local_deployment is not None:
                    def compose_operational(inputs, actor, db):
                        from pathlib import Path as _Path
                        source_dir = str(_Path("lab/sample-app").resolve())
                        record = compose_operational_workflow(
                            workflow_id=identifier(), workspace_id=workspace_id, project_id=project_id,
                            source_dir=source_dir, constraints=inputs.constraints, now=now(),
                            working_dir=source_dir, port=inputs.port,
                        )
                        return record.model_dump(mode="json")

                    def prepare_local(inputs, actor, db):
                        return local_deployment.prepare(db, actor, workspace_id, project_id, inputs)

                    def receipt_local(inputs, actor, db):
                        row = local_deployment.operation(db, actor, workspace_id, project_id, inputs.operation_id)
                        return local_deployment.details(row)

                    def cleanup_local(inputs, actor, db):
                        return local_deployment.cleanup(db, actor, workspace_id, project_id, inputs.operation_id)

                    def operational_available():
                        return available(lambda actor, db: bool(membership(db, actor, workspace_id)))

                    if "operational" in excluded:
                        excluded_connector_ids.add(OPERATIONAL_PROVIDER)
                    else:
                        offers[OPERATIONAL_COMPOSE] = ConnectorOffer(
                            connector_registry.operation(OPERATIONAL_PROVIDER, "1.0.0", OPERATIONAL_COMPOSE),
                            scoped_read(compose_operational), operational_available, instance_id=workspace_id, normalized=True,
                            tool_key="operational",
                        )
                        offers[OPERATIONAL_PREPARE] = ConnectorOffer(
                            connector_registry.operation(OPERATIONAL_PROVIDER, "1.0.0", OPERATIONAL_PREPARE),
                            scoped_read(prepare_local), operational_available, instance_id=workspace_id, normalized=True,
                            tool_key="operational",
                        )
                        offers[OPERATIONAL_RECEIPT] = ConnectorOffer(
                            connector_registry.operation(OPERATIONAL_PROVIDER, "1.0.0", OPERATIONAL_RECEIPT),
                            scoped_read(receipt_local), operational_available, instance_id=workspace_id, normalized=True,
                            tool_key="operational",
                        )
                        offers[OPERATIONAL_CLEANUP] = ConnectorOffer(
                            connector_registry.operation(OPERATIONAL_PROVIDER, "1.0.0", OPERATIONAL_CLEANUP),
                            scoped_read(cleanup_local), operational_available, instance_id=workspace_id, normalized=True,
                            tool_key="operational",
                        )
                if app.state.aws_read_adapter is not None:
                    actor = current_session(db)
                    candidates = connection_candidates(db, actor, "aws", aws_connection_id)
                    if len(candidates) == 1:
                        aws_id = candidates[0]

                        def aws_available(actor, db, kind):
                            _, connection = aws_connection(db, actor, workspace_id, project_id, aws_id,
                                                          connected=True, for_execution=True)
                            return db.scalar(select(ResourceGrantRecord.id).where(
                                ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
                                ResourceGrantRecord.connection_id == aws_id, ResourceGrantRecord.status == "ACTIVE",
                                ResourceGrantRecord.actor_id == actor.user_id,
                                ResourceGrantRecord.resource_id.startswith(aws_resource_prefix(connection.aws_role, kind)),
                            ).limit(1)) is not None

                        def read_aws(inputs, actor, db, kind):
                            resource_id = inputs.vpc_id if kind == "vpc" else inputs.resource_id
                            receipt = inspect_aws_resource(
                                db, actor, workspace_id, project_id, aws_id, kind, resource_id, inputs,
                            )
                            return {"status": "ok", "operation_id": receipt["operation_id"],
                                    "result": receipt["evidence"].model_dump(mode="json")}

                        for kind, capability in AWS_READ_CAPABILITIES.items():
                            def execute(inputs, actor, db, kind=kind):
                                return read_aws(inputs, actor, db, kind)

                            def check(actor, db, kind=kind):
                                return aws_available(actor, db, kind)

                            offers[capability] = ConnectorOffer(
                                connector_registry.operation("aws", "1.0.0", capability), scoped_read(execute),
                                lambda check=check: available(check), instance_id=aws_id, normalized=True, tool_key=aws_id,
                            )
                        if cloud_authority is not None and cloud_conversation_id:
                            def cloud_available(actor, db):
                                _, connection = aws_connection(db, actor, workspace_id, project_id, aws_id, connected=True)
                                return any(
                                    STOP_INSTANCE in ResourceGrantView.model_validate_json(row.grant_json).permitted_operations
                                    for row in db.scalars(select(ResourceGrantRecord).where(
                                        ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
                                        ResourceGrantRecord.connection_id == aws_id, ResourceGrantRecord.status == "ACTIVE",
                                        ResourceGrantRecord.actor_id == actor.user_id,
                                        ResourceGrantRecord.resource_id.startswith(aws_resource_prefix(connection.aws_role, "instance")),
                                    ))
                                )

                            def propose_stop(inputs, actor, db):
                                proposal = prepare_stop_operation(
                                    db, actor, workspace_id, project_id, aws_id, inputs, conversation_id=cloud_conversation_id,
                                )
                                return summarize_cloud_stop(proposal).model_dump(mode="json")

                            def read_stop(inputs, actor, db):
                                return {"status": "ok", "result": summarize_cloud_stop(
                                    get_conversation_cloud_stop(db, actor, workspace_id, project_id, aws_id,
                                                                cloud_conversation_id, inputs.operation_id),
                                ).model_dump(mode="json")}

                            offers[STOP_RECEIPT] = ConnectorOffer(
                                connector_registry.operation("aws", "1.0.0", STOP_RECEIPT), scoped_read(read_stop),
                                lambda: available(cloud_available), instance_id=aws_id, normalized=True, tool_key=aws_id,
                            )
                            if proposal_mode in {"plan", "execute", "autopilot"}:
                                offers[PREPARE_STOP] = ConnectorOffer(
                                    connector_registry.operation("aws", "1.0.0", PREPARE_STOP), scoped_read(propose_stop),
                                    lambda: available(cloud_available), instance_id=aws_id, normalized=True, tool_key=aws_id,
                                )
                device_id = project_device(db, workspace_id, project_id)
                if device_id and ({f"device:{device_id}", device_id, "local-agent"} & excluded):
                    excluded_connector_ids.add(local_agent_connector.CONNECTOR_ID)
                elif device_id:
                    def check_device(_actor, db):
                        return project_device(db, workspace_id, project_id) == device_id

                    def read_device(inputs, actor, db):
                        if not check_device(actor, db):
                            raise ConnectorDenied("Project device consent is unavailable.")
                        return read_device_connector(
                            workspace_id, device_id, actor, db, include_capabilities=inputs.include_capabilities,
                            revalidate_project=lambda: check_device(actor, db),
                        )

                    operation = connector_registry.operation(
                        local_agent_connector.CONNECTOR_ID, local_agent_connector.VERSION, local_agent_connector.CAPABILITY_ID,
                    )
                    offers[local_agent_connector.CAPABILITY_ID] = ConnectorOffer(
                        operation, scoped_read(read_device), lambda: available(check_device), instance_id=device_id,
                        tool_key=f"device:{device_id}",
                    )
                patch_device = project_device(db, workspace_id, project_id, permission="WRITE_EXECUTION_WORKSPACE")
                if patch_device and ({f"device:{patch_device}", patch_device, "local-agent"} & excluded):
                    excluded_connector_ids.add(local_agent_connector.CONNECTOR_ID)
                elif patch_device:
                    def check_patch(actor, db):
                        control = workspace_control(db, workspace_id)
                        return (membership(db, actor, workspace_id).role == "owner"
                                and control["kill_switch_state"] == "normal"
                                and control["max_autonomy"] in {"L2", "L3", "L4"}
                                and project_device(db, workspace_id, project_id, "WRITE_EXECUTION_WORKSPACE") == patch_device)

                    def propose_patch(inputs, actor, db):
                        result = invoke_sdk_patch(workspace_id, ProjectConnectorInvoke(
                            connector_id=local_agent_connector.CONNECTOR_ID, instance_id=patch_device, project_id=project_id,
                            capability_id=PATCH_CAPABILITY, arguments=inputs.model_dump(), mode=proposal_mode,
                        ), actor, db)
                        if on_patch is not None:
                            on_patch(result.operation_id)
                        return result

                    if available(check_patch):
                        patch = connector_registry.operation(local_agent_connector.CONNECTOR_ID, local_agent_connector.VERSION,
                                                             PATCH_CAPABILITY)
                        offers[PATCH_CAPABILITY] = ConnectorOffer(
                            patch, scoped_read(propose_patch), lambda: available(check_patch), instance_id=patch_device,
                            normalized=True, tool_key=f"device:{patch_device}",
                        )
        def excluded_offer(candidate):
            contract = candidate.operation.contract
            return bool({candidate.tool_key, contract.connector_id, contract.capability_id} & excluded)

        kept = {}
        for capability, candidate in offers.items():
            if excluded_offer(candidate):
                excluded_connector_ids.add(candidate.operation.contract.connector_id)
            else:
                kept[capability] = candidate
        # Only withhold a generic connector capability when no included
        # connection of that connector remains available.
        remaining_connectors = {candidate.operation.contract.connector_id for candidate in kept.values()}
        return kept, excluded_connector_ids - remaining_connectors

    def project_device(db, workspace_id, project_id, permission="READ_PROJECT"):
        grants = db.execute(select(LocalDirectoryGrant.device_id, LocalDirectoryGrant.allowed_ops_json)
                            .join(EnrolledDevice, EnrolledDevice.id == LocalDirectoryGrant.device_id).where(
            LocalDirectoryGrant.workspace_id == workspace_id, LocalDirectoryGrant.project_id == project_id,
            ~LocalDirectoryGrant.revoked, LocalDirectoryGrant.expires_at > now(),
            EnrolledDevice.workspace_id == workspace_id, EnrolledDevice.status != "revoked",
            EnrolledDevice.session_expires_at > now(),
        ))
        candidates = {device_id for device_id, operations in grants if permission in json.loads(operations)}
        return next(iter(candidates)) if len(candidates) == 1 else None

    def bind_project_offer(offers, operation, connector_id, instance_id, workspace_id, project_id, scoped_read, available,
                           on_receipt):
        capability = operation.contract.capability_id

        def execute(inputs, actor, db):
            receipt = invoke_project_read(workspace_id, ProjectConnectorInvoke(
                connector_id=connector_id, instance_id=instance_id, project_id=project_id, capability_id=capability,
                arguments=inputs.model_dump(),
            ), actor, db)
            if on_receipt is not None:
                on_receipt(receipt.operation_id)
            return receipt

        def checks(_actor, db):
            project_read_authority(db, workspace_id, project_id, connector_id, instance_id, resolve_secret=False)
            return True

        offers[capability] = ConnectorOffer(operation, scoped_read(execute), lambda: available(checks),
                                            instance_id=instance_id, normalized=True, tool_key=connector_id)

    @router.get("/workspaces/{workspace_id}/connectors/catalog")
    def connector_catalog(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return connector_registry.list_definitions()

    def github_instance(db, workspace_id, repository_id, owner_id):
        return db.scalar(select(ConnectorInstance).where(
            ConnectorInstance.workspace_id == workspace_id,
            ConnectorInstance.connector_id == github_connector.CONNECTOR_ID,
            ConnectorInstance.repository_id == repository_id,
            ConnectorInstance.owner_id == owner_id,
        ))

    def connector_matches_grant(instance, repo):
        return (not repo.revoked and instance.installation_id == repo.installation_id
                and instance.connector_version == github_connector.VERSION)

    def describe_github_instance(instance, repo, *, halted=False):
        if instance.revoked_at is not None:
            status = "revoked"
        elif connector_matches_grant(instance, repo):
            status = "active"
        else:
            status = "reconnect_required"
        can_read = status == "active" and bool(repo.commit) and not repo.needs_index and not halted
        return {
            "id": instance.id,
            "connector_id": instance.connector_id,
            "connector_version": instance.connector_version,
            "repository_id": instance.repository_id,
            "repository_name": repo.name,
            "status": status,
            "capabilities": [github_connector.CAPABILITY_ID] if can_read else [],
            "created_at": instance.created_at,
            "last_verified_at": instance.last_verified_at,
            "last_success_at": instance.last_success_at,
            "revoked_at": instance.revoked_at,
        }

    def update_github_instance(db, instance, **values):
        updated = db.execute(update(ConnectorInstance).where(
            ConnectorInstance.id == instance.id, ConnectorInstance.revision == instance.revision,
        ).values(**values))
        if not updated.rowcount:
            raise HTTPException(409, "Connector state changed. Reload and retry.")

    @router.get("/workspaces/{workspace_id}/connectors/instances")
    def list_connector_instances(workspace_id: str, include_all: bool = False, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        control = workspace_control(db, workspace_id)
        halted = control["kill_switch_state"] == "emergency_halt"
        rows = db.execute(select(ConnectorInstance, Repository).join(
            Repository, (Repository.id == ConnectorInstance.repository_id)
            & (Repository.workspace_id == ConnectorInstance.workspace_id),
        ).where(
            ConnectorInstance.workspace_id == workspace_id,
            ConnectorInstance.owner_id == session.user_id,
            Repository.connected_by == session.user_id,
        ).order_by(Repository.name, ConnectorInstance.id))
        github_rows = [describe_github_instance(instance, repo, halted=halted) for instance, repo in rows]
        if not include_all:
            return github_rows
        instances = [ConnectionView(
            id=row["id"], connector_id=row["connector_id"], connector_version=row["connector_version"],
            target_kind="repository", target_id=row["repository_id"], label=row["repository_name"],
            status=row["status"], capabilities=tuple(row["capabilities"]), last_verified_at=row["last_verified_at"],
            availability="blocked" if halted or row["status"] == "revoked"
            else "available" if row["capabilities"] else "verification_required",
        ) for row in github_rows]
        instances.append(describe_knowledge_instance(db, workspace_id, halted))
        grants = db.execute(select(LocalDirectoryGrant.device_id, LocalDirectoryGrant.allowed_ops_json,
                                   LocalDirectoryGrant.project_id).where(
            LocalDirectoryGrant.workspace_id == workspace_id, ~LocalDirectoryGrant.revoked,
            LocalDirectoryGrant.expires_at > now(),
        ))
        read_devices = set()
        write_devices = set()
        for device_id, allowed, project_id in grants:
            permissions = json.loads(allowed)
            if "READ_PROJECT" in permissions:
                read_devices.add(device_id)
            if project_id and "WRITE_EXECUTION_WORKSPACE" in permissions:
                write_devices.add(device_id)
        patch_enabled = (member.role == "owner" and control["kill_switch_state"] == "normal"
                         and control["max_autonomy"] in {"L2", "L3", "L4"})
        devices = db.scalars(select(EnrolledDevice).where(EnrolledDevice.workspace_id == workspace_id)
                             .order_by(EnrolledDevice.display_name, EnrolledDevice.id))
        instances.extend(describe_device_instance(device, device.id in read_devices, halted,
                                                   patch_enabled and device.id in write_devices) for device in devices)
        project_rows = db.scalars(select(WorkspaceConnectorSetting).where(
            WorkspaceConnectorSetting.workspace_id == workspace_id,
            WorkspaceConnectorSetting.project_id.is_not(None),
        ).order_by(WorkspaceConnectorSetting.connector_id))
        instances.extend(describe_project_connection(db, row, halted) for row in project_rows
                         if connector_registry.project_adapter(row.connector_id) is not None)
        return instances

    def resolve_connector_instance(workspace_id, connector_id, target_id, session, db):
        for instance in list_connector_instances(workspace_id, True, session, db):
            if instance.connector_id == connector_id and instance.target_id == target_id:
                return instance
        raise HTTPException(404, "Connector instance not found.")

    @router.get("/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}")
    def get_connector_instance(workspace_id: str, connector_id: str, target_id: str,
                               session=Depends(auth), db=Depends(get_db)) -> ConnectionView:
        return resolve_connector_instance(workspace_id, connector_id, target_id, session, db)

    @router.get("/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}/health")
    def check_connector_health(workspace_id: str, connector_id: str, target_id: str, session=Depends(auth),
                               db=Depends(get_db)) -> ConnectorHealth:
        instance = resolve_connector_instance(workspace_id, connector_id, target_id, session, db)
        control = workspace_control(db, workspace_id)
        source_before = health_project_source(db, instance)
        key = (session.id, workspace_id, instance.id, instance.status, instance.capabilities,
               source_before,
               instance.last_verified_at if connector_id == local_agent_connector.CONNECTOR_ID else None,
               bool(instance.last_verified_at and now() - instance.last_verified_at <= 120)
               if connector_id == local_agent_connector.CONNECTOR_ID else None,
               control["kill_switch_state"])
        cached = connector_health_cache.get(key)
        if cached and now() < cached.fresh_until:
            return cached
        environment = "provider" if connector_id == github_connector.CONNECTOR_ID else "control_plane"
        try:
            state = observe_connector_health(db, workspace_id, connector_id, target_id, instance, session, control)
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            state = "UNAVAILABLE"
        except HTTPException as exc:
            state = "REVOKED" if exc.status_code == 404 else "AUTHENTICATION_REQUIRED" if exc.status_code in {401, 403} else "UNAVAILABLE"
        latest = resolve_connector_instance(workspace_id, connector_id, target_id, session, db)
        if ((latest.id, latest.status, latest.capabilities) != (instance.id, instance.status, instance.capabilities)
                or health_project_source(db, latest) != source_before):
            instance = latest
            state = "REVOKED" if latest.status == "revoked" else "STALE"
        ts = now()
        evidence = identifier()
        result = ConnectorHealth(
            instance_id=instance.id, connector_version=instance.connector_version, checked_at=ts,
            last_success_at=ts if state == "CONNECTED" else cached.last_success_at if cached else None,
            fresh_until=ts + (60 if state == "RATE_LIMITED" else 30), state=state,
            error_category=None if state == "CONNECTED" else state.lower(),
            retryable=state in {"RATE_LIMITED", "UNAVAILABLE", "STALE"},
            capabilities=instance.capabilities if state == "CONNECTED" else (),
            environment=environment, evidence=evidence,
        )
        record_audit(db, workspace_id, session.user_id, "connector.health", evidence, "allow", f"{connector_id}:{state}")
        db.commit()
        if len(connector_health_cache) >= 256:
            connector_health_cache.pop(next(iter(connector_health_cache)), None)
        connector_health_cache[key] = result
        return result

    def health_project_source(db, instance):
        if instance.target_kind == "project":
            project = db.get(Project, instance.target_id, populate_existing=True)
            return project.active_source_id if project else None
        return None

    def observe_connector_health(db, workspace_id, connector_id, target_id, instance, session, control):
        if instance.status == "revoked":
            return "REVOKED"
        if control["kill_switch_state"] == "emergency_halt":
            return "UNAVAILABLE"
        if connector_id == local_agent_connector.CONNECTOR_ID:
            if instance.status == "reconnect_required":
                return "AUTHENTICATION_REQUIRED"
            device = current_connector_device(db, workspace_id, target_id)
            return "CONNECTED" if device.last_seen_at and now() - device.last_seen_at <= 120 else "STALE"
        if instance.status == "reconnect_required":
            return "STALE"
        if connector_id == github_connector.CONNECTOR_ID:
            repo = repository(db, session, workspace_id, target_id)
            try:
                token = github_user_token(session, db, workspace_id)
            except HTTPException as error:
                if error.status_code != 409:
                    raise
                return "AUTHENTICATION_REQUIRED"
            return github.probe_repository_grant(repo.installation_id, repo.github_id, token)
        if connector_id == knowledge_connector.CONNECTOR_ID:
            read_knowledge_connector(workspace_id, "technology", session, db, 1)
            return "CONNECTED"
        adapter, context = project_read_authority(db, workspace_id, target_id, connector_id, instance.id)
        return "CONNECTED" if adapter.health_check is None or adapter.health_check(context) else "DEGRADED"

    @router.post("/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}/{action}")
    def change_connector_instance(workspace_id: str, connector_id: str, target_id: str,
                                  action: Literal["connect", "revoke"], configuration: dict | None = None, session=Depends(auth),
                                  db=Depends(get_db)) -> ConnectionView:
        membership(db, session, workspace_id, owner=True)
        if connector_id == github_connector.CONNECTOR_ID:
            change = connect_github_instance if action == "connect" else revoke_github_instance
            change(workspace_id, target_id, session, db)
        elif connector_id == knowledge_connector.CONNECTOR_ID and target_id == workspace_id:
            return update_knowledge_instance(workspace_id, action, session, db)
        elif connector_id == local_agent_connector.CONNECTOR_ID:
            resolve_connector_instance(workspace_id, connector_id, target_id, session, db)
            if action == "connect":
                raise HTTPException(409, "Local Agent connection requires device enrollment.")
            revoke_device(workspace_id, target_id, session, db)
        elif adapter := connector_registry.project_adapter(connector_id):
            return change_project_connection(db, session, workspace_id, target_id, adapter, action, configuration)
        else:
            raise HTTPException(404, "Connector target not found.")
        return resolve_connector_instance(workspace_id, connector_id, target_id, session, db)

    def project_instance_id(row):
        return plans.fingerprint(plans.canonical([row.workspace_id, row.connector_id, row.project_id, row.revision]))[:32]

    def credential_ref(workspace_id, project_id, adapter):
        definition = adapter.definition
        return "mvo-cred-" + plans.fingerprint(plans.canonical([
            workspace_id, project_id, definition.connector_id, definition.provider, "project:read",
        ]))[:32]

    def credential_storage_key(adapter, reference):
        return f"connector:{adapter.definition.provider}:{reference}"

    def project_credential(db, workspace_id, project_id, adapter, configuration, *, resolve_secret=True):
        if not adapter.requires_credential:
            return None
        expected = credential_ref(workspace_id, project_id, adapter)
        if configuration.credential_ref != expected:
            raise HTTPException(403, "Credential is outside the connector scope.")
        row = db.get(WorkspaceProviderKey, (workspace_id, credential_storage_key(adapter, expected)), populate_existing=True)
        if not row:
            raise HTTPException(403, "Connector credential is required.")
        if not resolve_secret:
            return None
        try:
            return unseal(row.ciphertext)
        except (InvalidToken, ValueError):
            raise HTTPException(403, "Connector credential could not be resolved.") from None

    @router.put("/workspaces/{workspace_id}/connectors/credentials/{connector_id}/{project_id}")
    def update_connector_credential(workspace_id: str, connector_id: str, project_id: str, body: ConnectorCredentialInput,
                                    session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        adapter = connector_registry.project_adapter(connector_id)
        if not adapter or not adapter.requires_credential:
            raise HTTPException(404, "Connector does not accept a workspace credential.")
        reference = credential_ref(workspace_id, project_id, adapter)
        provider_key = credential_storage_key(adapter, reference)
        if body.secret is None:
            db.execute(delete(WorkspaceProviderKey).where(
                WorkspaceProviderKey.workspace_id == workspace_id, WorkspaceProviderKey.provider == provider_key,
            ))
        else:
            enforce_control(db, workspace_id, mutating=True)
            db.merge(WorkspaceProviderKey(workspace_id=workspace_id, provider=provider_key,
                                          ciphertext=seal(body.secret.get_secret_value())))
        db.execute(update(WorkspaceConnectorSetting).where(
            WorkspaceConnectorSetting.workspace_id == workspace_id, WorkspaceConnectorSetting.connector_id == connector_id,
            WorkspaceConnectorSetting.project_id == project_id,
        ).values(enabled=False, revision=WorkspaceConnectorSetting.revision + 1, updated_at=now()))
        record_audit(db, workspace_id, session.user_id, "connector.credential.update", project_id, "allow", connector_id)
        db.commit()
        return {"credential_ref": reference, "configured": body.secret is not None}

    def project_snapshot(db, workspace_id, project_id):
        project = project_in_workspace(db, workspace_id, project_id)
        db.refresh(project)
        source = db.get(ProjectSourceRecord, project.active_source_id, populate_existing=True) if project.active_source_id else None
        if (not source or source.workspace_id != workspace_id or source.project_id != project_id
                or source.stale or not source.commit_sha or len(source.snapshot_json) > 2_000_000):
            raise HTTPException(409, "An eligible current indexed project snapshot is required.")
        try:
            documents = tuple((item["path"], item["text"]) for item in json.loads(source.snapshot_json))
            if any(not isinstance(path, str) or not isinstance(content, str) for path, content in documents):
                raise ValueError("Invalid document")
        except (KeyError, TypeError, ValueError):
            raise HTTPException(409, "Stored project snapshot failed validation.") from None
        return ProjectSnapshot(source.id, source.commit_sha, source.source_type, source.provider, documents)

    def describe_project_connection(db, row, halted):
        adapter = connector_registry.project_adapter(row.connector_id)
        status = "revoked" if not row.enabled else "active"
        if row.enabled:
            try:
                valid = (row.connector_version == adapter.definition.version
                         and adapter.accepts_snapshot(project_snapshot(db, row.workspace_id, row.project_id)))
                if valid and adapter.requires_credential:
                    configuration = adapter.configuration_type.model_validate_json(row.configuration_json)
                    project_credential(db, row.workspace_id, row.project_id, adapter, configuration, resolve_secret=False)
            except (HTTPException, ValidationError):
                valid = False
            if not valid:
                status = "reconnect_required"
        eligible = status == "active" and not halted
        is_mcp = row.connector_id == mcp_manifest_connector.CONNECTOR_ID
        approval_caps = (mcp_manifest_connector.MUTATE_CAPABILITY_ID,) if eligible and is_mcp else ()
        perms = ("project:read", "project:write") if eligible and is_mcp else (("project:read",) if eligible else ())
        return ConnectionView(
            id=project_instance_id(row), connector_id=row.connector_id, connector_version=row.connector_version,
            target_kind="project", target_id=row.project_id, label=adapter.definition.name, status=status,
            availability="available" if eligible else "blocked" if halted or status == "revoked" else "verification_required",
            capabilities=tuple(op.contract.capability_id for op in adapter.operations) if eligible else (),
            permissions=perms, maturity=adapter.definition.maturity, updated_at=row.updated_at,
            credential_required=adapter.requires_credential,
            approval_required_capabilities=approval_caps,
        )

    def change_project_connection(db, session, workspace_id, project_id, adapter, action, configuration):
        project_in_workspace(db, workspace_id, project_id)
        definition = adapter.definition
        key = (workspace_id, definition.connector_id)
        row = db.get(WorkspaceConnectorSetting, key, populate_existing=True)
        if row and row.project_id != project_id:
            raise HTTPException(409, "This connector already has a different project target in the workspace.")
        enabled = action == "connect"
        if enabled:
            enforce_control(db, workspace_id, mutating=True)
            data = configuration if configuration is not None else json.loads(row.configuration_json) if row else {}
            try:
                validated = adapter.configuration_type.model_validate(data)
                configuration_json = validated.model_dump_json()
            except ValidationError:
                raise HTTPException(422, "Connector configuration does not match its manifest.") from None
            snapshot = project_snapshot(db, workspace_id, project_id)
            if not adapter.accepts_snapshot(snapshot):
                raise HTTPException(409, "Project snapshot does not support this connector.")
            credential = project_credential(db, workspace_id, project_id, adapter, validated)
            if adapter.health_check and not adapter.health_check(ProjectReadContext(snapshot, validated, credential)):
                raise HTTPException(403, "Connector could not verify the reviewed configuration.")
        elif row is None:
            raise HTTPException(404, "Connector instance not found.")
        else:
            configuration_json = row.configuration_json
        if row and row.enabled == enabled and row.connector_version == definition.version and row.configuration_json == configuration_json:
            return describe_project_connection(db, row, workspace_control(db, workspace_id)["kill_switch_state"] == "emergency_halt")
        values = dict(configuration_json=configuration_json, connector_version=definition.version, enabled=enabled, updated_at=now())
        try:
            if row:
                changed = db.execute(update(WorkspaceConnectorSetting).where(
                    WorkspaceConnectorSetting.workspace_id == workspace_id,
                    WorkspaceConnectorSetting.connector_id == definition.connector_id,
                    WorkspaceConnectorSetting.revision == row.revision,
                ).values(**values, revision=row.revision + 1))
                if not changed.rowcount:
                    raise HTTPException(409, "Connector state changed. Reload and retry.")
            else:
                db.add(WorkspaceConnectorSetting(workspace_id=workspace_id, connector_id=definition.connector_id,
                                                 project_id=project_id, **values))
            record_audit(db, workspace_id, session.user_id, f"connector.project.{action}", project_id, "allow", definition.connector_id)
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Connector state changed. Reload and retry.") from None
        return describe_project_connection(db, db.get(WorkspaceConnectorSetting, key, populate_existing=True),
                                           workspace_control(db, workspace_id)["kill_switch_state"] == "emergency_halt")

    def project_read_authority(db, workspace_id, project_id, connector_id, instance_id, *, resolve_secret=True):
        adapter = connector_registry.project_adapter(connector_id)
        row = db.get(WorkspaceConnectorSetting, (workspace_id, connector_id), populate_existing=True)
        if (adapter is None or row is None or row.project_id != project_id or not row.enabled
                or row.connector_version != adapter.definition.version or instance_id != project_instance_id(row)):
            raise HTTPException(404, "Authorized connector instance not found.")
        snapshot = project_snapshot(db, workspace_id, project_id)
        if not adapter.accepts_snapshot(snapshot):
            raise HTTPException(409, "Project snapshot does not support this connector.")
        try:
            configuration = adapter.configuration_type.model_validate_json(row.configuration_json)
        except (ValidationError, ValueError):
            raise HTTPException(409, "Stored connector configuration failed validation.") from None
        credential = project_credential(db, workspace_id, project_id, adapter, configuration, resolve_secret=resolve_secret)
        return adapter, ProjectReadContext(snapshot, configuration, credential)

    @router.post("/workspaces/{workspace_id}/connectors/invoke")
    def invoke_project_read(workspace_id: str, body: ProjectConnectorInvoke, session=Depends(auth), db=Depends(get_db)):
        if body.capability_id == PATCH_CAPABILITY and body.connector_id == local_agent_connector.CONNECTOR_ID:
            return invoke_sdk_patch(workspace_id, body, session, db)
        member = membership(db, session, workspace_id)
        control = enforce_control(db, workspace_id, mutating=False)
        adapter, context = project_read_authority(db, workspace_id, body.project_id, body.connector_id, body.instance_id)
        if not any(item.contract.capability_id == body.capability_id and item.contract.schema_version == body.schema_version
                   for item in adapter.operations):
            raise HTTPException(404, "Connector capability not found.")

        def revalidate():
            membership(db, session, workspace_id)
            enforce_control(db, workspace_id, mutating=False)
            _, latest = project_read_authority(db, workspace_id, body.project_id, body.connector_id, body.instance_id)
            if latest != context:
                raise HTTPException(409, "Connector snapshot changed during the read.")

        operation_id = identifier()
        start = time.monotonic()
        try:
            result = connector_gateway.read(
                body.connector_id, adapter.definition.version, body.capability_id, body.arguments,
                authority=ReadAuthority(member.role, "mercurivops.repository.read", frozenset({"project:read"}),
                                        control["kill_switch_state"]), context=context, revalidate=revalidate,
            )
        except ConnectorDenied:
            raise HTTPException(403, "Connector authorization or output policy denied the read.") from None
        except TimeoutError:
            raise HTTPException(504, "Connector read deadline exceeded.") from None
        except ValueError:
            raise HTTPException(422, "Connector request or result failed its contract.") from None
        receipt = ConnectorReadReceipt(
            operation_id=operation_id, connector_id=body.connector_id, instance_id=body.instance_id,
            capability_id=body.capability_id, schema_version=body.schema_version, workspace_id=workspace_id,
            project_id=body.project_id, result=result.model_dump(mode="json"), source_revision=context.snapshot.revision,
            evidence=(context.snapshot.source_id,), duration_ms=round((time.monotonic() - start) * 1_000, 2),
        )
        receipt_json = receipt.model_dump_json() if adapter.definition.mechanism == "mcp" else None
        detail = f"project={body.project_id}; source={context.snapshot.source_id}; revision={context.snapshot.revision}"
        if receipt_json is not None:
            detail += f"; receipt={digest(receipt_json)}"
        record_audit(db, workspace_id, session.user_id, body.capability_id, operation_id, "allow",
                     detail, receipt_json=receipt_json)
        db.commit()
        return receipt

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/connector-receipts")
    def conversation_connector_receipts(workspace_id: str, conversation_id: str, response: Response,
                                        session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        response.headers["Cache-Control"] = "no-store"
        rows = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id, AuditEvent.actor_id == session.user_id,
            AuditEvent.conversation_id == conversation.id, AuditEvent.receipt_json.is_not(None),
        ).order_by(AuditEvent.id.desc()).limit(30))
        evidence = []
        for row in rows:
            try:
                raw_json = row.receipt_json
                if not row.detail.endswith(f"; receipt={digest(raw_json)}"):
                    continue
                if '"capability_id":"mcp-reviewed-manifest.python.update"' in raw_json or '"exec_workspace_id"' in raw_json:
                    mut_ev = MCPMutationEvidence.model_validate_json(raw_json)
                    project_read_authority(db, workspace_id, conversation.project_id,
                                           mut_ev.connector_id, mut_ev.instance_id, resolve_secret=False)
                    evidence.append(mut_ev.model_dump(mode="json"))
                    continue
                receipt = ConnectorReadReceipt.model_validate_json(raw_json)
                if (receipt.workspace_id != workspace_id or receipt.project_id != conversation.project_id
                        or receipt.operation_id != row.target or receipt.capability_id != row.action):
                    continue
                _, context = project_read_authority(db, workspace_id, receipt.project_id,
                                                    receipt.connector_id, receipt.instance_id, resolve_secret=False)
                if receipt.evidence != (context.snapshot.source_id,) or receipt.source_revision != context.snapshot.revision:
                    continue
                evidence.append(receipt)
            except (HTTPException, ValidationError):
                continue
        return evidence

    exec_workspace_mgr = ExecutionWorkspaceManager()
    exec_source_hashes: dict[str, tuple[str, str]] = {}

    def describe_mcp_operation(op: ConnectorOperation, *, include_result: bool = True) -> dict:
        payload = json.loads(op.payload_json)
        res = json.loads(op.result_json or "{}") if include_result else {}
        return {
            "operation_id": op.id,
            "workspace_id": op.workspace_id,
            "project_id": op.project_id,
            "connector_id": op.connector_id,
            "instance_id": op.instance_id,
            "capability_id": op.capability_id,
            "operation_digest": op.operation_digest,
            "status": op.status,
            "approval_required": op.status == "PENDING",
            "approved": bool(payload.get("approval_id")),
            "approval_id": payload.get("approval_id"),
            "intent": payload.get("intent"),
            "result": res,
            "deadline": op.deadline,
            "created_at": op.created_at,
            "updated_at": op.updated_at,
        }

    @router.post("/workspaces/{workspace_id}/mcp/disposable-workspace")
    def create_mcp_disposable_workspace(
        workspace_id: str, body: MCPDisposableWorkspaceInput, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, body.project_id)
        enforce_control(db, workspace_id, mutating=True)
        if body.source_dir:
            src_root = Path(body.source_dir).resolve()
            if not src_root.is_dir() or not (src_root / "pyproject.toml").is_file():
                raise HTTPException(422, "source_dir must contain pyproject.toml.")
        else:
            snap = project_snapshot(db, workspace_id, body.project_id)
            raw_manifest = mcp_manifest_connector.manifest(snap)
            if not raw_manifest:
                raise HTTPException(422, "Project snapshot lacks pyproject.toml.")
            src_root = Path(exec_workspace_mgr.base_dir) / f"src_{identifier()[:10]}"
            src_root.mkdir(parents=True, exist_ok=True)
            (src_root / "pyproject.toml").write_text(raw_manifest, encoding="utf-8")
        src_sha = hashlib.sha256((src_root / "pyproject.toml").read_bytes()).hexdigest()
        ws = exec_workspace_mgr.create_workspace(str(src_root), prefer_worktree=False)
        exec_source_hashes[ws.exec_workspace_id] = (str(src_root), src_sha)
        return {
            "exec_workspace_id": ws.exec_workspace_id,
            "workspace_root": ws.workspace_root,
            "base_sha256": src_sha,
            "source_snapshot": ws.base_revision or src_sha,
        }

    @router.post("/workspaces/{workspace_id}/mcp/mutations/propose")
    def propose_mcp_mutation(
        workspace_id: str, body: MCPMutationProposeInput, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, body.project_id)
        if body.mode == "ask":
            raise HTTPException(403, "Read-only mode cannot propose an MCP mutation.")
        control = enforce_control(db, workspace_id, mutating=True)
        if control["max_autonomy"] not in {"L2", "L3", "L4"}:
            raise HTTPException(403, "Workspace autonomy blocks MCP mutation proposals.")
        if body.connector_id != mcp_manifest_connector.CONNECTOR_ID:
            raise HTTPException(404, "Reviewed MCP mutation connector not found.")
        project_read_authority(db, workspace_id, body.project_id, body.connector_id, body.instance_id)

        existing = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id,
            ConnectorOperation.idempotency_key == body.idempotency_key,
        )).first()
        if existing is not None:
            ex_intent = json.loads(existing.payload_json).get("intent", {})
            if (ex_intent.get("exec_workspace_id") != body.exec_workspace_id
                    or ex_intent.get("requires_python") != body.requires_python
                    or ex_intent.get("expected_base_sha256") != body.expected_base_sha256):
                raise HTTPException(409, "Idempotency key already bound to different MCP mutation arguments.")
            return describe_mcp_operation(existing)

        ws = exec_workspace_mgr.workspaces.get(body.exec_workspace_id)
        if not ws:
            raise HTTPException(404, "Disposable execution workspace not found.")
        try:
            ws_resolved = validate_disposable_workspace_containment(
                ws.workspace_root, exec_workspace_mgr.base_dir, ws.source_root
            )
        except ValueError as exc:
            raise HTTPException(403, str(exc)) from None
        manifest_file = ws_resolved / "pyproject.toml"
        if not manifest_file.is_file():
            raise HTTPException(422, "Disposable workspace lacks pyproject.toml.")
        raw_bytes = manifest_file.read_bytes()
        actual_base_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_base_sha != body.expected_base_sha256:
            raise HTTPException(409, "Base manifest hash changed before proposal.")
        try:
            post_bytes = compute_expected_post_bytes(raw_bytes, body.requires_python)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        expected_post_sha = hashlib.sha256(post_bytes).hexdigest()

        ts = now()
        op_id = f"mop_{identifier()[:12]}"
        t_digest = schema_digest(
            mcp_manifest_connector.MUTATE_INPUT_SCHEMA,
            mcp_manifest_connector.MUTATE_OUTPUT_SCHEMA,
        )
        intent = MCPMutationIntent(
            operation_id=op_id,
            workspace_id=workspace_id,
            project_id=body.project_id,
            actor_id=session.user_id,
            instance_id=body.instance_id,
            tool_schema_digest=t_digest,
            exec_workspace_id=body.exec_workspace_id,
            source_snapshot=exec_source_hashes.get(body.exec_workspace_id, ("", actual_base_sha))[1],
            expected_base_sha256=actual_base_sha,
            expected_post_sha256=expected_post_sha,
            requires_python=body.requires_python,
            deadline=ts + 600,
            idempotency_key=body.idempotency_key,
            sdk_mode=body.mode,
        )
        envelope = {
            "intent": intent.model_dump(mode="json"),
            "digest": intent.digest(),
            "conversation_id": body.conversation_id,
        }
        row = ConnectorOperation(
            id=op_id,
            workspace_id=workspace_id,
            project_id=body.project_id,
            connector_id=body.connector_id,
            instance_id=body.instance_id,
            capability_id=mcp_manifest_connector.MUTATE_CAPABILITY_ID,
            actor_id=session.user_id,
            operation_digest=intent.digest(),
            idempotency_key=body.idempotency_key,
            payload_json=plans.canonical(envelope),
            result_json="{}",
            status="PENDING",
            deadline=intent.deadline,
            created_at=ts,
            updated_at=ts,
        )
        db.add(row)
        record_audit(db, workspace_id, session.user_id, "mcp.mutation.propose", op_id, "allow", intent.digest(),
                     conversation_id=body.conversation_id)
        db.commit()
        return describe_mcp_operation(row)

    @router.post("/workspaces/{workspace_id}/mcp/mutations/{op_id}/approve")
    def approve_mcp_mutation(
        workspace_id: str, op_id: str, body: MCPMutationApproveInput, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        control = enforce_control(db, workspace_id, mutating=True)
        op = db.get(ConnectorOperation, op_id)
        if not op or op.workspace_id != workspace_id:
            raise HTTPException(404, "MCP mutation proposal not found.")
        envelope = json.loads(op.payload_json)
        intent = MCPMutationIntent.model_validate(envelope["intent"])
        if intent.actor_id != session.user_id or op.operation_digest != body.operation_digest:
            raise HTTPException(409, "Approval does not match this exact MCP mutation proposal.")
        if op.status != "PENDING":
            if envelope.get("approval_id"):
                return describe_mcp_operation(op)
            raise HTTPException(409, "MCP mutation proposal is no longer pending.")
        try:
            project_read_authority(db, workspace_id, op.project_id, op.connector_id, op.instance_id)
            connector_gateway.authorize_mcp_mutation(
                intent, body.operation_digest, actor_role="owner",
                permissions=frozenset({"project:read", "project:write"}), control=control, now=now(),
            )
        except ConnectorDenied as exc:
            raise HTTPException(403, str(exc)) from None
        envelope.update(approval_id=identifier(), approval_digest=body.operation_digest,
                        approver_id=session.user_id, approved_at=now())
        changed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == op.id,
            ConnectorOperation.status == "PENDING",
            ConnectorOperation.deadline > now(),
        ).values(status="QUEUED", payload_json=plans.canonical(envelope), updated_at=now()))
        if not changed.rowcount:
            db.refresh(op)
            if json.loads(op.payload_json).get("approval_id"):
                return describe_mcp_operation(op)
            raise HTTPException(409, "MCP mutation authorization changed.")
        record_audit(db, workspace_id, session.user_id, "mcp.mutation.approve", op_id, "allow", body.operation_digest,
                     conversation_id=envelope.get("conversation_id"))
        db.commit()
        db.refresh(op)
        return describe_mcp_operation(op)

    @router.post("/workspaces/{workspace_id}/mcp/mutations/{op_id}/execute")
    def execute_mcp_mutation(workspace_id: str, op_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        control = enforce_control(db, workspace_id, mutating=True)
        op = db.get(ConnectorOperation, op_id)
        if not op or op.workspace_id != workspace_id:
            raise HTTPException(404, "MCP mutation operation not found.")
        project_read_authority(db, workspace_id, op.project_id, op.connector_id, op.instance_id)
        if op.status == "SUCCEEDED":
            return describe_mcp_operation(op)
        envelope = json.loads(op.payload_json)
        approved_digest = envelope.get("approval_digest", "")
        intent = MCPMutationIntent.model_validate(envelope["intent"])
        try:
            connector_gateway.authorize_mcp_mutation(
                intent, approved_digest, actor_role="owner",
                permissions=frozenset({"project:read", "project:write"}), control=control, now=now(),
            )
        except ConnectorDenied as exc:
            raise HTTPException(403, str(exc)) from None

        claimed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == op.id,
            ConnectorOperation.status == "QUEUED",
            ConnectorOperation.deadline > now(),
        ).values(status="DISPATCHED", updated_at=now()))
        db.commit()
        if not claimed.rowcount:
            db.refresh(op)
            raise HTTPException(409, f"MCP mutation cannot be dispatched from state {op.status}.")

        ws = exec_workspace_mgr.workspaces.get(intent.exec_workspace_id)
        if not ws:
            op.status = "RECONCILIATION_REQUIRED"
            op.updated_at = now()
            db.commit()
            return describe_mcp_operation(op)

        try:
            ws_resolved = validate_disposable_workspace_containment(
                ws.workspace_root, exec_workspace_mgr.base_dir, ws.source_root
            )
            tool, _data = mutate_exchange(
                str(ws_resolved),
                intent.expected_base_sha256,
                intent.requires_python,
                op.id,
                outer_deadline=time.monotonic() + 20.0,
                kill_switch_state=control["kill_switch_state"],
            )
            tool_digest = tool.digest
        except PermissionError as exc:
            op.status = "BLOCKED"
            op.result_json = json.dumps({"error": str(exc)})
            op.updated_at = now()
            db.commit()
            raise HTTPException(423, str(exc)) from None
        except (ValueError, TimeoutError) as exc:
            op.status = "RECONCILIATION_REQUIRED"
            op.result_json = json.dumps({"error": str(exc)})
            op.updated_at = now()
            db.commit()
            return describe_mcp_operation(op)

        src_root, src_sha = exec_source_hashes.get(intent.exec_workspace_id, (None, None))
        verified = verify_disposable_manifest_effect(
            ws_resolved,
            expected_base_sha256=intent.expected_base_sha256,
            expected_post_sha256=intent.expected_post_sha256,
            expected_requires_python=intent.requires_python,
            source_root=src_root,
            expected_source_sha256=src_sha,
            expected_base_hashes=ws.base_hashes,
        )
        ev = MCPMutationEvidence(
            operation_id=op.id,
            status=verified["status"],
            instance_id=op.instance_id,
            tool_schema_digest=tool_digest,
            exec_workspace_id=intent.exec_workspace_id,
            before_sha256=intent.expected_base_sha256,
            after_sha256=verified["actual_post_sha256"] or ("0" * 64),
            requires_python=verified["actual_requires_python"],
            source_preserved=verified["source_preserved"],
            verification=verified["verification"],
        )
        op.status = verified["status"]
        op.result_json = ev.model_dump_json()
        op.updated_at = now()
        receipt_json = ev.model_dump_json()
        detail = f"project={op.project_id}; exec_ws={intent.exec_workspace_id}; receipt={digest(receipt_json)}"
        record_audit(db, workspace_id, session.user_id, op.capability_id, op.id,
                     "allow" if op.status == "SUCCEEDED" else "deny",
                     detail, conversation_id=envelope.get("conversation_id"), receipt_json=receipt_json)
        db.commit()
        db.refresh(op)
        return describe_mcp_operation(op)

    @router.post("/workspaces/{workspace_id}/mcp/mutations/{op_id}/reconcile")
    def reconcile_mcp_mutation(workspace_id: str, op_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=False)
        op = db.get(ConnectorOperation, op_id)
        if not op or op.workspace_id != workspace_id:
            raise HTTPException(404, "MCP mutation operation not found.")
        envelope = json.loads(op.payload_json)
        intent = MCPMutationIntent.model_validate(envelope["intent"])
        ws = exec_workspace_mgr.workspaces.get(intent.exec_workspace_id)
        if not ws:
            op.status = "RECONCILIATION_REQUIRED"
            op.updated_at = now()
            db.commit()
            return describe_mcp_operation(op)

        src_root, src_sha = exec_source_hashes.get(intent.exec_workspace_id, (None, None))
        verified = verify_disposable_manifest_effect(
            ws.workspace_root,
            expected_base_sha256=intent.expected_base_sha256,
            expected_post_sha256=intent.expected_post_sha256,
            expected_requires_python=intent.requires_python,
            source_root=src_root,
            expected_source_sha256=src_sha,
            expected_base_hashes=ws.base_hashes,
        )
        ev = MCPMutationEvidence(
            operation_id=op.id,
            status=verified["status"],
            instance_id=op.instance_id,
            tool_schema_digest=intent.tool_schema_digest,
            exec_workspace_id=intent.exec_workspace_id,
            before_sha256=intent.expected_base_sha256,
            after_sha256=verified["actual_post_sha256"] or ("0" * 64),
            requires_python=verified["actual_requires_python"],
            source_preserved=verified["source_preserved"],
            verification=verified["verification"],
        )
        op.status = verified["status"]
        op.result_json = ev.model_dump_json()
        op.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "mcp.mutation.reconcile", op.id,
                     "allow" if op.status == "SUCCEEDED" else "deny",
                     verified["reason"], conversation_id=envelope.get("conversation_id"))
        db.commit()
        db.refresh(op)
        return describe_mcp_operation(op)

    @router.get("/workspaces/{workspace_id}/mcp/mutations/{op_id}")
    def get_mcp_mutation(workspace_id: str, op_id: str, response: Response, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        op = db.get(ConnectorOperation, op_id)
        if not op or op.workspace_id != workspace_id:
            raise HTTPException(404, "MCP mutation operation not found.")
        response.headers["Cache-Control"] = "no-store"
        try:
            project_read_authority(db, workspace_id, op.project_id, op.connector_id, op.instance_id, resolve_secret=False)
        except HTTPException:
            return describe_mcp_operation(op, include_result=False)
        return describe_mcp_operation(op, include_result=True)

    def invoke_sdk_patch(workspace_id, body, session, db):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, body.project_id)
        if body.mode == "ask":
            raise HTTPException(403, "Read-only mode cannot propose a patch.")
        control = enforce_control(db, workspace_id, mutating=True)
        if control["max_autonomy"] not in {"L2", "L3", "L4"}:
            raise HTTPException(403, "Workspace autonomy blocks patch proposals.")
        device = current_connector_device(db, workspace_id, body.instance_id)
        try:
            patch = PatchProposal.model_validate(body.arguments)
        except ValidationError:
            raise HTTPException(422, "Invalid typed patch proposal.") from None
        target = db.get(LocalOperation, patch.workspace_operation_id)
        if not target or target.workspace_id != workspace_id or target.device_id != device.id:
            raise HTTPException(404, "Authorized execution workspace not found.")
        grant = db.get(LocalDirectoryGrant, target.grant_id, populate_existing=True) if target.grant_id else None
        if (not grant or grant.workspace_id != workspace_id or grant.device_id != device.id or grant.revoked
                or grant.project_id != body.project_id or grant.expires_at <= now()
                or "WRITE_EXECUTION_WORKSPACE" not in json.loads(grant.allowed_ops_json)):
            raise HTTPException(403, "Current project write permission is required.")
        request = DeviceOperationCreateInput(operation_type="apply_patch", grant_id=grant.id, payload=patch.model_dump())
        proposal = propose_local_patch(db, session, device, grant, request, sdk_instance_id=device.id, sdk_mode=body.mode)
        operation = get_device_operation(workspace_id, device.id, proposal["operation_id"], session, db)
        availability = {
            "PENDING": "REQUIRES_APPROVAL", "QUEUED": "AUTHORIZED_OPERATION", "DISPATCHED": "AUTHORIZED_OPERATION",
            "SUCCEEDED": "VERIFIED",
        }.get(operation["status"], operation["status"])
        return local_agent_connector.PatchReceipt(
            operation_id=proposal["operation_id"], operation_digest=proposal["operation_digest"],
            status=operation["status"], availability=availability,
            result=operation["result"].get("result"),
        )

    def knowledge_setting(db, workspace_id):
        return db.get(WorkspaceConnectorSetting, (workspace_id, knowledge_connector.CONNECTOR_ID), populate_existing=True)

    def knowledge_enabled(db, workspace_id):
        setting = knowledge_setting(db, workspace_id)
        return setting is None or (setting.enabled and setting.connector_version == knowledge_connector.VERSION)

    def describe_knowledge_instance(db, workspace_id, halted):
        setting = knowledge_setting(db, workspace_id)
        status = "active"
        if setting is not None:
            if not setting.enabled:
                status = "revoked"
            elif setting.connector_version != knowledge_connector.VERSION:
                status = "reconnect_required"
        available = status == "active" and not halted
        return ConnectionView(
            id=f"{knowledge_connector.CONNECTOR_ID}:{workspace_id}", connector_id=knowledge_connector.CONNECTOR_ID,
            connector_version=knowledge_connector.VERSION, target_kind="workspace", target_id=workspace_id,
            label="Stored knowledge search", status=status,
            availability="available" if available else "blocked" if halted or status == "revoked" else "verification_required",
            capabilities=(knowledge_connector.CAPABILITY_ID,) if available else (),
            updated_at=setting.updated_at if setting else None,
        )

    @router.post("/workspaces/{workspace_id}/connectors/knowledge/{action}")
    def update_knowledge_instance(workspace_id: str, action: Literal["connect", "revoke"],
                                  session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enable = action == "connect"
        control = enforce_control(db, workspace_id, mutating=True) if enable else workspace_control(db, workspace_id)
        current = knowledge_setting(db, workspace_id)
        if current is None or current.enabled != enable or current.connector_version != knowledge_connector.VERSION:
            try:
                db.merge(WorkspaceConnectorSetting(
                    workspace_id=workspace_id, connector_id=knowledge_connector.CONNECTOR_ID,
                    connector_version=knowledge_connector.VERSION, enabled=enable, updated_at=now(),
                ))
                record_audit(db, workspace_id, session.user_id, f"connector.knowledge.{action}", workspace_id,
                             "allow", "Stored knowledge search connection changed")
                db.commit()
            except IntegrityError:
                raise HTTPException(409, "Knowledge connection changed. Reload and retry.") from None
        return describe_knowledge_instance(db, workspace_id, control["kill_switch_state"] == "emergency_halt")

    @router.post("/workspaces/{workspace_id}/connectors/github/{repository_id}/connect")
    def connect_github_instance(workspace_id: str, repository_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        repo = repository(db, session, workspace_id, repository_id)
        enforce_control(db, workspace_id, mutating=True)
        instance = github_instance(db, workspace_id, repository_id, session.user_id)
        installation_id = repo.installation_id
        current_grant(github_user_token(session, db, workspace_id), repo)
        db.refresh(repo)
        if repo.revoked or repo.installation_id != installation_id or repo.connected_by != session.user_id:
            raise HTTPException(409, "Repository grant changed. Reload and retry.")
        verified_at = now()
        if instance is None:
            instance = ConnectorInstance(
                id=identifier(), workspace_id=workspace_id, connector_id=github_connector.CONNECTOR_ID,
                connector_version=github_connector.VERSION, repository_id=repository_id, owner_id=session.user_id,
                installation_id=installation_id, created_at=verified_at, last_verified_at=verified_at,
            )
            db.add(instance)
        elif instance.revoked_at is not None or not connector_matches_grant(instance, repo):
            update_github_instance(
                db, instance, installation_id=installation_id, connector_version=github_connector.VERSION,
                last_verified_at=verified_at, last_success_at=None, revoked_at=None, revision=instance.revision + 1,
            )
        else:
            update_github_instance(db, instance, last_verified_at=verified_at)
        try:
            record_audit(db, workspace_id, session.user_id, "connector.github.connect", repository_id,
                         "allow", "Current GitHub installation grant verified")
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Connector state changed. Reload and retry.") from None
        return describe_github_instance(instance, repo)

    @router.post("/workspaces/{workspace_id}/connectors/github/{repository_id}/revoke")
    def revoke_github_instance(workspace_id: str, repository_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        instance = github_instance(db, workspace_id, repository_id, session.user_id)
        repo = db.get(Repository, repository_id)
        if not instance or not repo or repo.connected_by != session.user_id:
            raise HTTPException(404, "Connector instance not found.")
        if instance.revoked_at is None:
            # Local revocation remains available during an emergency halt or a GitHub outage.
            update_github_instance(db, instance, revoked_at=now(), revision=instance.revision + 1)
            record_audit(db, workspace_id, session.user_id, "connector.github.revoke", repository_id,
                         "allow", "Repository inventory connector revoked")
            db.commit()
        return describe_github_instance(instance, repo)

    @router.get("/workspaces/{workspace_id}/connectors/github/{repository_id}/inventory")
    def github_connector_inventory(workspace_id: str, repository_id: str, limit: int = Query(20, ge=1, le=40),
                                   session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        repo = repository(db, session, workspace_id, repository_id)
        control = enforce_control(db, workspace_id, mutating=False)
        instance = github_instance(db, workspace_id, repository_id, session.user_id)
        if instance is not None:
            if instance.revoked_at is not None:
                raise HTTPException(403, "The repository inventory connector has been revoked.")
            if not connector_matches_grant(instance, repo):
                raise HTTPException(409, "The connector grant changed. Reconnect to continue.")
        current_grant(github_user_token(session, db, workspace_id), repo)
        if repo.needs_index or not repo.commit:
            raise HTTPException(409, "The authorized repository needs a current index.")
        epoch, installation = repo.head_epoch, repo.installation_id
        # One SQL snapshot binds the returned paths to the repository revision.
        rows = db.execute(select(Repository.commit, Repository.partial_index, Document.path,
                                 func.count(Document.path).over()).outerjoin(
            Document, Document.repository_id == Repository.id,
        ).where(
            Repository.id == repository_id, Repository.workspace_id == workspace_id,
            Repository.head_epoch == epoch, Repository.installation_id == installation,
            Repository.connected_by == session.user_id, ~Repository.revoked,
        ).order_by(Document.path).limit(limit)).all()
        if not rows:
            raise HTTPException(409, "Repository index changed. Retry the inventory.")
        commit, partial, _, total = rows[0]
        snapshot = github_connector.AuthorizedSnapshot(
            commit, total, partial, tuple(row.path for row in rows if row.path is not None),
        )
        def revalidate():
            db.refresh(repo)
            if (repo.revoked or repo.commit != commit or repo.needs_index
                    or repo.head_epoch != epoch or repo.installation_id != installation
                    or repo.connected_by != session.user_id):
                raise HTTPException(409, "Repository index changed. Retry the inventory.")
            if instance is not None:
                if not connector_matches_grant(instance, repo):
                    raise HTTPException(409, "Connector state changed. Reload and retry.")
                checked_at = now()
                update_github_instance(db, instance, last_verified_at=checked_at, last_success_at=checked_at)
            elif github_instance(db, workspace_id, repository_id, session.user_id) is not None:
                raise HTTPException(409, "Connector state changed. Reload and retry.")

        result = run_connector_read(
            github_connector, {"limit": limit}, role=member.role, action="mercurivops.repository.read",
            permission="contents:read", control=control, context=snapshot, revalidate=revalidate,
        )
        record_audit(db, workspace_id, session.user_id, github_connector.CAPABILITY_ID,
                     repo.id, "allow", f"commit={commit}, indexed_files={total}")
        db.commit()
        return result

    def current_connector_device(db, workspace_id, device_id):
        device = db.get(EnrolledDevice, device_id, populate_existing=True)
        if not device or device.workspace_id != workspace_id or device.status == "revoked":
            raise HTTPException(404, "Enrolled device not found.")
        if device.session_expires_at <= now():
            raise HTTPException(409, "Device enrollment expired. Enroll the agent again.")
        return device

    def describe_device_instance(device, project_granted, halted, patch_proposal=False):
        status = "revoked" if device.status == "revoked" else (
            "reconnect_required" if device.session_expires_at <= now() else "active"
        )
        available = status == "active" and not halted
        capabilities = (local_agent_connector.CAPABILITY_ID,) if available else ()
        if available and project_granted:
            capabilities += (local_agent_connector.SNAPSHOT_ID,)
        return ConnectionView(
            id=device.id, connector_id=local_agent_connector.CONNECTOR_ID,
            connector_version=local_agent_connector.VERSION, target_kind="device", target_id=device.id,
            label=device.display_name, status=status, availability="available" if available else (
                "blocked" if halted or status == "revoked" else "verification_required"
            ), capabilities=capabilities, last_verified_at=device.last_seen_at,
            approval_required_capabilities=(PATCH_CAPABILITY,) if available and patch_proposal else (),
        )

    @router.get("/workspaces/{workspace_id}/connectors/local-agent/{device_id}/inventory")
    def connector_device_inventory(workspace_id: str, device_id: str, include_capabilities: bool = True,
                                   session=Depends(auth), db=Depends(get_db)):
        return read_device_connector(workspace_id, device_id, session, db, include_capabilities=include_capabilities)

    def read_device_connector(workspace_id, device_id, session, db, *, include_capabilities, revalidate_project=None):
        member = membership(db, session, workspace_id)
        control = enforce_control(db, workspace_id, mutating=False)
        device = current_connector_device(db, workspace_id, device_id)
        capabilities = tuple(str(value)[:80] for value in json.loads(device.capabilities_json or "[]")[:32])
        snapshot = local_agent_connector.DeviceInventory(
            device_id=device.id, name=device.display_name, status=device.status, os_family=device.os_family,
            architecture=device.arch, agent_version=device.agent_version, last_seen_at=device.last_seen_at,
            capabilities=capabilities,
        )
        def revalidate():
            current_connector_device(db, workspace_id, device_id)
            if revalidate_project is not None and not revalidate_project():
                raise HTTPException(403, "Project device consent is unavailable.")

        result = run_connector_read(
            local_agent_connector, {"include_capabilities": include_capabilities}, role=member.role,
            action="mercurivops.device.read", permission="device:read",
            control=control, context=snapshot,
            revalidate=revalidate,
        )
        record_audit(db, workspace_id, session.user_id, local_agent_connector.CAPABILITY_ID,
                     device_id, "allow", "Read enrolled device heartbeat inventory")
        db.commit()
        return result

    @router.get("/workspaces/{workspace_id}/connectors/local-agent/{device_id}/snapshot")
    def connector_device_snapshot(workspace_id: str, device_id: str, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        control = enforce_control(db, workspace_id, mutating=False)
        current_connector_device(db, workspace_id, device_id)
        operation = db.scalar(select(LocalOperation).join(
            LocalDirectoryGrant, LocalDirectoryGrant.id == LocalOperation.grant_id,
        ).where(
            LocalOperation.workspace_id == workspace_id, LocalOperation.device_id == device_id,
            LocalOperation.operation_type == "snapshot", LocalOperation.status == "SUCCEEDED",
            LocalDirectoryGrant.workspace_id == workspace_id, LocalDirectoryGrant.device_id == device_id,
            ~LocalDirectoryGrant.revoked, LocalDirectoryGrant.expires_at > now(),
        ).order_by(LocalOperation.updated_at.desc(), LocalOperation.id.desc()).limit(1))
        if not operation:
            raise HTTPException(404, "No completed snapshot with an active directory grant.")

        def revalidate():
            current_connector_device(db, workspace_id, device_id)
            grant = db.get(LocalDirectoryGrant, operation.grant_id, populate_existing=True)
            if (not grant or grant.device_id != device_id or grant.workspace_id != workspace_id
                    or grant.revoked or grant.expires_at <= now()
                    or "READ_PROJECT" not in json.loads(grant.allowed_ops_json)):
                raise HTTPException(404, "Snapshot directory grant is unavailable.")

        revalidate()
        try:
            payload = json.loads(operation.result_json)["result"]["snapshot"]
            paths = tuple(repository_relative_path(item["path"]).as_posix() for item in payload[:25])
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, "Stored snapshot did not satisfy the inventory contract.") from None
        result = run_connector_read(
            local_agent_connector, {}, role=member.role, action="mercurivops.device.read", permission="directory:read",
            control=control, capability=local_agent_connector.SNAPSHOT_ID,
            context=local_agent_connector.SnapshotInventory(
                operation_id=operation.id, snapshot_at=operation.updated_at, paths=paths,
            ), revalidate=revalidate,
        )
        record_audit(db, workspace_id, session.user_id, local_agent_connector.SNAPSHOT_ID,
                     device_id, "allow", f"snapshot_operation={operation.id}")
        db.commit()
        return result

    @router.post("/workspaces/{workspace_id}/projects/onboard-url")
    def onboard_project_url(workspace_id: str, body: OnboardUrlInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        try:
            proj_ctx, docs_list, info = onboard_repository_from_url(body.url, workspace_id=workspace_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Repository provider error: {type(exc).__name__}") from None
        ts_now = now()
        proj_row = db.scalar(
            select(Project).where(Project.workspace_id == workspace_id, Project.name == proj_ctx.name)
        )
        if not proj_row:
            proj_row = Project(
                id=identifier(),
                workspace_id=workspace_id,
                name=proj_ctx.name,
                constraints_json=proj_ctx.constraints.model_dump_json(),
                created_at=ts_now,
                updated_at=ts_now,
            )
            db.add(proj_row)
        src_id = identifier()
        repo_rev = proj_ctx.sources[0].revision if proj_ctx.sources else None
        snap_payload = json.dumps([
            {"path": d.path, "blob": getattr(d, "blob", ""), "text": d.text}
            for d in docs_list
        ])
        db.add(ProjectSourceRecord(
            id=src_id,
            project_id=proj_row.id,
            workspace_id=workspace_id,
            source_type="git_repository",
            label=proj_ctx.name,
            provider=proj_ctx.sources[0].provider if proj_ctx.sources else "github",
            commit_sha=repo_rev.commit_sha if repo_rev else None,
            snapshot_json=snap_payload,
            maturity=proj_ctx.sources[0].maturity if proj_ctx.sources else "T3",
            stale=False,
            created_at=ts_now,
            updated_at=ts_now,
        ))
        proj_row.active_source_id = src_id
        proj_row.updated_at = ts_now
        inventory = classify_repository_artifacts(docs_list)
        synthesis = v3_synthesizer.synthesize(has_docker=inventory["has_docker"])
        record_audit(db, workspace_id, session.user_id, "project.onboard_url", proj_ctx.name, "allow", info.get("status", "onboarded"))
        db.commit()
        return {
            "status": info.get("status"),
            "project_id": proj_row.id,
            "project_context": proj_ctx.model_dump(),
            "inventory": inventory,
            "recommended_pipelines": [c.model_dump() for c in synthesis.candidates[:3]],
        }

    @router.get("/workspaces/{workspace_id}/projects")
    def list_projects(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(Project).where(Project.workspace_id == workspace_id).order_by(Project.updated_at.desc())).all()
        return [
            {
                "id": p.id,
                "name": p.name,
                "active_source_id": p.active_source_id,
                "updated_at": p.updated_at,
            }
            for p in rows
        ]

    @router.post("/workspaces/{workspace_id}/projects", status_code=201)
    def create_context_project(workspace_id: str, body: WorkspaceInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        name = body.name.strip()
        if not name or body.organization_id:
            raise HTTPException(422, "Enter a project name in the current workspace.")
        project = Project(id=identifier(), workspace_id=workspace_id, name=name,
                          created_at=now(), updated_at=now())
        db.add(project)
        db.commit()
        return {"id": project.id, "name": project.name, "active_source_id": None}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}")
    def get_project(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        proj = db.get(Project, project_id)
        if not proj or proj.workspace_id != workspace_id:
            raise HTTPException(404, "Project not found.")
        sources = db.scalars(select(ProjectSourceRecord).where(ProjectSourceRecord.project_id == proj.id)).all()
        return {
            "id": proj.id,
            "name": proj.name,
            "active_source_id": proj.active_source_id,
            "constraints": json.loads(proj.constraints_json or "{}"),
            "sources": [
                {
                    "id": s.id,
                    "source_type": s.source_type,
                    "label": s.label,
                    "provider": s.provider,
                    "commit_sha": s.commit_sha,
                    "connection_id": s.connection_id,
                    "resource_id": s.resource_id,
                    "maturity": s.maturity,
                    "stale": s.stale,
                    "selectable": selectable_project_source(db, s, actor_id=session.user_id),
                }
                for s in sources
            ],
        }

    def project_source_access(db, source, workspace_id, project_id, actor_id=None):
        if source.workspace_id != workspace_id or source.project_id != project_id:
            return False
        if source.source_type == "github_account_repository":
            if not source.connection_id or not source.resource_id or source.stale:
                return False
            conn_row = db.get(SelfServiceConnectionRecord, source.connection_id, populate_existing=True)
            if not conn_row or conn_row.workspace_id != workspace_id or conn_row.status != "CONNECTED":
                return False
            conn_view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
            grants = db.scalars(select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.connection_id == source.connection_id,
                ResourceGrantRecord.resource_id == source.resource_id,
                ResourceGrantRecord.status == "ACTIVE",
            ).execution_options(populate_existing=True)).all()
            if actor_id is None:
                return bool(grants)
            for stored in grants:
                gv = ResourceGrantView.model_validate_json(stored.grant_json)
                if check_resource_authority(db, actor_id=actor_id, workspace_id=workspace_id,
                        connection=conn_view, grant=gv, operation_id="github.account.repository.read")[0]:
                    return True
            return False
        if source.source_type != "local_directory":
            return True
        grant_id = source.local_grant_id or legacy_snapshot_grant(db, source)
        grant = db.get(LocalDirectoryGrant, grant_id, populate_existing=True) if grant_id else None
        if (not grant or grant.workspace_id != workspace_id or (grant.project_id and grant.project_id != project_id)
                or grant.revoked or grant.expires_at <= now() or "READ_PROJECT" not in json.loads(grant.allowed_ops_json)):
            return False
        device = db.get(EnrolledDevice, grant.device_id, populate_existing=True)
        return bool(device and device.workspace_id == workspace_id and device.status != "revoked"
                    and device.session_expires_at > now())

    def legacy_snapshot_grant(db, source):
        # Older imported sources did not retain a grant ID. Recover only an unambiguous recorded receipt.
        if len(source.snapshot_json) > 2_000_000:
            return None
        try:
            documents = json.loads(source.snapshot_json)
            candidates = list(db.execute(select(LocalOperation.grant_id, LocalOperation.result_json).where(
                LocalOperation.workspace_id == source.workspace_id, LocalOperation.operation_type == "snapshot",
                LocalOperation.status == "SUCCEEDED", LocalOperation.grant_id.is_not(None),
                LocalOperation.updated_at == source.created_at,
            ).limit(51)))
            if len(candidates) > 50:
                return None
            matching = {grant_id for grant_id, result in candidates
                        if (json.loads(result).get("result") or {}).get("snapshot") == documents}
        except (TypeError, ValueError, AttributeError):
            return None
        return next(iter(matching)) if len(matching) == 1 else None

    def selectable_project_source(db, source, actor_id=None):
        if source.source_type == "github_account_repository":
            return project_source_access(db, source, source.workspace_id, source.project_id, actor_id=actor_id)
        if source.source_type == "local_directory":
            return (source.local_grant_id is not None and not source.stale
                    and project_source_access(db, source, source.workspace_id, source.project_id))
        return (source.source_type == "git_repository" and source.provider == "github"
                and not source.stale and bool(source.commit_sha and len(source.commit_sha) == 40))

    class ProjectAccountRepoBody(BaseModel):
        connection_id: str = Field(min_length=1, max_length=64)
        resource_id: str = Field(min_length=1, max_length=256)
        label: str | None = Field(default=None, max_length=200)

    class ProjectOnboardingBody(BaseModel):
        operation_key: str = Field(min_length=8, max_length=128)
        name: str = Field(min_length=1, max_length=120)
        connection_id: str = Field(min_length=1, max_length=64)
        resource_id: str = Field(min_length=1, max_length=256)
        label: str | None = Field(default=None, max_length=200)

    @router.post("/workspaces/{workspace_id}/projects/onboard-account-repository")
    def onboard_project_account_repository(workspace_id: str, body: ProjectOnboardingBody,
                                           session=Depends(auth), db=Depends(get_db)):
        """Idempotent project creation + account-repository attachment scoped by (workspace, creator)."""
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        name = body.name.strip()
        op_key = body.operation_key.strip()
        if not name or len(op_key) < 8 or len(op_key) > 128:
            raise HTTPException(422, "Provide a project name and an operation key of at least 8 non-whitespace characters.")
        canonical = json.dumps(
            {
                "name": name,
                "connection_id": body.connection_id,
                "resource_id": body.resource_id,
                "label": body.label or "",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        req_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now_ts = now()

        op = db.scalar(select(ProjectOnboardingOperation).where(
            ProjectOnboardingOperation.workspace_id == workspace_id,
            ProjectOnboardingOperation.created_by == session.user_id,
            ProjectOnboardingOperation.operation_key == op_key,
        ))
        if op is not None:
            if op.request_hash != req_hash:
                raise HTTPException(409, "Operation key was already used with a different onboarding payload.")
            if op.status == "SOURCE_ATTACHED" and op.project_id and op.source_id:
                project = db.get(Project, op.project_id)
                return {
                    "operation_id": op.id,
                    "operation_key": op.operation_key,
                    "status": op.status,
                    "project_id": op.project_id,
                    "project_name": project.name if project else name,
                    "source_id": op.source_id,
                    "active_source_id": project.active_source_id if project else op.source_id,
                    "reused": True,
                }
        else:
            # WP10-AUD-06: verify repository authorization BEFORE creating a persistent Project
            # so an unauthorized first attempt never leaves an orphaned empty Project row.
            matched_precheck = next(
                (item for item in github_accounts.resources(session, workspace_id)
                 if item["connection_id"] == body.connection_id and item["resource_id"] == body.resource_id),
                None,
            )
            if matched_precheck is None:
                raise HTTPException(
                    403,
                    "Authorize this repository on your connected account before associating it with a project.",
                )
            project = Project(
                id=identifier(),
                workspace_id=workspace_id,
                name=name,
                created_at=now_ts,
                updated_at=now_ts,
            )
            op = ProjectOnboardingOperation(
                id=f"pon_{secrets.token_hex(8)}",
                workspace_id=workspace_id,
                created_by=session.user_id,
                operation_key=op_key,
                request_hash=req_hash,
                status="PROJECT_CREATED",
                project_id=project.id,
                connection_id=body.connection_id,
                resource_id=body.resource_id,
                label=body.label,
                created_at=now_ts,
                updated_at=now_ts,
            )
            try:
                db.add(project)
                db.flush()
                db.add(op)
                db.commit()
            except IntegrityError:
                db.rollback()
                op = db.scalar(select(ProjectOnboardingOperation).where(
                    ProjectOnboardingOperation.workspace_id == workspace_id,
                    ProjectOnboardingOperation.created_by == session.user_id,
                    ProjectOnboardingOperation.operation_key == op_key,
                ))
                if op is None:
                    raise
                if op.request_hash != req_hash:
                    raise HTTPException(409, "Operation key was already used with a different onboarding payload.") from None
                if op.status == "SOURCE_ATTACHED" and op.project_id and op.source_id:
                    existing_proj = db.get(Project, op.project_id)
                    return {
                        "operation_id": op.id,
                        "operation_key": op.operation_key,
                        "status": op.status,
                        "project_id": op.project_id,
                        "project_name": existing_proj.name if existing_proj else name,
                        "source_id": op.source_id,
                        "active_source_id": existing_proj.active_source_id if existing_proj else op.source_id,
                        "reused": True,
                    }

        project = project_in_workspace(db, workspace_id, op.project_id)
        matched = next(
            (item for item in github_accounts.resources(session, workspace_id)
             if item["connection_id"] == body.connection_id and item["resource_id"] == body.resource_id),
            None,
        )
        if matched is None:
            op.last_error = "REPOSITORY_NOT_AUTHORIZED"
            op.updated_at = now()
            db.commit()
            raise HTTPException(
                403,
                "Authorize this repository on your connected account before associating it with a project.",
            )
        existing_src = db.scalar(select(ProjectSourceRecord).where(
            ProjectSourceRecord.workspace_id == workspace_id,
            ProjectSourceRecord.project_id == project.id,
            ProjectSourceRecord.source_type == "github_account_repository",
            ProjectSourceRecord.connection_id == body.connection_id,
            ProjectSourceRecord.resource_id == body.resource_id,
        ))
        attach_ts = now()
        if existing_src is not None:
            existing_src.stale = False
            existing_src.label = body.label or matched["repository_name"]
            existing_src.updated_at = attach_ts
            src = existing_src
        else:
            src = ProjectSourceRecord(
                id=f"ps_{secrets.token_hex(8)}",
                project_id=project.id,
                workspace_id=workspace_id,
                source_type="github_account_repository",
                label=body.label or matched["repository_name"],
                provider="github",
                connection_id=body.connection_id,
                resource_id=body.resource_id,
                maturity="T4",
                stale=False,
                created_at=attach_ts,
                updated_at=attach_ts,
            )
            db.add(src)
        project.active_source_id = src.id
        project.updated_at = attach_ts
        op.status = "SOURCE_ATTACHED"
        op.source_id = src.id
        op.last_error = None
        op.updated_at = attach_ts
        record_audit(db, workspace_id, session.user_id, "project.onboard.account_repo", project.id, "allow", src.id)
        db.commit()
        return {
            "operation_id": op.id,
            "operation_key": op.operation_key,
            "status": op.status,
            "project_id": project.id,
            "project_name": project.name,
            "source_id": src.id,
            "active_source_id": project.active_source_id,
            "reused": False,
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/sources/account-repository", status_code=201)
    def associate_project_account_repository(workspace_id: str, project_id: str, body: ProjectAccountRepoBody,
                                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        project = project_in_workspace(db, workspace_id, project_id)
        matched = next(
            (item for item in github_accounts.resources(session, workspace_id)
             if item["connection_id"] == body.connection_id and item["resource_id"] == body.resource_id),
            None,
        )
        if matched is None:
            raise HTTPException(403, "Authorize this repository on your connected account before associating it with a project.")
        existing = db.scalar(select(ProjectSourceRecord).where(
            ProjectSourceRecord.workspace_id == workspace_id,
            ProjectSourceRecord.project_id == project_id,
            ProjectSourceRecord.source_type == "github_account_repository",
            ProjectSourceRecord.connection_id == body.connection_id,
            ProjectSourceRecord.resource_id == body.resource_id,
        ))
        if existing is not None:
            existing.stale = False
            existing.label = body.label or matched["repository_name"]
            existing.updated_at = now()
            project.active_source_id = existing.id
            project.updated_at = now()
            db.commit()
            return {"source_id": existing.id, "project_id": project.id, "active_source_id": project.active_source_id,
                    "connection_id": existing.connection_id, "resource_id": existing.resource_id, "label": existing.label}
        src = ProjectSourceRecord(
            id=f"ps_{secrets.token_hex(8)}",
            project_id=project.id,
            workspace_id=workspace_id,
            source_type="github_account_repository",
            label=body.label or matched["repository_name"],
            provider="github",
            connection_id=body.connection_id,
            resource_id=body.resource_id,
            maturity="T4",
            stale=False,
            created_at=now(),
            updated_at=now(),
        )
        db.add(src)
        project.active_source_id = src.id
        project.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "project.source.associate_account_repo", project.id, "allow", src.id)
        db.commit()
        return {"source_id": src.id, "project_id": project.id, "active_source_id": project.active_source_id,
                "connection_id": src.connection_id, "resource_id": src.resource_id, "label": src.label}

    @router.delete("/workspaces/{workspace_id}/projects/{project_id}/sources/{source_id}")
    def detach_project_source(workspace_id: str, project_id: str, source_id: str,
                              session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project = project_in_workspace(db, workspace_id, project_id)
        src = db.get(ProjectSourceRecord, source_id)
        if not src or src.workspace_id != workspace_id or src.project_id != project_id:
            raise HTTPException(404, "Project source not found.")
        if project.active_source_id == src.id:
            project.active_source_id = None
            project.updated_at = now()
        db.delete(src)
        record_audit(db, workspace_id, session.user_id, "project.source.detach", project.id, "allow", source_id)
        db.commit()
        return {"detached": True, "source_id": source_id, "project_id": project_id, "active_source_id": project.active_source_id}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/sources/{source_id}/select")
    def select_project_source(workspace_id: str, project_id: str, source_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        project = project_in_workspace(db, workspace_id, project_id)
        source = db.get(ProjectSourceRecord, source_id)
        if not source or source.workspace_id != workspace_id or source.project_id != project_id:
            raise HTTPException(404, "Project source not found.")
        if not selectable_project_source(db, source):
            raise HTTPException(409, "Only a current authorized indexed source can be selected.")
        project.active_source_id = source.id
        project.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "project.source.select", project.id, "allow", source.id)
        db.commit()
        return {"active_source_id": source.id}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/directory-grants")
    def list_project_directory_grants(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.execute(select(LocalDirectoryGrant, EnrolledDevice).join(
            EnrolledDevice, EnrolledDevice.id == LocalDirectoryGrant.device_id,
        ).where(
            LocalDirectoryGrant.workspace_id == workspace_id, LocalDirectoryGrant.project_id == project_id,
            ~LocalDirectoryGrant.revoked, LocalDirectoryGrant.expires_at > now(),
            EnrolledDevice.workspace_id == workspace_id, EnrolledDevice.status != "revoked",
            EnrolledDevice.session_expires_at > now(),
        ).order_by(EnrolledDevice.display_name, LocalDirectoryGrant.id).limit(50))
        return [{"id": grant.id, "device_id": device.id, "device_name": device.display_name,
                 "folder": Path(grant.canonical_root).name, "expires_at": grant.expires_at,
                 "permissions": json.loads(grant.allowed_ops_json), "last_seen_at": device.last_seen_at}
                for grant, device in rows]

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/intelligence")
    def get_project_intelligence(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        proj = db.get(Project, project_id)
        if not proj or proj.workspace_id != workspace_id:
            raise HTTPException(404, "Project not found.")
        src_row = db.get(ProjectSourceRecord, proj.active_source_id) if proj.active_source_id else None
        docs_list = []
        revision = "HEAD"
        if src_row and project_source_access(db, src_row, workspace_id, proj.id):
            raw_snap = json.loads(src_row.snapshot_json or "[]")
            docs_list = [
                SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                for item in raw_snap
            ]
            revision = src_row.commit_sha or "HEAD"
        snap = IncrementalProjectIndexer().index(
            docs_list,
            project_id=proj.id,
            workspace_id=workspace_id,
            revision=revision,
        )
        build_engineering_graph(snap)
        return {
            "project_id": proj.id,
            "workspace_id": workspace_id,
            "revision": snap.revision,
            "stats": snap.stats,
            "files_count": len(snap.files),
            "symbols_count": sum(len(f.symbols) for f in snap.files.values()),
            "graph_nodes": snap.graph_nodes,
            "graph_edges": snap.graph_edges,
            "consistency_findings": snap.consistency_findings,
        }

    def _project_docs_and_snap(db, workspace_id: str, project_id: str):
        proj = db.get(Project, project_id)
        if not proj or proj.workspace_id != workspace_id:
            raise HTTPException(404, "Project not found.")
        src_row = db.get(ProjectSourceRecord, proj.active_source_id) if proj.active_source_id else None
        docs_list = []
        revision = "HEAD"
        if src_row and src_row.workspace_id == workspace_id:
            raw_snap = json.loads(src_row.snapshot_json or "[]")
            docs_list = [
                SimpleNamespace(path=item["path"], blob=item.get("blob", ""), text=item.get("text", ""))
                for item in raw_snap
            ]
            revision = src_row.commit_sha or "HEAD"
        snap = IncrementalProjectIndexer().index(
            docs_list, project_id=proj.id, workspace_id=workspace_id, revision=revision,
        )
        build_engineering_graph(snap)
        return proj, docs_list, snap

    def _latest_req_row(db, workspace_id: str, project_id: str) -> RequirementsProfileRecord | None:
        return db.scalars(
            select(RequirementsProfileRecord)
            .where(
                RequirementsProfileRecord.workspace_id == workspace_id,
                RequirementsProfileRecord.project_id == project_id,
            )
            .order_by(RequirementsProfileRecord.revision.desc())
        ).first()

    def _save_req_profile(db, profile: EngineeringRequirementsProfile) -> EngineeringRequirementsProfile:
        ts = now()
        db.add(
            RequirementsProfileRecord(
                id=f"{profile.profile_id}_r{profile.revision}",
                workspace_id=profile.workspace_id,
                project_id=profile.project_id,
                conversation_id=profile.conversation_id,
                revision=profile.revision,
                parent_revision=profile.parent_revision,
                readiness_status=profile.readiness.status,
                revision_digest=profile.revision_digest,
                source_snapshot_id=profile.source_snapshot_id,
                source_revision=profile.source_revision,
                profile_json=profile.model_dump_json(),
                created_at=ts,
                updated_at=ts,
            )
        )
        db.commit()
        return profile

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/requirements")
    def get_project_requirements(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = _latest_req_row(db, workspace_id, project_id)
        if row is None:
            prof = build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
            _save_req_profile(db, prof)
            return prof.model_dump(mode="json")
        prof = EngineeringRequirementsProfile.model_validate_json(row.profile_json)
        if prof.source_revision != snap.revision:
            prof = invalidate_on_source_change(prof, snap, raw_docs=docs_list)
            _save_req_profile(db, prof)
        return prof.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/requirements/extract")
    def extract_project_requirements(
        workspace_id: str, project_id: str, body: RequirementsExtractInput, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        if body.conversation_id:
            conv = owned_conversation(db, session, workspace_id, body.conversation_id)
            if conv.project_id and conv.project_id != project_id:
                raise HTTPException(409, "Conversation belongs to a different project.")
        row = _latest_req_row(db, workspace_id, project_id)
        prior = EngineeringRequirementsProfile.model_validate_json(row.profile_json) if row else None
        if body.expected_revision is not None and prior and prior.revision != body.expected_revision:
            raise HTTPException(409, "Requirements profile revision is stale. Reload and retry.")
        prof = build_or_refine_requirements_profile(
            workspace_id, project_id, snap, raw_docs=docs_list,
            message=body.message, prior_profile=prior,
            conversation_id=body.conversation_id,
            clarification_answers=body.clarification_answers,
        )
        _save_req_profile(db, prof)
        record_audit(db, workspace_id, session.user_id, "requirements.extract", project_id, "allow",
                     f"rev={prof.revision}; readiness={prof.readiness.status}", conversation_id=body.conversation_id)
        db.commit()
        return prof.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/requirements/confirm")
    def confirm_project_requirements(
        workspace_id: str, project_id: str, body: RequirementsConfirmInput, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = _latest_req_row(db, workspace_id, project_id)
        prior = EngineeringRequirementsProfile.model_validate_json(row.profile_json) if row else None
        if body.expected_revision is not None and prior and prior.revision != body.expected_revision:
            raise HTTPException(409, "Requirements profile revision is stale. Reload and retry.")
        prof = build_or_refine_requirements_profile(
            workspace_id, project_id, snap, raw_docs=docs_list,
            prior_profile=prior,
            confirm_req_ids=body.confirm_req_ids,
            reject_req_ids=body.reject_req_ids,
            clarification_answers=body.clarification_answers,
        )
        _save_req_profile(db, prof)
        record_audit(db, workspace_id, session.user_id, "requirements.confirm", project_id, "allow",
                     f"rev={prof.revision}; readiness={prof.readiness.status}")
        db.commit()
        return prof.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/requirements/revisions")
    def list_project_requirement_revisions(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(
            select(RequirementsProfileRecord)
            .where(
                RequirementsProfileRecord.workspace_id == workspace_id,
                RequirementsProfileRecord.project_id == project_id,
            )
            .order_by(RequirementsProfileRecord.revision.desc())
        ).all()
        return [
            {
                "revision": r.revision,
                "parent_revision": r.parent_revision,
                "readiness_status": r.readiness_status,
                "revision_digest": r.revision_digest,
                "source_revision": r.source_revision,
                "updated_at": r.updated_at,
            }
            for r in rows
        ]

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/requirements/handoff")
    def export_project_requirements_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = _latest_req_row(db, workspace_id, project_id)
        prof = (
            EngineeringRequirementsProfile.model_validate_json(row.profile_json)
            if row
            else build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
        )
        return export_m43_handoff(prof).model_dump(mode="json")

    def _latest_arch_row(db, workspace_id: str, project_id: str) -> ArchitectureGenerationRecord | None:
        return db.scalar(
            select(ArchitectureGenerationRecord)
            .where(
                ArchitectureGenerationRecord.workspace_id == workspace_id,
                ArchitectureGenerationRecord.project_id == project_id,
            )
            .order_by(ArchitectureGenerationRecord.created_at.desc())
        )

    def _save_arch_result(db, res: ArchitectureGenerationResult) -> None:
        db.add(
            ArchitectureGenerationRecord(
                id=res.generation_id,
                workspace_id=res.workspace_id,
                project_id=res.project_id,
                requirements_profile_id=res.requirements_profile_id,
                requirements_revision=res.requirements_revision,
                source_revision=res.source_revision,
                catalogue_version=res.catalogue_version,
                status=res.status,
                stale=res.stale,
                result_json=res.model_dump_json(),
                created_at=res.created_at,
            )
        )
        db.commit()

    def _sync_arch_staleness(db, row: ArchitectureGenerationRecord, req_rev: int, src_rev: str | None) -> ArchitectureGenerationResult:
        res = ArchitectureGenerationResult.model_validate_json(row.result_json)
        checked = invalidate_architecture_generation(
            res,
            current_requirements_revision=req_rev,
            current_source_revision=src_rev,
        )
        if checked.stale and not res.stale:
            row.stale = True
            row.status = checked.status
            row.result_json = checked.model_dump_json()
            db.commit()
        return checked

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/architectures")
    def list_project_architectures(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        rows = db.scalars(
            select(ArchitectureGenerationRecord)
            .where(
                ArchitectureGenerationRecord.workspace_id == workspace_id,
                ArchitectureGenerationRecord.project_id == project_id,
            )
            .order_by(ArchitectureGenerationRecord.created_at.desc())
        ).all()
        generations = [_sync_arch_staleness(db, r, req_rev, snap.revision).model_dump(mode="json") for r in rows]
        return {"latest": generations[0] if generations else None, "generations": generations}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/architectures/generate")
    def generate_project_architectures(
        workspace_id: str,
        project_id: str,
        body: dict | None = None,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            prof = build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
            _save_req_profile(db, prof)
        else:
            prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
            if prof.source_revision != snap.revision:
                prof = invalidate_on_source_change(prof, snap, raw_docs=docs_list)
                _save_req_profile(db, prof)
        expected_req_rev = payload.get("expected_requirements_revision")
        if expected_req_rev is not None and int(expected_req_rev) != prof.revision:
            raise HTTPException(409, "Requirements revision is stale. Reload requirements before generating architectures.")
        max_candidates = int(payload.get("max_candidates", 10))
        if max_candidates < 1 or max_candidates > 25:
            raise HTTPException(422, "max_candidates must be between 1 and 25.")
        req = ArchitectureGenerationRequest(
            workspace_id=workspace_id,
            project_id=project_id,
            requirements_revision=prof.revision,
            max_candidates=max_candidates,
            include_rejected=bool(payload.get("include_rejected", True)),
        )
        res = generate_architecture_candidates(
            prof,
            snap,
            request=req,
            knowledge_store=v3_knowledge,
            capability_registry=v3_capabilities,
        )
        _save_arch_result(db, res)
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}")
    def get_project_architecture_generation(
        workspace_id: str, project_id: str, generation_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(ArchitectureGenerationRecord).where(
                ArchitectureGenerationRecord.id == generation_id,
                ArchitectureGenerationRecord.workspace_id == workspace_id,
                ArchitectureGenerationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Architecture generation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        return _sync_arch_staleness(db, row, req_rev, snap.revision).model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}/candidates/{candidate_id}")
    def get_project_architecture_candidate(
        workspace_id: str,
        project_id: str,
        generation_id: str,
        candidate_id: str,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        gen = ArchitectureGenerationResult.model_validate(
            get_project_architecture_generation(workspace_id, project_id, generation_id, session=session, db=db)
        )
        all_cands = gen.eligible_candidates + gen.conditional_candidates + gen.rejected_candidates
        cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
        if cand is None:
            raise HTTPException(404, "Architecture candidate not found.")
        return cand.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}/candidates/{candidate_id}/handoff")
    def export_project_architecture_handoff(
        workspace_id: str,
        project_id: str,
        generation_id: str,
        candidate_id: str,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        membership(db, session, workspace_id)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(ArchitectureGenerationRecord).where(
                ArchitectureGenerationRecord.id == generation_id,
                ArchitectureGenerationRecord.workspace_id == workspace_id,
                ArchitectureGenerationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Architecture generation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = (
            EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
            if req_row
            else build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
        )
        gen = _sync_arch_staleness(db, row, prof.revision, snap.revision)
        try:
            return export_m44_handoff(gen, candidate_id, prof, snap).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _save_pipe_result(db, res: PipelineGenerationResult) -> None:
        db.add(
            PipelineGenerationRecord(
                id=res.generation_id,
                workspace_id=res.workspace_id,
                project_id=res.project_id,
                architecture_generation_id=res.architecture_generation_id,
                requirements_revision=res.requirements_revision,
                source_revision=res.source_revision,
                catalogue_version=res.catalogue_version,
                status=res.status,
                stale=res.stale,
                result_json=res.model_dump_json(),
                created_at=res.created_at,
            )
        )
        db.commit()

    def _sync_pipe_staleness(
        db, row: PipelineGenerationRecord, req_rev: int, src_rev: str | None, arch_stale: bool
    ) -> PipelineGenerationResult:
        res = PipelineGenerationResult.model_validate_json(row.result_json)
        checked = invalidate_pipeline_generation(
            res,
            current_requirements_revision=req_rev,
            current_source_revision=src_rev,
            architecture_stale=arch_stale,
        )
        if checked.stale and not res.stale:
            row.stale = True
            row.status = checked.status
            row.result_json = checked.model_dump_json()
            db.commit()
        return checked

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/pipelines")
    def list_project_pipelines(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and (_sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale))
        rows = db.scalars(
            select(PipelineGenerationRecord)
            .where(
                PipelineGenerationRecord.workspace_id == workspace_id,
                PipelineGenerationRecord.project_id == project_id,
            )
            .order_by(PipelineGenerationRecord.created_at.desc())
        ).all()
        gens = [_sync_pipe_staleness(db, r, req_rev, snap.revision, arch_stale).model_dump(mode="json") for r in rows]
        return {"latest": gens[0] if gens else None, "generations": gens}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/pipelines/enumerate")
    def enumerate_project_pipelines(
        workspace_id: str,
        project_id: str,
        body: dict | None = None,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            prof = build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
            _save_req_profile(db, prof)
        else:
            prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Generate M43 architecture candidates before enumerating pipelines.")
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision, snap.revision)
        expected_arch = payload.get("expected_architecture_generation_id")
        if expected_arch and expected_arch != arch_res.generation_id:
            raise HTTPException(409, "Architecture generation is stale. Reload and retry.")
        req = PipelineGenerationRequest(
            workspace_id=workspace_id,
            project_id=project_id,
            architecture_generation_id=arch_res.generation_id,
            architecture_candidate_ids=list(payload.get("architecture_candidate_ids") or []),
            max_candidates=min(int(payload.get("max_candidates", 8)), 16),
            max_expanded_states=min(int(payload.get("max_expanded_states", 64)), 120),
        )
        res = enumerate_pipeline_candidates(
            arch_res, prof, snap, request=req, knowledge_store=v3_knowledge, capability_registry=v3_capabilities
        )
        _save_pipe_result(db, res)
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/pipelines/{generation_id}/candidates/{candidate_id}")
    def get_project_pipeline_candidate(
        workspace_id: str, project_id: str, generation_id: str, candidate_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(PipelineGenerationRecord).where(
                PipelineGenerationRecord.id == generation_id,
                PipelineGenerationRecord.workspace_id == workspace_id,
                PipelineGenerationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Pipeline generation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and _sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale)
        gen = _sync_pipe_staleness(db, row, req_rev, snap.revision, arch_stale)
        cand = next((c for c in (gen.eligible_candidates + gen.conditional_candidates) if c.candidate_id == candidate_id), None)
        if cand is None:
            raise HTTPException(404, "Pipeline candidate not found.")
        return cand.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/pipelines/{generation_id}/candidates/{candidate_id}/handoff")
    def export_project_pipeline_handoff(
        workspace_id: str, project_id: str, generation_id: str, candidate_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(PipelineGenerationRecord).where(
                PipelineGenerationRecord.id == generation_id,
                PipelineGenerationRecord.workspace_id == workspace_id,
                PipelineGenerationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Pipeline generation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and _sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale)
        gen = _sync_pipe_staleness(db, row, req_rev, snap.revision, arch_stale)
        try:
            return export_m45_handoff(gen, candidate_id).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _save_eval_result(db, res: CompatibilityEvaluationResult) -> None:
        db.add(
            CompatibilityEvaluationRecord(
                id=res.evaluation_id,
                workspace_id=res.workspace_id,
                project_id=res.project_id,
                requirements_revision=res.requirements_revision,
                architecture_generation_id=res.architecture_generation_id,
                pipeline_generation_id=res.pipeline_generation_id,
                source_revision=res.source_revision,
                preference_profile_name=res.preference_profile.name,
                status=res.status,
                stale=res.stale,
                result_json=res.model_dump_json(),
                created_at=res.created_at,
            )
        )
        db.commit()

    def _sync_eval_staleness(
        db, row: CompatibilityEvaluationRecord, req_rev: int, src_rev: str | None, arch_stale: bool, pipe_stale: bool
    ) -> CompatibilityEvaluationResult:
        res = CompatibilityEvaluationResult.model_validate_json(row.result_json)
        checked = invalidate_compatibility_evaluation(
            res,
            current_requirements_revision=req_rev,
            current_source_revision=src_rev,
            architecture_stale=arch_stale,
            pipeline_stale=pipe_stale,
        )
        if checked.stale and not res.stale:
            row.stale = True
            row.status = checked.status
            row.result_json = checked.model_dump_json()
            db.commit()
        return checked

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/evaluations")
    def list_project_evaluations(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and _sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        pipe_stale = bool(pipe_row and _sync_pipe_staleness(db, pipe_row, req_rev, snap.revision, arch_stale).stale)
        rows = db.scalars(
            select(CompatibilityEvaluationRecord)
            .where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id)
            .order_by(CompatibilityEvaluationRecord.created_at.desc())
        ).all()
        evals = [_sync_eval_staleness(db, r, req_rev, snap.revision, arch_stale, pipe_stale).model_dump(mode="json") for r in rows]
        return {"latest": evals[0] if evals else None, "evaluations": evals}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/evaluations/run")
    def run_project_evaluation(
        workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            prof = build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
            _save_req_profile(db, prof)
        else:
            prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Generate M43 architecture candidates before running compatibility evaluation.")
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision, snap.revision)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision, snap.revision, arch_res.stale) if pipe_row else None
        try:
            req = CompatibilityEvaluationRequest(
                workspace_id=workspace_id,
                project_id=project_id,
                preference_profile_name=str(payload.get("preference_profile_name", "balanced")),
                custom_weights=payload.get("custom_weights"),
            )
            res = evaluate_and_rank_candidates(
                prof, snap, arch_res, pipe_res,
                request=req, knowledge_store=v3_knowledge, capability_registry=v3_capabilities,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        _save_eval_result(db, res)
        return res.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/evaluations/{evaluation_id}/rerank")
    def rerank_project_evaluation(
        workspace_id: str, project_id: str, evaluation_id: str, body: dict | None = None,
        session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(CompatibilityEvaluationRecord).where(
                CompatibilityEvaluationRecord.id == evaluation_id,
                CompatibilityEvaluationRecord.workspace_id == workspace_id,
                CompatibilityEvaluationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Compatibility evaluation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and _sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        pipe_stale = bool(pipe_row and _sync_pipe_staleness(db, pipe_row, req_rev, snap.revision, arch_stale).stale)
        ev = _sync_eval_staleness(db, row, req_rev, snap.revision, arch_stale, pipe_stale)
        try:
            updated = rerank_evaluation(
                ev,
                preference_profile_name=str(payload.get("preference_profile_name", "balanced")),
                custom_weights=payload.get("custom_weights"),
            )
        except ValueError as exc:
            raise HTTPException(422 if "weight" in str(exc).lower() else 409, str(exc)) from exc
        row.preference_profile_name = updated.preference_profile.name
        row.result_json = updated.model_dump_json()
        db.commit()
        return updated.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/evaluations/{evaluation_id}/candidates/{candidate_id}/handoff")
    def export_project_m46_handoff(
        workspace_id: str, project_id: str, evaluation_id: str, candidate_id: str,
        session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(CompatibilityEvaluationRecord).where(
                CompatibilityEvaluationRecord.id == evaluation_id,
                CompatibilityEvaluationRecord.workspace_id == workspace_id,
                CompatibilityEvaluationRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Compatibility evaluation not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Architecture generation missing.")
        arch_res = _sync_arch_staleness(db, arch_row, req_rev, snap.revision)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        if pipe_row is None:
            raise HTTPException(409, "Pipeline generation missing.")
        pipe_res = _sync_pipe_staleness(db, pipe_row, req_rev, snap.revision, arch_res.stale)
        ev = _sync_eval_staleness(db, row, req_rev, snap.revision, arch_res.stale, pipe_res.stale)
        try:
            return export_m46_handoff(ev, candidate_id, arch_res, pipe_res).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _save_bundle(db, bundle: ArtifactBundle) -> None:
        db.add(
            ArtifactBundleRecord(
                id=bundle.bundle_id,
                workspace_id=bundle.workspace_id,
                project_id=bundle.project_id,
                requirements_revision=bundle.requirements_revision,
                architecture_candidate_id=bundle.architecture_candidate_id,
                pipeline_candidate_id=bundle.pipeline_candidate_id,
                evaluation_id=bundle.evaluation_id,
                source_revision=bundle.source_revision,
                bundle_fingerprint=bundle.bundle_fingerprint,
                status=bundle.status,
                stale=bundle.stale,
                bundle_json=bundle.model_dump_json(),
                created_at=bundle.created_at,
            )
        )
        db.commit()

    def _sync_bundle_staleness(
        db, row: ArtifactBundleRecord, req_rev: int, src_rev: str | None, eval_stale: bool
    ) -> ArtifactBundle:
        b = ArtifactBundle.model_validate_json(row.bundle_json)
        checked = invalidate_artifact_bundle(
            b,
            current_requirements_revision=req_rev,
            current_source_revision=src_rev,
            evaluation_stale=eval_stale,
        )
        if checked.stale and not b.stale:
            row.stale = True
            row.status = checked.status
            row.bundle_json = checked.model_dump_json()
            db.commit()
        return checked

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/artifacts")
    def list_project_artifacts(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_stale = bool(arch_row and _sync_arch_staleness(db, arch_row, req_rev, snap.revision).stale)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        pipe_stale = bool(pipe_row and _sync_pipe_staleness(db, pipe_row, req_rev, snap.revision, arch_stale).stale)
        eval_row = db.scalar(
            select(CompatibilityEvaluationRecord)
            .where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id)
            .order_by(CompatibilityEvaluationRecord.created_at.desc())
        )
        eval_stale = bool(eval_row and _sync_eval_staleness(db, eval_row, req_rev, snap.revision, arch_stale, pipe_stale).stale)
        rows = db.scalars(
            select(ArtifactBundleRecord)
            .where(ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id)
            .order_by(ArtifactBundleRecord.created_at.desc())
        ).all()
        bundles = [_sync_bundle_staleness(db, r, req_rev, snap.revision, eval_stale).model_dump(mode="json") for r in rows]
        return {"latest": bundles[0] if bundles else None, "bundles": bundles}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/artifacts/compile")
    def compile_project_artifacts(
        workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        raw_texts = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in docs_list if getattr(d, "path", "")}
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            raise HTTPException(409, "Extract requirements before compiling artifacts.")
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Generate architectures before compiling artifacts.")
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision, snap.revision)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        if pipe_row is None:
            raise HTTPException(409, "Enumerate pipelines before compiling artifacts.")
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(
            select(CompatibilityEvaluationRecord)
            .where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id)
            .order_by(CompatibilityEvaluationRecord.created_at.desc())
        )
        if eval_row is None:
            raise HTTPException(409, "Run compatibility evaluation before compiling artifacts.")
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)

        candidate_id = str(payload.get("candidate_id") or "")
        if not candidate_id:
            avail = eval_res.eligible_ranked + eval_res.conditional_opportunities
            if not avail:
                raise HTTPException(409, "No eligible or conditional candidate available for compilation.")
            candidate_id = avail[0]
        try:
            bundle = compile_engineering_artifacts(
                prof, snap, arch_res, pipe_res, eval_res,
                request=ArtifactCompilationRequest(workspace_id=workspace_id, project_id=project_id, candidate_id=candidate_id),
                raw_texts=raw_texts,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _save_bundle(db, bundle)
        return bundle.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/artifacts/{bundle_id}/export")
    def export_project_artifact_bundle(
        workspace_id: str, project_id: str, bundle_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(ArtifactBundleRecord).where(
                ArtifactBundleRecord.id == bundle_id,
                ArtifactBundleRecord.workspace_id == workspace_id,
                ArtifactBundleRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Artifact bundle not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        bundle = _sync_bundle_staleness(db, row, req_rev, snap.revision, False)
        try:
            zbytes = export_safe_zip_bytes(bundle)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(
            content=zbytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{bundle_id}.zip"'},
        )

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/artifacts/{bundle_id}/handoff")
    def export_project_m47_handoff(
        workspace_id: str, project_id: str, bundle_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(ArtifactBundleRecord).where(
                ArtifactBundleRecord.id == bundle_id,
                ArtifactBundleRecord.workspace_id == workspace_id,
                ArtifactBundleRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Artifact bundle not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = (
            EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
            if req_row
            else build_or_refine_requirements_profile(workspace_id, project_id, snap, raw_docs=docs_list)
        )
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        if pipe_row is None:
            raise HTTPException(409, "Pipeline generation missing.")
        pipe_res = PipelineGenerationResult.model_validate_json(pipe_row.result_json)
        bundle = _sync_bundle_staleness(db, row, prof.revision, snap.revision, False)
        try:
            return export_m47_handoff(bundle, prof, pipe_res).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _save_cost_estimate(db, est: CostEstimationResult) -> None:
        db.add(
            CostEstimateRecord(
                id=est.estimate_id,
                workspace_id=est.workspace_id,
                project_id=est.project_id,
                requirements_revision=est.requirements_revision,
                architecture_candidate_id=est.architecture_candidate_id,
                pipeline_candidate_id=est.pipeline_candidate_id,
                evaluation_id=est.evaluation_id,
                artifact_bundle_id=est.artifact_bundle_id,
                source_revision=est.source_revision,
                estimate_fingerprint=est.estimate_fingerprint,
                status=est.status,
                stale=est.stale,
                estimate_json=est.model_dump_json(),
                created_at=time.time_ns() // 1000,
            )
        )
        db.commit()

    def _sync_cost_staleness(db, row: CostEstimateRecord, req_rev: int, src_rev: str | None) -> CostEstimationResult:
        est = CostEstimationResult.model_validate_json(row.estimate_json)
        if not est.stale and (req_rev != est.requirements_revision or (src_rev and src_rev != est.source_revision)):
            checked = invalidate_cost_estimate(est, current_requirements_revision=req_rev, current_source_revision=src_rev)
            row.stale = True
            row.status = checked.status
            row.estimate_json = checked.model_dump_json()
            db.commit()
            return checked
        return est

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/costs/sources")
    def list_project_pricing_sources(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _project_docs_and_snap(db, workspace_id, project_id)
        reg = build_default_pricing_registry()
        return {"catalogue_version": reg.version, "adapters": [a.model_dump(mode="json") for a in reg.list_adapters()]}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/costs/refresh-pricing")
    def refresh_project_pricing_sources(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        _project_docs_and_snap(db, workspace_id, project_id)
        reg = build_default_pricing_registry()
        results = [fetch_official_pricing_status(a.source.source_url, gateway=None) for a in reg.list_adapters()]
        return {"catalogue_version": reg.version, "live_retrieval": results}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/costs")
    def list_project_cost_estimates(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        rows = db.scalars(
            select(CostEstimateRecord)
            .where(CostEstimateRecord.workspace_id == workspace_id, CostEstimateRecord.project_id == project_id)
            .order_by(CostEstimateRecord.created_at.desc())
        ).all()
        estimates = [_sync_cost_staleness(db, r, req_rev, snap.revision).model_dump(mode="json") for r in rows]
        return {"latest": estimates[0] if estimates else None, "estimates": estimates}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/costs/estimate")
    def estimate_project_cost(
        workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            raise HTTPException(409, "Extract requirements before estimating costs.")
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Generate architectures before estimating costs.")
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision, snap.revision)
        pipe_row = db.scalar(
            select(PipelineGenerationRecord)
            .where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id)
            .order_by(PipelineGenerationRecord.created_at.desc())
        )
        if pipe_row is None:
            raise HTTPException(409, "Enumerate pipelines before estimating costs.")
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(
            select(CompatibilityEvaluationRecord)
            .where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id)
            .order_by(CompatibilityEvaluationRecord.created_at.desc())
        )
        if eval_row is None:
            raise HTTPException(409, "Run compatibility evaluation before estimating costs.")
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)

        bundle_row = db.scalar(
            select(ArtifactBundleRecord)
            .where(ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id)
            .order_by(ArtifactBundleRecord.created_at.desc())
        )
        bundle_obj = _sync_bundle_staleness(db, bundle_row, prof.revision, snap.revision, eval_res.stale) if bundle_row else None

        candidate_id = str(payload.get("candidate_id") or "")
        if not candidate_id:
            avail = eval_res.eligible_ranked + eval_res.conditional_opportunities
            if not avail:
                raise HTTPException(409, "No eligible or conditional candidate available for cost estimation.")
            candidate_id = avail[0]

        scen_data = payload.get("scenario") if isinstance(payload.get("scenario"), dict) else {}
        try:
            scenario = UsageScenario.model_validate(scen_data)
            est = estimate_candidate_cost(
                prof, arch_res, pipe_res, eval_res,
                request=CostEstimationRequest(workspace_id=workspace_id, project_id=project_id, candidate_id=candidate_id, scenario=scenario),
                bundle=bundle_obj,
                source_revision=snap.revision,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _save_cost_estimate(db, est)
        if payload.get("apply_to_evaluation", True):
            updated_eval = apply_financial_evidence_to_evaluation(eval_res, [est])
            eval_row.result_json = updated_eval.model_dump_json()
            db.commit()
        return est.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/scenario")
    def update_project_cost_scenario(
        workspace_id: str, project_id: str, estimate_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        row = db.scalar(
            select(CostEstimateRecord).where(
                CostEstimateRecord.id == estimate_id,
                CostEstimateRecord.workspace_id == workspace_id,
                CostEstimateRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Cost estimate not found.")
        prior = CostEstimationResult.model_validate_json(row.estimate_json)
        payload = body or {}
        scen_data = {**prior.usage_scenario.model_dump(mode="json"), **payload, "revision": prior.usage_scenario.revision + 1}
        return estimate_project_cost(
            workspace_id=workspace_id, project_id=project_id,
            body={"candidate_id": f"{prior.architecture_candidate_id}::{prior.pipeline_candidate_id}" if "::" in prior.architecture_candidate_id else None, "scenario": scen_data},
            session=session, db=db,
        ) if False else _recalc_from_prior(db, workspace_id, project_id, prior, scen_data)

    def _recalc_from_prior(db, workspace_id: str, project_id: str, prior: CostEstimationResult, scen_data: dict) -> dict:
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_res = _sync_arch_staleness(db, _latest_arch_row(db, workspace_id, project_id), prof.revision, snap.revision)
        pipe_row = db.scalar(select(PipelineGenerationRecord).where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id).order_by(PipelineGenerationRecord.created_at.desc()))
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)
        cand_id = next(e.candidate_id for e in eval_res.evaluations if e.architecture_candidate_id == prior.architecture_candidate_id and e.pipeline_candidate_id == prior.pipeline_candidate_id)
        try:
            scenario = UsageScenario.model_validate(scen_data)
            est = estimate_candidate_cost(
                prof, arch_res, pipe_res, eval_res,
                request=CostEstimationRequest(workspace_id=workspace_id, project_id=project_id, candidate_id=cand_id, scenario=scenario),
                source_revision=snap.revision,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _save_cost_estimate(db, est)
        return est.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/handoff")
    def export_project_m48_handoff(
        workspace_id: str, project_id: str, estimate_id: str, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(
            select(CostEstimateRecord).where(
                CostEstimateRecord.id == estimate_id,
                CostEstimateRecord.workspace_id == workspace_id,
                CostEstimateRecord.project_id == project_id,
            )
        )
        if row is None:
            raise HTTPException(404, "Cost estimate not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        est = _sync_cost_staleness(db, row, req_rev, snap.revision)
        try:
            return export_m48_handoff(est).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def _save_comparison(db, cmp_snap: EngineeringComparisonSnapshot) -> None:
        db.add(
            ComparisonSnapshotRecord(
                id=cmp_snap.comparison_id,
                workspace_id=cmp_snap.workspace_id,
                project_id=cmp_snap.project_id,
                requirements_revision=cmp_snap.requirements_revision,
                source_revision=cmp_snap.source_revision,
                evaluation_id=cmp_snap.evaluation_id,
                comparison_fingerprint=cmp_snap.comparison_fingerprint,
                stale=cmp_snap.stale,
                comparison_json=cmp_snap.model_dump_json(),
                created_at=time.time_ns() // 1000,
            )
        )
        db.commit()

    def _sync_comparison_staleness(db, row: ComparisonSnapshotRecord, req_rev: int, src_rev: str) -> EngineeringComparisonSnapshot:
        cmp_obj = EngineeringComparisonSnapshot.model_validate_json(row.comparison_json)
        if not cmp_obj.stale and (req_rev != cmp_obj.requirements_revision or src_rev != cmp_obj.source_revision):
            checked = invalidate_comparison_snapshot(cmp_obj, current_requirements_revision=req_rev, current_source_revision=src_rev)
            row.stale = True
            row.comparison_json = checked.model_dump_json()
            db.commit()
            return checked
        return cmp_obj

    def _save_decision(db, dec: EngineeringDecisionRecord) -> None:
        db.add(
            EngineeringDecisionRecordDB(
                id=dec.decision_id,
                revision=dec.revision,
                workspace_id=dec.workspace_id,
                project_id=dec.project_id,
                comparison_id=dec.comparison_id,
                requirements_revision=dec.requirements_revision,
                selected_candidate_id=dec.selected_identity.candidate_id,
                status=dec.status,
                stale=dec.stale,
                decision_json=dec.model_dump_json(),
                created_at=time.time_ns() // 1000,
            )
        )
        db.commit()

    def _sync_decision_staleness(db, row: EngineeringDecisionRecordDB, req_rev: int, eval_res: CompatibilityEvaluationResult | None = None) -> EngineeringDecisionRecord:
        dec = EngineeringDecisionRecord.model_validate_json(row.decision_json)
        hard_viol = bool(eval_res and dec.selected_identity.candidate_id in eval_res.rejected_excluded)
        if not dec.stale and (req_rev != dec.requirements_revision or hard_viol):
            checked = invalidate_engineering_decision(dec, current_requirements_revision=req_rev, hard_budget_violated=hard_viol)
            row.stale = True
            row.status = checked.status
            row.decision_json = checked.model_dump_json()
            db.commit()
            return checked
        return dec

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/comparisons")
    def list_project_comparisons(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        rows = db.scalars(
            select(ComparisonSnapshotRecord)
            .where(ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id)
            .order_by(ComparisonSnapshotRecord.created_at.desc())
        ).all()
        items = [_sync_comparison_staleness(db, r, req_rev, snap.revision).model_dump(mode="json") for r in rows]
        return {"latest": items[0] if items else None, "comparisons": items}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/comparisons")
    def create_project_comparison(workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        if req_row is None:
            raise HTTPException(409, "Extract requirements before creating comparison.")
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        if arch_row is None:
            raise HTTPException(409, "Generate architectures before creating comparison.")
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision, snap.revision)
        pipe_row = db.scalar(select(PipelineGenerationRecord).where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id).order_by(PipelineGenerationRecord.created_at.desc()))
        if pipe_row is None:
            raise HTTPException(409, "Enumerate pipelines before creating comparison.")
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        if eval_row is None:
            raise HTTPException(409, "Evaluate compatibility before creating comparison.")
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)

        bundle_rows = db.scalars(select(ArtifactBundleRecord).where(ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id).order_by(ArtifactBundleRecord.created_at.desc())).all()
        bundles = [_sync_bundle_staleness(db, br, prof.revision, snap.revision, eval_res.stale) for br in bundle_rows[:5]]
        cost_rows = db.scalars(select(CostEstimateRecord).where(CostEstimateRecord.workspace_id == workspace_id, CostEstimateRecord.project_id == project_id).order_by(CostEstimateRecord.created_at.desc())).all()
        estimates = [_sync_cost_staleness(db, cr, prof.revision, snap.revision) for cr in cost_rows[:10]]

        req_obj = EngineeringComparisonRequest(
            workspace_id=workspace_id,
            project_id=project_id,
            max_alternatives=int(payload.get("max_alternatives", 12)),
            include_rejected=bool(payload.get("include_rejected", True)),
            filter_ci_engine=payload.get("filter_ci_engine"),
            preference_profile_name=payload.get("preference_profile_name"),
        )
        try:
            cmp_snap = build_comparison_snapshot(prof, snap, arch_res, pipe_res, eval_res, request=req_obj, bundles=bundles, estimates=estimates)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _save_comparison(db, cmp_snap)
        return cmp_snap.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/comparisons/{comparison_id}/preferences")
    def update_comparison_preferences_route(workspace_id: str, project_id: str, comparison_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        pref_name = str(payload.get("preference_profile_name") or "balanced")
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_res = _sync_arch_staleness(db, _latest_arch_row(db, workspace_id, project_id), prof.revision, snap.revision)
        pipe_res = _sync_pipe_staleness(db, db.scalar(select(PipelineGenerationRecord).where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id).order_by(PipelineGenerationRecord.created_at.desc())), prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)
        bundle_rows = db.scalars(select(ArtifactBundleRecord).where(ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id).order_by(ArtifactBundleRecord.created_at.desc())).all()
        bundles = [_sync_bundle_staleness(db, br, prof.revision, snap.revision, eval_res.stale) for br in bundle_rows[:5]]
        cost_rows = db.scalars(select(CostEstimateRecord).where(CostEstimateRecord.workspace_id == workspace_id, CostEstimateRecord.project_id == project_id).order_by(CostEstimateRecord.created_at.desc())).all()
        estimates = [_sync_cost_staleness(db, cr, prof.revision, snap.revision) for cr in cost_rows[:10]]
        try:
            updated_eval, cmp_snap = recompare_with_preferences(
                prof, snap, arch_res, pipe_res, eval_res,
                preference_profile_name=pref_name,
                request=EngineeringComparisonRequest(workspace_id=workspace_id, project_id=project_id, preference_profile_name=pref_name),
                bundles=bundles, estimates=estimates,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        eval_row.result_json = updated_eval.model_dump_json()
        db.commit()
        _save_comparison(db, cmp_snap)
        return cmp_snap.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/comparisons/{comparison_id}/scenario")
    def update_comparison_scenario_route(workspace_id: str, project_id: str, comparison_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json)
        arch_res = _sync_arch_staleness(db, _latest_arch_row(db, workspace_id, project_id), prof.revision, snap.revision)
        pipe_res = _sync_pipe_staleness(db, db.scalar(select(PipelineGenerationRecord).where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id).order_by(PipelineGenerationRecord.created_at.desc())), prof.revision, snap.revision, arch_res.stale)
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision, snap.revision, arch_res.stale, pipe_res.stale)
        bundle_rows = db.scalars(select(ArtifactBundleRecord).where(ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id).order_by(ArtifactBundleRecord.created_at.desc())).all()
        bundles = [_sync_bundle_staleness(db, br, prof.revision, snap.revision, eval_res.stale) for br in bundle_rows[:5]]
        try:
            scenario = UsageScenario.model_validate(payload)
            estimates, updated_eval, cmp_snap = recompare_with_scenario(
                prof, snap, arch_res, pipe_res, eval_res,
                scenario=scenario,
                request=EngineeringComparisonRequest(workspace_id=workspace_id, project_id=project_id, scenario=scenario),
                bundles=bundles,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        for est in estimates:
            _save_cost_estimate(db, est)
        eval_row.result_json = updated_eval.model_dump_json()
        db.commit()
        _save_comparison(db, cmp_snap)
        return cmp_snap.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/decisions")
    def list_project_decisions(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        eval_res = CompatibilityEvaluationResult.model_validate_json(eval_row.result_json) if eval_row else None
        rows = db.scalars(
            select(EngineeringDecisionRecordDB)
            .where(EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id)
            .order_by(EngineeringDecisionRecordDB.revision.desc(), EngineeringDecisionRecordDB.created_at.desc())
        ).all()
        decisions = [_sync_decision_staleness(db, r, req_rev, eval_res).model_dump(mode="json") for r in rows]
        return {"latest": decisions[0] if decisions else None, "decisions": decisions}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/decisions/select")
    def select_project_decision(workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row is not None else 1
        cmp_id = str(payload.get("comparison_id") or "")
        cmp_row = (
            db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.id == cmp_id, ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id))
            if cmp_id
            else db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id).order_by(ComparisonSnapshotRecord.created_at.desc()))
        )
        if cmp_row is None:
            raise HTTPException(409, "Create a comparison snapshot before selecting an alternative.")
        cmp_obj = _sync_comparison_staleness(db, cmp_row, req_rev, snap.revision)
        prior_row = db.scalar(
            select(EngineeringDecisionRecordDB)
            .where(EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id)
            .order_by(EngineeringDecisionRecordDB.revision.desc(), EngineeringDecisionRecordDB.created_at.desc())
        )
        prior_dec = EngineeringDecisionRecord.model_validate_json(prior_row.decision_json) if prior_row else None
        cand_id = str(payload.get("candidate_id") or "")
        if not cand_id and cmp_obj.alternatives:
            avail = [a for a in cmp_obj.alternatives if a.ranking_group in {"ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES"}]
            if avail:
                cand_id = avail[0].identity.candidate_id
        try:
            dec = select_engineering_alternative(
                cmp_obj, candidate_id=cand_id, actor_id=str(getattr(session, "user_id", "owner")),
                rationale=str(payload.get("rationale") or ""), prior_decision=prior_dec,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _save_decision(db, dec)
        return dec.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/decisions/{decision_id}/package")
    def export_project_decision_package(workspace_id: str, project_id: str, decision_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(select(EngineeringDecisionRecordDB).where(EngineeringDecisionRecordDB.id == decision_id, EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id))
        if row is None:
            raise HTTPException(404, "Engineering decision not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        dec = _sync_decision_staleness(db, row, req_rev)
        cmp_row = db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.id == dec.comparison_id, ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id))
        cmp_obj = _sync_comparison_staleness(db, cmp_row, req_rev, snap.revision)
        bundle = None
        if dec.artifact_bundle_id:
            br = db.scalar(select(ArtifactBundleRecord).where(ArtifactBundleRecord.id == dec.artifact_bundle_id, ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id))
            if br:
                bundle = ArtifactBundle.model_validate_json(br.bundle_json)
        est = None
        if dec.cost_estimate_id:
            cr = db.scalar(select(CostEstimateRecord).where(CostEstimateRecord.id == dec.cost_estimate_id, CostEstimateRecord.workspace_id == workspace_id, CostEstimateRecord.project_id == project_id))
            if cr:
                est = CostEstimationResult.model_validate_json(cr.estimate_json)
        try:
            zbytes = export_engineering_package_zip(dec, cmp_obj, bundle=bundle, estimate=est)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(content=zbytes, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{decision_id}-package.zip"'})

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/decisions/{decision_id}/handoff")
    def export_project_m49_handoff(workspace_id: str, project_id: str, decision_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        row = db.scalar(select(EngineeringDecisionRecordDB).where(EngineeringDecisionRecordDB.id == decision_id, EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id))
        if row is None:
            raise HTTPException(404, "Engineering decision not found.")
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else row.requirements_revision
        dec = _sync_decision_staleness(db, row, req_rev)
        cmp_row = db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.id == dec.comparison_id, ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id))
        cmp_obj = _sync_comparison_staleness(db, cmp_row, req_rev, snap.revision)
        try:
            return export_m49_handoff(dec, cmp_obj).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/workflow")
    def get_project_workflow(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else 1
        rows = db.scalars(
            select(EngineeringWorkflowRecord)
            .where(EngineeringWorkflowRecord.workspace_id == workspace_id, EngineeringWorkflowRecord.project_id == project_id)
            .order_by(EngineeringWorkflowRecord.revision.desc(), EngineeringWorkflowRecord.created_at.desc())
        ).all()
        items = []
        for r in rows:
            wf = EngineeringRecommendationResult.model_validate_json(r.workflow_json)
            if not wf.stale and (wf.requirements_revision != req_rev or wf.source_revision != snap.revision):
                wf = wf.model_copy(update={"stale": True, "status": "STALE", "invalidation_reasons": ["Upstream revision changed."]})
                r.stale = True
                r.status = "STALE"
                r.workflow_json = wf.model_dump_json()
                db.commit()
            items.append(wf.model_dump(mode="json"))
        return {"latest": items[0] if items else None, "workflows": items}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/workflow/recommend")
    def run_project_recommendation_workflow(
        workspace_id: str, project_id: str, body: dict | None = None, session=Depends(auth), db=Depends(get_db)
    ):
        membership(db, session, workspace_id, owner=True)
        payload = body or {}
        _proj, docs_list, snap = _project_docs_and_snap(db, workspace_id, project_id)
        raw_texts = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in docs_list if getattr(d, "path", "")}

        req_row = _latest_req_row(db, workspace_id, project_id)
        prof = EngineeringRequirementsProfile.model_validate_json(req_row.profile_json) if req_row else None
        arch_row = _latest_arch_row(db, workspace_id, project_id)
        arch_res = _sync_arch_staleness(db, arch_row, prof.revision if prof else 1, snap.revision) if arch_row else None
        pipe_row = db.scalar(select(PipelineGenerationRecord).where(PipelineGenerationRecord.workspace_id == workspace_id, PipelineGenerationRecord.project_id == project_id).order_by(PipelineGenerationRecord.created_at.desc()))
        pipe_res = _sync_pipe_staleness(db, pipe_row, prof.revision if prof else 1, snap.revision, arch_res.stale if arch_res else False) if pipe_row else None
        eval_row = db.scalar(select(CompatibilityEvaluationRecord).where(CompatibilityEvaluationRecord.workspace_id == workspace_id, CompatibilityEvaluationRecord.project_id == project_id).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        eval_res = _sync_eval_staleness(db, eval_row, prof.revision if prof else 1, snap.revision, arch_res.stale if arch_res else False, pipe_res.stale if pipe_res else False) if eval_row else None
        cmp_row = db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id).order_by(ComparisonSnapshotRecord.created_at.desc()))
        cmp_obj = _sync_comparison_staleness(db, cmp_row, prof.revision if prof else 1, snap.revision) if cmp_row else None
        dec_row = db.scalar(select(EngineeringDecisionRecordDB).where(EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id).order_by(EngineeringDecisionRecordDB.revision.desc(), EngineeringDecisionRecordDB.created_at.desc()))
        dec_obj = _sync_decision_staleness(db, dec_row, prof.revision if prof else 1, eval_res) if dec_row else None
        prior_wf_row = db.scalar(select(EngineeringWorkflowRecord).where(EngineeringWorkflowRecord.workspace_id == workspace_id, EngineeringWorkflowRecord.project_id == project_id).order_by(EngineeringWorkflowRecord.revision.desc(), EngineeringWorkflowRecord.created_at.desc()))
        prior_wf = EngineeringRecommendationResult.model_validate_json(prior_wf_row.workflow_json) if prior_wf_row else None

        wf_req = EngineeringRecommendationRequest(
            workspace_id=workspace_id,
            project_id=project_id,
            conversation_id=payload.get("conversation_id"),
            thread_id=payload.get("thread_id"),
            intent=payload.get("intent", "full_recommendation"),
            user_message=str(payload.get("user_message") or ""),
            preference_profile_name=payload.get("preference_profile_name"),
        )
        try:
            wf_res, artifacts = orchestrate_engineering_workflow(
                snap, request=wf_req, profile=prof, arch_result=arch_res, pipe_result=pipe_res,
                eval_result=eval_res, comparison=cmp_obj, decision=dec_obj, raw_texts=raw_texts, prior_workflow=prior_wf,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

        if artifacts.get("profile") and (prof is None or artifacts["profile"].revision != prof.revision):
            _save_req_profile(db, artifacts["profile"])
        if artifacts.get("arch_result") and (arch_res is None or artifacts["arch_result"].generation_id != arch_res.generation_id):
            _save_arch_result(db, artifacts["arch_result"])
        if artifacts.get("pipe_result") and (pipe_res is None or artifacts["pipe_result"].generation_id != pipe_res.generation_id):
            _save_pipe_result(db, artifacts["pipe_result"])
        if artifacts.get("eval_result") and (eval_res is None or artifacts["eval_result"].evaluation_id != eval_res.evaluation_id):
            _save_eval_result(db, artifacts["eval_result"])
        if artifacts.get("comparison") and (cmp_obj is None or artifacts["comparison"].comparison_id != cmp_obj.comparison_id):
            _save_comparison(db, artifacts["comparison"])
        if artifacts.get("estimate"):
            _save_cost_estimate(db, artifacts["estimate"])
        if artifacts.get("bundle"):
            _save_bundle(db, artifacts["bundle"])

        db.add(EngineeringWorkflowRecord(
            id=wf_res.workflow_id, revision=wf_res.revision, workspace_id=workspace_id, project_id=project_id,
            conversation_id=wf_res.conversation_id, thread_id=wf_res.thread_id, requirements_revision=wf_res.requirements_revision,
            status=wf_res.status, stale=wf_res.stale, workflow_json=wf_res.model_dump_json(), created_at=time.time_ns() // 1000,
        ))
        db.commit()
        return wf_res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/workflow/{workflow_id}/handoff")
    def export_project_m50_handoff(workspace_id: str, project_id: str, workflow_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        _proj, _docs, snap = _project_docs_and_snap(db, workspace_id, project_id)
        wf_row = db.scalar(select(EngineeringWorkflowRecord).where(EngineeringWorkflowRecord.id == workflow_id, EngineeringWorkflowRecord.workspace_id == workspace_id, EngineeringWorkflowRecord.project_id == project_id))
        if wf_row is None:
            raise HTTPException(404, "Workflow record not found.")
        wf = EngineeringRecommendationResult.model_validate_json(wf_row.workflow_json)
        if wf.stale:
            raise HTTPException(409, "Workflow is STALE; re-run recommendation before exporting M50 handoff.")
        dec_row = db.scalar(select(EngineeringDecisionRecordDB).where(EngineeringDecisionRecordDB.workspace_id == workspace_id, EngineeringDecisionRecordDB.project_id == project_id).order_by(EngineeringDecisionRecordDB.revision.desc(), EngineeringDecisionRecordDB.created_at.desc()))
        cmp_row = db.scalar(select(ComparisonSnapshotRecord).where(ComparisonSnapshotRecord.workspace_id == workspace_id, ComparisonSnapshotRecord.project_id == project_id).order_by(ComparisonSnapshotRecord.created_at.desc()))
        if dec_row is None or cmp_row is None:
            raise HTTPException(409, "Select an engineering alternative before exporting M50 handoff.")
        dec = _sync_decision_staleness(db, dec_row, wf.requirements_revision)
        cmp_obj = _sync_comparison_staleness(db, cmp_row, wf.requirements_revision, snap.revision)
        bundle = None
        if dec.artifact_bundle_id:
            br = db.scalar(select(ArtifactBundleRecord).where(ArtifactBundleRecord.id == dec.artifact_bundle_id, ArtifactBundleRecord.workspace_id == workspace_id, ArtifactBundleRecord.project_id == project_id))
            if br:
                bundle = ArtifactBundle.model_validate_json(br.bundle_json)
        try:
            return export_m50_handoff(dec, cmp_obj, repository_source_id=project_id, bundle=bundle).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/workspaces/{workspace_id}/pipelines/synthesize")
    def synthesize_pipelines(workspace_id: str, body: PipelineSynthesizeInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        constraints = ProjectConstraints(
            team_size=body.team_size,
            budget_sensitivity=body.budget_sensitivity,
            prefer_managed=body.prefer_managed,
            require_kubernetes=body.require_kubernetes,
            allow_self_hosted=body.allow_self_hosted,
        )
        return v3_synthesizer.synthesize(constraints=constraints, has_docker=body.has_docker).model_dump()

    @router.get("/workspaces/{workspace_id}/capabilities")
    def list_v3_capabilities(workspace_id: str, technology: str | None = None, q: str | None = None,
                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        legacy = [c.model_dump() for c in v3_capabilities.list_all(technology=technology)]
        try:
            managed_items = composio_routes.managed_discovery_for_user(
                workspace_id, session.user_id, technology or ""
            )
        except Exception:
            managed_items = []
        try:
            resolution, _key = workspace_model_resolution(db, workspace_id, "chat", agent=True, required=False)
            readiness = resolution.public()
        except Exception:
            readiness = None
        catalog = build_workspace_catalog(
            db=db, workspace_id=workspace_id, actor_id=session.user_id,
            managed_items=managed_items,
            connector_definitions=connector_registry.list_definitions(),
            model_resolution=readiness,
        )
        if technology and technology.strip():
            needle = technology.strip().lower()
            def _tech_match(entry):
                values = {str(entry.get(field) or "").lower() for field in ("technology", "domain", "toolkit", "id")}
                return any(needle in value for value in values if value)
            catalog = [entry for entry in catalog if _tech_match(entry)]
        if q and q.strip():
            tokens = [token for token in q.strip().lower().replace("_", " ").replace(".", " ").split() if token]
            if tokens:
                def _query_match(entry):
                    hay = " ".join(str(entry.get(field) or "") for field in (
                        "id", "label", "domain", "technology", "toolkit", "description",
                        "governing_tool", "governing_specialist",
                    )).lower()
                    return any(token in hay for token in tokens)
                catalog = [entry for entry in catalog if _query_match(entry)]
        return {
            "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
            "capabilities": legacy,
            "catalog": catalog,
            "model_readiness": readiness,
        }

    def read_knowledge_connector(workspace_id, query, session, db, limit=5):
        member = membership(db, session, workspace_id)
        control = enforce_control(db, workspace_id, mutating=False)

        def revalidate():
            membership(db, session, workspace_id)
            require_knowledge_connection(db, workspace_id)

        revalidate()
        result = run_connector_read(
            knowledge_connector, {"query": query, "limit": limit}, role=member.role, action="mercurivops.knowledge.read",
            permission="workspace:read", control=control,
            context=knowledge_connector.AuthorizedKnowledge(workspace_id, v3_knowledge),
            revalidate=revalidate,
        )
        record_audit(db, workspace_id, session.user_id, knowledge_connector.CAPABILITY_ID,
                     "stored_knowledge", "allow", f"matches={len(result.matches)}")
        db.commit()
        return result

    @router.get("/workspaces/{workspace_id}/knowledge/catalogue")
    def list_knowledge_catalogue(workspace_id: str, q: str = "", session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        scheduler = KnowledgeRefreshScheduler(factory)
        matches = []
        if q.strip():
            result = read_knowledge_connector(workspace_id, q.strip(), session, db)
            matches = result.model_dump(mode="json")["matches"]
        sources = db.scalars(select(TechKnowledgeSource).where(
            TechKnowledgeSource.policy_state == "enabled", ~TechKnowledgeSource.auth_required,
        ).order_by(TechKnowledgeSource.technology_id, TechKnowledgeSource.id).limit(50)) if member.role == "owner" and not q.strip() else ()
        return {
            "technologies": v3_knowledge.list_technologies(),
            "queue_status": scheduler.queue_status(),
            "matches": matches,
            "refresh_sources": [{"id": row.id, "technology": row.technology_id,
                                 "freshness": row.freshness_status, "last_refresh_at": row.last_succeeded_at}
                                for row in sources],
        }

    @router.post("/workspaces/{workspace_id}/knowledge/refresh")
    def trigger_knowledge_refresh(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        scheduler = KnowledgeRefreshScheduler(factory)
        enqueued = scheduler.enqueue_due_jobs(limit=3)
        worker = KnowledgeIngestionWorker(factory, ResearchService(store=v3_knowledge))
        run_res = worker.run_once(f"api_{workspace_id}")
        return {"enqueued_jobs": enqueued, "worker_result": run_res, "queue_status": scheduler.queue_status()}

    @router.get("/workspaces/{workspace_id}/knowledge/{technology}")
    def lookup_v3_knowledge(workspace_id: str, technology: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        require_knowledge_connection(db, workspace_id)
        result = v3_knowledge.lookup(technology, workspace_id=workspace_id)
        require_knowledge_connection(db, workspace_id)
        return result

    def require_knowledge_connection(db, workspace_id):
        if not knowledge_enabled(db, workspace_id):
            raise HTTPException(403, "Stored knowledge search connection is revoked or requires reconnection.")

    @router.get("/workspaces/{workspace_id}/research/providers")
    def list_research_providers(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        svc = ResearchService(store=v3_knowledge)
        return {"providers": svc.provider_matrix()}

    @router.post("/workspaces/{workspace_id}/research/query")
    def run_workspace_research(workspace_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        technology = str(body.get("technology", "")).strip()
        if not technology:
            raise HTTPException(422, "technology is required.")
        url = str(body.get("url", "")).strip() or None
        svc = ResearchService(store=v3_knowledge)
        return svc.research_documentation(technology, url=url)

    def authenticate_device(device_id, request, db, *, allow_revoked=False):
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            raise HTTPException(401, "Missing device bearer token.")
        raw = auth_header[7:].strip()
        dev = db.get(EnrolledDevice, device_id)
        if not dev or (dev.status == "revoked" and not allow_revoked) or dev.session_expires_at <= now():
            raise HTTPException(401, "Device session invalid, expired, or revoked.")
        if not hmac.compare_digest(dev.session_hash, digest(raw)):
            raise HTTPException(401, "Invalid device session credential.")
        if not allow_revoked and not current_membership(db, dev.enrolled_by, dev.workspace_id):
            raise HTTPException(401, "Device authority is unavailable.")
        owner = db.get(User, dev.enrolled_by, populate_existing=True)
        dev.principal = Principal(dev.enrolled_by, "device:" + dev.id, kind="device", credential_id=dev.id,
            authentication_method="device_bearer", channel="device", expires_at=dev.session_expires_at,
            scoped_workspace_id=dev.workspace_id, account_status=owner.status if owner else "UNAVAILABLE",
            assurance="evidence_submission_only" if allow_revoked else "device_credential_validated")
        return dev

    def device_auth(device_id: str, request: Request, db=Depends(get_db)):
        return authenticate_device(device_id, request, db)

    def device_result_auth(device_id: str, request: Request, db=Depends(get_db)):
        return authenticate_device(device_id, request, db, allow_revoked=True)

    @router.post("/workspaces/{workspace_id}/devices/enroll/start")
    def enroll_device_start(workspace_id: str, body: DeviceEnrollStartInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        raw_token = f"mvo_enr_{secrets.token_urlsafe(24)}"
        exp = now() + body.ttl_seconds
        db.add(LocalEnrollmentToken(
            token_hash=digest(raw_token),
            workspace_id=workspace_id,
            created_by=session.user_id,
            device_name=body.device_name,
            expires_at=exp,
            consumed_at=None,
            revoked=False,
        ))
        record_audit(db, workspace_id, session.user_id, "device.enroll_start", body.device_name, "allow", f"ttl={body.ttl_seconds}")
        db.commit()
        return {"enrollment_token": raw_token, "expires_at": exp, "workspace_id": workspace_id}

    @router.post("/workspaces/{workspace_id}/devices/enroll/complete")
    def enroll_device_complete(workspace_id: str, body: DeviceEnrollCompleteInput, db=Depends(get_db)):
        ts_now = now()
        tok_hash = digest(body.enrollment_token)
        tok = db.get(LocalEnrollmentToken, tok_hash)
        if not tok or tok.workspace_id != workspace_id or tok.revoked or tok.expires_at <= ts_now:
            raise HTTPException(401, "Invalid or expired enrollment token.")
        if not current_membership(db, tok.created_by, workspace_id):
            raise HTTPException(401, "Enrollment authority is unavailable.")
        upd = db.execute(
            update(LocalEnrollmentToken)
            .where(LocalEnrollmentToken.token_hash == tok_hash, LocalEnrollmentToken.consumed_at.is_(None))
            .values(consumed_at=ts_now)
        )
        if upd.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Enrollment token has already been consumed.")
        dev_id = identifier()
        session_secret = f"mvo_dev_{secrets.token_urlsafe(32)}"
        db.add(EnrolledDevice(
            id=dev_id,
            workspace_id=workspace_id,
            enrolled_by=tok.created_by,
            display_name=body.display_name,
            os_family=body.os_family,
            arch=body.arch,
            agent_version=body.agent_version,
            session_hash=digest(session_secret),
            session_expires_at=ts_now + 86400 * 7,
            capabilities_json=json.dumps(body.capabilities),
            environment_json="{}",
            status="online",
            last_seen_at=0,
            created_at=ts_now,
        ))
        record_audit(db, workspace_id, tok.created_by, "device.enrolled", dev_id, "allow", f"{body.display_name} ({body.os_family})")
        db.commit()
        return {"device_id": dev_id, "device_session_token": session_secret, "status": "online"}

    @router.get("/workspaces/{workspace_id}/integrations/broker")
    def get_active_integration_broker(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        from foundation.integrations.broker import get_active_integration_broker as _get_broker
        from foundation.integrations.openconnector_adapter import resolve_integration_broker_config

        membership(db, session, workspace_id)
        active = _get_broker()
        return active.public_config() if active is not None else resolve_integration_broker_config().public()

    @router.get("/workspaces/{workspace_id}/integrations/openconnector/status")
    def get_openconnector_status(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        from foundation.integrations.openconnector_adapter import (
            list_openconnector_auth_configs,
            list_openconnector_connections,
            resolve_integration_broker_config,
        )

        membership(db, session, workspace_id)
        broker = resolve_integration_broker_config().public()
        if broker["provider"] != "openconnector" or broker["status"] != "configured":
            return {
                "broker": broker,
                "reachable": False,
                "github_auth_configs": [],
                "github_connections": [],
                "github_ready": False,
                "github_connected": False,
                "reason": broker["reason"],
            }
        scoped_user_id = f"{workspace_id}:{session.user_id}"
        auth_cfgs = list_openconnector_auth_configs(toolkit="github")
        conns = list_openconnector_connections(toolkit="github", user_id=scoped_user_id)
        gh_cfgs = auth_cfgs.get("items") or []
        gh_conns = conns.get("items") or []
        gh_connected = any(str(c.get("status") or "").lower() in {"active", "connected"} for c in gh_conns)
        return {
            "broker": broker,
            "reachable": bool(auth_cfgs.get("ok") and conns.get("ok")),
            "github_auth_configs": gh_cfgs,
            "github_connections": gh_conns,
            "github_ready": len(gh_cfgs) >= 1,
            "github_connected": gh_connected,
            "reason": (
                "GitHub is connected via Open Connector."
                if gh_connected
                else (
                    "GitHub Auth Config is ready. Click Connect GitHub to sign in."
                    if gh_cfgs
                    else "Create a GitHub Auth Config in Open Connector first, then click Connect GitHub."
                )
            ),
        }

    @router.post("/workspaces/{workspace_id}/integrations/openconnector/github/connect-link")
    def create_openconnector_github_link(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        from foundation.integrations.openconnector_adapter import (
            create_openconnector_connect_link,
            list_openconnector_auth_configs,
            resolve_integration_broker_config,
        )

        membership(db, session, workspace_id)
        broker = resolve_integration_broker_config().public()
        if broker["provider"] != "openconnector" or broker["status"] != "configured":
            raise HTTPException(409, broker["reason"])
        auth_cfgs = list_openconnector_auth_configs(toolkit="github")
        if not auth_cfgs.get("ok"):
            raise HTTPException(502, auth_cfgs.get("reason") or "Unable to query Open Connector auth configs.")
        items = auth_cfgs.get("items") or []
        if len(items) == 0:
            raise HTTPException(
                409,
                {
                    "code": "connector.authConfig.AUTH_CONFIG_REQUIRED",
                    "message": "No GitHub Auth Config exists in your Open Connector project yet.",
                    "fix": "In Open Connector Cloud (https://openconnector.dev), open your project -> Auth Configs -> create a GitHub OAuth or GitHub App Auth Config (read:user, repo). Then click Connect GitHub again.",
                },
            )
        if len(items) > 1:
            raise HTTPException(
                409,
                {
                    "code": "AMBIGUOUS_AUTH_CONFIG",
                    "message": f"Found {len(items)} GitHub Auth Configs in Open Connector; keep one active or specify auth_config_id explicitly.",
                    "auth_config_ids": [i.get("id") for i in items],
                },
            )
        scoped_user_id = f"{workspace_id}:{session.user_id}"
        configured = os.getenv("OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID", "").strip()
        chosen = next((i for i in items if i.get("id") == configured), None) or next(
            (i for i in items if i.get("auth_method_id") == "github.app"), items[0]
        )
        result = create_openconnector_connect_link(
            toolkit="github",
            user_id=scoped_user_id,
            auth_config_id=str(chosen["id"]),
            scopes=None,
        )
        if not result.get("ok"):
            raise HTTPException(409 if result.get("status") == "auth_config_required" else 502, result)
        return result

    @router.get("/workspaces/{workspace_id}/integrations/openconnector/github/repos")
    def list_openconnector_github_repos(
        workspace_id: str,
        connection_id: str | None = None,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        from foundation.integrations.openconnector_adapter import (
            list_github_repos_via_openconnector,
            list_openconnector_connections,
            resolve_integration_broker_config,
        )

        membership(db, session, workspace_id)
        broker = resolve_integration_broker_config().public()
        if broker["provider"] != "openconnector" or broker["status"] != "configured":
            return {"connected": False, "repos": [], "reason": broker["reason"]}
        scoped_user_id = f"{workspace_id}:{session.user_id}"
        conns = list_openconnector_connections(toolkit="github", user_id=scoped_user_id)
        if not conns.get("ok"):
            raise HTTPException(502, conns.get("reason") or "Unable to query Open Connector connections.")
        active = [
            c for c in (conns.get("items") or [])
            if str(c.get("status") or "").lower() in {"active", "connected"} and c.get("id")
        ]
        if not active:
            return {"connected": False, "repos": [], "reason": "No active GitHub connection for this user in this workspace."}
        if connection_id:
            selected = [c for c in active if str(c.get("id")) == connection_id]
            if not selected:
                raise HTTPException(404, "Selected GitHub connection is not active for this user in this workspace.")
            conn_id = str(selected[0]["id"])
        elif len(active) > 1:
            raise HTTPException(409, {
                "code": "MULTIPLE_CONNECTIONS",
                "message": "Multiple active GitHub connections found for this user; pass connection_id explicitly.",
                "connection_ids": [str(c.get("id")) for c in active],
            })
        else:
            conn_id = str(active[0]["id"])
        result = list_github_repos_via_openconnector(connection_id=conn_id, per_page=30)
        if not result.get("ok"):
            raise HTTPException(502, result.get("reason") or "Failed to list GitHub repositories via Open Connector.")
        return {"connected": True, "connection_id": conn_id, "repos": result["repos"], "reason": result["reason"]}

    @router.post("/workspaces/{workspace_id}/integrations/openconnector/github/repositories", status_code=201)
    def connect_openconnector_repository(
        workspace_id: str, body: OpenConnectorRepositoryInput, session=Depends(auth), db=Depends(get_db),
    ):
        """Register, or refresh to the current head, a repository grant verified through Open Connector."""
        membership(db, session, workspace_id, owner=True)
        broker = active_integration_broker()
        if broker is None:
            raise HTTPException(409, "Open Connector is not the active integration provider.")
        user_id = session.user_id
        db.rollback()
        try:
            match = broker.find_github_repository(user_id=f"{workspace_id}:{user_id}", full_name=body.full_name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except (RuntimeError, KeyError, TypeError):
            raise HTTPException(502, "Could not verify GitHub repository access.") from None
        if not match:
            raise HTTPException(404, "The GitHub App is not installed on that repository for this user.")
        membership(db, session, workspace_id, owner=True)
        repo = db.scalar(select(Repository).where(Repository.workspace_id == workspace_id,
                                                  Repository.github_id == match["github_id"]))
        if not repo:
            repo = Repository(id=identifier(), workspace_id=workspace_id, connected_by=user_id, **match)
            db.add(repo)
        elif repo.connected_by != user_id:
            raise HTTPException(409, "Repository is already connected by another workspace member.")
        elif repo.revoked or any(getattr(repo, key) != value for key, value in match.items()):
            for key, value in match.items():
                setattr(repo, key, value)
            repo.revoked, repo.needs_index = False, True
            repo.head_epoch += 1
        record_audit(db, workspace_id, user_id, "github.repository.connect", repo.id, "allowed", match["name"])
        try:
            db.commit()
        except IntegrityError:
            raise HTTPException(409, "Repository is already connected.") from None
        return {"id": repo.id, "name": repo.name, "commit": repo.commit, "needs_index": repo.needs_index}

    @router.get("/workspaces/{workspace_id}/integrations/openconnector/github/repos/{owner}/{repo}/snapshot")
    def get_openconnector_github_repo_snapshot(
        workspace_id: str,
        owner: str,
        repo: str,
        connection_id: str | None = None,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        from foundation.integrations.openconnector_adapter import (
            fetch_github_repo_snapshot_via_openconnector,
            list_openconnector_connections,
            resolve_integration_broker_config,
        )

        membership(db, session, workspace_id)
        broker = resolve_integration_broker_config().public()
        if broker["provider"] != "openconnector" or broker["status"] != "configured":
            raise HTTPException(409, broker["reason"])
        scoped_user_id = f"{workspace_id}:{session.user_id}"
        conns = list_openconnector_connections(toolkit="github", user_id=scoped_user_id)
        if not conns.get("ok"):
            raise HTTPException(502, conns.get("reason") or "Unable to query Open Connector connections.")
        active = [
            c for c in (conns.get("items") or [])
            if str(c.get("status") or "").lower() in {"active", "connected"} and c.get("id")
        ]
        if not active:
            raise HTTPException(409, "No active GitHub connection for this user in this workspace.")
        if connection_id:
            selected = [c for c in active if str(c.get("id")) == connection_id]
            if not selected:
                raise HTTPException(404, "Selected GitHub connection is not active for this user in this workspace.")
            conn_id = str(selected[0]["id"])
        elif len(active) > 1:
            raise HTTPException(409, {
                "code": "MULTIPLE_CONNECTIONS",
                "message": "Multiple active GitHub connections found for this user; pass connection_id explicitly.",
                "connection_ids": [str(c.get("id")) for c in active],
            })
        else:
            conn_id = str(active[0]["id"])
        snap = fetch_github_repo_snapshot_via_openconnector(
            connection_id=conn_id,
            full_name=f"{owner}/{repo}",
            max_files=16,
            max_chars_per_file=3500,
        )
        if not snap.get("ok"):
            raise HTTPException(502, snap.get("reason") or "Failed to fetch repository snapshot via Open Connector.")
        return snap

    @router.post("/workspaces/{workspace_id}/plans/{plan_id}/validate-flagship3")
    def validate_flagship3_for_plan(
        workspace_id: str,
        plan_id: str,
        body: dict | None = None,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        """Persist Flagship 3 manifests into an isolated local dir and validate via Docker Compose (no push/apply)."""
        import re as _re

        from foundation.execution.docker_flagship import persist_and_validate_flagship3

        membership(db, session, workspace_id)
        safe_plan = _re.sub(r"[^a-zA-Z0-9_-]", "", plan_id)[:48]
        if not safe_plan:
            raise HTTPException(422, "Invalid plan_id.")
        payload = body or {}
        app_name = _re.sub(r"[^a-zA-Z0-9_-]", "-", str(payload.get("app_name") or "mercurivops-app")).strip("-").lower() or "mercurivops-app"
        plan_digest = str(payload.get("plan_digest") or "")[:128]
        port = int(payload.get("port") or 8000)
        target_dir = Path("local_state") / "flagship3" / workspace_id / safe_plan
        return persist_and_validate_flagship3(
            target_dir,
            app_name=app_name,
            plan_id=safe_plan,
            plan_digest=plan_digest,
            port=max(1, min(port, 65535)),
            run_docker_build=False,
        )

    @router.get("/workspaces/{workspace_id}/devices")
    def list_devices(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(EnrolledDevice).where(EnrolledDevice.workspace_id == workspace_id)).all()
        return [serialize_enrolled_device(d) for d in rows]

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/revoke")
    def revoke_device(workspace_id: str, device_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        dev = db.get(EnrolledDevice, device_id)
        if not dev or dev.workspace_id != workspace_id:
            raise HTTPException(404, "Device not found.")
        dev.status = "revoked"
        record_audit(db, workspace_id, session.user_id, "device.revoke", device_id, "allow", "revoked")
        db.commit()
        return {"device_id": device_id, "status": "revoked"}

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/grants")
    def create_device_grant(workspace_id: str, device_id: str, body: DeviceGrantInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        if body.project_id:
            project_in_workspace(db, workspace_id, body.project_id)
        dev = db.get(EnrolledDevice, device_id)
        if not dev or dev.workspace_id != workspace_id or dev.status == "revoked":
            raise HTTPException(404, "Active device not found.")
        try:
            canonical_root = normalize_canonical_root(body.canonical_root)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        ts_now = now()
        grant_id = identifier()
        allowed = filter_grant_capabilities(body.capabilities)
        db.add(LocalDirectoryGrant(
            id=grant_id,
            device_id=device_id,
            workspace_id=workspace_id,
            project_id=body.project_id,
            canonical_root=canonical_root,
            allowed_ops_json=json.dumps(allowed),
            grant_revision=1,
            expires_at=ts_now + body.ttl_seconds,
            revoked=False,
            created_at=ts_now,
        ))
        record_audit(db, workspace_id, session.user_id, "device.grant_create", grant_id, "allow", format_grant_audit_label(allowed))
        db.commit()
        return {"grant_id": grant_id, "device_id": device_id, "expires_at": ts_now + body.ttl_seconds}

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/grants/{grant_id}/revoke")
    def revoke_device_grant(workspace_id: str, device_id: str, grant_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        grant = db.get(LocalDirectoryGrant, grant_id)
        if not grant or grant.workspace_id != workspace_id or grant.device_id != device_id:
            raise HTTPException(404, "Directory grant not found.")
        grant.revoked = True
        grant.grant_revision += 1
        record_audit(db, workspace_id, session.user_id, "device.grant_revoke", grant_id, "allow", "revoked")
        db.commit()
        return {"grant_id": grant_id, "revoked": True}

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/grants/{grant_id}/validate-plan")
    def validate_plan_with_device_grant(
        workspace_id: str,
        device_id: str,
        grant_id: str,
        body: dict,
        session=Depends(auth),
        db=Depends(get_db),
    ):
        from foundation.agent_runtime.plan_validator import run_safe_local_plan_validation

        membership(db, session, workspace_id, owner=True)
        ctrl = enforce_control(db, workspace_id, mutating=False)
        if ctrl["kill_switch_state"] == "emergency_halt":
            raise HTTPException(423, "Emergency halt active; local plan validation blocked.")
        grant = db.get(LocalDirectoryGrant, grant_id)
        if not grant or grant.workspace_id != workspace_id or grant.device_id != device_id:
            raise HTTPException(404, "Directory grant not found.")
        if grant.revoked or grant.expires_at <= now():
            raise HTTPException(409, "Directory grant is expired or revoked.")
        caps = set(json.loads(grant.allowed_ops_json or "[]"))
        if "READ_PROJECT" not in caps:
            raise HTTPException(403, "Directory grant lacks READ_PROJECT capability.")
        plan_id = str(body.get("plan_id") or "").strip()
        plan_digest = str(body.get("plan_digest") or "").strip()
        try:
            receipt = run_safe_local_plan_validation(
                plan_id=plan_id,
                plan_digest=plan_digest,
                canonical_root=grant.canonical_root,
                grant_approved=True,
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        record_audit(
            db,
            workspace_id,
            session.user_id,
            "plan.local_validate",
            grant_id,
            "allow",
            f"{receipt['overall_status']} {receipt['receipt_digest'][:16]}",
        )
        db.commit()
        return receipt

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/operations")
    def queue_device_operation(workspace_id: str, device_id: str, body: DeviceOperationCreateInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        is_mut = body.operation_type in {"create_exec_workspace", "apply_patch", "run_command"}
        ctrl = enforce_control(db, workspace_id, mutating=is_mut)
        if ctrl["kill_switch_state"] == "emergency_halt":
            raise HTTPException(423, "Emergency halt active; local operations blocked.")
        dev = db.get(EnrolledDevice, device_id)
        if not dev or dev.workspace_id != workspace_id or dev.status == "revoked" or dev.session_expires_at <= now():
            raise HTTPException(404, "Active device not found.")
        grant = None
        if body.grant_id:
            grant = db.get(LocalDirectoryGrant, body.grant_id)
            if not grant or grant.workspace_id != workspace_id or grant.device_id != device_id or grant.revoked or grant.expires_at <= now():
                raise HTTPException(409, "Directory grant is missing, expired, or revoked.")
        if is_mut:
            if not grant:
                raise HTTPException(409, "Mutating local operations require an active directory grant.")
            grant_caps = set(json.loads(grant.allowed_ops_json or "[]"))
            req_cap = "EXECUTE_APPROVED_COMMANDS" if body.operation_type == "run_command" else "WRITE_EXECUTION_WORKSPACE"
            if req_cap not in grant_caps:
                raise HTTPException(403, f"Directory grant lacks {req_cap} capability.")
        if body.operation_type == "apply_patch":
            return propose_local_patch(db, session, dev, grant, body)
        payload = body.payload
        if body.conversation_id:
            if body.operation_type != "run_command" or not grant or not grant.project_id:
                raise HTTPException(422, "A command association requires a project directory grant.")
            conversation = owned_conversation(db, session, workspace_id, body.conversation_id)
            if conversation.project_id != grant.project_id:
                raise HTTPException(404, "Conversation does not match the command project.")
            project_in_workspace(db, workspace_id, grant.project_id)
            target_id = payload.get("workspace_operation_id")
            target = db.get(LocalOperation, target_id) if isinstance(target_id, str) else None
            if (not target or target.workspace_id != workspace_id or target.device_id != device_id
                    or target.grant_id != grant.id or target.operation_type != "create_exec_workspace"
                    or target.status != "SUCCEEDED"):
                raise HTTPException(404, "Authorized disposable execution workspace not found.")
            entry = json.loads(target.result_json).get("result") or {}
            if (entry.get("mode") != "disposable_copy" or not entry.get("exec_workspace_id")
                    or not isinstance(entry.get("workspace_root"), str)
                    or payload.get("exec_workspace_id") != entry["exec_workspace_id"]):
                raise HTTPException(404, "Authorized disposable execution workspace not found.")
            try:
                command = CommandRequest.model_validate({**payload, "cwd": entry["workspace_root"]})
            except ValidationError:
                raise HTTPException(422, "Command must specify an executable and bounded structured arguments.") from None
            if any(len(arg) > 2048 or redact_command_text(arg) != arg for arg in [command.executable, *command.args]):
                raise HTTPException(422, "Command arguments contain protected or oversized values.")
            payload = {**command.model_dump(), "exec_workspace_id": entry["exec_workspace_id"],
                       "command_actor_id": session.user_id,
                       "command_grant_revision": grant.grant_revision}
        ts_now = now()
        op_id = identifier()
        db.add(LocalOperation(
            id=op_id,
            workspace_id=workspace_id,
            device_id=device_id,
            grant_id=body.grant_id,
            operation_type=body.operation_type,
            conversation_id=body.conversation_id,
            payload_json=json.dumps(payload),
            status="QUEUED",
            result_json="{}",
            lease_expires_at=ts_now + body.lease_seconds,
            created_at=ts_now,
            updated_at=ts_now,
        ))
        record_audit(db, workspace_id, session.user_id, "device.op_queue", op_id, "allow", body.operation_type)
        db.commit()
        return {"operation_id": op_id, "status": "QUEUED"}

    def describe_patch(op):
        payload = json.loads(op.payload_json)
        return {"operation_id": op.id, "status": op.status, "operation_digest": payload.get("digest"),
                "approval_id": payload.get("approval_id"), "lease_expires_at": op.lease_expires_at}

    def propose_local_patch(db, session, device, grant, body, *, sdk_instance_id=None, sdk_mode=None):
        try:
            proposal = PatchProposal.model_validate(body.payload)
        except (ValidationError, ValueError):
            raise HTTPException(422, "Patch requires a bounded proposal with exact base hashes.") from None
        if not github.safe_text(plans.canonical(proposal.model_dump(mode="json"))):
            raise HTTPException(422, "Patch proposal contains credential-like material.")
        if grant.project_id is not None:
            project_in_workspace(db, device.workspace_id, grant.project_id)
        op_id = plans.fingerprint(plans.canonical([device.workspace_id, device.id, proposal.idempotency_key]))[:32]

        def existing_patch(row):
            envelope = json.loads(row.payload_json)
            intent = envelope.get("intent", {})
            if (intent.get("proposal") != proposal.model_dump(mode="json") or intent.get("actor_id") != session.user_id
                    or intent.get("sdk_instance_id") != sdk_instance_id or intent.get("sdk_mode") != sdk_mode
                    or row.grant_id != grant.id or envelope.get("requested_lease") != body.lease_seconds):
                raise HTTPException(409, "Idempotency key is already bound to a different patch.")
            return describe_patch(row)

        existing = db.get(LocalOperation, op_id)
        if existing:
            return existing_patch(existing)
        target = db.get(LocalOperation, proposal.workspace_operation_id)
        if (not target or target.workspace_id != device.workspace_id or target.device_id != device.id
                or target.grant_id != grant.id or target.operation_type != "create_exec_workspace"
                or target.status != "SUCCEEDED"):
            raise HTTPException(404, "Authorized execution workspace not found.")
        target_info = json.loads(target.result_json).get("result") or {}
        if target_info.get("mode") != "disposable_copy":
            raise HTTPException(409, "Approved patches require a recorded disposable execution workspace.")
        ts = now()
        try:
            intent = PatchIntent(
                operation_id=op_id, workspace_id=device.workspace_id, project_id=grant.project_id,
                actor_id=session.user_id, device_id=device.id, grant_id=grant.id, grant_revision=grant.grant_revision,
                exec_workspace_id=target_info.get("exec_workspace_id"), source_snapshot=target_info.get("source_snapshot"),
                deadline=min(ts + body.lease_seconds, grant.expires_at), proposal=proposal,
                sdk_instance_id=sdk_instance_id, sdk_schema_version=1 if sdk_instance_id else None,
                sdk_mode=sdk_mode,
            )
        except ValidationError:
            raise HTTPException(409, "Execution workspace lacks verified snapshot metadata. Create a new workspace.") from None
        envelope = {"intent": intent.model_dump(mode="json"), "digest": intent.digest(), "requested_lease": body.lease_seconds}
        row = LocalOperation(id=op_id, workspace_id=device.workspace_id, device_id=device.id, grant_id=grant.id,
                             operation_type="apply_patch", payload_json=plans.canonical(envelope), status="PENDING",
                             result_json="{}", lease_expires_at=intent.deadline, created_at=ts, updated_at=ts)
        try:
            record_audit(db, device.workspace_id, session.user_id, "device.patch.propose", op_id, "allow", intent.digest())
            db.add(row)
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.get(LocalOperation, op_id)
            if existing is None:
                raise
            return existing_patch(existing)
        return describe_patch(row)

    def authorize_local_patch(db, op, envelope, approved_digest, control, device):
        try:
            intent = PatchIntent.model_validate(envelope.get("intent"))
        except ValidationError:
            raise ConnectorDenied("Recorded patch intent is invalid.") from None
        grant = db.get(LocalDirectoryGrant, op.grant_id, populate_existing=True)
        actor = current_membership(db, intent.actor_id, op.workspace_id)
        workspace = db.get(Workspace, op.workspace_id)
        if (not actor or not workspace or not db.get(OrganizationMember, (workspace.organization_id, intent.actor_id))
                or not grant or grant.revoked or grant.expires_at <= now() or grant.device_id != op.device_id
                or grant.workspace_id != op.workspace_id or grant.grant_revision != intent.grant_revision
                or device.workspace_id != op.workspace_id or device.status == "revoked"
                or (intent.sdk_instance_id is not None and
                    (intent.sdk_instance_id != device.id or intent.sdk_schema_version != 1 or intent.sdk_mode is None))
                or grant.project_id != intent.project_id or (intent.project_id is not None
                    and (not (project := db.get(Project, intent.project_id)) or project.workspace_id != op.workspace_id))
                or (intent.operation_id, intent.workspace_id, intent.device_id, intent.grant_id, intent.deadline)
                != (op.id, op.workspace_id, device.id, op.grant_id, op.lease_expires_at)
                or envelope.get("digest") != intent.digest()):
            raise ConnectorDenied("Patch target or current authorization changed.")
        connector_gateway.authorize_patch(
            intent, approved_digest, actor_role=actor.role, permissions=frozenset(json.loads(grant.allowed_ops_json)),
            control=control, now=now(),
        )
        return intent

    @router.post("/workspaces/{workspace_id}/devices/{device_id}/operations/{op_id}/approve")
    def approve_local_patch(workspace_id: str, device_id: str, op_id: str, body: PatchApproval,
                            session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        control = enforce_control(db, workspace_id, mutating=True)
        device = current_connector_device(db, workspace_id, device_id)
        op = db.get(LocalOperation, op_id)
        if not op or op.workspace_id != workspace_id or op.device_id != device_id or op.operation_type != "apply_patch":
            raise HTTPException(404, "Patch proposal not found.")
        envelope = json.loads(op.payload_json)
        if envelope.get("intent", {}).get("actor_id") != session.user_id or envelope.get("digest") != body.operation_digest:
            raise HTTPException(409, "Approval does not match this exact patch proposal.")
        if op.status != "PENDING":
            if envelope.get("approval_id"):
                return describe_patch(op)
            raise HTTPException(409, "Patch proposal is no longer pending.")
        try:
            authorize_local_patch(db, op, envelope, body.operation_digest, control, device)
        except ConnectorDenied as exc:
            raise HTTPException(403, str(exc)) from None
        envelope.update(approval_id=identifier(), approval_digest=body.operation_digest,
                        approver_id=session.user_id, approved_at=now())
        changed = db.execute(update(LocalOperation).where(
            LocalOperation.id == op.id, LocalOperation.status == "PENDING", LocalOperation.lease_expires_at > now(),
        ).values(status="QUEUED", payload_json=plans.canonical(envelope), updated_at=now()))
        if not changed.rowcount:
            db.refresh(op)
            if json.loads(op.payload_json).get("approval_id"):
                return describe_patch(op)
            raise HTTPException(409, "Patch authorization changed. Reload the proposal.")
        record_audit(db, workspace_id, session.user_id, "device.patch.approve", op_id, "allow", body.operation_digest)
        db.commit()
        return describe_patch(op)

    @router.get("/workspaces/{workspace_id}/devices/{device_id}/operations/{op_id}")
    def get_device_operation(workspace_id: str, device_id: str, op_id: str,
                             session=Depends(auth), db=Depends(get_db), *, response: Response = None):
        membership(db, session, workspace_id)
        op = db.get(LocalOperation, op_id)
        if not op or op.workspace_id != workspace_id or op.device_id != device_id:
            raise HTTPException(404, "Operation not found.")
        if op.operation_type in {"list_files", "read_file", "snapshot"} and not active_operation_read_grant(db, op):
            raise HTTPException(404, "Operation evidence is unavailable.")
        if op.operation_type == "run_command":
            if response is not None:
                response.headers["Cache-Control"] = "no-store"
            review = command_review(db, op, session)
            if review is None:
                raise HTTPException(404, "Operation evidence is unavailable.")
            return review
        if op.operation_type == "apply_patch":
            actor = json.loads(op.payload_json).get("intent", {}).get("actor_id")
            if actor and actor != session.user_id:
                raise HTTPException(404, "Operation not found.")
        return device_operation_view(op)

    def active_operation_read_grant(db, op):
        grant = db.get(LocalDirectoryGrant, op.grant_id, populate_existing=True) if op.grant_id else None
        return (grant is not None and grant.workspace_id == op.workspace_id and grant.device_id == op.device_id
                and not grant.revoked and grant.expires_at > now()
                and "READ_PROJECT" in json.loads(grant.allowed_ops_json))

    def device_operation_view(op):
        status = op.status
        if op.operation_type == "apply_patch" and op.lease_expires_at <= now():
            status = {"PENDING": "EXPIRED", "QUEUED": "EXPIRED", "DISPATCHED": "RECONCILIATION_REQUIRED"}.get(status, status)
        if op.operation_type == "run_command" and op.lease_expires_at <= now():
            status = {"QUEUED": "EXPIRED", "DISPATCHED": "RECONCILIATION_REQUIRED"}.get(status, status)
        return {
            "id": op.id,
            "operation_type": op.operation_type,
            "status": status,
            "result": json.loads(op.result_json or "{}"),
            "updated_at": op.updated_at,
        }

    def command_grant(db, op):
        grant = db.get(LocalDirectoryGrant, op.grant_id, populate_existing=True) if op.grant_id else None
        payload = json.loads(op.payload_json or "{}")
        if (not grant or grant.workspace_id != op.workspace_id or grant.device_id != op.device_id
                or grant.revoked or grant.expires_at <= now()
                or "EXECUTE_APPROVED_COMMANDS" not in json.loads(grant.allowed_ops_json)
                or (op.conversation_id and payload.get("command_grant_revision") != grant.grant_revision)):
            return None
        return grant

    def safe_command_result(raw):
        if not isinstance(raw, dict):
            return None
        metadata = {key: raw[key] for key in (
            "exit_code", "duration_ms", "started_at", "completed_at",
        ) if type(raw.get(key)) is int or (type(raw.get(key)) is float and math.isfinite(raw[key]))}
        for key in ("executable", "cwd", "execution_workspace_id"):
            if isinstance(raw.get(key), str):
                metadata[key] = redact_command_text(raw[key][:2048])
        args = raw.get("args")
        if isinstance(args, list):
            metadata["args"] = [redact_command_text(arg[:2048]) for arg in args[:24] if isinstance(arg, str)]
        stdout, stderr = (
            raw[key] if isinstance(raw.get(key), str) else ""
            for key in ("stdout", "stderr")
        )
        output = bound_command_output(stdout, stderr, MAX_OUTPUT_BYTES)
        return {**metadata, **output, "truncated": raw.get("truncated") is True or output["truncated"],
                "timed_out": raw.get("timed_out") is True}

    def command_review(db, op, session):
        if membership(db, session, op.workspace_id).role != "owner":
            return None
        grant = command_grant(db, op)
        device = db.get(EnrolledDevice, op.device_id, populate_existing=True)
        if not grant or not device or device.status == "revoked":
            return None
        if op.conversation_id:
            conversation = owned_conversation(db, session, op.workspace_id, op.conversation_id)
            if conversation.project_id != grant.project_id:
                return None
        if grant.project_id:
            project_in_workspace(db, op.workspace_id, grant.project_id)
        detail = device_operation_view(op)
        stored = detail["result"]
        detail["result"] = {"result": safe_command_result(stored.get("result")),
                            "reason": "Worker reported a command error." if stored.get("reason") else None}
        return {**detail, "workspace_id": op.workspace_id, "project_id": grant.project_id,
                "conversation_id": op.conversation_id, "device_id": op.device_id,
                "device_name": device.display_name, "evidence_id": op.id,
                "verification": "worker_reported" if detail["result"]["result"] else "unavailable"}

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/commands")
    def conversation_commands(workspace_id: str, conversation_id: str, response: Response,
                              session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        response.headers["Cache-Control"] = "no-store"
        operations = db.scalars(select(LocalOperation).where(
            LocalOperation.workspace_id == workspace_id, LocalOperation.conversation_id == conversation.id,
            LocalOperation.operation_type == "run_command",
        ).order_by(LocalOperation.created_at.desc(), LocalOperation.id).limit(30))
        return [review for op in operations if (review := command_review(db, op, session)) is not None]

    def patch_review(db, op, session, control):
        envelope = json.loads(op.payload_json)
        raw = envelope.get("intent", {})
        if raw.get("actor_id") != session.user_id:
            return None
        try:
            intent = PatchIntent.model_validate(raw)
        except ValidationError:
            return None
        detail = device_operation_view(op)
        device = db.get(EnrolledDevice, op.device_id)
        can_approve = False
        if (detail["status"] == "PENDING" and device is not None and device.session_expires_at > now()
                and control["kill_switch_state"] == "normal"):
            try:
                authorize_local_patch(db, op, envelope, intent.digest(), control, device)
                can_approve = True
            except ConnectorDenied:
                pass
        return {
            **detail, "device_id": op.device_id, "device_name": device.display_name if device else None,
            "project_id": intent.project_id, "operation_digest": envelope["digest"],
            "capability_id": intent.capability_id, "connector_instance_id": intent.sdk_instance_id or op.device_id,
            "execution_workspace_id": intent.exec_workspace_id, "source_snapshot": intent.source_snapshot,
            "risk": policy.classify_action("local.workspace.patch"), "expires_at": intent.deadline,
            "limits": {"files": intent.max_files, "bytes": intent.max_bytes},
            "edits": [edit.model_dump(mode="json") for edit in intent.proposal.edits],
            "can_approve": can_approve, "approved_at": envelope.get("approved_at"),
        }

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/operations")
    def conversation_operations(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        control = workspace_control(db, workspace_id)
        operations = db.scalars(select(LocalOperation).where(
            LocalOperation.workspace_id == workspace_id, LocalOperation.conversation_id == conversation.id,
            LocalOperation.operation_type == "apply_patch",
        ).order_by(LocalOperation.created_at.desc(), LocalOperation.id).limit(30))
        return [review for op in operations if (review := patch_review(db, op, session, control)) is not None
                and review["project_id"] == conversation.project_id]

    @router.post("/devices/{device_id}/heartbeat")
    def device_heartbeat(device_id: str, body: DeviceHeartbeatInput, dev=Depends(device_auth), db=Depends(get_db)):
        ts_now = now()
        dev.last_seen_at = ts_now
        if body.environment is not None:
            dev.environment_json = json.dumps(body.environment)
        ctrl = workspace_control(db, dev.workspace_id)
        grants = db.scalars(
            select(LocalDirectoryGrant).where(
                LocalDirectoryGrant.device_id == dev.id,
                ~LocalDirectoryGrant.revoked,
                LocalDirectoryGrant.expires_at > ts_now,
            )
        ).all()
        db.execute(update(LocalOperation).where(
            LocalOperation.workspace_id == dev.workspace_id, LocalOperation.device_id == dev.id,
            LocalOperation.operation_type == "apply_patch", LocalOperation.status.in_(["PENDING", "QUEUED"]),
            LocalOperation.lease_expires_at <= ts_now,
        ).values(status="EXPIRED", updated_at=ts_now))
        queued = []
        if ctrl["kill_switch_state"] != "emergency_halt":
            ops = db.scalars(
                select(LocalOperation).where(
                    LocalOperation.device_id == dev.id,
                    LocalOperation.status == "QUEUED",
                    LocalOperation.lease_expires_at > ts_now,
                )
            ).all()
            for op in ops:
                if ctrl["kill_switch_state"] == "safe_mode" and op.operation_type in {
                    "create_exec_workspace", "apply_patch", "run_command",
                }:
                    continue
                next_status = "BLOCKED" if op.grant_id and not any(g.id == op.grant_id for g in grants) else "DISPATCHED"
                payload = json.loads(op.payload_json or "{}")
                if op.operation_type == "apply_patch" and next_status == "DISPATCHED":
                    try:
                        if (not payload.get("approval_id")
                                or payload.get("approver_id") != payload.get("intent", {}).get("actor_id")):
                            raise ConnectorDenied("Patch has no recorded approval.")
                        authorize_local_patch(db, op, payload, payload.get("approval_digest", ""), ctrl, dev)
                    except ConnectorDenied:
                        next_status = "BLOCKED"
                if op.operation_type == "run_command" and next_status == "DISPATCHED":
                    grant = command_grant(db, op)
                    if not grant:
                        next_status = "BLOCKED"
                    elif op.conversation_id:
                        actor_id = payload.get("command_actor_id")
                        actor = current_membership(db, actor_id, op.workspace_id)
                        conversation = db.get(Conversation, op.conversation_id, populate_existing=True)
                        workspace = db.get(Workspace, op.workspace_id)
                        if (not actor or actor.role != "owner" or not conversation or not workspace
                                or not db.get(OrganizationMember, (workspace.organization_id, actor_id))
                                or conversation.user_id != actor_id or conversation.workspace_id != workspace.id
                                or conversation.project_id != grant.project_id):
                            next_status = "BLOCKED"
                claimed = db.execute(update(LocalOperation).where(
                    LocalOperation.id == op.id, LocalOperation.status == "QUEUED",
                    LocalOperation.lease_expires_at > ts_now,
                ).values(status=next_status, updated_at=ts_now))
                if not claimed.rowcount or next_status == "BLOCKED":
                    continue
                queued.append({
                    "id": op.id,
                    "grant_id": op.grant_id,
                    "operation_type": op.operation_type,
                    "payload": payload,
                    "lease_expires_at": op.lease_expires_at,
                })
        recoveries = list(db.scalars(select(LocalOperation.id).where(
            LocalOperation.workspace_id == dev.workspace_id, LocalOperation.device_id == dev.id,
            LocalOperation.operation_type == "apply_patch", LocalOperation.status == "DISPATCHED",
            LocalOperation.lease_expires_at <= ts_now,
        ).order_by(LocalOperation.lease_expires_at).limit(25)))
        db.commit()
        return {
            "kill_switch_state": ctrl["kill_switch_state"],
            "grants": [
                {
                    "id": g.id,
                    "canonical_root": g.canonical_root,
                    "allowed_ops": json.loads(g.allowed_ops_json or "[]"),
                    "expires_at": g.expires_at,
                    "revision": g.grant_revision,
                    "revoked": g.revoked,
                }
                for g in grants
            ],
            "queued_operations": queued,
            "recover_patch_operations": recoveries,
        }

    @router.post("/devices/{device_id}/operations/{op_id}/result")
    def device_operation_result(device_id: str, op_id: str, body: DeviceOperationResultInput,
                                dev=Depends(device_result_auth), db=Depends(get_db)):
        op = db.get(LocalOperation, op_id)
        if not op or op.device_id != dev.id or op.workspace_id != dev.workspace_id:
            raise HTTPException(404, "Operation not found.")
        if dev.status == "revoked" and op.operation_type != "apply_patch":
            raise HTTPException(401, "Device session revoked.")
        ts_now = now()
        result = {"result": body.result, "reason": body.reason}
        status = body.status
        if op.operation_type == "run_command":
            recorded = safe_command_result(body.result) if status in {"SUCCEEDED", "FAILED"} else None
            request_payload = json.loads(op.payload_json)
            if recorded is not None and status in {"SUCCEEDED", "FAILED"}:
                raw = body.result
                args = request_payload.get("args", [])
                expected_args = [str(arg) for arg in args] if isinstance(args, list) else None
                if (raw.get("executable") != str(request_payload.get("executable", "")).strip().lower()
                        or raw.get("args") != expected_args
                        or type(raw.get("exit_code")) is not int
                        or (status == "SUCCEEDED") != (raw["exit_code"] == 0 and raw.get("timed_out") is not True)
                        or (raw.get("execution_workspace_id") is not None
                            and raw["execution_workspace_id"] != request_payload.get("exec_workspace_id"))
                        or (op.conversation_id and (raw.get("cwd") != request_payload.get("cwd")
                            or raw.get("execution_workspace_id") != request_payload.get("exec_workspace_id")))):
                    raise HTTPException(409, "Command result does not match the authorized request.")
            elif status == "SUCCEEDED":
                raise HTTPException(409, "Command success requires an execution receipt.")
            result = {"result": recorded, "reason": "Worker reported a command error." if body.reason else None}
        if op.operation_type in {"list_files", "read_file", "snapshot"} and not active_operation_read_grant(db, op):
            status = "BLOCKED"
            result = {"result": None, "reason": "The directory grant no longer authorizes disclosure."}
        if op.operation_type == "apply_patch" and body.status == "SUCCEEDED":
            raw = body.result or {}
            try:
                envelope = json.loads(op.payload_json)
                intent = PatchIntent.model_validate(envelope.get("intent"))
            except ValidationError:
                raise HTTPException(409, "Patch success lacks canonical intent.") from None
            observed = raw.get("verification")
            if (not isinstance(observed, dict) or raw.get("operation_digest") != envelope.get("approval_digest")
                    or raw.get("operation_digest") != intent.digest()
                    or observed.get("pre_hashes") != intent.base_hashes()
                    or observed.get("post_hashes") != intent.post_hashes()
                    or observed.get("source_hashes") != intent.base_hashes()):
                raise HTTPException(409, "Patch success lacks matching post-write verification.")
            diff = raw.get("unified_diff")
            if isinstance(diff, str) and (len(diff) > 262_144 or not github.safe_text(diff)):
                result = {"result": {key: value for key, value in raw.items() if key != "unified_diff"},
                          "reason": body.reason}
        accepted = db.execute(update(LocalOperation).where(
            LocalOperation.id == op.id, LocalOperation.status == "DISPATCHED",
        ).values(status=status, result_json=json.dumps(result), updated_at=ts_now))
        if not accepted.rowcount:
            db.refresh(op)
            if op.status == status and json.loads(op.result_json) == result:
                return {"operation_id": op.id, "status": op.status}
            raise HTTPException(409, "Operation result conflicts with its current state.")
        if status == "SUCCEEDED" and op.operation_type == "snapshot" and op.grant_id and body.result:
            grant = db.get(LocalDirectoryGrant, op.grant_id)
            snap_docs = body.result.get("snapshot", [])
            proj_name = f"local:{Path(grant.canonical_root).name}" if grant else f"local:{dev.display_name}"
            proj_row = (project_in_workspace(db, dev.workspace_id, grant.project_id) if grant and grant.project_id else
                        db.scalar(select(Project).where(Project.workspace_id == dev.workspace_id, Project.name == proj_name)))
            if not proj_row:
                proj_row = Project(
                    id=identifier(),
                    workspace_id=dev.workspace_id,
                    name=proj_name,
                    constraints_json="{}",
                    created_at=ts_now,
                    updated_at=ts_now,
                )
                db.add(proj_row)
            src_id = identifier()
            db.add(ProjectSourceRecord(
                id=src_id,
                project_id=proj_row.id,
                workspace_id=dev.workspace_id,
                source_type="local_directory",
                label=proj_name,
                provider="local_agent",
                commit_sha=None,
                local_grant_id=op.grant_id,
                snapshot_json=json.dumps(snap_docs),
                maturity="T4",
                stale=False,
                created_at=ts_now,
                updated_at=ts_now,
            ))
            if not proj_row.active_source_id or not grant or not grant.project_id:
                proj_row.active_source_id = src_id
            proj_row.updated_at = ts_now
        db.commit()
        return {"operation_id": op.id, "status": op.status}

    def plan_record(db, session, workspace_id, plan_id, mutation=False):
        membership(db, session, workspace_id, owner=mutation)
        plan = db.get(Plan, plan_id)
        if not plan or plan.workspace_id != workspace_id or plan.author_id != session.user_id:
            raise HTTPException(404, "Plan not found.")
        repo = repository(db, session, workspace_id, plan.repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if mutation:
            # Release the read transaction used during the provider check, then lock and reload.
            repo_id, installation_id, github_id = repo.id, repo.installation_id, repo.github_id
            db.rollback()
            repo = db.scalar(select(Repository).where(Repository.id == repo_id).with_for_update())
            plan = db.scalar(select(Plan).where(Plan.id == plan_id).with_for_update())
            if (not repo or not plan or repo.workspace_id != workspace_id or repo.revoked
                    or repo.installation_id != installation_id or repo.github_id != github_id
                    or repo.connected_by != session.user_id or plan.author_id != session.user_id):
                raise HTTPException(404, "Plan not found.")
            membership(db, session, workspace_id, owner=True)
        return plan, repo

    @router.get("/workspaces/{workspace_id}/repositories/{repository_id}/plans")
    def list_plans(workspace_id: str, repository_id: str, session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        rows = db.scalars(select(Plan).where(
            Plan.workspace_id == workspace_id, Plan.repository_id == repository_id,
            Plan.author_id == session.user_id,
        ).order_by(Plan.created_at.desc(), Plan.id.desc()).limit(20))
        return [plans.serialize(db, plan) for plan in rows]

    @router.post("/workspaces/{workspace_id}/plans", status_code=201)
    def create_plan(workspace_id: str, body: PlanDraftInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        repo = repository(db, session, workspace_id, body.repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index before planning.")
        objective = body.objective.strip()
        if not objective or not github.safe_text(objective):
            raise HTTPException(422, "Enter a CI review objective without credentials.")
        project_id = (body.project_id or "").strip() or None
        if project_id:
            project_in_workspace(db, workspace_id, project_id)
        docs_list = list(db.scalars(select(Document).where(Document.repository_id == repo.id)))
        evidence_revision = _documents_evidence_revision(docs_list)
        plan_id = identifier()
        payload = plans.draft(
            plan_id, workspace_id, repo, objective, plan_type=body.plan_type,
            project_id=project_id, evidence_revision=evidence_revision,
        )
        plan = Plan(id=plan_id, workspace_id=workspace_id, author_id=session.user_id, repository_id=repo.id,
                    revision=1, created_at=now(), payload=payload, digest=plans.fingerprint(payload), status="draft")
        db.add(plan)
        db.commit()
        return plans.serialize(db, plan)

    def change_plan(db, plan, repo, position, **values):
        # The epoch condition also checks SQLite, where SELECT FOR UPDATE is unavailable.
        snapshot = select(Repository.id).where(
            Repository.id == repo.id, Repository.head_epoch == repo.head_epoch, ~Repository.revoked,
        ).exists()
        changed = db.execute(update(Plan).where(
            Plan.id == plan.id, Plan.status == plan.status, Plan.next_step == position,
            Plan.digest == plan.digest, snapshot,
        ).values(**values)).rowcount
        if not changed:
            raise HTTPException(409, "Plan or repository changed. Refresh the plan before retrying.")

    @router.post("/workspaces/{workspace_id}/plans/{plan_id}/approve")
    def approve_plan(workspace_id: str, plan_id: str, body: PlanDecision,
                     session=Depends(auth), db=Depends(get_db)):
        enforce_control(db, workspace_id, mutating=True)
        plan, repo = plan_record(db, session, workspace_id, plan_id, mutation=True)
        if body.digest != plan.digest or plan.status != "draft" or not plans.matches_policy(plan, repo):
            raise HTTPException(409, "The draft or indexed commit changed. Create a fresh plan.")
        change_plan(db, plan, repo, 0, status="approved", approved_by=session.user_id, approved_at=now())
        record_audit(db, workspace_id, session.user_id, "plan.approve", plan.id, "allowed", f"digest={plan.digest[:12]}")
        db.commit()
        return plans.serialize(db, plan)

    @router.post("/workspaces/{workspace_id}/plans/{plan_id}/cancel")
    def cancel_repository_plan(workspace_id: str, plan_id: str, session=Depends(auth), db=Depends(get_db)):
        plan, repo = plan_record(db, session, workspace_id, plan_id, mutation=True)
        if plan.status == "cancelled":
            return plans.serialize(db, plan)
        if plan.status not in {"draft", "approved"}:
            raise HTTPException(409, "Only draft or approved repository plans can be cancelled.")
        change_plan(db, plan, repo, plan.next_step, status="cancelled")
        record_audit(db, workspace_id, session.user_id, "plan.cancel", plan.id, "allowed", "Cancelled local plan")
        db.commit()
        return plans.serialize(db, plan)

    @router.post("/workspaces/{workspace_id}/plans/{plan_id}/advance")
    def advance_plan(workspace_id: str, plan_id: str, body: PlanAdvance,
                     session=Depends(auth), db=Depends(get_db)):
        plan, repo = plan_record(db, session, workspace_id, plan_id, mutation=True)
        ctrl = workspace_control(db, workspace_id)
        if ctrl["kill_switch_state"] != "normal":
            raise HTTPException(423, f"Plan execution blocked while kill switch is in {ctrl['kill_switch_state']}.")
        if (body.digest != plan.digest or plan.status != "approved" or plan.next_step != body.position
                or plan.approved_by != session.user_id or plan.approved_at is None
                or now() >= plan.approved_at + plans.APPROVAL_TTL or not plans.matches_policy(plan, repo)):
            raise HTTPException(409, "Plan is stale, expired, or missing approval for this step.")
        policy_version = json.loads(plan.payload).get("policy_version", plans.POLICY_VERSION)
        steps = plans.steps_for(policy_version)
        if body.position >= len(steps):
            raise HTTPException(422, "Invalid step position for this plan.")
        previous = db.get(PlanResult, (plan.id, body.position - 1)) if body.position else None
        if body.position and previous is None:
            raise HTTPException(409, "The prerequisite result is missing.")
        last = body.position + 1
        # Claim the requested position before reading the snapshot. Until commit, both the position
        # and result are invisible to other transactions. A failure rolls both back.
        change_plan(db, plan, repo, body.position, next_step=last,
                    status="completed" if last == len(steps) else "approved")
        documents = db.scalars(select(Document).where(Document.repository_id == repo.id))
        result = plans.execute_step(body.position, documents, repo.partial_index,
                                    json.loads(previous.result) if previous else None,
                                    policy_version=policy_version)
        db.add(PlanResult(plan_id=plan.id, position=body.position,
                          result=plans.canonical(result), recorded_at=now()))
        db.commit()
        return plans.serialize(db, plan)

    @router.get("/workspaces/{workspace_id}/repositories/{repository_id}/intelligence")
    def repository_intelligence(workspace_id: str, repository_id: str, session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index first.")
        docs = db.scalars(select(Document).where(Document.repository_id == repo.id)).all()
        return {
            "repository": repo.name,
            "commit": repo.commit,
            "stack": intelligence.detect_stack(docs),
            "security": security_scan.scan_documents(docs),
        }

    @router.post("/workspaces/{workspace_id}/repositories/{repository_id}/diagnose")
    def diagnose_repository(workspace_id: str, repository_id: str, body: DiagnoseInput,
                            session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index first.")
        docs = db.scalars(select(Document).where(Document.repository_id == repo.id)).all()
        if body.domain == "ci":
            return phase3_ops.triage_and_fix_ci(docs, failure_log=body.symptom)
        if body.domain == "iac":
            return phase3_ops.review_iac_and_drift(docs)
        return phase3_ops.troubleshoot_k8s_gitops(docs, symptom=body.symptom)

    @router.post("/workspaces/{workspace_id}/plans/{plan_id}/publish-pr")
    def publish_plan_pr(workspace_id: str, plan_id: str, body: PlanPublishInput,
                        session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        initial_plan = db.get(Plan, plan_id)
        if not initial_plan or initial_plan.workspace_id != workspace_id or initial_plan.author_id != session.user_id:
            raise HTTPException(404, "Plan not found.")
        try:
            initial_payload = json.loads(initial_plan.payload)
        except (TypeError, ValueError):
            initial_payload = {}
        initial_project = initial_payload.get("project_id") if isinstance(initial_payload, dict) else None
        if initial_project is not None and (not isinstance(initial_project, str) or not initial_project.strip()):
            raise HTTPException(409, "Plan project binding is malformed.")
        verified = _verified_human_or_http(
            db, session, workspace_id, project_id=initial_project or None,
            allowed_roles=("owner", "admin"), action="github.legacy.publish_pr",
        )
        plan, repo = plan_record(db, session, workspace_id, plan_id, mutation=True)
        plan_payload = json.loads(plan.payload)
        plan_project_id = plan_payload.get("project_id") or None
        if plan_project_id != (initial_project or None):
            raise HTTPException(409, "Plan project binding changed. Refresh the plan before publishing.")
        ctrl = workspace_control(db, workspace_id)
        results = db.scalars(select(PlanResult).where(PlanResult.plan_id == plan.id).order_by(PlanResult.position)).all()
        proposed_files: dict[str, str] = {}
        for row in results:
            parsed = json.loads(row.result)
            if parsed.get("proposed_files"):
                proposed_files.update(parsed["proposed_files"])
        if not proposed_files:
            raise HTTPException(409, "No proposed file changes found in this plan.")
        try:
            bound = validate_plan_approval_binding(
                plan,
                workspace_id=workspace_id,
                repository_record_id=repo.id,
                repository_name=repo.name,
                project_id=plan_project_id,
                actor_id=verified.user_id,
                actor_role=verified.role,
                commit_sha=repo.commit,
                evidence_revision=plan_payload.get("evidence_revision") or None,
                repo=repo,
                now_ts=now(),
                allowed_roles=("owner", "admin"),
                allowed_statuses=("approved", "completed"),
                verified_principal=verified,
            )
        except ApprovalBindingError as exc:
            record_audit(db, workspace_id, session.user_id, "github.branch_pr", plan.id, "denied", exc.code)
            db.commit()
            raise HTTPException(exc.status_code, exc.message) from None
        decision = policy.evaluate(
            action="github.branch_pr",
            actor_role=verified.role,
            plan_approved=True,
            digest_matches=body.digest == plan.digest and plans.matches_policy(plan, repo),
            approval_expired=bound["expires_at"] is not None and now() >= bound["expires_at"],
            repo_revoked=repo.revoked,
            needs_index=repo.needs_index,
            kill_switch_state=ctrl["kill_switch_state"],
            max_autonomy=ctrl["max_autonomy"],
        )
        if not decision.allowed:
            record_audit(db, workspace_id, session.user_id, "github.branch_pr", plan.id, "denied", decision.reason)
            db.commit()
            raise HTTPException(409, decision.reason)
        checked_files: dict[str, str] = {}
        for path, content in proposed_files.items():
            if not isinstance(path, str) or not isinstance(content, str):
                raise HTTPException(409, "Plan proposed file changes are malformed.")
            try:
                safe_path = validate_safe_repo_path(path)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if safe_path != path or not github.safe_text(content):
                raise HTTPException(409, "Plan proposed file changes were rejected by the safety filter.")
            checked_files[safe_path] = content
        branch = body.branch_name.strip() or f"mercurivops/plan-{plan.id[:8]}"
        title = body.title.strip() or f"MercurivOps: {plan_payload['objective'][:80]}"
        pr_body = f"Generated and sandbox-validated by MercurivOps (plan `{plan.id}`, digest `{plan.digest[:12]}`)."
        if not github.safe_text(branch) or not github.safe_text(title) or not github.safe_text(pr_body):
            raise HTTPException(409, "Plan pull request metadata was rejected by the credential filter.")
        params_digest = canonical_digest({
            "workspace_id": workspace_id,
            "project_id": plan_project_id,
            "plan_id": plan.id,
            "plan_digest": plan.digest,
            "repository_record_id": repo.id,
            "github_repository_id": repo.github_id,
            "installation_id": repo.installation_id,
            "base_commit": repo.commit,
            "branch_name": branch,
            "files": {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(checked_files.items())},
            "title": title,
            "body": pr_body,
            "actor_id": verified.user_id,
            "actor_role": verified.role,
        })
        claim_id = f"legacy-plan-pr:{plan.id}:{plan.digest}"
        claim = GitHubOperationRecord(
            id=claim_id, workspace_id=workspace_id, project_id=plan_project_id or "",
            repository_id=repo.github_id, operation_type="github.legacy.branch_pr",
            params_digest=params_digest, state="EXECUTING", receipt_json="{}", updated_at=now(),
        )
        db.add(claim)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            record_audit(db, workspace_id, session.user_id, "github.branch_pr", plan.id, "denied", "approval_replay")
            db.commit()
            raise HTTPException(409, "Plan approval has already been consumed for pull request creation.") from None
        try:
            with legacy_github_branch_pr_authorization(
                principal=verified,
                workspace_id=workspace_id,
                project_id=plan_project_id,
                plan_id=plan.id,
                plan_digest=plan.digest,
                installation_id=repo.installation_id,
                repo_id=repo.github_id,
                base_commit=repo.commit,
                branch_name=branch,
                files=checked_files,
                title=title,
                body=pr_body,
            ):
                pr = github.create_branch_and_pr(
                    repo.installation_id, repo.github_id, repo.commit, branch, checked_files, title, pr_body,
                )
        except PermissionError as exc:
            claim.state = "FAILED"
            claim.updated_at = now()
            db.commit()
            record_audit(db, workspace_id, session.user_id, "github.branch_pr", plan.id, "denied", str(exc)[:180])
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (httpx.HTTPStatusError, httpx.HTTPError, RuntimeError, KeyError, ValueError) as exc:
            claim.state = "FAILED"
            claim.updated_at = now()
            db.commit()
            record_audit(db, workspace_id, session.user_id, "github.branch_pr", plan.id, "failed", type(exc).__name__)
            db.commit()
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {403, 404}:
                raise HTTPException(
                    403,
                    "GitHub App installation lacks write permissions (Contents, Pull requests, and Workflows write).",
                ) from None
            raise HTTPException(502, "GitHub PR creation failed.") from None
        claim.state = "SUCCEEDED"
        claim.receipt_json = json.dumps(pr, sort_keys=True)
        claim.updated_at = now()
        record_audit(db, workspace_id, verified.user_id, "github.branch_pr", f"{repo.name}#{pr['pr_number']}", "allowed", f"branch={branch}")
        db.commit()
        return pr

    @router.get("/workspaces/{workspace_id}/plans/{plan_id}/verify")
    def verify_plan_pr(workspace_id: str, plan_id: str, pr_number: int = Query(gt=0),
                       session=Depends(auth), db=Depends(get_db)):
        _plan, repo = plan_record(db, session, workspace_id, plan_id, mutation=False)
        try:
            return github.verify_pr_and_runs(repo.installation_id, repo.github_id, pr_number)
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError):
            raise HTTPException(502, "Independent PR verification failed.") from None

    @router.get("/workspaces/{workspace_id}/cloud/connections")
    def list_cloud_connections(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(CloudConnection).where(
            CloudConnection.workspace_id == workspace_id,
        ).order_by(CloudConnection.created_at.desc())).all()
        return {
            "targets": [
                {
                    "id": t.id,
                    "label": t.label,
                    "managed_container_service": t.managed_container_service,
                    "federated_auth": t.federated_auth,
                    "default_region": t.default_region,
                    "identity_hint": t.identity_hint,
                }
                for t in cloud.CLOUD_TARGETS.values()
            ],
            "connections": [
                {
                    "id": r.id,
                    "provider": r.provider,
                    "name": r.name,
                    "auth_mode": r.auth_mode,
                    "identity_ref": r.identity_ref,
                    "region": r.region,
                    "created_at": r.created_at,
                }
                for r in rows
            ],
        }

    @router.post("/workspaces/{workspace_id}/cloud/connections", status_code=201)
    def create_cloud_connection(workspace_id: str, body: CloudConnectionInput,
                                session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        if not github.safe_text(body.identity_ref):
            raise HTTPException(422, "Provide a federated identity reference, never a raw secret key.")
        target = cloud.CLOUD_TARGETS[body.provider]
        conn = CloudConnection(
            id=identifier(),
            workspace_id=workspace_id,
            provider=body.provider,
            name=body.name.strip(),
            auth_mode=target.federated_auth,
            identity_ref=body.identity_ref.strip(),
            region=body.region.strip() or target.default_region,
            created_at=now(),
        )
        db.add(conn)
        db.commit()
        return {
            "id": conn.id,
            "provider": conn.provider,
            "name": conn.name,
            "auth_mode": conn.auth_mode,
            "identity_ref": conn.identity_ref,
            "region": conn.region,
            "created_at": conn.created_at,
        }

    @router.get("/workspaces/{workspace_id}/deployments")
    def list_deployments(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(DeploymentRecord).where(
            DeploymentRecord.workspace_id == workspace_id,
        ).order_by(DeploymentRecord.created_at.desc()).limit(25)).all()
        return [
            {
                "id": d.id,
                "environment": d.environment,
                "provider": d.provider,
                "target_service": d.target_service,
                "artifact_ref": d.artifact_ref,
                "status": "rollback_unverified" if d.status == "rolled_back" else d.status,
                "iac_preview": d.iac_preview,
                "created_at": d.created_at,
            }
            for d in rows
        ]

    @router.post("/workspaces/{workspace_id}/deployments", status_code=201)
    def create_deployment(workspace_id: str, body: DeploymentCreateInput,
                          session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        ctrl = workspace_control(db, workspace_id)
        if ctrl["kill_switch_state"] != "normal":
            raise HTTPException(423, f"Deployments are blocked while kill switch is in {ctrl['kill_switch_state']}.")
        conn = db.get(CloudConnection, body.cloud_connection_id)
        if not conn or conn.workspace_id != workspace_id:
            raise HTTPException(404, "Cloud connection not found.")
        if body.repository_id:
            repo = repository(db, session, workspace_id, body.repository_id)
            current_grant(github_user_token(session, db, workspace_id), repo)
        target = cloud.CLOUD_TARGETS[conn.provider]
        iac_hcl = cloud.generate_opentofu(
            conn.provider, body.service_name, conn.region, body.artifact_ref, body.environment,
        )
        dep = DeploymentRecord(
            id=identifier(),
            workspace_id=workspace_id,
            repository_id=body.repository_id,
            cloud_connection_id=conn.id,
            environment=body.environment,
            provider=conn.provider,
            target_service=f"{target.managed_container_service}:{body.service_name.strip()}",
            artifact_ref=body.artifact_ref.strip(),
            status="awaiting_approval",
            iac_preview=iac_hcl,
            created_at=now(),
        )
        db.add(dep)
        db.add(UsageEvent(
            workspace_id=workspace_id,
            category="cloud_iac_plan",
            units=1,
            detail=f"{conn.provider}:{body.environment}",
            recorded_at=now(),
        ))
        db.commit()
        return {
            "id": dep.id,
            "environment": dep.environment,
            "provider": dep.provider,
            "target_service": dep.target_service,
            "artifact_ref": dep.artifact_ref,
            "status": dep.status,
            "iac_preview": dep.iac_preview,
            "created_at": dep.created_at,
        }

    @router.post("/workspaces/{workspace_id}/deployments/{deployment_id}/approve")
    def approve_deployment(workspace_id: str, deployment_id: str,
                           session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        dep = db.get(DeploymentRecord, deployment_id)
        if not dep or dep.workspace_id != workspace_id:
            raise HTTPException(404, "Deployment not found.")
        approved = db.execute(update(DeploymentRecord).where(
            DeploymentRecord.id == deployment_id,
            DeploymentRecord.workspace_id == workspace_id,
            DeploymentRecord.status == "awaiting_approval",
        ).values(status="approved")).rowcount
        if not approved:
            raise HTTPException(409, "Deployment is not awaiting approval.")
        db.commit()
        return {"id": deployment_id, "status": "approved"}

    @router.post("/workspaces/{workspace_id}/deployments/{deployment_id}/rollback")
    def rollback_deployment(workspace_id: str, deployment_id: str,
                            session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        dep = db.get(DeploymentRecord, deployment_id)
        if not dep or dep.workspace_id != workspace_id:
            raise HTTPException(404, "Deployment not found.")
        raise HTTPException(409, "Cloud rollback is unavailable without a verified deployment and provider executor.")

    @router.post("/workspaces/{workspace_id}/deployments/{deployment_id}/cancel")
    def cancel_deployment_plan(workspace_id: str, deployment_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        changed = db.execute(update(DeploymentRecord).where(
            DeploymentRecord.id == deployment_id,
            DeploymentRecord.workspace_id == workspace_id,
            DeploymentRecord.status.in_(("awaiting_approval", "approved")),
        ).values(status="cancelled")).rowcount
        if not changed:
            dep = db.get(DeploymentRecord, deployment_id)
            if not dep or dep.workspace_id != workspace_id:
                raise HTTPException(404, "Deployment not found.")
            raise HTTPException(409, "This deployment plan cannot be cancelled.")
        record_audit(db, workspace_id, session.user_id, "cloud.plan_cancel", deployment_id,
                     "allow", "Cancelled local plan")
        db.commit()
        return {"id": deployment_id, "status": "cancelled"}

    @router.get("/workspaces/{workspace_id}/automations")
    def list_automations(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(AutomationRule).where(
            AutomationRule.workspace_id == workspace_id,
        ).order_by(AutomationRule.created_at.desc())).all()
        return [
            {
                "id": r.id,
                "name": r.name,
                "trigger_type": r.trigger_type,
                "action": r.action,
                "cooldown_seconds": r.cooldown_seconds,
                "max_attempts": r.max_attempts,
                "enabled": r.enabled,
            }
            for r in rows
        ]

    @router.post("/workspaces/{workspace_id}/automations", status_code=201)
    def create_automation(workspace_id: str, body: AutomationRuleInput,
                          session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        rule = AutomationRule(
            id=identifier(),
            workspace_id=workspace_id,
            name=body.name.strip(),
            trigger_type=body.trigger_type,
            action=body.action,
            cooldown_seconds=body.cooldown_seconds,
            max_attempts=body.max_attempts,
            enabled=True,
            created_at=now(),
        )
        db.add(rule)
        db.commit()
        return {
            "id": rule.id,
            "name": rule.name,
            "trigger_type": rule.trigger_type,
            "action": rule.action,
            "cooldown_seconds": rule.cooldown_seconds,
            "max_attempts": rule.max_attempts,
            "enabled": rule.enabled,
        }

    @router.get("/workspaces/{workspace_id}/incidents")
    def list_incidents(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(IncidentRecord).where(
            IncidentRecord.workspace_id == workspace_id,
        ).order_by(IncidentRecord.created_at.desc()).limit(25)).all()
        return [
            {
                "id": i.id,
                "title": i.title,
                "severity": i.severity,
                "source": i.source,
                "status": i.status,
                "remediation_plan": i.remediation_plan,
                "attempts": i.attempts,
                "created_at": i.created_at,
            }
            for i in rows
        ]

    @router.post("/workspaces/{workspace_id}/incidents", status_code=201)
    def create_incident(workspace_id: str, body: IncidentCreateInput,
                        session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        inc = IncidentRecord(
            id=identifier(),
            workspace_id=workspace_id,
            title=body.title.strip(),
            severity=body.severity,
            source=body.source,
            status="open",
            remediation_plan=cloud.propose_remediation(body.source, body.severity, body.title),
            attempts=0,
            created_at=now(),
        )
        db.add(inc)
        db.commit()
        return {
            "id": inc.id,
            "title": inc.title,
            "severity": inc.severity,
            "source": inc.source,
            "status": inc.status,
            "remediation_plan": inc.remediation_plan,
            "attempts": inc.attempts,
            "created_at": inc.created_at,
        }

    @router.get("/workspaces/{workspace_id}/usage")
    def workspace_usage(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(UsageEvent).where(
            UsageEvent.workspace_id == workspace_id,
        ).order_by(UsageEvent.recorded_at.desc()).limit(50)).all()
        totals = {}
        for r in rows:
            totals[r.category] = totals.get(r.category, 0) + r.units
        return {
            "totals": totals,
            "events": [
                {
                    "category": r.category,
                    "units": r.units,
                    "detail": r.detail,
                    "recorded_at": r.recorded_at,
                }
                for r in rows[:20]
            ],
        }

    @router.get("/workspaces/{workspace_id}/audit")
    def list_audit_events(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id,
        ).order_by(AuditEvent.recorded_at.desc(), AuditEvent.id.desc()).limit(50)).all()
        return [
            {
                "id": e.id,
                "actor_id": e.actor_id,
                "action": e.action,
                "target": e.target,
                "decision": e.decision,
                "detail": e.detail,
                "recorded_at": e.recorded_at,
                "event_hash": e.event_hash,
            }
            for e in rows
        ]

    @router.get("/workspaces/{workspace_id}/audit/verify")
    def verify_workspace_audit(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return verify_audit_chain(db, workspace_id)

    @router.get("/use-cases")
    def get_use_cases(session=Depends(auth)):
        return use_cases.registry_summary()

    @router.get("/tools")
    def get_tools(session=Depends(auth)):
        return {"tools": tools.list_tools()}

    @router.get("/workspaces/{workspace_id}/agent-runs")
    def list_agent_runs(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(AgentRun).where(
            AgentRun.workspace_id == workspace_id,
        ).order_by(AgentRun.created_at.desc()).limit(25)).all()
        return [
            {
                "id": r.id,
                "use_case_id": r.use_case_id,
                "agent_role": r.agent_role,
                "autonomy_level": r.autonomy_level,
                "status": r.status,
                "summary": r.summary,
                "created_at": r.created_at,
            }
            for r in rows
        ]

    @router.get("/workspaces/{workspace_id}/evaluations/run")
    def run_evaluations(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return evals.run_suite()

    @router.get("/workspaces/{workspace_id}/release-gate")
    def release_gate(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        reg = use_cases.registry_summary()
        ev = evals.run_suite()
        audit_status = verify_audit_chain(db, workspace_id)
        covered = reg["progress"]["implemented_core"] + reg["progress"]["partial_core"]
        verified_live = 1  # Only DX-01 has live browser + GitHub read + Groq verification so far
        return {
            "pass_gate_target": reg["gates"]["pass"],
            "merit_gate_target": reg["gates"]["merit"],
            "distinction_gate_target": reg["gates"]["distinction"],
            "implemented_core": reg["progress"]["implemented_core"],
            "partial_core": reg["progress"]["partial_core"],
            "covered_core": covered,
            "verified_live_core": verified_live,
            "local_baseline_ready": covered >= reg["gates"]["pass"] and ev["verdict"] == "PASS" and audit_status["valid"],
            "pass_gate_met": verified_live >= reg["gates"]["pass"] and ev["verdict"] == "PASS" and audit_status["valid"],
            "evaluation_verdict": ev["verdict"],
            "evaluation_pass_rate": ev["pass_rate"],
            "audit_chain_valid": audit_status["valid"],
        }

    @router.get("/workspaces/{workspace_id}/tokens")
    def list_tokens(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        rows = db.scalars(select(ApiToken).where(
            ApiToken.workspace_id == workspace_id,
        ).order_by(ApiToken.created_at.desc())).all()
        return [
            {
                "id": t.id,
                "name": t.name,
                "prefix": t.prefix,
                "scopes": json.loads(t.scopes),
                "revoked": t.revoked,
                "created_at": t.created_at,
            }
            for t in rows
        ]

    @router.post("/workspaces/{workspace_id}/tokens", status_code=201)
    def create_token(workspace_id: str, body: ApiTokenInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        raw = f"mvops_{secrets.token_urlsafe(24)}"
        expires = body.expires_at or now() + 90 * DAY
        if not now() < expires <= now() + 90 * DAY:
            raise HTTPException(422, "Choose an expiration within the next 90 days.")
        tok = ApiToken(
            id=identifier(),
            workspace_id=workspace_id,
            created_by=session.user_id,
            name=body.name.strip(),
            prefix=raw[:14],
            token_hash=digest(raw),
            scopes=json.dumps(body.scopes),
            created_at=now(),
            revoked=False,
            expires_at=expires,
        )
        db.add(tok)
        record_audit(db, workspace_id, session.user_id, "token.create", tok.id, "allowed", f"prefix={tok.prefix}")
        db.commit()
        return {
            "id": tok.id,
            "name": tok.name,
            "prefix": tok.prefix,
            "token": raw,
            "scopes": body.scopes,
            "created_at": tok.created_at,
        }

    @router.post("/workspaces/{workspace_id}/tokens/{token_id}/revoke")
    def revoke_token(workspace_id: str, token_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        tok = db.get(ApiToken, token_id)
        if not tok or tok.workspace_id != workspace_id:
            raise HTTPException(404, "API token not found.")
        tok.revoked = True
        db.commit()
        return {"id": tok.id, "revoked": True}

    @router.get("/workspaces/{workspace_id}/mcp")
    def list_mcp(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(McpIntegration).where(
            McpIntegration.workspace_id == workspace_id,
        ).order_by(McpIntegration.created_at.desc())).all()
        return [
            {
                "id": m.id,
                "name": m.name,
                "endpoint": m.endpoint,
                "allowed_capabilities": json.loads(m.allowed_capabilities),
                "enabled": m.enabled,
            }
            for m in rows
        ]

    @router.post("/workspaces/{workspace_id}/mcp", status_code=201)
    def register_mcp(workspace_id: str, body: McpCreateInput, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        try:
            endpoint = extensions.validate_mcp_endpoint(body.endpoint)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        caps = extensions.sanitize_mcp_capabilities(body.capabilities)
        item = McpIntegration(
            id=identifier(),
            workspace_id=workspace_id,
            name=body.name.strip(),
            endpoint=endpoint,
            allowed_capabilities=json.dumps(caps),
            enabled=True,
            created_at=now(),
        )
        db.add(item)
        db.commit()
        return {
            "id": item.id,
            "name": item.name,
            "endpoint": item.endpoint,
            "allowed_capabilities": caps,
            "enabled": item.enabled,
        }

    @router.get("/ecosystem/adapters")
    def ecosystem_adapters(session=Depends(auth)):
        return {"adapters": extensions.list_ecosystem_adapters()}

    @router.post("/workspaces/{workspace_id}/operate/analyze-logs")
    def operate_analyze_logs(workspace_id: str, body: LogAnalyzeInput,
                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        analysis = phase4_operate.analyze_logs(body.logs)
        incident = None
        if body.create_incident and analysis["error_count"] > 0:
            inc = IncidentRecord(
                id=identifier(),
                workspace_id=workspace_id,
                title=analysis["root_cause"][:180],
                severity=analysis["severity"],
                source="ci_failure",
                status="open",
                remediation_plan=f"Suggested runbook: {analysis['suggested_runbook']}",
                attempts=0,
                created_at=now(),
            )
            db.add(inc)
            db.commit()
            incident = {"id": inc.id, "title": inc.title, "severity": inc.severity, "status": inc.status}
        return {**analysis, "incident": incident}

    @router.post("/workspaces/{workspace_id}/incidents/{incident_id}/runbook")
    def operate_execute_runbook(workspace_id: str, incident_id: str, body: RunbookExecuteInput,
                                session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        inc = db.get(IncidentRecord, incident_id)
        if not inc or inc.workspace_id != workspace_id:
            raise HTTPException(404, "Incident not found.")
        ctrl = workspace_control(db, workspace_id)
        spec = phase4_operate.SAFE_RUNBOOKS[body.runbook]
        if ctrl["kill_switch_state"] == "emergency_halt":
            raise HTTPException(423, "Global emergency halt is active.")
        if ctrl["kill_switch_state"] == "safe_mode" and spec["risk"] != "R0":
            raise HTTPException(409, "Safe mode is active; only read-only diagnostics runbooks are permitted.")
        if inc.attempts >= 3:
            raise HTTPException(409, "Incident runbook retry limit (3) reached; escalate to human operator.")
        inc.attempts += 1
        inc.status = "mitigated" if spec["risk"] != "R0" else inc.status
        record_audit(
            db, workspace_id, session.user_id, f"runbook.{body.runbook}", inc.id,
            "allowed", f"attempt={inc.attempts},risk={spec['risk']}",
        )
        db.commit()
        return {
            "incident_id": inc.id,
            "runbook": body.runbook,
            "label": spec["label"],
            "status": inc.status,
            "attempts": inc.attempts,
            "summary": spec["summary"],
        }

    @router.post("/workspaces/{workspace_id}/operate/release-notes")
    def operate_release_notes(workspace_id: str, body: ReleaseNotesInput,
                              session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, body.repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index first.")
        docs = db.scalars(select(Document).where(Document.repository_id == repo.id)).all()
        return phase4_operate.generate_release_notes(repo.name, repo.commit, docs, version_tag=body.version_tag)

    @router.post("/workspaces/{workspace_id}/operate/smoke-check")
    def operate_smoke_check(workspace_id: str, body: SmokeCheckInput,
                            session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        try:
            return phase4_operate.run_smoke_check(body.url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/repositories/{repository_id}/secure/remediate")
    def secure_remediate(workspace_id: str, repository_id: str,
                         session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index first.")
        docs = db.scalars(select(Document).where(Document.repository_id == repo.id)).all()
        return phase5_secure_opt.remediate_security(docs)

    @router.post("/workspaces/{workspace_id}/database/verify-backup")
    def verify_backup(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        result = phase5_secure_opt.verify_database_backup(engine)
        record_audit(
            db, workspace_id, session.user_id, "database.verify_backup",
            result["dialect"], result["verdict"], result["detail"][:120],
        )
        db.commit()
        return result

    @router.get("/workspaces/{workspace_id}/finops/analyze")
    def finops_analyze(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        usage_rows = db.scalars(select(UsageEvent).where(UsageEvent.workspace_id == workspace_id)).all()
        deployments = db.scalars(select(DeploymentRecord).where(DeploymentRecord.workspace_id == workspace_id)).all()
        repo_ids = list(db.scalars(select(Repository.id).where(
            Repository.workspace_id == workspace_id, ~Repository.revoked,
        )))
        docs = db.scalars(select(Document).where(Document.repository_id.in_(repo_ids))).all() if repo_ids else []
        return phase5_secure_opt.analyze_finops(usage_rows, deployments, docs)

    @router.post("/workspaces/{workspace_id}/repositories/{repository_id}/runbook")
    def living_runbook(workspace_id: str, repository_id: str,
                       session=Depends(auth), db=Depends(get_db)):
        repo = repository(db, session, workspace_id, repository_id)
        current_grant(github_user_token(session, db, workspace_id), repo)
        if not repo.commit or repo.needs_index:
            raise HTTPException(409, "Refresh the repository index first.")
        docs = db.scalars(select(Document).where(Document.repository_id == repo.id)).all()
        incidents = db.scalars(select(IncidentRecord).where(IncidentRecord.workspace_id == workspace_id)).all()
        return phase5_secure_opt.generate_living_runbook(repo.name, repo.commit, docs, incidents)

    class GitHubProposalCreateBody(BaseModel):
        target_branch: str = Field(default="mercurivops/ci-update", min_length=3, max_length=120)
        proposed_files: dict[str, str] = Field(default_factory=dict)
        bundle_id: str | None = None

    class GitHubApproveBody(BaseModel):
        approved_operations: list[str] = Field(
            default_factory=lambda: ["github.branch.create", "github.commit.create", "github.pull.create"]
        )

    class GitHubExecuteBody(BaseModel):
        operation_id: str = Field(default="op_gh_default", min_length=4, max_length=80)
        commit_message: str = Field(default="chore(mercurivops): apply approved engineering changes", min_length=4, max_length=200)
        pr_title: str = Field(default="MercurivOps: Apply governed engineering changes", min_length=4, max_length=160)
        pr_body: str = Field(default="Prepared from verified engineering bundle.", max_length=4000)

    class GitHubWorkflowActionBody(BaseModel):
        proposal_id: str
        operation_id: str = Field(default="op_wf_default", min_length=4, max_length=80)
        workflow_id: str | None = None
        ref: str | None = None

    broker_dir = os.getenv("MERCURIVOPS_LOCAL_VAULT_DIR")
    credential_broker = UniversalCredentialBroker(broker_dir)
    install_account_oauth(router, app=app, factory=factory, broker=credential_broker, auth=auth,
                          membership=membership, get_db=get_db, enforce_control=enforce_control,
                          credential_store_configured=bool(broker_dir), seal=seal, unseal=unseal, audit=record_audit)
    github_accounts = install_github_account_routes(router, app=app, factory=factory, broker=credential_broker, auth=auth,
                          membership=membership, get_db=get_db, enforce_control=enforce_control, audit=record_audit)

    def _managed_callbacks(session, workspace_id: str, thread_id: str | None, conversation_id: str | None, *,
                          run_id: str | None = None, repository_name: str | None = None,
                          project_id: str | None = None):
        def _auth_fn(toolkit: str, req_kind: str, resource_id: str | None):
            with factory.begin() as writer:
                if req_kind == "RESOURCE_GRANT_REQUIRED":
                    req = composio_routes.create_in_chat_grant_requirement(
                        writer,
                        workspace_id=workspace_id,
                        user_id=session.user_id,
                        session_id=session.id,
                        toolkit=toolkit,
                        resource_id=resource_id,
                        thread_id=thread_id,
                        conversation_id=conversation_id,
                        run_id=run_id,
                    )
                else:
                    req = composio_routes.create_in_chat_auth_requirement(
                        writer,
                        workspace_id=workspace_id,
                        user_id=session.user_id,
                        session_id=session.id,
                        toolkit=toolkit,
                        thread_id=thread_id,
                        conversation_id=conversation_id,
                        run_id=run_id,
                    )
                data = req.model_dump(mode="json")
                data["requirement"] = req_kind
                if resource_id:
                    data["resource_id"] = resource_id
                data["workspace_id"] = workspace_id
                if run_id:
                    data["run_id"] = run_id
                if thread_id:
                    data["thread_id"] = thread_id
                if conversation_id:
                    data["conversation_id"] = conversation_id
                if repository_name:
                    data["repository_name"] = repository_name
                if project_id:
                    data["project_id"] = project_id
                return data

        return {
            "managed_discovery_fn": lambda tech="": composio_routes.managed_discovery_for_user(
                workspace_id, session.user_id, tech
            ),
            "managed_auth_fn": _auth_fn,
            "managed_execute_fn": lambda toolkit, slug, args, conn_id=None, res_id=None: composio_routes.managed_execute_for_user(
                workspace_id, session.user_id, toolkit, slug, args, conn_id, res_id
            ),
        }

    def _resume_managed_graph(db, *, session, workspace_id: str, conversation, thread_id: str, resume_value: dict,
                              run_id: str | None = None):
        member = membership(db, session, workspace_id)
        ctrl = workspace_control(db, workspace_id)
        resolution, key = workspace_model_resolution(db, workspace_id, "chat", agent=True)
        provider = resolution.effective_provider or "local"
        model = resolution.effective_model or "mercurivops-local-evidence"
        context = _resume_context_for_conversation(db, session, workspace_id, conversation)
        prior_requirement = None
        if run_id:
            try:
                parent_run = db.get(AgentRun, run_id, populate_existing=True)
                if parent_run is not None and parent_run.result_json:
                    parent_meta = json.loads(parent_run.result_json)
                    if isinstance(parent_meta, dict):
                        interrupt_payload = parent_meta.get("interrupt_payload")
                        if isinstance(interrupt_payload, dict):
                            prior_requirement = (
                                interrupt_payload.get("requirement")
                                or interrupt_payload.get("type")
                            )
            except Exception:
                prior_requirement = None
        project_id = conversation.project_id or (
            context["project"].id if context.get("project") is not None else None
        )
        repo_record = context.get("repo_record")
        repo_record_id = repo_record.id if repo_record is not None else None
        connector_reads, excluded_connectors = agent_connector_reads(
            session.id, workspace_id, conversation.repository_id, project_id,
            proposal_mode="ask", cloud_conversation_id=conversation.id,
        )
        db.rollback()
        allow_mutation = False
        managed_available = managed_provider_available(app.state)
        is_pg = getattr(deep_runtime, "execution_store", None) is not None
        control = RunControl()
        if not is_pg:
            try:
                with factory.begin() as writer:
                    if writer.get(AgentRun, control.run_id) is None:
                        writer.add(AgentRun(
                            id=control.run_id,
                            workspace_id=workspace_id,
                            user_id=session.user_id,
                            conversation_id=conversation.id,
                            thread_id=thread_id,
                            use_case_id="DX-01",
                            agent_role="supervisor",
                            autonomy_level=ctrl["max_autonomy"],
                            status="ACTIVE",
                            summary="deepagents active",
                            created_at=now(),
                        ))
            except Exception:
                logger.warning("m41.resume.run_preinsert_failed workspace_id=%s", workspace_id)
            control.persist = lambda evt, _rid=control.run_id: _persist_graph_event(_rid, evt)
        ctx = _build_runtime_tool_context(
            db=db,
            session=session,
            workspace_id=workspace_id,
            actor_id=session.user_id,
            actor_role=member.role,
            conversation_id=conversation.id,
            thread_id=thread_id,
            run_id=control.run_id,
            project_id=project_id,
            explicit_repository_id=conversation.repository_id,
            repo_record_id=repo_record_id,
            repository_name=context.get("repository_name"),
            commit_sha=context.get("commit_sha"),
            documents=context.get("docs_list") or [],
            evidence_revision=_documents_evidence_revision(context.get("docs_list") or []),
            effective_task="chat",
            provider=provider,
            model=model,
            credential=key,
            resolution=resolution,
            control=control,
            allow_mutation=allow_mutation,
            managed_available=managed_available,
            connector_reads=connector_reads,
            excluded_tool_keys=excluded_connectors,
            sdk_chat=False,
            repo_revoked=context.get("repo_revoked", False),
            needs_index=context.get("needs_index", False),
        )
        if isinstance(resume_value, dict):
            ctx.managed_resume_value = dict(resume_value)
            ctx.managed_prior_requirement = str(prior_requirement) if prior_requirement else None
        try:
            agent_res = deep_runtime.resume_turn(
                thread_id=thread_id,
                ctx=ctx,
                resume_value=resume_value,
                provider=provider,
                model=model,
                api_key=key,
                harness_profile="STRUCTURED",
            )
        except Exception:
            if not is_pg:
                try:
                    with factory.begin() as writer:
                        child = writer.get(AgentRun, control.run_id)
                        if child is not None and child.status == "ACTIVE":
                            child.status = "FAILED"
                            child.summary = "deepagents failed"
                            child.result_json = json.dumps({
                                "contract_version": chat_contract.CHAT_EVENT_CONTRACT_VERSION,
                                "run_id": control.run_id,
                                "thread_id": thread_id,
                                "status": "FAILED",
                                "error_type": "ResumeError",
                            }, sort_keys=True)
                except Exception:
                    pass
            raise
        try:
            agent_res.model_resolution = resolution.public()
        except Exception:
            pass
        if not is_pg:
            try:
                final_status = "CANCELLED" if agent_res.cancelled else "INTERRUPTED" if agent_res.interrupted else "COMPLETED"
                with factory.begin() as writer:
                    child = writer.get(AgentRun, control.run_id)
                    if child is not None:
                        child.status = final_status
                        child.summary = f"deepagents {final_status.lower()}"
                        child.result_json = json.dumps(chat_contract.serialize_turn_result(agent_res, extra={
                            "run_id": agent_res.run_id or control.run_id,
                            "thread_id": agent_res.thread_id,
                            "runtime_engine": agent_res.runtime_engine,
                            "conversation_id": conversation.id,
                            "resumed": True,
                            "status": final_status,
                            "model_resolution": resolution.public(),
                        }), sort_keys=True)
            except Exception:
                pass
        return agent_res

    composio_routes = install_composio_routes(router, app=app, factory=factory, auth=auth,
                          membership=membership, get_db=get_db, enforce_control=enforce_control,
                          audit=record_audit, owned_conversation=owned_conversation,
                          resume_graph_fn=_resume_managed_graph)

    def scoped_operation(db, model, operation_id, workspace_id, project_id):
        row = db.get(model, operation_id)
        if row is not None and (row.workspace_id != workspace_id or row.project_id != project_id):
            raise HTTPException(404, "Operation not found.")
        return row

    def _resolve_v31_provider_credentials(
        db,
        *,
        workspace_id: str,
        actor_id: str | None,
        actor_role: str = "owner",
        provider_id: str,
        project_id: str,
        operation_id: str,
        kill_switch_state: str = "normal",
    ) -> tuple[SelfServiceConnectionView, str] | None:
        conn_rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == provider_id,
                or_(
                    SelfServiceConnectionRecord.project_id.is_(None),
                    SelfServiceConnectionRecord.project_id == project_id,
                    SelfServiceConnectionRecord.ownership_scope == "ORGANIZATION",
                ),
            ).order_by(SelfServiceConnectionRecord.updated_at.desc())
        ).all()
        if not conn_rows:
            if production_persistence:
                raise HTTPException(409, "An explicit authorized account connection is required in production.")
            if db.scalar(select(SelfServiceConnectionRecord.id).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == provider_id,
            ).limit(1)) is not None:
                raise HTTPException(403, "No provider connection covers this project.")
            return None
        if not actor_id:
            raise HTTPException(403, "An authenticated requesting actor is required.")
        last_reason = "No active resource grant covers this operation."
        ts = int(time.time())
        for conn_row in conn_rows:
            try:
                conn_view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
            except ValueError:
                raise HTTPException(403, "Credential state requires reconciliation before execution.") from None
            if conn_row.ownership_scope != "ORGANIZATION" and conn_row.project_id not in (None, project_id):
                continue
            effective_actor = actor_id
            grant_view = None
            grant_rows = db.scalars(
                select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id == conn_view.connection_id,
                    ResourceGrantRecord.actor_id == effective_actor,
                    ResourceGrantRecord.status == "ACTIVE",
                ).order_by(ResourceGrantRecord.updated_at.desc())
            ).all()
            for gr in grant_rows:
                gv = ResourceGrantView.model_validate_json(gr.grant_json)
                if (
                    gv.actor_id == effective_actor
                    and gv.project_id in (None, project_id)
                    and operation_id in gv.permitted_operations
                    and (gv.expires_at is None or ts < gv.expires_at)
                ):
                    grant_view = gv
                    break
            allowed, reason = check_resource_authority(db,
                actor_id=effective_actor,
                actor_role=actor_role,
                workspace_id=workspace_id,
                connection=conn_view,
                grant=grant_view,
                operation_id=operation_id,
                kill_switch_state=kill_switch_state,
            )
            if not allowed:
                last_reason = reason
                continue
            if conn_view.auth_strategy == "composio_managed":
                logger.warning(
                    "v31.credential.composio_broker_guard workspace_id=%s project_id=%s provider_id=%s "
                    "connection_id=%s outcome=managed_session_required",
                    workspace_id, project_id, provider_id, conn_view.connection_id,
                )
                raise HTTPException(
                    409,
                    "Composio-managed connections use the managed session path; no vaulted credential is stored.",
                )
            if not conn_view.credential_ref:
                logger.warning(
                    "v31.credential.missing_ref workspace_id=%s project_id=%s provider_id=%s "
                    "connection_id=%s outcome=failed_closed",
                    workspace_id, project_id, provider_id, conn_view.connection_id,
                )
                raise HTTPException(409, f"No brokered credential is stored for '{provider_id}' connection '{conn_view.connection_id}'.")
            reconcile_outcome = _v31_reconcile_rotation_state(db, conn_row, conn_view, allow_repair=False)
            if reconcile_outcome in {"failed_closed", "revoked", "reconciliation_required", "revocation_pending"}:
                logger.warning(
                    "v31.credential.reconcile_blocked workspace_id=%s project_id=%s provider_id=%s "
                    "connection_id=%s outcome=%s",
                    workspace_id, project_id, provider_id, conn_view.connection_id, reconcile_outcome,
                )
                raise HTTPException(403, "Credential version state requires reconciliation before execution.")
            if (conn_row.status != "CONNECTED" or conn_view.status != "CONNECTED"
                    or conn_view.health_status != "healthy"
                    or conn_view.rotation_pending is not None
                    or conn_view.revocation_pending):
                logger.warning(
                    "v31.credential.state_unavailable workspace_id=%s project_id=%s provider_id=%s "
                    "connection_id=%s outcome=failed_closed",
                    workspace_id, project_id, provider_id, conn_view.connection_id,
                )
                raise HTTPException(403, "Credential version state requires reconciliation before execution.")
            try:
                # Legacy connections with credential_version=None deliberately retain broker-side
                # version-unbound resolution; every newly stored credential persists a version.
                _handle, secret = credential_broker.resolve_for_execution(
                    conn_view.credential_ref,
                    workspace_id=workspace_id,
                    owner_id=conn_view.owner_id,
                    connection_id=conn_view.connection_id,
                    provider_id=provider_id,
                    expected_version=conn_view.credential_version,
                )
            except PermissionError as exc:
                logger.warning(
                    "v31.credential.broker_denied workspace_id=%s project_id=%s provider_id=%s "
                    "connection_id=%s error_class=%s",
                    workspace_id, project_id, provider_id, conn_view.connection_id, type(exc).__name__,
                )
                raise HTTPException(403, str(exc)) from None
            return conn_view, secret
        raise HTTPException(403, last_reason)

    def _mage_credentials(connection_id, identity):
        with factory() as mage_db:
            row = mage_db.get(SelfServiceConnectionRecord, connection_id)
            if row is None:
                raise PermissionError("Mage connection not found.")
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            if view.revocation_pending:
                raise PermissionError("Connection revocation is pending.")
            if not view.credential_ref:
                raise PermissionError("No provisioned Mage credential is stored for this connection.")
            _handle, secret = credential_broker.resolve_for_execution(
                view.credential_ref,
                workspace_id=row.workspace_id,
                owner_id=row.owner_id,
                connection_id=connection_id,
                provider_id="mage",
            )
            return secret

    if mage_adapter is None:
        mage_adapter = MageAdapter(_mage_credentials)
    if mage_adapter.transport is None:
        from foundation.v3.mage_controlled import maybe_controlled_transport

        controlled_transport = maybe_controlled_transport()
        if controlled_transport is not None:
            mage_adapter.transport = controlled_transport
    app.state.mage_adapter = mage_adapter

    from foundation.v3.mage_worker import pending_mage_operation_ids, run_mage_operation

    def _mage_pending(worker_id, reconcile=False):
        db = app.state.database()
        try:
            return pending_mage_operation_ids(db, reconcile=reconcile)
        finally:
            db.close()

    def _mage_run(operation_id, worker_id, reconcile=False):
        db = app.state.database()
        try:
            return run_mage_operation(db, adapter=mage_adapter, broker=credential_broker,
                                      operation_id=operation_id, worker_id=worker_id, reconcile=reconcile)
        finally:
            db.close()

    app.state.pending_mage_run_ids = _mage_pending
    app.state.run_mage_pipeline_run = _mage_run


    def _resolve_v31_managed_github_engine(
        db,
        *,
        workspace_id: str,
        project_id: str | None,
        actor_id: str | None,
        actor_role: str,
        operation_id: str,
        kill_switch_state: str,
        repo_row: Repository | None,
    ):
        conn_rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == "github",
                or_(
                    SelfServiceConnectionRecord.project_id.is_(None),
                    SelfServiceConnectionRecord.project_id == project_id,
                    SelfServiceConnectionRecord.ownership_scope == "ORGANIZATION",
                ),
            ).order_by(SelfServiceConnectionRecord.updated_at.desc())
        ).all()
        if not conn_rows:
            return None
        managed_rows: list[tuple[object, SelfServiceConnectionView]] = []
        for conn_row in conn_rows:
            try:
                conn_view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
            except ValueError:
                logger.warning(
                    "v31.credential.connection_state_invalid workspace_id=%s project_id=%s "
                    "provider_id=github connection_id=%s outcome=failed_closed error_class=ValueError",
                    workspace_id, project_id, conn_row.id,
                )
                raise HTTPException(403, "Credential state requires reconciliation before execution.") from None
            if conn_view.auth_strategy == "composio_managed":
                managed_rows.append((conn_row, conn_view))
        if not managed_rows:
            return None
        if operation_id != READ_OP:
            logger.warning(
                "v31.credential.composio_operation_denied workspace_id=%s project_id=%s "
                "provider_id=github connection_id=%s operation_id=%s outcome=denied",
                workspace_id, project_id, managed_rows[0][0].id, operation_id,
            )
            raise HTTPException(403, "Managed connection authority is limited to read-only repository investigation.")
        if not actor_id:
            raise HTTPException(403, "An authenticated requesting actor is required.")
        last_reason = "No active resource grant covers this operation."
        ts = int(time.time())
        for conn_row, conn_view in managed_rows:
            if conn_row.ownership_scope != "ORGANIZATION" and conn_row.project_id not in (None, project_id):
                continue
            if not (
                conn_view.connection_id == conn_row.id
                and conn_view.workspace_id == workspace_id
                and conn_view.owner_id == conn_row.owner_id
                and conn_view.provider_id == "github"
                and conn_row.provider_id == "github"
                and conn_view.auth_strategy == "composio_managed"
                and conn_view.status == "CONNECTED"
                and conn_row.status == "CONNECTED"
                and conn_view.health_status not in {"revoked", "degraded"}
                and conn_view.rotation_pending is None
                and not conn_view.revocation_pending
                and bool(str(conn_row.credential_ref or "").strip())
                and bool(str(conn_view.credential_ref or "").strip())
                and str(conn_row.credential_ref) == str(conn_view.credential_ref)
            ):
                logger.warning(
                    "v31.credential.composio_connection_invalid workspace_id=%s project_id=%s "
                    "provider_id=github connection_id=%s outcome=failed_closed",
                    workspace_id, project_id, conn_row.id,
                )
                raise HTTPException(403, "Managed connection state requires reconciliation before execution.")
            grant_rows = db.scalars(
                select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id == conn_row.id,
                    ResourceGrantRecord.actor_id == actor_id,
                    ResourceGrantRecord.status == "ACTIVE",
                ).order_by(ResourceGrantRecord.updated_at.desc())
            ).all()
            grant_view = None
            for gr in grant_rows:
                try:
                    gv = ResourceGrantView.model_validate_json(gr.grant_json)
                except ValueError:
                    logger.warning(
                        "v31.credential.composio_grant_invalid workspace_id=%s project_id=%s "
                        "provider_id=github connection_id=%s outcome=failed_closed error_class=ValueError",
                        workspace_id, project_id, conn_row.id,
                    )
                    raise HTTPException(403, "Managed grant state requires reconciliation before execution.") from None
                if (
                    gv.grant_id != gr.id
                    or gv.connection_id != conn_row.id
                    or gv.workspace_id != workspace_id
                    or gv.actor_id != actor_id
                    or gv.resource_id != gr.resource_id
                    or gv.status != "ACTIVE"
                    or gv.provider_id != "github"
                ):
                    last_reason = "Managed grant identity does not match stored authorization state."
                    continue
                if gv.project_id not in (None, project_id):
                    continue
                if operation_id not in gv.permitted_operations:
                    last_reason = f"Resource grant does not permit '{operation_id}'."
                    continue
                if gv.expires_at is not None and ts >= gv.expires_at:
                    last_reason = "Resource grant expired."
                    continue
                identity = canonical_managed_grant_identity(gv)
                if identity is None or parse_managed_resource_id(gv.resource_id) != identity[0]:
                    last_reason = "Managed grant resource identity is invalid."
                    continue
                if repo_row is not None:
                    if int(identity[0]) != int(repo_row.github_id):
                        last_reason = "Managed grant does not match the selected repository."
                        continue
                    if identity[1].lower() != repo_row.name.lower():
                        last_reason = "Managed grant label does not match the selected repository."
                        continue
                grant_view = gv
                break
            allowed, reason = check_resource_authority(
                db,
                actor_id=actor_id,
                actor_role=actor_role,
                workspace_id=workspace_id,
                connection=conn_view,
                grant=grant_view,
                operation_id=operation_id,
                kill_switch_state=kill_switch_state,
            )
            if not allowed:
                last_reason = reason
                continue
            logger.info(
                "v31.credential.composio_managed_resolved workspace_id=%s project_id=%s "
                "provider_id=github connection_id=%s operation_id=%s outcome=managed_session_path",
                workspace_id, project_id, conn_row.id, operation_id,
            )
            inst_id = repo_row.installation_id if repo_row is not None else 1
            rid = repo_row.github_id if repo_row is not None else 1
            rname = repo_row.name if repo_row is not None else "v31/github-repo"
            rcommit = repo_row.commit if repo_row is not None else "0" * 40
            return _ManagedComposioReadOnlyEngine(), inst_id, rid, rname, rcommit
        logger.warning(
            "v31.credential.composio_authority_denied workspace_id=%s project_id=%s provider_id=github "
            "actor_present=%s operation_id=%s outcome=denied",
            workspace_id, project_id, bool(actor_id), operation_id,
        )
        raise HTTPException(403, last_reason)

    def _github_engine_for(
        repo_row: Repository | None,
        *,
        db=None,
        workspace_id: str | None = None,
        project_id: str | None = None,
        actor_id: str | None = None,
        actor_role: str = "owner",
        operation_id: str = "dispatch_workflow",
    ) -> tuple[GitHubExecutionEngine, int, int, str, str]:
        harness = getattr(app.state, "github_harness", None)
        broker = active_integration_broker()
        if harness is None and broker is not None:
            # Open Connector is the only GitHub path when selected; never fall back to a direct one.
            if repo_row is None or repo_row.revoked or not repo_row.commit:
                raise HTTPException(409, "No authorized GitHub repository grant is available.")
            try:
                engine = broker.github_engine(
                    user_id=f"{repo_row.workspace_id}:{repo_row.connected_by}", repository_id=repo_row.github_id,
                    full_name=repo_row.name, installation_id=repo_row.installation_id,
                )
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            return engine, repo_row.installation_id, repo_row.github_id, repo_row.name, repo_row.commit
        if db is not None and workspace_id and project_id:
            ctrl = workspace_control(db, workspace_id)
            managed_res = _resolve_v31_managed_github_engine(
                db,
                workspace_id=workspace_id,
                project_id=project_id,
                actor_id=actor_id,
                actor_role=actor_role,
                operation_id=operation_id,
                kill_switch_state=ctrl["kill_switch_state"],
                repo_row=repo_row,
            )
            if managed_res is not None:
                return managed_res
            v31_res = _resolve_v31_provider_credentials(
                db,
                workspace_id=workspace_id,
                actor_id=actor_id,
                actor_role=actor_role,
                provider_id="github",
                project_id=project_id,
                operation_id=operation_id,
                kill_switch_state=ctrl["kill_switch_state"],
            )
        else:
            if production_persistence:
                raise HTTPException(409, "This GitHub path requires explicit project and account authorization.")
            v31_res = None
        if harness is not None:
            eng = getattr(app.state, "github_engine", None)
            if eng is None:
                eng = GitHubExecutionEngine(harness)
                app.state.github_engine = eng
            return eng, harness.installation_id, harness.repository_id, harness.full_name, harness.branches[harness.default_branch]
        if v31_res is not None:
            _conn_view, token = v31_res
            inst_id = repo_row.installation_id if repo_row is not None else 1
            rid = repo_row.github_id if repo_row is not None else 1
            rname = repo_row.name if repo_row is not None else "v31/github-repo"
            rcommit = repo_row.commit if repo_row is not None else "0" * 40
            return GitHubExecutionEngine(LiveGitHubClient(pat_token=token)), inst_id, rid, rname, rcommit
        if repo_row is not None and not repo_row.revoked:
            return (
                GitHubExecutionEngine(LiveGitHubClient()),
                repo_row.installation_id,
                repo_row.github_id,
                repo_row.name,
                repo_row.commit,
            )
        raise HTTPException(409, "No authorized GitHub repository grant or configured provider is available.")

    def _resolve_project_repo(db, workspace_id: str, project_id: str) -> Repository | None:
        return select_project_repository(db, workspace_id, project_id)

    def _verified_human_or_http(
        db,
        session,
        workspace_id: str,
        *,
        project_id: str | None = None,
        allowed_roles: tuple[str, ...] = ("owner", "admin"),
        action: str,
    ):
        try:
            return verify_human_principal(
                db,
                getattr(session, "principal", None),
                workspace_id=workspace_id,
                project_id=project_id,
                allowed_roles=allowed_roles,
                action=action,
            )
        except PrincipalTrustError as exc:
            raise HTTPException(exc.status_code, exc.message) from None

    def _persist_github_receipts(db, eng, *, workspace_id: str, project_id: str, operation_ids: tuple[str, ...]) -> None:
        for op_key in operation_ids:
            rec = eng.receipts.get(op_key)
            if rec is None:
                continue
            existing_op = db.get(GitHubOperationRecord, rec.operation_id)
            if existing_op is None:
                db.add(GitHubOperationRecord(
                    id=rec.operation_id, workspace_id=workspace_id, project_id=project_id,
                    repository_id=rec.repository_id, operation_type=rec.operation_type,
                    params_digest=rec.params_digest, state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            else:
                existing_op.state = rec.state
                existing_op.receipt_json = rec.model_dump_json()
                existing_op.updated_at = now()

    def _authorize_project_read(db, session, workspace_id, project_id):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)

    def _github_read_engine(db, session, workspace_id, project_id):
        principal = getattr(session, "principal", None)
        member = current_membership(db, session.user_id, workspace_id)
        if getattr(app.state, "github_harness", None) is not None and app.state.github_harness.revoked:
            raise HTTPException(403, "Repository grant is revoked.")
        engine, installation_id, repository_id, _name, _head = _github_engine_for(
            _resolve_project_repo(db, workspace_id, project_id), db=db, workspace_id=workspace_id,
            project_id=project_id, actor_id=getattr(principal, "user_id", session.user_id),
            actor_role=member.role, operation_id="github.pull.inspect",
        )
        return engine, installation_id, repository_id

    install_github_verification_routes(
        router, auth=auth, get_db=get_db,
        authorize_read=_authorize_project_read, engine_for=_github_read_engine,
    )

    install_engineering_workflow_routes(
        router,
        app=app,
        auth=auth,
        membership=membership,
        project_in_workspace=project_in_workspace,
        get_db=get_db,
        record_audit=record_audit,
        verify_audit_chain=verify_audit_chain,
        github_engine_for=_github_engine_for,
    )

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/github/status")
    def github_project_status(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        harness = getattr(app.state, "github_harness", None)
        if harness is None:
            return {
                "connected": bool(repo_row and not repo_row.revoked),
                "mode": "live_not_configured" if repo_row is None else "live_grant",
                "repository_id": repo_row.github_id if repo_row else None,
                "repository_name": repo_row.name if repo_row else None,
                "revoked": bool(repo_row.revoked) if repo_row else False,
                "operations": sorted(GITHUB_PERMISSION_MATRIX),
                "branches": [],
                "pulls": [],
                "workflows": [],
                "runs": [],
            }
        eng, inst_id, rid, full_name, _head = _github_engine_for(repo_row)
        if harness.revoked or (repo_row is not None and repo_row.revoked):
            return {
                "connected": False,
                "mode": "controlled_harness",
                "repository_id": rid,
                "repository_name": full_name,
                "revoked": True,
                "operations": sorted(GITHUB_PERMISSION_MATRIX),
                "branches": [],
                "pulls": [],
                "workflows": [],
                "runs": [],
            }
        meta = eng.inspect_repo(inst_id, rid)
        return {
            "connected": True,
            "mode": "controlled_harness",
            "repository_id": meta.repository_id,
            "repository_name": meta.full_name,
            "default_branch": meta.default_branch,
            "head_commit": meta.head_commit,
            "revoked": False,
            "operations": sorted(GITHUB_PERMISSION_MATRIX),
            "branches": eng.list_branches(inst_id, rid).branches,
            "pulls": eng.list_pulls(inst_id, rid, "all").pulls,
            "workflows": eng.list_workflows(inst_id, rid).items,
            "runs": eng.list_runs(inst_id, rid).items,
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/proposals")
    def create_github_proposal_endpoint(
        workspace_id: str, project_id: str, body: GitHubProposalCreateBody,
        session=Depends(auth), db=Depends(get_db),
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        eng, inst_id, rid, full_name, base_commit = _github_engine_for(repo_row)
        if getattr(app.state, "github_harness", None) is not None and app.state.github_harness.revoked:
            raise HTTPException(403, "Repository grant is revoked.")
        files = dict(body.proposed_files)
        bundle = None
        if not files:
            b_row = db.scalars(
                select(ArtifactBundleRecord).where(
                    ArtifactBundleRecord.workspace_id == workspace_id,
                    ArtifactBundleRecord.project_id == project_id,
                    ~ArtifactBundleRecord.stale,
                ).order_by(ArtifactBundleRecord.created_at.desc())
            ).first()
            if b_row is not None:
                bundle = ArtifactBundle.model_validate_json(b_row.bundle_json)
                files = {a.target_path: a.content for a in bundle.artifacts}
        if not files:
            # Never invent a change to someone's repository.
            raise HTTPException(409, "There are no file changes to propose. Provide the files or generate a bundle first.")
        meta = eng.inspect_repo(inst_id, rid)
        try:
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=rid,
                repository_name=full_name, installation_id=inst_id, base_branch=meta.default_branch,
                base_commit=base_commit, target_branch=body.target_branch, proposed_files=files,
                provider=eng.provider, bundle=bundle,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id,
            repository_id=rid, installation_id=inst_id, base_commit=prop.base_commit,
            target_branch=prop.target_branch, proposal_digest=prop.proposal_digest,
            status="PROPOSED", proposal_json=prop.model_dump_json(), created_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "github.proposal.create", prop.proposal_id, "allowed", prop.target_branch)
        db.commit()
        return prop.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/github/proposals")
    def list_github_proposals_endpoint(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(
            select(GitHubProposalRecord).where(
                GitHubProposalRecord.workspace_id == workspace_id,
                GitHubProposalRecord.project_id == project_id,
            ).order_by(GitHubProposalRecord.created_at.desc())
        ).all()
        ops = db.scalars(
            select(GitHubOperationRecord).where(
                GitHubOperationRecord.workspace_id == workspace_id,
                GitHubOperationRecord.project_id == project_id,
            ).order_by(GitHubOperationRecord.updated_at.desc())
        ).all()
        return {
            "proposals": [{**json.loads(r.proposal_json), "status": r.status, "approval_digest": r.approval_digest} for r in rows],
            "operations": [json.loads(o.receipt_json) for o in ops],
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/approve")
    def approve_github_proposal_endpoint(
        workspace_id: str, project_id: str, proposal_id: str, body: GitHubApproveBody,
        session=Depends(auth), db=Depends(get_db),
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        verified = _verified_human_or_http(
            db, session, workspace_id, project_id=project_id,
            allowed_roles=("owner", "admin"), action="github.proposal.approve",
        )
        row = db.get(GitHubProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        prop = GitHubChangeProposal.model_validate_json(row.proposal_json)
        try:
            verify_proposal_integrity(prop)
            env = issue_github_approval(
                prop, actor_id=verified.user_id, actor_role=verified.role,
                approved_operations=body.approved_operations, verified_principal=verified,
            )
        except PermissionError as exc:
            record_audit(db, workspace_id, verified.user_id, "github.proposal.approve", proposal_id, "denied", str(exc)[:180])
            db.commit()
            raise HTTPException(403, str(exc)) from None
        row.approval_digest = env.approval_digest
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        record_audit(db, workspace_id, verified.user_id, "github.proposal.approve", proposal_id, "allowed", env.approval_digest[:16])
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/execute")
    def execute_github_proposal_endpoint(
        workspace_id: str, project_id: str, proposal_id: str, body: GitHubExecuteBody,
        session=Depends(auth), db=Depends(get_db),
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        verified = _verified_human_or_http(
            db, session, workspace_id, project_id=project_id,
            allowed_roles=("owner", "admin"), action="github.proposal.execute",
        )
        row = db.get(GitHubProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub change proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before executing GitHub mutations.")
        prop = GitHubChangeProposal.model_validate_json(row.proposal_json)
        env = GitHubApprovalEnvelope.model_validate_json(row.approval_json)
        if (
            prop.proposal_id != row.id
            or prop.workspace_id != row.workspace_id
            or prop.project_id != row.project_id
            or prop.repository_id != row.repository_id
            or prop.installation_id != row.installation_id
            or prop.proposal_digest != row.proposal_digest
            or row.approval_digest != env.approval_digest
        ):
            raise HTTPException(409, "Stored proposal or approval record is inconsistent.")
        ctrl = workspace_control(db, workspace_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        revoked = bool((repo_row and repo_row.revoked) or (getattr(app.state, "github_harness", None) and app.state.github_harness.revoked))
        persisted_ops = {
            suffix: db.get(GitHubOperationRecord, f"{body.operation_id}:{suffix}")
            for suffix in ("branch", "commit", "pull")
        }
        replay_all = all(persisted_ops.values())
        allowed_row_statuses = ("APPROVED", "EXECUTED", "RECONCILIATION_REQUIRED") if replay_all else ("APPROVED",)
        if not replay_all and row.status != "APPROVED":
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        try:
            verify_github_approval(
                prop,
                env,
                principal=verified,
                required_operations=[
                    "github.branch.create",
                    "github.commit.create",
                    "github.pull.create",
                ],
                workspace_id=workspace_id,
                project_id=project_id,
                repository_id=row.repository_id,
                installation_id=row.installation_id,
                approval_status=row.status,
                allowed_statuses=allowed_row_statuses,
                kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"],
                repo_revoked=revoked,
                now=now(),
            )
        except PermissionError as exc:
            record_audit(db, workspace_id, verified.user_id, "github.proposal.execute", proposal_id, "denied", str(exc)[:180])
            db.commit()
            raise HTTPException(403, str(exc)) from None
        if replay_all:
            expected_ops = {
                "branch": (
                    "github.branch.create",
                    canonical_digest({"op": "github.branch.create", "branch": prop.target_branch, "base": prop.base_commit}),
                ),
                "commit": (
                    "github.commit.create",
                    canonical_digest({"op": "github.commit.create", "proposal_digest": prop.proposal_digest, "message": body.commit_message}),
                ),
                "pull": (
                    "github.pull.create",
                    canonical_digest({"op": "github.pull.create", "branch": prop.target_branch, "base": prop.base_branch, "title": body.pr_title}),
                ),
            }
            parsed_receipts: dict[str, dict] = {}
            for suffix, (expected_type, expected_params) in expected_ops.items():
                op_row = persisted_ops[suffix]
                try:
                    rec_json = json.loads(op_row.receipt_json)
                except (TypeError, ValueError):
                    raise HTTPException(409, "Stored GitHub operation receipt is malformed.") from None
                if (
                    op_row.workspace_id != workspace_id
                    or op_row.project_id != project_id
                    or op_row.repository_id != prop.repository_id
                    or op_row.operation_type != expected_type
                    or op_row.params_digest != expected_params
                    or not isinstance(rec_json, dict)
                    or rec_json.get("workspace_id") != workspace_id
                    or rec_json.get("project_id") != project_id
                    or rec_json.get("repository_id") != prop.repository_id
                    or rec_json.get("installation_id") != prop.installation_id
                    or rec_json.get("approval_digest") != env.approval_digest
                    or rec_json.get("base_revision") != prop.base_commit
                ):
                    raise HTTPException(
                        409,
                        f"Operation '{body.operation_id}' was already consumed with different parameters or scope.",
                    )
                parsed_receipts[suffix] = rec_json
            br_rec = parsed_receipts["branch"]
            cm_rec = parsed_receipts["commit"]
            pr_rec = parsed_receipts["pull"]
            return {
                "branch": {"branch_name": br_rec["target"], "head_sha": br_rec["external_refs"].get("head_sha", row.base_commit), "verified": br_rec["state"] == "SUCCEEDED", "state": br_rec["state"]},
                "commit": {"branch_name": cm_rec["target"], "commit_sha": cm_rec["external_refs"].get("commit_sha", ""), "parent_sha": cm_rec["base_revision"], "tree_sha": cm_rec["external_refs"].get("tree_sha", ""), "verified_paths": cm_rec["verification"].get("verified_paths", []), "verified": cm_rec["state"] == "SUCCEEDED", "state": cm_rec["state"]},
                "pull": {"pr_number": pr_rec["external_refs"].get("pr_number", 0), "html_url": pr_rec["external_refs"].get("html_url", ""), "state": pr_rec["external_refs"].get("pr_state", "open"), "head_branch": prop.target_branch, "head_sha": pr_rec["external_refs"].get("head_sha", ""), "base_branch": prop.base_branch, "changed_files": pr_rec["verification"].get("changed_files", []), "verified": pr_rec["state"] == "SUCCEEDED", "operation_state": pr_rec["state"]},
            }
        claimed = db.execute(
            update(GitHubProposalRecord)
            .where(GitHubProposalRecord.id == proposal_id, GitHubProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        try:
            eng, _inst_id, _rid, _name, _head = _github_engine_for(
                repo_row,
                db=db,
                workspace_id=workspace_id,
                project_id=project_id,
                actor_id=verified.user_id,
                actor_role=verified.role,
                operation_id="create_pull_request",
            )
        except HTTPException as exc:
            row.status = "BLOCKED" if exc.status_code == 403 else "RECONCILIATION_REQUIRED"
            db.commit()
            raise
        if _inst_id != prop.installation_id or _rid != prop.repository_id:
            row.status = "BLOCKED"
            record_audit(db, workspace_id, verified.user_id, "github.proposal.execute", proposal_id, "denied", "engine_repository_mismatch")
            db.commit()
            raise HTTPException(403, "Configured GitHub engine does not match the approved repository.")

        def _lease(operation_type: str):
            return issue_github_mutation_authorization(
                eng,
                principal=verified,
                proposal=prop,
                approval=env,
                operation_type=operation_type,
                kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"],
                repo_revoked=revoked,
                approval_status="EXECUTING",
                allowed_statuses=("APPROVED", "EXECUTING"),
                now=now(),
            )

        try:
            br = eng.create_branch(
                proposal=prop, approval=env, operation_id=f"{body.operation_id}:branch",
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"], repo_revoked=revoked,
                mutation_authorization=_lease("github.branch.create"),
            )
            cm = eng.create_commit(
                proposal=prop, approval=env, operation_id=f"{body.operation_id}:commit",
                commit_message=body.commit_message, kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"], repo_revoked=revoked,
                mutation_authorization=_lease("github.commit.create"),
            )
            pr = eng.create_pull(
                proposal=prop, approval=env, operation_id=f"{body.operation_id}:pull",
                title=body.pr_title, body=body.pr_body, kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"], repo_revoked=revoked,
                mutation_authorization=_lease("github.pull.create"),
            )
        except PermissionError as exc:
            _persist_github_receipts(
                db, eng, workspace_id=workspace_id, project_id=project_id,
                operation_ids=(f"{body.operation_id}:branch", f"{body.operation_id}:commit", f"{body.operation_id}:pull"),
            )
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            _persist_github_receipts(
                db, eng, workspace_id=workspace_id, project_id=project_id,
                operation_ids=(f"{body.operation_id}:branch", f"{body.operation_id}:commit", f"{body.operation_id}:pull"),
            )
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        _persist_github_receipts(
            db, eng, workspace_id=workspace_id, project_id=project_id,
            operation_ids=(f"{body.operation_id}:branch", f"{body.operation_id}:commit", f"{body.operation_id}:pull"),
        )
        row.status = "EXECUTED" if pr.verified else "RECONCILIATION_REQUIRED"
        record_audit(db, workspace_id, verified.user_id, "github.proposal.execute", f"pr#{pr.pr_number}", "allowed", pr.head_sha[:12])
        db.commit()
        return {"branch": br.model_dump(mode="json"), "commit": cm.model_dump(mode="json"), "pull": pr.model_dump(mode="json")}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/github/runs/{run_id}/logs")
    def github_run_logs_endpoint(workspace_id: str, project_id: str, run_id: int, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        eng, inst_id, rid, _name, _head = _github_engine_for(repo_row)
        if getattr(app.state, "github_harness", None) and app.state.github_harness.revoked:
            raise HTTPException(403, "Repository grant is revoked.")
        jobs = eng.list_jobs(inst_id, rid, run_id).jobs
        logs = eng.read_logs(inst_id, rid, run_id)
        triage = triage_workflow_failure(run_id=run_id, jobs=jobs, log_excerpt=logs.excerpt)
        return {"jobs": jobs, "logs": logs.model_dump(mode="json"), "triage": triage.model_dump(mode="json")}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/github/runs/{run_id}/{action}")
    def github_workflow_action_endpoint(
        workspace_id: str, project_id: str, run_id: int, action: Literal["dispatch", "rerun", "cancel"],
        body: GitHubWorkflowActionBody, session=Depends(auth), db=Depends(get_db),
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        verified = _verified_human_or_http(
            db, session, workspace_id, project_id=project_id,
            allowed_roles=("owner", "admin"), action="github.workflow.action",
        )
        row = db.get(GitHubProposalRecord, body.proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id or not row.approval_json:
            raise HTTPException(409, "Explicit approval for workflow control is required.")
        prop = GitHubChangeProposal.model_validate_json(row.proposal_json)
        env = GitHubApprovalEnvelope.model_validate_json(row.approval_json)
        if (
            prop.proposal_id != row.id
            or prop.workspace_id != row.workspace_id
            or prop.project_id != row.project_id
            or prop.repository_id != row.repository_id
            or prop.installation_id != row.installation_id
            or prop.proposal_digest != row.proposal_digest
            or row.approval_digest != env.approval_digest
        ):
            raise HTTPException(409, "Stored proposal or approval record is inconsistent.")
        ctrl = workspace_control(db, workspace_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        revoked = bool((repo_row and repo_row.revoked) or (getattr(app.state, "github_harness", None) and app.state.github_harness.revoked))
        op_type = f"github.actions.workflow.{action}"
        try:
            verify_github_approval(
                prop,
                env,
                principal=verified,
                required_operations=[op_type],
                workspace_id=workspace_id,
                project_id=project_id,
                repository_id=row.repository_id,
                installation_id=row.installation_id,
                approval_status=row.status,
                allowed_statuses=("APPROVED", "EXECUTED"),
                kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"],
                repo_revoked=revoked,
                now=now(),
            )
        except PermissionError as exc:
            record_audit(db, workspace_id, verified.user_id, "github.workflow.action", body.proposal_id, "denied", str(exc)[:180])
            db.commit()
            raise HTTPException(403, str(exc)) from None
        params_digest = canonical_digest({
            "approval_id": env.approval_id,
            "approval_digest": env.approval_digest,
            "operation_type": op_type,
            "operation_id": body.operation_id,
            "action": action,
            "workflow_id": body.workflow_id,
            "run_id": run_id,
            "ref": body.ref,
        })
        claim_id = f"github-workflow-claim:{env.approval_id}:{op_type}"
        claim = GitHubOperationRecord(
            id=claim_id, workspace_id=workspace_id, project_id=project_id,
            repository_id=prop.repository_id, operation_type=op_type,
            params_digest=params_digest, state="EXECUTING", receipt_json="{}", updated_at=now(),
        )
        db.add(claim)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing_claim = db.get(GitHubOperationRecord, claim_id)
            if (
                existing_claim is not None
                and existing_claim.state == "SUCCEEDED"
                and existing_claim.params_digest == params_digest
                and existing_claim.workspace_id == workspace_id
                and existing_claim.project_id == project_id
                and existing_claim.repository_id == prop.repository_id
                and existing_claim.operation_type == op_type
            ):
                try:
                    cached = json.loads(existing_claim.receipt_json)
                except (TypeError, ValueError):
                    cached = None
                if isinstance(cached, dict):
                    return cached
            raise HTTPException(409, "Approval has already been consumed or is in progress.") from None
        try:
            eng, _inst_id, _rid, _name, _head = _github_engine_for(
                repo_row,
                db=db,
                workspace_id=workspace_id,
                project_id=project_id,
                actor_id=verified.user_id,
                actor_role=verified.role,
                operation_id=op_type,
            )
        except HTTPException as exc:
            claim.state = "FAILED"
            claim.updated_at = now()
            if exc.status_code == 403:
                row.status = "BLOCKED"
            db.commit()
            raise
        if _inst_id != prop.installation_id or _rid != prop.repository_id:
            claim.state = "FAILED"
            claim.updated_at = now()
            row.status = "BLOCKED"
            record_audit(db, workspace_id, verified.user_id, "github.workflow.action", body.proposal_id, "denied", "engine_repository_mismatch")
            db.commit()
            raise HTTPException(403, "Configured GitHub engine does not match the approved repository.")
        try:
            lease = issue_github_mutation_authorization(
                eng,
                principal=verified,
                proposal=prop,
                approval=env,
                operation_type=op_type,
                kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"],
                repo_revoked=revoked,
                approval_status=row.status,
                allowed_statuses=("APPROVED", "EXECUTED"),
                now=now(),
            )
            res = eng.control_workflow(
                action=action, proposal=prop, approval=env, operation_id=body.operation_id,
                workflow_id=body.workflow_id, run_id=run_id, ref=body.ref,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"], repo_revoked=revoked,
                now=now(), mutation_authorization=lease,
            )
        except PermissionError as exc:
            claim.state = "FAILED"
            claim.updated_at = now()
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            claim.state = "FAILED"
            claim.updated_at = now()
            db.commit()
            raise HTTPException(400, str(exc)) from None
        claim.state = res.operation_state
        claim.receipt_json = res.model_dump_json()
        claim.updated_at = now()
        record_audit(db, workspace_id, verified.user_id, "github.workflow.action", body.operation_id, "allowed", op_type)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/github/m51-handoff")
    def github_m51_handoff_endpoint(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        harness = getattr(app.state, "github_harness", None)
        return export_m51_handoff(
            workspace_id=workspace_id,
            project_id=project_id,
            repository_id=harness.repository_id if harness else (repo_row.github_id if repo_row else None),
            repository_name=harness.full_name if harness else (repo_row.name if repo_row else None),
        ).model_dump(mode="json")

    class JenkinsConnectBody(BaseModel):
        controller_url: str
        username: str = Field(min_length=1, max_length=120)
        api_token: SecretStr
        allowed_job_prefix: str = ""

    class JenkinsProposalCreateBody(BaseModel):
        job_path: str = Field(default="example-api/CI", min_length=1, max_length=240)
        parameters: dict[str, object] = Field(default_factory=dict)
        source_revision: str | None = None

    class JenkinsApproveBody(BaseModel):
        approved_operations: list[str] = Field(default_factory=lambda: ["jenkins.build.schedule", "jenkins.queue.cancel", "jenkins.build.stop"])

    class JenkinsExecuteBody(BaseModel):
        operation_id: str = Field(default="op_jk_default", min_length=4, max_length=80)

    def _jenkins_engine_for(
        db,
        workspace_id: str,
        project_id: str,
        *,
        actor_id: str | None = None,
        actor_role: str = "owner",
        operation_id: str = "trigger_build",
    ) -> tuple[JenkinsExecutionEngine, JenkinsConnectionRecord | None]:
        conn = db.scalars(
            select(JenkinsConnectionRecord).where(
                JenkinsConnectionRecord.workspace_id == workspace_id,
                JenkinsConnectionRecord.project_id == project_id,
            ).order_by(JenkinsConnectionRecord.updated_at.desc())
        ).first()
        ctrl = workspace_control(db, workspace_id)
        v31_res = _resolve_v31_provider_credentials(
            db,
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_role=actor_role,
            provider_id="jenkins",
            project_id=project_id,
            operation_id=operation_id,
            kill_switch_state=ctrl["kill_switch_state"],
        )
        harness = getattr(app.state, "jenkins_harness", None)
        if harness is not None:
            if conn is not None and conn.revoked:
                raise HTTPException(403, "Jenkins connection is revoked.")
            if harness.revoked:
                raise HTTPException(403, "Jenkins connection is revoked.")
            eng = getattr(app.state, "jenkins_engine", None)
            if eng is None:
                client = LiveJenkinsHttpClient(
                    controller_url=harness.controller_url,
                    username="mercurivops-ci",
                    api_token="jenkins-test-token",
                    transport=harness,
                    allow_insecure_test_transport=True,
                )
                eng = JenkinsExecutionEngine(client)
                app.state.jenkins_engine = eng
            return eng, conn
        if v31_res is not None:
            conn_view, secret = v31_res
            controller_url = conn.controller_url if conn is not None else (conn_view.endpoints[0] if conn_view.endpoints else "")
            if not controller_url:
                raise HTTPException(409, "Jenkins controller URL is not configured on connection.")
            username, _, api_token = secret.partition(":")
            if not api_token:
                username, api_token = "mercurivops-ci", secret
            return JenkinsExecutionEngine(LiveJenkinsHttpClient(controller_url=controller_url, username=username, api_token=api_token)), conn
        if conn is None:
            raise HTTPException(409, "No authorized Jenkins controller connection is configured for this project.")
        if conn.revoked:
            raise HTTPException(403, "Jenkins connection is revoked.")
        username = os.getenv("MERCURIVOPS_JENKINS_USERNAME", "").strip()
        api_token = os.getenv("MERCURIVOPS_JENKINS_API_TOKEN", "").strip()
        if not username or not api_token:
            raise HTTPException(409, "Jenkins runtime credentials are not configured; failing closed without simulated fallback.")
        return JenkinsExecutionEngine(LiveJenkinsHttpClient(controller_url=conn.controller_url, username=username, api_token=api_token)), conn

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/jenkins/status")
    def jenkins_project_status(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        conn = db.scalars(
            select(JenkinsConnectionRecord).where(
                JenkinsConnectionRecord.workspace_id == workspace_id,
                JenkinsConnectionRecord.project_id == project_id,
            ).order_by(JenkinsConnectionRecord.updated_at.desc())
        ).first()
        harness = getattr(app.state, "jenkins_harness", None)
        if harness is None and conn is None:
            return {"connected": False, "mode": "unconfigured", "revoked": False, "jobs": [], "builds": []}
        if (conn is not None and conn.revoked) or (harness is not None and harness.revoked):
            return {"connected": False, "mode": "controlled_harness" if harness else "live_controller", "revoked": True, "controller_url": conn.controller_url if conn else harness.controller_url, "jobs": [], "builds": []}
        try:
            eng, _c = _jenkins_engine_for(db, workspace_id, project_id)
            ctrl_meta = eng.inspect_controller()
            jobs = eng.list_jobs().jobs
            default_job = jobs[0]["fullName"] if jobs else "example-api/CI"
            builds = eng.list_builds(default_job).builds if jobs else []
            return {
                "connected": True,
                "mode": "controlled_harness" if harness else "live_controller",
                "revoked": False,
                "controller_url": ctrl_meta.controller_url,
                "version": ctrl_meta.version,
                "jobs": jobs,
                "builds": builds,
            }
        except HTTPException as exc:
            return {"connected": False, "mode": "unconfigured", "revoked": False, "error": exc.detail, "jobs": [], "builds": []}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/jenkins/connect")
    def connect_jenkins_controller(workspace_id: str, project_id: str, body: JenkinsConnectBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "jenkins_harness", None)
        try:
            clean_url = validate_jenkins_controller_url(body.controller_url, allow_insecure_test_transport=harness is not None)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        conn_id = f"jkc_{secrets.token_hex(6)}"
        token = body.api_token.get_secret_value()
        if not token.strip():
            raise HTTPException(422, "A Jenkins API token is required.")
        cred_ref = credential_broker.store_secret(
            workspace_id=workspace_id, owner_id=session.user_id, connection_id=conn_id,
            provider_id="jenkins", plaintext_secret=f"{body.username}:{token}",
        )
        rec = JenkinsConnectionRecord(
            id=conn_id, workspace_id=workspace_id, project_id=project_id,
            controller_url=clean_url, allowed_job_prefix=body.allowed_job_prefix,
            credential_ref=cred_ref, revision=1, revoked=False, updated_at=now(),
        )
        db.add(rec)
        record_audit(db, workspace_id, session.user_id, "jenkins.connect", clean_url, "allowed", cred_ref)
        db.commit()
        return {"id": rec.id, "controller_url": rec.controller_url, "credential_ref": rec.credential_ref, "revoked": False}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/jenkins/revoke")
    def revoke_jenkins_controller(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        db.execute(
            update(JenkinsConnectionRecord)
            .where(JenkinsConnectionRecord.workspace_id == workspace_id, JenkinsConnectionRecord.project_id == project_id)
            .values(revoked=True, updated_at=now())
        )
        record_audit(db, workspace_id, session.user_id, "jenkins.revoke", project_id, "allowed", "revoked")
        db.commit()
        return {"revoked": True}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals")
    def create_jenkins_proposal_endpoint(workspace_id: str, project_id: str, body: JenkinsProposalCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, conn = _jenkins_engine_for(db, workspace_id, project_id)
        try:
            prop = prepare_jenkins_build_proposal(
                workspace_id=workspace_id, project_id=project_id,
                connector_instance_id=conn.id if conn else "jk_harness",
                connection_revision=conn.revision if conn else 1,
                client=eng.client, job_path=body.job_path, parameters=dict(body.parameters),
                source_revision=body.source_revision,
            )
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(JenkinsProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id,
            controller_url=prop.controller_url, job_path=prop.job_path, config_fingerprint=prop.config_fingerprint,
            proposal_digest=prop.proposal_digest, status="PROPOSED", proposal_json=prop.model_dump_json(), created_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "jenkins.proposal.create", prop.proposal_id, "allowed", prop.job_path)
        db.commit()
        return prop.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals")
    def list_jenkins_proposals_endpoint(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(
            select(JenkinsProposalRecord).where(
                JenkinsProposalRecord.workspace_id == workspace_id,
                JenkinsProposalRecord.project_id == project_id,
            ).order_by(JenkinsProposalRecord.created_at.desc())
        ).all()
        ops = db.scalars(
            select(JenkinsOperationRecord).where(
                JenkinsOperationRecord.workspace_id == workspace_id,
                JenkinsOperationRecord.project_id == project_id,
            ).order_by(JenkinsOperationRecord.updated_at.desc())
        ).all()
        return {
            "proposals": [{**json.loads(r.proposal_json), "status": r.status, "approval_digest": r.approval_digest} for r in rows],
            "operations": [json.loads(o.receipt_json) for o in ops],
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals/{proposal_id}/approve")
    def approve_jenkins_proposal_endpoint(workspace_id: str, project_id: str, proposal_id: str, body: JenkinsApproveBody, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(JenkinsProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Jenkins build proposal not found.")
        prop = JenkinsBuildProposal.model_validate_json(row.proposal_json)
        env = issue_jenkins_approval(prop, actor_id=session.user_id, actor_role=member.role, approved_operations=body.approved_operations)
        row.approval_digest = env.approval_digest
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        record_audit(db, workspace_id, session.user_id, "jenkins.proposal.approve", proposal_id, "allowed", env.approval_digest[:16])
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals/{proposal_id}/execute")
    def execute_jenkins_proposal_endpoint(workspace_id: str, project_id: str, proposal_id: str, body: JenkinsExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(JenkinsProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Jenkins build proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before scheduling Jenkins builds.")
        existing_op = scoped_operation(db, JenkinsOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            rec = json.loads(existing_op.receipt_json)
            return {
                "operation_id": rec["operation_id"],
                "job_path": rec["job_path"],
                "queue_id": rec.get("queue_id"),
                "build_number": rec.get("build_number"),
                "state": rec["state"],
                "verified": rec["state"] == "SUCCEEDED",
            }
        claimed = db.execute(
            update(JenkinsProposalRecord)
            .where(JenkinsProposalRecord.id == proposal_id, JenkinsProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = JenkinsBuildProposal.model_validate_json(row.proposal_json)
        env = JenkinsApprovalEnvelope.model_validate_json(row.approval_json)
        try:
            eng, conn = _jenkins_engine_for(
                db,
                workspace_id,
                project_id,
                actor_id=session.user_id,
                operation_id="trigger_build",
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                row.status = "BLOCKED"
                db.commit()
            raise
        ctrl = workspace_control(db, workspace_id)
        revoked = bool((conn and conn.revoked) or (getattr(app.state, "jenkins_harness", None) and app.state.jenkins_harness.revoked))
        try:
            res = eng.schedule_build(
                proposal=prop, approval=env, operation_id=body.operation_id,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"], revoked=revoked,
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        rec = eng.receipts[body.operation_id]
        db.add(JenkinsOperationRecord(
            id=rec.operation_id, workspace_id=workspace_id, project_id=project_id,
            controller_url=rec.controller_url, job_path=rec.job_path, operation_type=rec.operation_type,
            params_digest=rec.params_digest, state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "jenkins.build.schedule", f"{prop.job_path}#{res.build_number}", "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/jenkins/builds/{build_number}/evidence")
    def jenkins_build_evidence_endpoint(workspace_id: str, project_id: str, build_number: int, job_path: str = "example-api/CI", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, _conn = _jenkins_engine_for(db, workspace_id, project_id)
        build = eng.inspect_build(job_path, build_number)
        logs = eng.read_logs(job_path, build_number)
        tests = eng.inspect_tests(job_path, build_number)
        artifacts = eng.inspect_artifacts(job_path, build_number)
        triage = triage_jenkins_failure(job_path=job_path, build_number=build_number, log_excerpt=logs.excerpt, test_result=tests) if build.normalized_state in {"FAILED", "UNSTABLE"} else None
        return {
            "build": build.model_dump(mode="json"),
            "logs": logs.model_dump(mode="json"),
            "tests": tests.model_dump(mode="json"),
            "artifacts": artifacts.model_dump(mode="json"),
            "triage": triage.model_dump(mode="json") if triage else None,
        }

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/jenkins/m52-handoff")
    def jenkins_m52_handoff_endpoint(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return export_m52_handoff(workspace_id=workspace_id, project_id=project_id).model_dump(mode="json")


    class SelfServiceConnectBody(BaseModel):
        provider_id: Literal["github", "jenkins", "gitlab", "azure_devops", "container_registry", "ssh", "local_agent", "mcp"]
        display_name: str = Field(min_length=2, max_length=80)
        ownership_scope: Literal["PERSONAL", "PROJECT", "ORGANIZATION"] = "PERSONAL"
        project_id: str | None = None
        route: Literal["DIRECT_PROVIDER", "LOCAL_AGENT", "FUTURE_ISOLATED_WORKER"] = "DIRECT_PROVIDER"
        auth_strategy: str | None = None
        secret: SecretStr | None = None
        resources: list[str] = Field(default_factory=list)

        @model_validator(mode="after")
        def _resolve_auth_strategy(self):
            try:
                self.auth_strategy = validate_generic_connection_contract(
                    self.provider_id,
                    self.auth_strategy,
                    route=self.route,
                    secret=self.secret.get_secret_value() if self.secret is not None else None,
                    resources=self.resources,
                )
            except ValueError as exc:
                raise ValueError(str(exc)) from None
            return self

    class ResourceGrantCreateBody(BaseModel):
        resource_id: str = Field(min_length=1, max_length=200)
        permitted_operations: list[str] = Field(default_factory=list)
        project_id: str | None = None

    class AzureConnectBody(AzureIdentity):
        display_name: str = Field(min_length=2, max_length=80)

    def azure_connection(db, actor, workspace_id, project_id, connection_id, *, connected=False, for_execution=False):
        if for_execution:
            membership(db, actor, workspace_id)
        else:
            membership(db, actor, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if for_execution:
            allowed_row = (row is not None and row.workspace_id == workspace_id
                           and connection_allows_execution(row, actor_id=actor.user_id, project_id=project_id)
                           and row.provider_id == AZURE_CLOUD)
        else:
            allowed_row = (row is not None and row.workspace_id == workspace_id and row.project_id == project_id
                           and row.owner_id == actor.user_id and row.provider_id == AZURE_CLOUD and row.status != "REVOKED")
        if not allowed_row:
            raise HTTPException(404, "Azure connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.azure_identity is None or (connected and row.status != "CONNECTED"):
            raise HTTPException(409, "Verify the Azure tenant and subscription before inspecting resources.")
        return row, view

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections", status_code=201)
    def create_azure_connection(workspace_id: str, project_id: str, body: AzureConnectBody,
                                session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        identity = AzureIdentity.model_validate(body.model_dump(exclude={"display_name"}))
        connection = SelfServiceConnectionView(
            connection_id=identifier(), provider_id=AZURE_CLOUD, display_name=body.display_name,
            owner_id=session.user_id, workspace_id=workspace_id, project_id=project_id,
            external_account_id=identity.subscription_id, auth_strategy="azure_workload_federation",
            azure_identity=identity, status="VERIFICATION_PENDING",
        )
        db.add(SelfServiceConnectionRecord(
            id=connection.connection_id, workspace_id=workspace_id, project_id=project_id, provider_id=AZURE_CLOUD,
            owner_id=session.user_id, status=connection.status, connection_json=connection.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "azure.cloud.connection.create", connection.connection_id,
                     "allowed", "Scoped Entra workload identity request")
        db.commit()
        return connection

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/verify")
    def verify_azure_connection(workspace_id: str, project_id: str, connection_id: str,
                                session=Depends(auth), db=Depends(get_db)):
        row, connection = azure_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        if azure_arm is None:
            raise HTTPException(503, "An explicitly configured Azure workload identity is required.")
        revision = row.revision
        db.rollback()
        try:
            azure_arm.verify_identity(connection_id, connection.azure_identity)
        except Exception:
            raise HTTPException(502, "Azure tenant and subscription verification failed.") from None
        row, _ = azure_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        connection.status = "CONNECTED"
        connection.health_status = "healthy"
        connection.verified_at = str(now())
        changed = db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id, SelfServiceConnectionRecord.status != "REVOKED",
            SelfServiceConnectionRecord.revision == revision,
        ).values(status=connection.status, connection_json=connection.model_dump_json(), updated_at=now()))
        if not changed.rowcount:
            raise HTTPException(409, "Azure connection changed during verification.")
        record_audit(db, workspace_id, session.user_id, "azure.cloud.connection.verify", connection_id, "allowed",
                     "ARM subscription and tenant verified")
        db.commit()
        return connection

    def azure_grant_scope(db, session, workspace_id, project_id, connection_id, body, *, for_execution=False):
        row, connection = azure_connection(db, session, workspace_id, project_id, connection_id, connected=True,
                                          for_execution=for_execution)
        try:
            capability = AZURE_READS[resource_kind(body.resource_id, connection.azure_identity.subscription_id)]
        except ValueError:
            raise HTTPException(403, "Azure resource is outside the connection subscription.") from None
        grant_id = digest(f"{connection_id}:{body.resource_id}")[:32]
        grant = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if grant and (grant.workspace_id, grant.project_id, grant.connection_id, grant.actor_id) != (
            workspace_id, project_id, connection_id, session.user_id,
        ):
            raise HTTPException(404, "Azure resource grant is unavailable.")
        if for_execution and (grant is None or grant.status != "ACTIVE" or grant.actor_id != session.user_id):
            grant = None
        return row, connection, capability, grant_id, grant

    def inspect_azure_resource(db, session, workspace_id, project_id, connection_id, body):
        def authority():
            row, connection, operation, _, _ = azure_grant_scope(
                db, session, workspace_id, project_id, connection_id, body, for_execution=True,
            )
            grant, _grant_row = find_active_grant(
                db, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
                actor_id=session.user_id, resource_id=body.resource_id, operation_id=operation,
            )
            allowed, _ = check_resource_authority(db,
                actor_id=session.user_id, actor_role=membership(db, session, workspace_id).role,
                workspace_id=workspace_id, connection=connection, grant=grant, operation_id=operation,
            )
            if not allowed:
                raise HTTPException(403, "An active exact Azure read grant is required.")
            return row.revision, connection.azure_identity, operation

        current = authority()
        if azure_arm is None:
            raise HTTPException(503, "Azure ARM adapter is unavailable.")
        def revalidate():
            if current != authority():
                raise HTTPException(409, "Azure connection changed during inspection.")

        db.rollback()
        try:
            evidence = connector_gateway.read(
                AZURE_CLOUD, "1.0.0", current[2], body.model_dump(),
                authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset({"project:read"}),
                                        workspace_control(db, workspace_id)["kill_switch_state"]),
                context=(azure_arm, connection_id, current[1]), revalidate=revalidate,
            )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "Azure resource inspection failed.") from None
        operation_id = identifier()
        record_audit(db, workspace_id, session.user_id, current[2], operation_id, "allowed", body.resource_id)
        db.commit()
        return {"operation_id": operation_id, "evidence": evidence}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/diagnose")
    def diagnose_kube_workload(workspace_id: str, project_id: str, connection_id: str, body: KubeResourceRequest,
                               session=Depends(auth), db=Depends(get_db)):
        _, connection, _, _, grant = kube_grant_scope(db, session, workspace_id, project_id, connection_id, body)
        if grant is None or grant.status != "ACTIVE" or grant.resource_id != body.resource_path:
            raise HTTPException(403, "An active exact Kubernetes read grant is required.")
        db.rollback()
        if kube_adapter is None:
            raise HTTPException(503, "Kubernetes adapter is unavailable.")
        try:
            diagnosis = kube_adapter.diagnose(connection_id, connection.kube_identity, body)
        except Exception:
            raise HTTPException(502, "Kubernetes diagnosis failed.") from None
        operation_id = identifier()
        record_audit(db, workspace_id, session.user_id, KUBE_DIAGNOSE, operation_id, "allowed", body.resource_path)
        db.commit()
        return {"operation_id": operation_id, "diagnosis": diagnosis}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/helm/generate")
    def helm_generate(workspace_id: str, project_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.helm_engineering import generate_chart
        try:
            return generate_chart(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/helm/inspect")
    def helm_inspect(workspace_id: str, project_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.helm_engineering import inspect_chart
        try:
            return inspect_chart(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/helm/release-plan")
    def helm_release_plan(workspace_id: str, project_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.helm_engineering import HelmChartEvidence, release_plan
        try:
            chart = HelmChartEvidence.model_validate(body["chart"])
            return release_plan(chart, release_name=body["release_name"], namespace=body["namespace"])
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitops/drift")
    def gitops_drift(workspace_id: str, project_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.gitops_engineering import GitOpsApplication, compare_desired_live
        try:
            application = GitOpsApplication.model_validate(body["application"])
            return compare_desired_live(application, desired=body.get("desired"), live=body.get("live"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitops/change/prepare")
    def gitops_change_prepare(workspace_id: str, project_id: str, body: dict, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.gitops_engineering import GitOpsApplication, prepare_gitops_change
        try:
            application = GitOpsApplication.model_validate(body["application"])
            return prepare_gitops_change(application, base_content=body["base_content"], proposed_content=body["proposed_content"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitops/proposal")
    def create_gitops_proposal_endpoint(workspace_id: str, project_id: str, body: dict,
                                        session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from foundation.v3.github_engineering import prepare_github_change_proposal
        from foundation.v3.gitops_engineering import GitOpsApplication, prepare_gitops_change
        try:
            application = GitOpsApplication.model_validate(body["application"])
            change = prepare_gitops_change(application, base_content=body["base_content"],
                                           proposed_content=body["proposed_content"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        repo_row = _resolve_project_repo(db, workspace_id, project_id)
        eng, inst_id, rid, full_name, base_commit = _github_engine_for(repo_row)
        if getattr(app.state, "github_harness", None) is not None and app.state.github_harness.revoked:
            raise HTTPException(403, "Repository grant is revoked.")
        meta = eng.inspect_repo(inst_id, rid)
        try:
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=rid,
                repository_name=full_name, installation_id=inst_id, base_branch=meta.default_branch,
                base_commit=base_commit, target_branch=body.get("target_branch", "gitops-web-change"),
                proposed_files={application.manifest_path: change.proposed_content}, provider=eng.provider,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id,
            repository_id=rid, installation_id=inst_id, base_commit=prop.base_commit,
            target_branch=prop.target_branch, proposal_digest=prop.proposal_digest,
            status="PROPOSED", proposal_json=prop.model_dump_json(), created_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "gitops.proposal.create", prop.proposal_id, "allowed", prop.target_branch)
        db.commit()
        return {"proposal": prop.model_dump(mode="json"), "change": change.model_dump(mode="json")}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/resources/{action}")
    def azure_inventory_action(workspace_id: str, project_id: str, connection_id: str,
                               action: Literal["grant", "revoke", "inspect"], body: AzureResourceRequest,
                               session=Depends(auth), db=Depends(get_db)):
        if action == "inspect":
            return inspect_azure_resource(db, session, workspace_id, project_id, connection_id, body)
        if action == "grant":
            enforce_control(db, workspace_id, mutating=True)
        _, _, capability, grant_id, existing = azure_grant_scope(db, session, workspace_id, project_id, connection_id, body)
        if action == "revoke":
            if not existing:
                raise HTTPException(404, "Azure resource grant not found.")
            grant = ResourceGrantView.model_validate_json(existing.grant_json)
            if existing.status == "ACTIVE":
                existing.status = grant.status = "REVOKED"
                grant.revision += 1
                existing.grant_json = grant.model_dump_json()
                existing.updated_at = now()
                record_audit(db, workspace_id, session.user_id, "azure.cloud.grant.revoke", grant_id, "allowed", body.resource_id)
                db.commit()
            return grant
        if existing:
            if existing.status != "ACTIVE":
                raise HTTPException(409, "This Azure resource grant was revoked.")
            return ResourceGrantView.model_validate_json(existing.grant_json)
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, provider_id=AZURE_CLOUD, resource_id=body.resource_id,
            permitted_operations=[capability],
        )
        db.add(ResourceGrantRecord(
            id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, resource_id=body.resource_id, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "azure.cloud.grant.create", grant_id, "allowed", body.resource_id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Azure resource grant changed concurrently.") from None
        return grant

    class GcpConnectBody(GcpIdentity):
        display_name: str = Field(min_length=2, max_length=80)

    def gcp_connection(db, actor, workspace_id, project_id, connection_id, *, connected=False, for_execution=False):
        if for_execution:
            membership(db, actor, workspace_id)
        else:
            membership(db, actor, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if for_execution:
            allowed_row = (row is not None and row.workspace_id == workspace_id
                           and connection_allows_execution(row, actor_id=actor.user_id, project_id=project_id)
                           and row.provider_id == GCP_CLOUD)
        else:
            allowed_row = (row is not None and row.workspace_id == workspace_id and row.project_id == project_id
                           and row.owner_id == actor.user_id and row.provider_id == GCP_CLOUD and row.status != "REVOKED")
        if not allowed_row:
            raise HTTPException(404, "GCP connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.gcp_identity is None or (connected and row.status != "CONNECTED"):
            raise HTTPException(409, "Verify the GCP project and service account before inspecting resources.")
        return row, view

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/connections", status_code=201)
    def create_gcp_connection(workspace_id: str, project_id: str, body: GcpConnectBody,
                              session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        identity = GcpIdentity.model_validate(body.model_dump(exclude={"display_name"}))
        connection = SelfServiceConnectionView(
            connection_id=identifier(), provider_id=GCP_CLOUD, display_name=body.display_name,
            owner_id=session.user_id, workspace_id=workspace_id, project_id=project_id,
            external_account_id=identity.project_id, auth_strategy="gcp_workload_federation",
            gcp_identity=identity, status="VERIFICATION_PENDING",
        )
        db.add(SelfServiceConnectionRecord(
            id=connection.connection_id, workspace_id=workspace_id, project_id=project_id, provider_id=GCP_CLOUD,
            owner_id=session.user_id, status=connection.status, connection_json=connection.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "gcp.cloud.connection.create", connection.connection_id,
                     "allowed", "Scoped GCP workload identity request")
        db.commit()
        return connection

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/verify")
    def verify_gcp_connection(workspace_id: str, project_id: str, connection_id: str,
                              session=Depends(auth), db=Depends(get_db)):
        row, connection = gcp_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        if gcp_adapter is None:
            raise HTTPException(503, "An explicitly configured GCP workload identity is required.")
        revision = row.revision
        db.rollback()
        try:
            gcp_adapter.verify_identity(connection_id, connection.gcp_identity)
        except Exception:
            raise HTTPException(502, "GCP project identity verification failed.") from None
        row, _ = gcp_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        connection.status = "CONNECTED"
        connection.health_status = "healthy"
        connection.verified_at = str(now())
        changed = db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id, SelfServiceConnectionRecord.status != "REVOKED",
            SelfServiceConnectionRecord.revision == revision,
        ).values(status=connection.status, connection_json=connection.model_dump_json(), updated_at=now()))
        if not changed.rowcount:
            raise HTTPException(409, "GCP connection changed during verification.")
        record_audit(db, workspace_id, session.user_id, "gcp.cloud.connection.verify", connection_id, "allowed",
                     "GCP project identity verified")
        db.commit()
        return connection

    def gcp_grant_scope(db, session, workspace_id, project_id, connection_id, body, *, for_execution=False):
        row, connection = gcp_connection(db, session, workspace_id, project_id, connection_id, connected=True,
                                        for_execution=for_execution)
        try:
            capability = GCP_READS[gcp_resource_kind(body.resource_path)]
        except ValueError:
            raise HTTPException(403, "GCP resource is outside the connection project.") from None
        if gcp_resource_parts(body.resource_path)["project"] != connection.gcp_identity.project_id:
            raise HTTPException(403, "GCP resource is outside the connection project.")
        grant_id = digest(f"{connection_id}:{body.resource_path}")[:32]
        grant = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if grant and (grant.workspace_id, grant.project_id, grant.connection_id, grant.actor_id) != (
            workspace_id, project_id, connection_id, session.user_id,
        ):
            raise HTTPException(404, "GCP resource grant is unavailable.")
        if for_execution and (grant is None or grant.status != "ACTIVE" or grant.actor_id != session.user_id):
            grant = None
        return row, connection, capability, grant_id, grant

    def inspect_gcp_resource(db, session, workspace_id, project_id, connection_id, body):
        def authority():
            row, connection, operation, _, _ = gcp_grant_scope(
                db, session, workspace_id, project_id, connection_id, body, for_execution=True,
            )
            grant, _grant_row = find_active_grant(
                db, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
                actor_id=session.user_id, resource_id=body.resource_path, operation_id=operation,
            )
            allowed, _ = check_resource_authority(db,
                actor_id=session.user_id, actor_role=membership(db, session, workspace_id).role,
                workspace_id=workspace_id, connection=connection, grant=grant, operation_id=operation,
            )
            if not allowed:
                raise HTTPException(403, "An active exact GCP read grant is required.")
            return row.revision, connection.gcp_identity, operation

        current = authority()
        if gcp_adapter is None:
            raise HTTPException(503, "GCP adapter is unavailable.")

        def revalidate():
            if current != authority():
                raise HTTPException(409, "GCP connection changed during inspection.")

        db.rollback()
        try:
            evidence = connector_gateway.read(
                GCP_CLOUD, "1.0.0", current[2], body.model_dump(),
                authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset({"project:read"}),
                                        workspace_control(db, workspace_id)["kill_switch_state"]),
                context=(gcp_adapter, connection_id, current[1]), revalidate=revalidate,
            )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "GCP resource inspection failed.") from None
        operation_id = identifier()
        record_audit(db, workspace_id, session.user_id, current[2], operation_id, "allowed", body.resource_path)
        db.commit()
        return {"operation_id": operation_id, "evidence": evidence}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/resources/{action}")
    def gcp_inventory_action(workspace_id: str, project_id: str, connection_id: str,
                             action: Literal["grant", "revoke", "inspect"], body: GcpResourceRequest,
                             session=Depends(auth), db=Depends(get_db)):
        if action == "inspect":
            return inspect_gcp_resource(db, session, workspace_id, project_id, connection_id, body)
        if action == "grant":
            enforce_control(db, workspace_id, mutating=True)
        _, _, capability, grant_id, existing = gcp_grant_scope(db, session, workspace_id, project_id, connection_id, body)
        if action == "revoke":
            if not existing:
                raise HTTPException(404, "GCP resource grant not found.")
            grant = ResourceGrantView.model_validate_json(existing.grant_json)
            if existing.status == "ACTIVE":
                existing.status = grant.status = "REVOKED"
                grant.revision += 1
                existing.grant_json = grant.model_dump_json()
                existing.updated_at = now()
                record_audit(db, workspace_id, session.user_id, "gcp.cloud.grant.revoke", grant_id, "allowed", body.resource_path)
                db.commit()
            return grant
        if existing:
            if existing.status != "ACTIVE":
                raise HTTPException(409, "This GCP resource grant was revoked.")
            return ResourceGrantView.model_validate_json(existing.grant_json)
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, provider_id=GCP_CLOUD, resource_id=body.resource_path,
            permitted_operations=[capability],
        )
        db.add(ResourceGrantRecord(
            id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, resource_id=body.resource_path, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "gcp.cloud.grant.create", grant_id, "allowed", body.resource_path)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "GCP resource grant changed concurrently.") from None
        return grant

    class KubeConnectBody(KubeIdentity):
        display_name: str = Field(min_length=2, max_length=80)

    def kube_connection(db, actor, workspace_id, project_id, connection_id, *, connected=False, for_execution=False):
        if for_execution:
            membership(db, actor, workspace_id)
        else:
            membership(db, actor, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if for_execution:
            allowed_row = (row is not None and row.workspace_id == workspace_id
                           and connection_allows_execution(row, actor_id=actor.user_id, project_id=project_id)
                           and row.provider_id == KUBE_PROVIDER)
        else:
            allowed_row = (row is not None and row.workspace_id == workspace_id and row.project_id == project_id
                           and row.owner_id == actor.user_id and row.provider_id == KUBE_PROVIDER and row.status != "REVOKED")
        if not allowed_row:
            raise HTTPException(404, "Kubernetes connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.kube_identity is None or (connected and row.status != "CONNECTED"):
            raise HTTPException(409, "Verify the Kubernetes namespace before inspecting workloads.")
        return row, view

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections", status_code=201)
    def create_kube_connection(workspace_id: str, project_id: str, body: KubeConnectBody,
                               session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        identity = KubeIdentity.model_validate(body.model_dump(exclude={"display_name"}))
        if identity.credential_ref.startswith("cred_"):
            raise HTTPException(
                409,
                "A pre-bound broker credential cannot be attached to a new Kubernetes connection; " "provision the token for this connection instead.",
            )
        connection = SelfServiceConnectionView(
            connection_id=identifier(), provider_id=KUBE_PROVIDER, display_name=body.display_name,
            owner_id=session.user_id, workspace_id=workspace_id, project_id=project_id,
            external_account_id=identity.cluster_id, auth_strategy="kubernetes_token",
            kube_identity=identity, status="VERIFICATION_PENDING",
        )
        db.add(SelfServiceConnectionRecord(
            id=connection.connection_id, workspace_id=workspace_id, project_id=project_id, provider_id=KUBE_PROVIDER,
            owner_id=session.user_id, status=connection.status, connection_json=connection.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "kube.connection.create", connection.connection_id,
                     "allowed", "Scoped Kubernetes connection request")
        db.commit()
        return connection

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/verify")
    def verify_kube_connection(workspace_id: str, project_id: str, connection_id: str,
                               session=Depends(auth), db=Depends(get_db)):
        row, connection = kube_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        if kube_adapter is None:
            raise HTTPException(503, "An explicitly configured Kubernetes adapter is required.")
        revision = row.revision
        db.rollback()
        try:
            kube_adapter.verify_cluster(connection_id, connection.kube_identity)
        except Exception:
            raise HTTPException(502, "Kubernetes namespace verification failed.") from None
        row, _ = kube_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        connection.status = "CONNECTED"
        connection.health_status = "healthy"
        connection.verified_at = str(now())
        changed = db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id, SelfServiceConnectionRecord.status != "REVOKED",
            SelfServiceConnectionRecord.revision == revision,
        ).values(status=connection.status, connection_json=connection.model_dump_json(), updated_at=now()))
        if not changed.rowcount:
            raise HTTPException(409, "Kubernetes connection changed during verification.")
        record_audit(db, workspace_id, session.user_id, "kube.connection.verify", connection_id, "allowed",
                     "Kubernetes namespace verified")
        db.commit()
        return connection

    def kube_grant_scope(db, session, workspace_id, project_id, connection_id, body, *, for_execution=False):
        row, connection = kube_connection(db, session, workspace_id, project_id, connection_id, connected=True,
                                         for_execution=for_execution)
        try:
            capability = KUBE_READS[kube_resource_kind(body.resource_path)]
        except ValueError:
            raise HTTPException(403, "Kubernetes resource is outside the connection namespace.") from None
        if kube_resource_parts(body.resource_path)["namespace"] != connection.kube_identity.namespace:
            raise HTTPException(403, "Kubernetes resource is outside the connection namespace.")
        grant_id = digest(f"{connection_id}:{body.resource_path}")[:32]
        grant = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if grant and (grant.workspace_id, grant.project_id, grant.connection_id, grant.actor_id) != (
            workspace_id, project_id, connection_id, session.user_id,
        ):
            raise HTTPException(404, "Kubernetes resource grant is unavailable.")
        if for_execution and (grant is None or grant.status != "ACTIVE" or grant.actor_id != session.user_id):
            grant = None
        return row, connection, capability, grant_id, grant

    def inspect_kube_resource(db, session, workspace_id, project_id, connection_id, body):
        def authority():
            row, connection, operation, _, _ = kube_grant_scope(
                db, session, workspace_id, project_id, connection_id, body, for_execution=True,
            )
            grant, _grant_row = find_active_grant(
                db, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
                actor_id=session.user_id, resource_id=body.resource_path, operation_id=operation,
            )
            allowed, _ = check_resource_authority(db,
                actor_id=session.user_id, actor_role=membership(db, session, workspace_id).role,
                workspace_id=workspace_id, connection=connection, grant=grant, operation_id=operation,
            )
            if not allowed:
                raise HTTPException(403, "An active exact Kubernetes read grant is required.")
            return row.revision, connection.kube_identity, operation

        current = authority()
        if kube_adapter is None:
            raise HTTPException(503, "Kubernetes adapter is unavailable.")

        def revalidate():
            if current != authority():
                raise HTTPException(409, "Kubernetes connection changed during inspection.")

        db.rollback()
        try:
            evidence = connector_gateway.read(
                KUBE_PROVIDER, "1.0.0", current[2], body.model_dump(),
                authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset({"cluster:read"}),
                                        workspace_control(db, workspace_id)["kill_switch_state"]),
                context=(kube_adapter, connection_id, current[1]), revalidate=revalidate,
            )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "Kubernetes resource inspection failed.") from None
        operation_id = identifier()
        record_audit(db, workspace_id, session.user_id, current[2], operation_id, "allowed", body.resource_path)
        db.commit()
        return {"operation_id": operation_id, "evidence": evidence}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/resources/{action}")
    def kube_inventory_action(workspace_id: str, project_id: str, connection_id: str,
                              action: Literal["grant", "revoke", "inspect"], body: KubeResourceRequest,
                              session=Depends(auth), db=Depends(get_db)):
        if action == "inspect":
            return inspect_kube_resource(db, session, workspace_id, project_id, connection_id, body)
        if action == "grant":
            enforce_control(db, workspace_id, mutating=True)
        _, _, capability, grant_id, existing = kube_grant_scope(db, session, workspace_id, project_id, connection_id, body)
        if action == "revoke":
            if not existing:
                raise HTTPException(404, "Kubernetes resource grant not found.")
            grant = ResourceGrantView.model_validate_json(existing.grant_json)
            if existing.status == "ACTIVE":
                existing.status = grant.status = "REVOKED"
                grant.revision += 1
                existing.grant_json = grant.model_dump_json()
                existing.updated_at = now()
                record_audit(db, workspace_id, session.user_id, "kube.grant.revoke", grant_id, "allowed", body.resource_path)
                db.commit()
            return grant
        if existing:
            if existing.status != "ACTIVE":
                raise HTTPException(409, "This Kubernetes resource grant was revoked.")
            return ResourceGrantView.model_validate_json(existing.grant_json)
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, provider_id=KUBE_PROVIDER, resource_id=body.resource_path,
            permitted_operations=[capability],
        )
        db.add(ResourceGrantRecord(
            id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, resource_id=body.resource_path, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "kube.grant.create", grant_id, "allowed", body.resource_path)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Kubernetes resource grant changed concurrently.") from None
        return grant

    class AwsConnectBody(AwsRoleConfiguration):
        display_name: str = Field(min_length=2, max_length=80)

    def aws_connection(db, session, workspace_id, project_id, connection_id, *, connected=False, for_execution=False):
        if for_execution:
            membership(db, session, workspace_id)
        else:
            membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if for_execution:
            allowed_row = (row is not None and row.workspace_id == workspace_id
                           and connection_allows_execution(row, actor_id=session.user_id, project_id=project_id)
                           and row.provider_id == "aws")
        else:
            allowed_row = (row is not None and row.workspace_id == workspace_id and row.project_id == project_id
                           and row.owner_id == session.user_id and row.provider_id == "aws" and row.status != "REVOKED")
        if not allowed_row:
            raise HTTPException(404, "AWS connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.aws_role is None or (connected and row.status != "CONNECTED"):
            raise HTTPException(409, "Verify the scoped AWS role before inspecting resources.")
        return row, view

    def reviewed_aws_adapter():
        adapter = getattr(app.state, "aws_read_adapter", None)
        if adapter is None:
            raise HTTPException(503, "An explicit platform STS identity is required.")
        return adapter

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections", status_code=201)
    def create_aws_connection(workspace_id: str, project_id: str, body: AwsConnectBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        connection_id = identifier()
        binding = AwsRoleBinding(
            account_id=body.account_id, region=body.region, role_arn=body.role_arn,
            external_id=secrets.token_hex(24),
        )
        connection = SelfServiceConnectionView(
            connection_id=connection_id, provider_id="aws", display_name=body.display_name, owner_id=session.user_id,
            workspace_id=workspace_id, project_id=project_id, external_account_id=binding.account_id,
            auth_strategy="aws_sts_external_id", aws_role=binding, status="VERIFICATION_PENDING",
        )
        db.add(SelfServiceConnectionRecord(
            id=connection_id, workspace_id=workspace_id, project_id=project_id, provider_id="aws", owner_id=session.user_id,
            status=connection.status, connection_json=connection.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "aws.connection.create", connection_id, "allowed", "STS setup")
        db.commit()
        return connection

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/verify")
    def verify_aws_connection(workspace_id: str, project_id: str, connection_id: str, session=Depends(auth), db=Depends(get_db)):
        row, connection = aws_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        revision = row.revision
        adapter = reviewed_aws_adapter()
        actor_id = session.user_id
        db.rollback()
        try:
            adapter.verify_identity(connection.aws_role)
        except Exception:
            raise HTTPException(502, "AWS role verification failed.") from None
        row, _ = aws_connection(db, session, workspace_id, project_id, connection_id)
        connection.status = "CONNECTED"
        connection.health_status = "healthy"
        connection.verified_at = str(now())
        changed = db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id, SelfServiceConnectionRecord.status != "REVOKED",
            SelfServiceConnectionRecord.revision == revision,
        ).values(status=connection.status, connection_json=connection.model_dump_json(), updated_at=now()))
        if not changed.rowcount:
            raise HTTPException(409, "AWS connection changed during verification.")
        record_audit(db, workspace_id, actor_id, "aws.connection.verify", connection_id, "allowed", "Verified scoped STS identity")
        db.commit()
        return connection

    def grant_aws_resource(db, session, workspace_id, project_id, connection_id, kind, resource_id):
        _, connection = aws_connection(db, session, workspace_id, project_id, connection_id, connected=True)
        enforce_control(db, workspace_id, mutating=True)
        resource = aws_resource_prefix(connection.aws_role, kind) + resource_id
        gid = digest(f"{connection_id}:{resource}")[:32]
        row = db.get(ResourceGrantRecord, gid)
        if row is not None:
            if row.status != "ACTIVE":
                raise HTTPException(409, "This AWS resource grant has been revoked.")
            return ResourceGrantView.model_validate_json(row.grant_json)
        grant = ResourceGrantView(
            grant_id=gid, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, provider_id="aws", resource_id=resource,
            permitted_operations=[AWS_READ_CAPABILITIES[kind]],
        )
        db.add(ResourceGrantRecord(
            id=gid, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, resource_id=resource, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, f"aws.{kind}.grant", gid, "allowed", resource)
        db.commit()
        return grant

    def revoke_aws_resource(db, session, workspace_id, project_id, connection_id, kind, resource_id):
        _, connection = aws_connection(db, session, workspace_id, project_id, connection_id)
        resource = aws_resource_prefix(connection.aws_role, kind) + resource_id
        gid = digest(f"{connection_id}:{resource}")[:32]
        row = db.get(ResourceGrantRecord, gid)
        if row is None or row.project_id != project_id or row.workspace_id != workspace_id:
            raise HTTPException(404, "AWS resource grant not found.")
        grant = ResourceGrantView.model_validate_json(row.grant_json)
        if row.status == "ACTIVE":
            grant.status = row.status = "REVOKED"
            grant.revision += 1
            row.grant_json = grant.model_dump_json()
            row.updated_at = now()
            record_audit(db, workspace_id, session.user_id, f"aws.{kind}.revoke", gid, "allowed", resource)
            db.commit()
        return grant

    def inspect_aws_resource(db, session, workspace_id, project_id, connection_id, kind, resource_id, body):
        row, connection = aws_connection(db, session, workspace_id, project_id, connection_id, connected=True,
                                        for_execution=True)
        binding = connection.aws_role
        resource = aws_resource_prefix(binding, kind) + resource_id
        operation = AWS_READ_CAPABILITIES[kind]
        label = "VPC" if kind == "vpc" else kind

        def verify_grant():
            grant, _grant_row = find_active_grant(
                db, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
                actor_id=session.user_id, resource_id=resource, operation_id=operation,
            )
            authorized, _ = check_resource_authority(db,
                actor_id=session.user_id, actor_role=membership(db, session, workspace_id).role,
                workspace_id=workspace_id, connection=connection, grant=grant, operation_id=operation,
            )
            if not authorized:
                raise HTTPException(403, f"An active resource grant is required for this {label}.")

        verify_grant()
        revision = row.revision
        adapter = reviewed_aws_adapter()
        control = workspace_control(db, workspace_id)
        db.rollback()

        def revalidate():
            latest, _ = aws_connection(db, session, workspace_id, project_id, connection_id, connected=True,
                                       for_execution=True)
            if latest.revision != revision:
                raise HTTPException(409, "AWS connection changed during inspection.")
            verify_grant()

        try:
            evidence = connector_gateway.read(
                "aws", "1.0.0", operation, body.model_dump(),
                authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset({"project:read"}),
                                        control["kill_switch_state"]),
                context=(adapter, binding), revalidate=revalidate,
            )
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, f"AWS {label} verification failed.") from None
        operation_id = identifier()
        record_audit(db, workspace_id, session.user_id, operation, operation_id, "allowed", resource)
        db.commit()
        return {"operation_id": operation_id, "evidence": evidence}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-grants")
    def grant_aws_vpc(workspace_id: str, project_id: str, connection_id: str, body: AwsVpcRequest,
                      session=Depends(auth), db=Depends(get_db)):
        return grant_aws_resource(db, session, workspace_id, project_id, connection_id, "vpc", body.vpc_id)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-grants/revoke")
    def revoke_aws_vpc(workspace_id: str, project_id: str, connection_id: str, body: AwsVpcRequest,
                       session=Depends(auth), db=Depends(get_db)):
        return revoke_aws_resource(db, session, workspace_id, project_id, connection_id, "vpc", body.vpc_id)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-inspection")
    def inspect_aws_vpc(workspace_id: str, project_id: str, connection_id: str, body: AwsVpcRequest,
                        session=Depends(auth), db=Depends(get_db)):
        return inspect_aws_resource(db, session, workspace_id, project_id, connection_id, "vpc", body.vpc_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/resources/{kind}/{action}")
    def aws_inventory_action(workspace_id: str, project_id: str, connection_id: str,
                             kind: Literal["subnet", "instance"], action: Literal["grant", "revoke", "inspect"],
                             body: AwsSubnetRequest | AwsInstanceRequest, session=Depends(auth), db=Depends(get_db)):
        expected = AwsSubnetRequest if kind == "subnet" else AwsInstanceRequest
        if not isinstance(body, expected):
            raise HTTPException(422, f"Resource ID is invalid for an AWS {kind}.")
        scope = (db, session, workspace_id, project_id, connection_id, kind, body.resource_id)
        if action == "inspect":
            return inspect_aws_resource(*scope, body)
        handler = grant_aws_resource if action == "grant" else revoke_aws_resource
        return handler(*scope)

    def cloud_stop_scope(db, actor, workspace_id, project_id, connection_id, instance_id, operation=STOP_INSTANCE):
        if cloud_authority is None:
            raise HTTPException(503, "EC2 stop execution authority is unavailable.")
        row, connection = aws_connection(db, actor, workspace_id, project_id, connection_id, connected=True)
        binding = connection.aws_role
        resource = CloudResource(
            workspace_id=workspace_id, project_id=project_id, connection_id=connection_id,
            account_id=binding.account_id, region=binding.region, resource_id=instance_id,
            canonical_id=aws_resource_prefix(binding, "instance") + instance_id,
        )
        control = enforce_control(db, workspace_id, mutating=True)
        grant_row = db.scalar(select(ResourceGrantRecord).where(
            ResourceGrantRecord.id == digest(f"{connection_id}:{resource.canonical_id}:{operation}")[:32],
            ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
            ResourceGrantRecord.connection_id == connection_id, ResourceGrantRecord.actor_id == actor.user_id,
            ResourceGrantRecord.resource_id == resource.canonical_id, ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True))
        grant = ResourceGrantView.model_validate_json(grant_row.grant_json) if grant_row else None
        allowed, _ = check_resource_authority(db,
            actor_id=actor.user_id, actor_role="owner", workspace_id=workspace_id,
            connection=connection, grant=grant, operation_id=operation,
            kill_switch_state=control["kill_switch_state"],
        )
        if not allowed or grant.resource_id != resource.canonical_id or grant.provider_id != "aws":
            raise HTTPException(403, "An exact active EC2 management grant is required.")
        setting = db.get(WorkspaceControl, workspace_id, populate_existing=True)
        revision = digest(plans.canonical({**control, "updated_at": setting.updated_at if setting else None}))
        return row.revision, resource, binding, grant, control, revision

    def reserve_cloud_resources(db, targets, workspace_id, project_id, operation_id, authority, worker, deadline):
        for arn in sorted(set(targets)):
            db.add(CloudResourceReservation(
                canonical_id=arn, workspace_id=workspace_id, project_id=project_id, operation_id=operation_id,
                worker_id=worker, authority=authority, lease_expires_at=deadline,
            ))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "A cloud resource is reserved by another operation.") from None

    def release_cloud_reservation(db, operation_id, workspace_id, project_id, authority):
        db.execute(delete(CloudResourceReservation).where(
            CloudResourceReservation.operation_id == operation_id, CloudResourceReservation.workspace_id == workspace_id,
            CloudResourceReservation.project_id == project_id, CloudResourceReservation.authority == authority,
        ))

    def azure_mutation_control(db, workspace_id):
        controls = enforce_control(db, workspace_id, mutating=True)
        stored = db.get(WorkspaceControl, workspace_id, populate_existing=True)
        return {**controls, "revision": digest(plans.canonical({
            **controls, "updated_at": stored.updated_at if stored else None,
        }))}

    azure_mutations = AzureMutations(
        factory=factory, adapter=azure_arm, authority=azure_authority, connection=azure_connection,
        control=azure_mutation_control, reserve=reserve_cloud_resources, release=release_cloud_reservation,
        audit=record_audit, now=now, identifier=identifier,
    ) if azure_authority is not None else None
    if azure_mutations is not None:
        app.state.provision_azure_management_grants = azure_mutations.provision
        app.state.pending_azure_deallocation_ids = azure_mutations.pending
        app.state.run_azure_deallocation = azure_mutations.run

    def reviewed_azure_mutation(action, *args):
        if azure_mutations is None:
            raise HTTPException(503, "Azure mutation authority is unavailable.")
        try:
            return getattr(azure_mutations, action)(*args)
        except (ValueError, PermissionError):
            raise HTTPException(403, "Current Azure scope, ownership, pricing or approval is unavailable.") from None
        except httpx.HTTPError:
            raise HTTPException(502, "Azure provider evidence is unavailable.") from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/management-registration")
    def register_azure_management(workspace_id: str, project_id: str, connection_id: str, body: AzureResourceRequest,
                                  session=Depends(auth), db=Depends(get_db)):
        return reviewed_azure_mutation("register", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/deallocate")
    def prepare_azure_deallocation(workspace_id: str, project_id: str, connection_id: str, body: AzureDeallocationRequest,
                                   session=Depends(auth), db=Depends(get_db)):
        return reviewed_azure_mutation("prepare", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/deallocate/{operation_id}/approve")
    def approve_azure_deallocation(workspace_id: str, project_id: str, operation_id: str, body: MCPMutationApproveInput,
                                   session=Depends(auth), db=Depends(get_db)):
        return reviewed_azure_mutation("approve", db, session, workspace_id, project_id, operation_id, body.operation_digest)

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/deallocate/{operation_id}")
    def get_azure_deallocation(workspace_id: str, project_id: str, operation_id: str, session=Depends(auth), db=Depends(get_db)):
        row = reviewed_azure_mutation("operation", db, session, workspace_id, project_id, operation_id)
        return azure_mutations.details(row)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/azure-deallocations")
    def conversation_azure_deallocations(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        if not conversation.project_id or azure_mutations is None:
            return []
        scope = plans.canonical({"conversation_id": conversation_id})[1:-1]
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == conversation.project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == AZURE_DEALLOCATE,
            ConnectorOperation.payload_json.contains(scope, autoescape=True),
        ).order_by(ConnectorOperation.created_at.desc()).limit(10)).all()
        visible = []
        for row in rows:
            try:
                current = azure_mutations.operation(db, session, workspace_id, conversation.project_id, row.id)
                visible.append(azure_mutations.details(current))
            except HTTPException:
                continue
        return visible

    def gcp_mutation_control(db, workspace_id):
        controls = enforce_control(db, workspace_id, mutating=True)
        stored = db.get(WorkspaceControl, workspace_id, populate_existing=True)
        return {**controls, "revision": digest(plans.canonical({
            **controls, "updated_at": stored.updated_at if stored else None,
        }))}

    gcp_mutations = GoogleMutations(
        factory=factory, adapter=gcp_adapter, authority=gcp_authority, connection=gcp_connection,
        control=gcp_mutation_control, reserve=reserve_cloud_resources, release=release_cloud_reservation,
        audit=record_audit, now=now, identifier=identifier,
    ) if gcp_authority is not None else None
    if gcp_mutations is not None:
        app.state.provision_gcp_management_grants = gcp_mutations.provision
        app.state.pending_gcp_stop_ids = gcp_mutations.pending
        app.state.run_gcp_stop = gcp_mutations.run

    def reviewed_gcp_mutation(action, *args):
        if gcp_mutations is None:
            raise HTTPException(503, "GCP mutation authority is unavailable.")
        try:
            return getattr(gcp_mutations, action)(*args)
        except (ValueError, PermissionError):
            raise HTTPException(403, "Current GCP scope, ownership, pricing or approval is unavailable.") from None
        except httpx.HTTPError:
            raise HTTPException(502, "GCP provider evidence is unavailable.") from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/management-registration")
    def register_gcp_management(workspace_id: str, project_id: str, connection_id: str, body: GcpResourceRequest,
                                session=Depends(auth), db=Depends(get_db)):
        return reviewed_gcp_mutation("register", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/stop")
    def prepare_gcp_stop(workspace_id: str, project_id: str, connection_id: str, body: GcpStopRequest,
                         session=Depends(auth), db=Depends(get_db)):
        return reviewed_gcp_mutation("prepare", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gcp/stop/{operation_id}/approve")
    def approve_gcp_stop(workspace_id: str, project_id: str, operation_id: str, body: MCPMutationApproveInput,
                         session=Depends(auth), db=Depends(get_db)):
        return reviewed_gcp_mutation("approve", db, session, workspace_id, project_id, operation_id, body.operation_digest)

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/gcp/stop/{operation_id}")
    def get_gcp_stop(workspace_id: str, project_id: str, operation_id: str, session=Depends(auth), db=Depends(get_db)):
        row = reviewed_gcp_mutation("operation", db, session, workspace_id, project_id, operation_id)
        return gcp_mutations.details(row)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/gcp-stops")
    def conversation_gcp_stops(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        if not conversation.project_id or gcp_mutations is None:
            return []
        scope = plans.canonical({"conversation_id": conversation_id})[1:-1]
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == conversation.project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == GCP_STOP,
            ConnectorOperation.payload_json.contains(scope, autoescape=True),
        ).order_by(ConnectorOperation.created_at.desc()).limit(10)).all()
        visible = []
        for row in rows:
            try:
                current = gcp_mutations.operation(db, session, workspace_id, conversation.project_id, row.id)
                visible.append(gcp_mutations.details(current))
            except HTTPException:
                continue
        return visible

    def kube_mutation_control(db, workspace_id):
        controls = enforce_control(db, workspace_id, mutating=True)
        stored = db.get(WorkspaceControl, workspace_id, populate_existing=True)
        return {**controls, "revision": digest(plans.canonical({
            **controls, "updated_at": stored.updated_at if stored else None,
        }))}

    kube_mutations = KubernetesMutations(
        factory=factory, adapter=kube_adapter, authority=kube_authority, connection=kube_connection,
        control=kube_mutation_control, reserve=reserve_cloud_resources, release=release_cloud_reservation,
        audit=record_audit, now=now, identifier=identifier,
    ) if kube_authority is not None else None
    if kube_mutations is not None:
        app.state.provision_kube_management_grants = kube_mutations.provision
        app.state.pending_kube_restart_ids = kube_mutations.pending
        app.state.run_kube_restart = kube_mutations.run

    def reviewed_kube_mutation(action, *args):
        if kube_mutations is None:
            raise HTTPException(503, "Kubernetes mutation authority is unavailable.")
        try:
            return getattr(kube_mutations, action)(*args)
        except (ValueError, PermissionError):
            raise HTTPException(403, "Current Kubernetes scope, ownership, pricing or approval is unavailable.") from None
        except httpx.HTTPError:
            raise HTTPException(502, "Kubernetes provider evidence is unavailable.") from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/management-registration")
    def register_kube_management(workspace_id: str, project_id: str, connection_id: str, body: KubeResourceRequest,
                                 session=Depends(auth), db=Depends(get_db)):
        return reviewed_kube_mutation("register", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/restart")
    def prepare_kube_restart(workspace_id: str, project_id: str, connection_id: str, body: KubeRestartRequest,
                             session=Depends(auth), db=Depends(get_db)):
        return reviewed_kube_mutation("prepare", db, session, workspace_id, project_id, connection_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/kube/restart/{operation_id}/approve")
    def approve_kube_restart(workspace_id: str, project_id: str, operation_id: str, body: MCPMutationApproveInput,
                             session=Depends(auth), db=Depends(get_db)):
        return reviewed_kube_mutation("approve", db, session, workspace_id, project_id, operation_id, body.operation_digest)

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/kube/restart/{operation_id}")
    def get_kube_restart(workspace_id: str, project_id: str, operation_id: str, session=Depends(auth), db=Depends(get_db)):
        row = reviewed_kube_mutation("operation", db, session, workspace_id, project_id, operation_id)
        return kube_mutations.details(row)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/kube-restarts")
    def conversation_kube_restarts(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        if not conversation.project_id or kube_mutations is None:
            return []
        scope = plans.canonical({"conversation_id": conversation_id})[1:-1]
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == conversation.project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == KUBE_RESTART,
            ConnectorOperation.payload_json.contains(scope, autoescape=True),
        ).order_by(ConnectorOperation.created_at.desc()).limit(10)).all()
        visible = []
        for row in rows:
            try:
                current = kube_mutations.operation(db, session, workspace_id, conversation.project_id, row.id)
                visible.append(kube_mutations.details(current))
            except HTTPException:
                continue
        return visible

    _operational_constraints: dict = {}

    def revalidate_engineering(identity):
        from foundation.v3.operational_workflow import EngineeringRecords, onboard_source, select_deployment_strategy
        source = onboard_source(identity.working_dir)
        constraints = _operational_constraints.get((identity.workspace_id, identity.project_id), {})
        engineering = EngineeringRecords(source_revision="rev-m61", requirements_revision=1, workflow_status="RECOMMENDED")
        strategy = select_deployment_strategy(source, constraints, engineering)
        if strategy.strategy != "local_process":
            raise PermissionError("The reviewed engineering decision changed after approval.")

    local_deployment = LocalDeploymentMutations(
        factory=factory, adapter=LocalDeploymentAdapter(python_executable=sys.executable),
        authority=LocalDeploymentAuthority(worker_id="local-worker", reviewed_workspace=lambda _: True, pricing=lambda *_: None),
        control=kube_mutation_control, audit=record_audit, now=now, identifier=identifier,
        revalidate_engineering=revalidate_engineering,
    )
    app.state.pending_local_launch_ids = local_deployment.pending
    app.state.run_local_launch = local_deployment.run

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/local/deployments")
    def prepare_local_deployment(workspace_id: str, project_id: str, body: LocalProcessIdentity,
                                 session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        return local_deployment.prepare(db, session, workspace_id, project_id, body)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}/approve")
    def approve_local_deployment(workspace_id: str, project_id: str, operation_id: str, body: MCPMutationApproveInput,
                                 session=Depends(auth), db=Depends(get_db)):
        return local_deployment.approve(db, session, workspace_id, project_id, operation_id, body.operation_digest)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}/cleanup")
    def cleanup_local_deployment(workspace_id: str, project_id: str, operation_id: str,
                                 session=Depends(auth), db=Depends(get_db)):
        return local_deployment.cleanup(db, session, workspace_id, project_id, operation_id)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/operational/compose")
    def compose_operational_endpoint(workspace_id: str, project_id: str, body: dict,
                                     session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        from pathlib import Path

        source_dir = str(Path("lab/sample-app").resolve())
        constraints = body.get("constraints", {}) if isinstance(body, dict) else {}
        port = int(body.get("port", 8765)) if isinstance(body, dict) else 8765
        _operational_constraints[(workspace_id, project_id)] = constraints
        record = compose_operational_workflow(
            workflow_id=identifier(), workspace_id=workspace_id, project_id=project_id,
            source_dir=source_dir, constraints=constraints, now=now(), working_dir=source_dir, port=port,
        )
        if record.proposal is not None and record.status == "EXECUTION_READY":
            prepared = local_deployment.prepare(db, session, workspace_id, project_id, record.proposal.identity)
            return {**record.model_dump(mode="json"), "deployment": prepared}
        return record.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/local-deployments")
    def conversation_local_deployments(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        if not conversation.project_id:
            return []
        scope = plans.canonical({"conversation_id": conversation_id})[1:-1]
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == conversation.project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == LAUNCH,
            ConnectorOperation.payload_json.contains(scope, autoescape=True),
        ).order_by(ConnectorOperation.created_at.desc()).limit(10)).all()
        return [local_deployment.details(row) for row in rows]

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/local/deployments")
    def project_local_deployments(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == LAUNCH,
        ).order_by(ConnectorOperation.created_at.desc()).limit(20)).all()
        return [local_deployment.details(row) for row in rows]

    class MageConnectBody(BaseModel):
        api_server: str = Field(pattern=r"^https://[a-z0-9.-]+(:[0-9]{1,5})?$", max_length=256)
        display_name: str = Field(min_length=2, max_length=80)
        api_key: str | None = Field(default=None, min_length=1, max_length=512)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections", status_code=201)
    def create_mage_connection(workspace_id: str, project_id: str, body: MageConnectBody,
                               session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        connection_id = identifier()
        credential_ref = None
        if body.api_key:
            credential_ref = credential_broker.store_secret(
                workspace_id=workspace_id, owner_id=session.user_id, connection_id=connection_id,
                provider_id="mage", plaintext_secret=body.api_key,
            )
        connection = SelfServiceConnectionView(
            connection_id=connection_id, provider_id="mage", display_name=body.display_name,
            owner_id=session.user_id, workspace_id=workspace_id, project_id=project_id,
            external_account_id=body.api_server, auth_strategy="mage_api_key",
            credential_ref=credential_ref, status="VERIFICATION_PENDING",
        )
        db.add(SelfServiceConnectionRecord(
            id=connection.connection_id, workspace_id=workspace_id, project_id=project_id, provider_id="mage",
            owner_id=session.user_id, status=connection.status, connection_json=connection.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "mage.connection.create", connection.connection_id,
                     "allowed", "Scoped Mage connection request")
        db.commit()
        return connection

    def mage_connection(db, actor, workspace_id, project_id, connection_id, *, for_execution=False):
        if for_execution:
            membership(db, actor, workspace_id)
        else:
            membership(db, actor, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if for_execution:
            allowed_row = (row is not None and row.workspace_id == workspace_id
                           and connection_allows_execution(row, actor_id=actor.user_id, project_id=project_id)
                           and row.provider_id == "mage")
        else:
            allowed_row = (row is not None and row.workspace_id == workspace_id and row.project_id == project_id
                           and row.owner_id == actor.user_id and row.provider_id == "mage" and row.status != "REVOKED")
        if not allowed_row:
            raise HTTPException(404, "Mage connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        identity = MageIdentity(api_server=view.external_account_id, api_key_ref=view.credential_ref or "unprovisioned")
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        return row, view, identity

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/verify")
    def verify_mage_connection(workspace_id: str, project_id: str, connection_id: str,
                               session=Depends(auth), db=Depends(get_db)):
        _row, view, identity = mage_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        db.rollback()
        try:
            mage_adapter.list_pipelines(connection_id, identity)
        except Exception:
            raise HTTPException(502, "Mage connection verification failed.") from None
        _row, view, _ = mage_connection(db, session, workspace_id, project_id, connection_id)
        enforce_control(db, workspace_id, mutating=True)
        view.status = "CONNECTED"
        view.health_status = "healthy"
        view.verified_at = str(now())
        db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id,
        ).values(status=view.status, connection_json=view.model_dump_json(), updated_at=now()))
        record_audit(db, workspace_id, session.user_id, "mage.connection.verify", connection_id, "allowed",
                     "Mage connection verified")
        db.commit()
        return view

    MAGE_READ_OPS = frozenset({LIST_PIPELINES, INSPECT_PIPELINE, LIST_RUNS})

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/pipelines")
    def list_mage_pipelines(workspace_id: str, project_id: str, connection_id: str,
                            session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        _row, _view, identity = mage_connection(db, session, workspace_id, project_id, connection_id)
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        try:
            pipelines = mage_adapter.list_pipelines(connection_id, identity)
        except Exception:
            raise HTTPException(502, "Mage pipeline inspection failed.") from None
        return {"pipelines": [p.model_dump(mode="json") for p in pipelines]}

    class MageGrantBody(BaseModel):
        resource_id: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$", max_length=64)
        permitted_operations: list[str] = Field(min_length=1, max_length=8)

    def mage_grant_scope(db, actor, workspace_id, project_id, connection_id, resource_id, operation_id,
                         *, for_execution=False):
        _row, view, identity = mage_connection(db, actor, workspace_id, project_id, connection_id,
                                              for_execution=for_execution)
        control = workspace_control(db, workspace_id)
        grant, _grant_row = find_active_grant(
            db, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=actor.user_id, resource_id=resource_id, operation_id=operation_id,
        )
        allowed, _reason = check_resource_authority(db,
            actor_id=actor.user_id, actor_role=membership(db, actor, workspace_id).role,
            workspace_id=workspace_id, connection=view, grant=grant,
            operation_id=operation_id, kill_switch_state=control["kill_switch_state"],
        )
        if allowed:
            return view, identity
        raise HTTPException(403, "No active Mage resource grant covers this operation.")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/grants", status_code=201)
    def create_mage_grant(workspace_id: str, project_id: str, connection_id: str, body: MageGrantBody,
                          session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        _row, _view, identity = mage_connection(db, session, workspace_id, project_id, connection_id)
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        operations = sorted(set(body.permitted_operations))
        if not operations or not set(operations) <= MAGE_READ_OPS:
            raise HTTPException(422, "Mage grants may only cover verified read operations.")
        try:
            pipelines = mage_adapter.list_pipelines(connection_id, identity)
        except Exception:
            raise HTTPException(502, "Mage pipeline verification failed.") from None
        if body.resource_id not in {p.uuid for p in pipelines}:
            raise HTTPException(409, "Grant target is not an authorized pipeline on this connection.")
        grant_id = digest(f"mage:{connection_id}:{body.resource_id}:{','.join(operations)}")[:32]
        if db.get(ResourceGrantRecord, grant_id):
            raise HTTPException(409, "Existing Mage grant requires a reviewed transition.")
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, provider_id="mage", resource_id=body.resource_id,
            permitted_operations=operations,
        )
        db.add(ResourceGrantRecord(
            id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=session.user_id, resource_id=body.resource_id, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "mage.grant.create", grant_id, "allowed",
                     "Exact Mage read grant")
        db.commit()
        return grant

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/grants/{grant_id}/revoke")
    def revoke_mage_grant(workspace_id: str, project_id: str, connection_id: str, grant_id: str,
                          session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        grow = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if (grow is None or grow.connection_id != connection_id or grow.workspace_id != workspace_id
                or grow.project_id != project_id
                or ResourceGrantView.model_validate_json(grow.grant_json).provider_id != "mage"):
            raise HTTPException(404, "Mage grant not found.")
        grant = ResourceGrantView.model_validate_json(grow.grant_json)
        if grow.actor_id != session.user_id and grant.granted_by != session.user_id:
            raise HTTPException(404, "Mage grant not found.")
        grant.status = "REVOKED"
        db.execute(update(ResourceGrantRecord).where(ResourceGrantRecord.id == grant_id).values(
            status="REVOKED", grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "mage.grant.revoke", grant_id, "allowed",
                     "Mage read grant revoked")
        db.commit()
        return grant

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/revoke")
    def revoke_mage_connection(workspace_id: str, project_id: str, connection_id: str,
                               session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if (row is None or row.workspace_id != workspace_id or row.project_id != project_id
                or row.owner_id != session.user_id or row.provider_id != "mage"):
            raise HTTPException(404, "Mage connection not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.credential_ref:
            try:
                credential_broker.revoke_secret(view.credential_ref, workspace_id=workspace_id, owner_id=session.user_id)
            except (KeyError, PermissionError):
                pass
        view.status = "REVOKED"
        view.health_status = "revoked"
        view.revoked_at = str(now())
        db.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == connection_id,
        ).values(status="REVOKED", connection_json=view.model_dump_json(), updated_at=now()))
        for grow in db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id, ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.status == "ACTIVE",
        )):
            grant = ResourceGrantView.model_validate_json(grow.grant_json)
            grant.status = "REVOKED"
            db.execute(update(ResourceGrantRecord).where(ResourceGrantRecord.id == grow.id).values(
                status="REVOKED", grant_json=grant.model_dump_json(), updated_at=now(),
            ))
        record_audit(db, workspace_id, session.user_id, "mage.connection.revoke", connection_id, "allowed",
                     "Mage connection, credential and grants revoked")
        db.commit()
        return view

    def mage_exec_grant(db, actor, workspace_id, project_id, connection_id, pipeline_uuid):
        _row, view, _identity = mage_connection(db, actor, workspace_id, project_id, connection_id)
        control = workspace_control(db, workspace_id)
        rows = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.project_id == project_id,
            ResourceGrantRecord.connection_id == connection_id, ResourceGrantRecord.actor_id == actor.user_id,
            ResourceGrantRecord.resource_id == pipeline_uuid, ResourceGrantRecord.status == "ACTIVE",
        ))
        for grow in rows:
            allowed, _reason = check_resource_authority(db,
                actor_id=actor.user_id, actor_role="owner", workspace_id=workspace_id, connection=view,
                grant=ResourceGrantView.model_validate_json(grow.grant_json), operation_id=MAGE_EXECUTE_OP,
                kill_switch_state=control["kill_switch_state"],
            )
            if allowed:
                return grow
        return None

    class MageExecGrantBody(BaseModel):
        pipeline_uuid: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
        grantee_user_id: str | None = Field(default=None, min_length=1, max_length=64)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/execution-grants", status_code=201)
    def create_mage_execution_grant(workspace_id: str, project_id: str, connection_id: str, body: MageExecGrantBody,
                                    session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        _row, view, identity = mage_connection(db, session, workspace_id, project_id, connection_id)
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        if view.status != "CONNECTED":
            raise HTTPException(409, "Mage connection must be verified (CONNECTED) before granting execution.")
        try:
            pipelines = mage_adapter.list_pipelines(connection_id, identity)
        except Exception:
            raise HTTPException(502, "Mage pipeline verification failed.") from None
        if body.pipeline_uuid not in {p.uuid for p in pipelines}:
            raise HTTPException(409, "Execution grant target is not an authorized pipeline on this connection.")
        grantee_id = body.grantee_user_id or session.user_id
        if grantee_id != session.user_id and current_membership(db, grantee_id, workspace_id) is None:
            raise HTTPException(404, "Execution grantee is not a workspace member.")
        if grantee_id == session.user_id:
            grant_id = digest(f"mageexec:{connection_id}:{body.pipeline_uuid}")[:32]
        else:
            grant_id = digest(f"mageexec:{connection_id}:{body.pipeline_uuid}:{grantee_id}")[:32]
        if db.get(ResourceGrantRecord, grant_id):
            raise HTTPException(409, "Existing Mage execution grant requires a reviewed transition.")
        grant = ResourceGrantView(
            grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=grantee_id, provider_id="mage", resource_id=body.pipeline_uuid,
            permitted_operations=[MAGE_EXECUTE_OP], granted_by=session.user_id,
        )
        db.add(ResourceGrantRecord(
            id=grant_id, connection_id=connection_id, workspace_id=workspace_id, project_id=project_id,
            actor_id=grantee_id, resource_id=body.pipeline_uuid, status=grant.status,
            grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "mage.execution.grant", grant_id, "allowed",
                     f"grantee={grantee_id};owner={session.user_id}")
        db.commit()
        return grant

    class MageExecProposalBody(BaseModel):
        connection_id: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
        pipeline_uuid: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
        schedule_id: str = Field(pattern=r"^[0-9]{1,20}$")
        variables: dict[str, str] = Field(default_factory=dict)
        artifact_bundle_id: str | None = None
        execution_target: str = "reviewed_provider_pipeline"

    def mage_artifact_applicability(db, workspace_id, project_id, bundle_id):
        if not bundle_id:
            return False, False
        brow = db.get(ArtifactBundleRecord, bundle_id)
        if brow is None or brow.workspace_id != workspace_id or brow.project_id != project_id:
            raise HTTPException(404, "Artifact bundle not found.")
        bundle = ArtifactBundle.model_validate_json(brow.bundle_json)
        req_row = _latest_req_row(db, workspace_id, project_id)
        req_rev = req_row.revision if req_row else 1
        return ((not bundle.stale) and bundle.requirements_revision == req_rev), True

    def mage_actor_grants(db, *, workspace_id, project_id, connection_id, pipeline_uuid, actor_id, actor_role, view):
        """Live execution + read authority for one actor on one exact pipeline."""
        control = workspace_control(db, workspace_id)
        exec_row = None
        read_present = False
        rows = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.project_id == project_id,
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.actor_id == actor_id,
            ResourceGrantRecord.resource_id == pipeline_uuid,
            ResourceGrantRecord.status == "ACTIVE",
        ))
        ts = now()
        for grow in rows:
            grant = ResourceGrantView.model_validate_json(grow.grant_json)
            if grant.status != "ACTIVE" or grant.actor_id != actor_id:
                continue
            if grant.project_id not in (None, project_id):
                continue
            if grant.expires_at is not None and ts >= grant.expires_at:
                continue
            if MAGE_EXECUTE_OP in grant.permitted_operations:
                allowed, _reason = check_resource_authority(db,
                    actor_id=actor_id, actor_role=actor_role, workspace_id=workspace_id, connection=view,
                    grant=grant, operation_id=MAGE_EXECUTE_OP, kill_switch_state=control["kill_switch_state"],
                )
                if allowed and exec_row is None:
                    exec_row = grow
            read_ops = sorted(set(grant.permitted_operations) & MAGE_READ_OPS)
            if read_ops:
                allowed, _reason = check_resource_authority(db,
                    actor_id=actor_id, actor_role=actor_role, workspace_id=workspace_id, connection=view,
                    grant=grant, operation_id=read_ops[0], kill_switch_state=control["kill_switch_state"],
                )
                if allowed:
                    read_present = True
        return exec_row, read_present

    def mage_prepare_proposal(db, actor, workspace_id, project_id, *, connection_id, pipeline_uuid,
                              schedule_id, variables, artifact_bundle_id):
        """Prepare a proposal for the connection owner (owner journey) or an authorized
        cross-member grantee (execution grant + read grant), failing closed otherwise."""
        member = membership(db, actor, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=False)
        if mage_adapter is None:
            raise HTTPException(503, "An explicitly configured Mage adapter is required.")
        row = None
        view = None
        identity = None
        is_owner = False
        if connection_id:
            candidate = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
            visible_project = (candidate is not None and candidate.project_id in (None, project_id)) or (
                candidate is not None and candidate.ownership_scope == "ORGANIZATION"
            )
            if (candidate is None or candidate.workspace_id != workspace_id
                    or candidate.provider_id != "mage" or not visible_project):
                raise HTTPException(404, "Mage connection not found.")
            is_owner = candidate.owner_id == actor.user_id
            row, view, identity = mage_connection(
                db, actor, workspace_id, project_id, connection_id, for_execution=not is_owner,
            )
        else:
            candidates = list(db.scalars(select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.provider_id == "mage",
                SelfServiceConnectionRecord.status == "CONNECTED",
            ).order_by(SelfServiceConnectionRecord.updated_at.desc())))
            usable = []
            for candidate in candidates:
                if candidate.project_id not in (None, project_id) and candidate.ownership_scope != "ORGANIZATION":
                    continue
                candidate_is_owner = candidate.owner_id == actor.user_id
                try:
                    cand_row, cand_view, cand_identity = mage_connection(
                        db, actor, workspace_id, project_id, candidate.id, for_execution=not candidate_is_owner,
                    )
                except HTTPException:
                    continue
                if candidate_is_owner:
                    if mage_exec_grant(db, actor, workspace_id, project_id, candidate.id, pipeline_uuid) is not None:
                        usable.append((cand_row, cand_view, cand_identity, True))
                else:
                    exec_row, read_present = mage_actor_grants(
                        db, workspace_id=workspace_id, project_id=project_id, connection_id=candidate.id,
                        pipeline_uuid=pipeline_uuid, actor_id=actor.user_id, actor_role=member.role, view=cand_view,
                    )
                    if exec_row is not None and read_present:
                        usable.append((cand_row, cand_view, cand_identity, False))
            if len(usable) != 1:
                raise HTTPException(409, "Configure exactly one connected Mage connection for this project.")
            row, view, identity, is_owner = usable[0]
        if view.status != "CONNECTED":
            raise HTTPException(409, "Mage connection must be verified (CONNECTED).")
        if is_owner:
            grant_row = mage_exec_grant(db, actor, workspace_id, project_id, connection_id or row.id, pipeline_uuid)
            if grant_row is None:
                raise HTTPException(403, "Explicit Mage execution grant is required before preparing a run.")
        else:
            grant_row, read_present = mage_actor_grants(
                db, workspace_id=workspace_id, project_id=project_id, connection_id=row.id,
                pipeline_uuid=pipeline_uuid, actor_id=actor.user_id, actor_role=member.role, view=view,
            )
            if grant_row is None:
                raise HTTPException(403, "An explicit Mage execution grant is required before preparing a run.")
            if not read_present:
                raise HTTPException(403, "An active Mage read grant is required before preparing a run.")
        engine = MageExecutionEngine(mage_adapter)
        try:
            content_digest = engine.pipeline_content_digest(row.id, identity, pipeline_uuid)
            schedule_pipeline = engine.schedule_pipeline(row.id, identity, schedule_id)
        except Exception:
            raise HTTPException(502, "Mage provider evidence could not be established.") from None
        if schedule_pipeline != pipeline_uuid:
            raise HTTPException(409, "The schedule does not map to the authorized pipeline.")
        applicable, requires = mage_artifact_applicability(db, workspace_id, project_id, artifact_bundle_id)
        req_row = _latest_req_row(db, workspace_id, project_id)
        credential_version = None
        if view.credential_ref:
            try:
                credential_version = credential_broker.credential_version(
                    view.credential_ref, workspace_id=workspace_id, owner_id=view.owner_id,
                    connection_id=row.id, provider_id="mage",
                )
            except Exception:
                raise HTTPException(409, "The Mage connection credential is unavailable for review.") from None
        proposal = prepare_mage_execution_proposal(
            workspace_id=workspace_id, project_id=project_id, actor_id=actor.user_id,
            connection_id=row.id, connection_revision=view.revision,
            pipeline_uuid=pipeline_uuid, schedule_id=schedule_id,
            pipeline_content_digest=content_digest, requirements_revision=req_row.revision if req_row else 1,
            grant_id=grant_row.id, variables=variables, artifact_bundle_id=artifact_bundle_id,
            artifact_applicable=applicable, requires_artifact=requires,
            connection_owner_id=view.owner_id, connection_credential_version=credential_version,
        )
        db.add(MageProposalRecord(
            id=proposal.proposal_id, workspace_id=workspace_id, project_id=project_id,
            connection_id=row.id, pipeline_uuid=pipeline_uuid, schedule_id=schedule_id,
            digest=proposal.digest, status="PROPOSED", proposal_json=proposal.model_dump_json(),
            created_by=actor.user_id, created_at=now(), updated_at=now(),
        ))
        record_audit(db, workspace_id, actor.user_id, "mage.execution.propose", proposal.proposal_id, "allowed",
                     f"owner={view.owner_id};digest={proposal.digest}")
        db.commit()
        return proposal

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/executions", status_code=201)
    def create_mage_execution_proposal(workspace_id: str, project_id: str, body: MageExecProposalBody,
                                       session=Depends(auth), db=Depends(get_db)):
        if body.execution_target == "generated_artifact":
            raise HTTPException(409, "Generated local Mage artifacts are not deployed to the provider; executing generated "
                                     "artifacts cannot be established safely. Prepare a reviewed existing provider pipeline instead.")
        if body.execution_target != "reviewed_provider_pipeline":
            raise HTTPException(422, "Unsupported Mage execution target.")
        proposal = mage_prepare_proposal(
            db, session, workspace_id, project_id, connection_id=body.connection_id,
            pipeline_uuid=body.pipeline_uuid, schedule_id=body.schedule_id,
            variables=body.variables, artifact_bundle_id=body.artifact_bundle_id,
        )
        return proposal.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/approve")
    def approve_mage_execution(workspace_id: str, project_id: str, proposal_id: str,
                               session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(MageProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        conn_row = db.get(SelfServiceConnectionRecord, row.connection_id)
        if conn_row is None or conn_row.workspace_id != workspace_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        proposal = MageExecutionProposal.model_validate_json(row.proposal_json)
        control = workspace_control(db, workspace_id)
        try:
            authorize_mage_approver(
                proposal, approver_id=session.user_id, approver_role=member.role,
                connection_owner_id=conn_row.owner_id,
            )
            envelope = issue_mage_approval(
                proposal, approved_by=session.user_id, approver_role=member.role,
                kill_switch_state=control["kill_switch_state"], max_autonomy=control["max_autonomy"],
                approver_authorized=(conn_row.owner_id == session.user_id),
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = envelope.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "mage.execution.approve", proposal_id, "allowed",
                     f"actor={proposal.actor_id};owner={conn_row.owner_id};digest={proposal.digest}")
        db.commit()
        return envelope.model_dump(mode="json")

    class MageExecExecuteBody(BaseModel):
        operation_id: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
        trigger_token: str = Field(min_length=1, max_length=256)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/execute")
    def execute_mage_execution(workspace_id: str, project_id: str, proposal_id: str, body: MageExecExecuteBody,
                               session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(MageProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before triggering a Mage pipeline.")
        existing = scoped_operation(db, MageOperationRecord, body.operation_id, workspace_id, project_id)
        if existing is not None:
            return json.loads(existing.receipt_json)
        claimed = db.execute(
            update(MageProposalRecord)
            .where(MageProposalRecord.id == proposal_id, MageProposalRecord.status == "APPROVED")
            .values(status="EXECUTING", updated_at=now())
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        proposal = MageExecutionProposal.model_validate_json(row.proposal_json)
        approval = MageApprovalEnvelope.model_validate_json(row.approval_json)
        conn_row = db.get(SelfServiceConnectionRecord, proposal.connection_id)
        if conn_row is None or conn_row.workspace_id != workspace_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        if proposal.actor_id != conn_row.owner_id:
            raise HTTPException(409, "Cross-member Mage proposals must execute through the durable independent worker.")
        _r, view, identity = mage_connection(db, session, workspace_id, project_id, proposal.connection_id)
        control = workspace_control(db, workspace_id)
        grant_row = mage_exec_grant(db, session, workspace_id, project_id, proposal.connection_id, proposal.pipeline_uuid)
        engine = MageExecutionEngine(mage_adapter)
        try:
            current_content = engine.pipeline_content_digest(proposal.connection_id, identity, proposal.pipeline_uuid)
            current_schedule = engine.schedule_pipeline(proposal.connection_id, identity, proposal.schedule_id)
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc) or "Mage credential authority changed at dispatch.") from None
        except MageApiError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except Exception:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(502, "Provider evidence could not be resolved at dispatch.") from None
        applicable, _requires = mage_artifact_applicability(db, workspace_id, project_id, proposal.artifact_bundle_id)
        try:
            authorize_mage_dispatch(
                proposal, approval, now=now(), kill_switch_state=control["kill_switch_state"],
                current_connection_revision=view.revision, current_content_digest=current_content,
                current_schedule_pipeline=current_schedule, grant_allowed=grant_row is not None,
                artifact_applicable=applicable,
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        token_ref = credential_broker.store_secret(
            workspace_id=workspace_id, owner_id=conn_row.owner_id, connection_id=proposal.connection_id,
            provider_id=MAGE_TRIGGER_PROVIDER, plaintext_secret=body.trigger_token,
        )
        try:
            _h, token = credential_broker.resolve_for_execution(
                token_ref, workspace_id=workspace_id, owner_id=conn_row.owner_id,
                connection_id=proposal.connection_id, provider_id=MAGE_TRIGGER_PROVIDER,
            )
        finally:
            credential_broker.revoke_secret(token_ref, workspace_id=workspace_id, owner_id=conn_row.owner_id)
        try:
            result = engine.trigger(proposal.connection_id, identity, proposal.schedule_id, token,
                                    proposal.runtime_variables.as_dict())
        except (PermissionError, MageApiError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            receipt = MageRunReceipt(
                operation_id=body.operation_id, workspace_id=workspace_id, project_id=project_id,
                proposal_digest=proposal.digest, pipeline_uuid=proposal.pipeline_uuid, schedule_id=proposal.schedule_id,
                accepted=False, state="RECONCILIATION_REQUIRED", unreconciled=True, failure_reason=str(exc),
            )
            db.add(MageOperationRecord(id=receipt.operation_id, workspace_id=workspace_id, project_id=project_id,
                                      pipeline_uuid=proposal.pipeline_uuid, operation_type="mage.pipeline.run",
                                      state=receipt.state, receipt_json=receipt.model_dump_json(), updated_at=now()))
            db.commit()
            raise HTTPException(409, "Mage trigger response was ambiguous; execution intent preserved for reconciliation.") from None
        run_id = result.pipeline_run_id
        observed = engine.observe_run(proposal.connection_id, identity, proposal.pipeline_uuid, run_id) if run_id else None
        matched = bool(observed and observed.pipeline_run_id == run_id)
        observed_status = (observed.status or "").lower() if matched else ""
        verified = matched and observed_status in {"success", "succeeded", "complete", "completed"}
        if verified:
            state = "EXECUTED"
        elif matched and observed_status in {"failed", "cancelled", "canceled", "error"}:
            state = "FAILED"
        else:
            state = "RECONCILIATION_REQUIRED"
        receipt = MageRunReceipt(
            operation_id=body.operation_id, workspace_id=workspace_id, project_id=project_id,
            proposal_digest=proposal.digest, pipeline_uuid=proposal.pipeline_uuid, schedule_id=proposal.schedule_id,
            provider_run_id=run_id, accepted=result.accepted, state=state,
            observed_state=observed.status if observed else None, verified=verified, unreconciled=(state == "RECONCILIATION_REQUIRED"),
        )
        db.add(MageOperationRecord(id=receipt.operation_id, workspace_id=workspace_id, project_id=project_id,
                                  pipeline_uuid=proposal.pipeline_uuid, operation_type="mage.pipeline.run",
                                  state=state, receipt_json=receipt.model_dump_json(), updated_at=now()))
        row.status = "EXECUTED" if verified else state
        record_audit(db, workspace_id, session.user_id, "mage.pipeline.run", run_id or proposal.pipeline_uuid,
                     "allowed" if verified else "blocked", state)
        db.commit()
        return receipt.model_dump(mode="json")

    class MageExecEnqueueBody(BaseModel):
        operation_id: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")
        trigger_token: str = Field(min_length=1, max_length=256)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/enqueue", status_code=201)
    def enqueue_mage_execution(workspace_id: str, project_id: str, proposal_id: str, body: MageExecEnqueueBody,
                               session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        enforce_control(db, workspace_id, mutating=True)
        row = db.get(MageProposalRecord, proposal_id, populate_existing=True)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        conn_row = db.get(SelfServiceConnectionRecord, row.connection_id)
        if conn_row is None or conn_row.workspace_id != workspace_id:
            raise HTTPException(404, "Mage execution proposal not found.")
        if not (conn_row.owner_id == session.user_id or member.role in {"owner", "admin"}):
            raise HTTPException(403, "Only the connection owner or a workspace owner may enqueue a Mage execution.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before enqueuing a Mage operation.")
        existing = scoped_operation(db, MageOperationRecord, body.operation_id, workspace_id, project_id)
        if existing is not None:
            return {"operation_id": body.operation_id, "state": existing.state}
        proposal = MageExecutionProposal.model_validate_json(row.proposal_json)
        approval = MageApprovalEnvelope.model_validate_json(row.approval_json)
        approver_member = current_membership(db, approval.approved_by, workspace_id)
        try:
            authorize_mage_approver(
                proposal, approver_id=approval.approved_by,
                approver_role=approver_member.role if approver_member is not None else None,
                connection_owner_id=conn_row.owner_id,
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        if (approval.approval_digest != proposal.digest or row.digest != proposal.digest
                or proposal.digest != proposal.compute_digest()):
            raise HTTPException(409, "Stored approval no longer matches the reviewed Mage proposal digest.")
        claimed = db.execute(
            update(MageProposalRecord)
            .where(MageProposalRecord.id == proposal_id, MageProposalRecord.status == "APPROVED")
            .values(status="EXECUTING", updated_at=now())
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be enqueued from state '{row.status}'.")
        credential_ref = credential_broker.store_secret(
            workspace_id=workspace_id, owner_id=conn_row.owner_id, connection_id=proposal.connection_id,
            provider_id=MAGE_TRIGGER_PROVIDER, plaintext_secret=body.trigger_token,
        )
        credential_version = credential_broker.credential_version(
            credential_ref, workspace_id=workspace_id, owner_id=conn_row.owner_id,
            connection_id=proposal.connection_id, provider_id=MAGE_TRIGGER_PROVIDER,
        )
        from foundation.v3.mage_worker import enqueue_mage_operation

        enqueue_mage_operation(db, row, body.operation_id, credential_ref, now(),
                               credential_version=credential_version)
        record_audit(db, workspace_id, session.user_id, "mage.execution.enqueue", body.operation_id, "allowed",
                     f"actor={proposal.actor_id};approver={approval.approved_by};digest={proposal.digest}")
        db.commit()
        return {"operation_id": body.operation_id, "state": "QUEUED"}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/mage/proposals")
    def list_mage_proposals(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(select(MageProposalRecord).where(
            MageProposalRecord.workspace_id == workspace_id, MageProposalRecord.project_id == project_id,
        ).order_by(MageProposalRecord.created_at.desc())).all()
        return {"proposals": [
            {"proposal_id": row.id, "status": row.status, "pipeline_uuid": row.pipeline_uuid,
             "schedule_id": row.schedule_id, "digest": row.digest, "created_at": row.created_at}
            for row in rows
        ]}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/mage/executions")
    def list_mage_executions(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(select(MageOperationRecord).where(
            MageOperationRecord.workspace_id == workspace_id, MageOperationRecord.project_id == project_id,
        ).order_by(MageOperationRecord.updated_at.desc())).all()
        operations = []
        for row in rows:
            receipt = json.loads(row.receipt_json or "{}")
            receipt.update({"operation_id": row.id, "pipeline_uuid": row.pipeline_uuid, "state": row.state})
            operations.append(receipt)
        return {"operations": operations}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}")
    def get_local_deployment(workspace_id: str, project_id: str, operation_id: str,
                             session=Depends(auth), db=Depends(get_db)):
        row = local_deployment.operation(db, session, workspace_id, project_id, operation_id)
        return local_deployment.details(row)

    def ownership_for_stop(db, actor, resource, connection_revision):
        if production_cloud is None:
            return controlled_cloud.ownership(resource)
        record = db.get(CloudOwnershipRecord, resource.canonical_id, populate_existing=True)
        if (record is None or record.connection_revision != connection_revision or record.registered_by != actor.user_id):
            raise PermissionError("Current platform ownership registration is required.")
        registration = cloud_stop_scope(db, actor, resource.workspace_id, resource.project_id,
                                        resource.connection_id, resource.resource_id, REGISTER_MANAGEMENT)[3]
        if (registration.grant_id, registration.revision) != (record.registration_grant_id, record.registration_grant_revision):
            raise PermissionError("The registration grant has changed.")
        stored = CloudOwnership.model_validate_json(record.ownership_json)
        if production_cloud.reviewed_ownership(resource) != stored:
            raise PermissionError("Reviewed ownership evidence changed.")
        return stored

    def quote_for_stop(resource, **options):
        if production_cloud is not None:
            return price_reviewed_stop(resource, production_cloud.pricing(resource), **options)
        return price_controlled_stop(resource, controlled_cloud.pricing(resource), **options)

    def provision_reviewed_cloud_grants(resource: CloudResource, owner_id: str) -> tuple[str, str]:
        """Operator entry point. Registration and stop grants are never issued by model or HTTP input."""
        if production_cloud is None:
            raise PermissionError("Production cloud grant provisioning is unavailable.")
        with factory() as db:
            actor = SimpleNamespace(user_id=owner_id)
            enforce_control(db, resource.workspace_id, mutating=True)
            _, connection = aws_connection(
                db, actor, resource.workspace_id, resource.project_id, resource.connection_id, connected=True,
            )
            binding = connection.aws_role
            if (resource.account_id, resource.region, resource.canonical_id) != (
                binding.account_id, binding.region, aws_resource_prefix(binding, "instance") + resource.resource_id,
            ):
                raise PermissionError("The grant target does not match the verified connection.")
            AwsInstanceRequest(resource_id=resource.resource_id)
            review = require_native_ownership(resource, production_cloud.reviewed_ownership(resource), now())
            ids = []
            for purpose in (REGISTER_MANAGEMENT, STOP_INSTANCE):
                grant_id = digest(f"{resource.connection_id}:{resource.canonical_id}:{purpose}")[:32]
                if db.get(ResourceGrantRecord, grant_id):
                    raise PermissionError("Existing cloud grants require a reviewed transition.")
                grant = ResourceGrantView(
                    grant_id=grant_id, connection_id=resource.connection_id, workspace_id=resource.workspace_id,
                    project_id=resource.project_id, actor_id=owner_id, provider_id="aws",
                    resource_id=resource.canonical_id, permitted_operations=[purpose], expires_at=review.valid_until,
                )
                db.add(ResourceGrantRecord(
                    id=grant_id, connection_id=resource.connection_id, workspace_id=resource.workspace_id,
                    project_id=resource.project_id, actor_id=owner_id, resource_id=resource.canonical_id,
                    status=grant.status, grant_json=grant.model_dump_json(), updated_at=now(),
                ))
                ids.append(grant_id)
            record_audit(db, resource.workspace_id, owner_id, "aws.management.grants.provision",
                         resource.canonical_id, "allowed", "Trusted operator reviewed exact registration and stop grants.")
            db.commit()
            return ids[0], ids[1]

    app.state.provision_reviewed_cloud_grants = provision_reviewed_cloud_grants

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/management-registration")
    def register_cloud_management(workspace_id: str, project_id: str, connection_id: str, body: AwsInstanceRequest,
                                  session=Depends(auth), db=Depends(get_db)):
        if production_cloud is None:
            raise HTTPException(503, "Production management registration is unavailable.")
        revision, resource, binding, grant, _, _ = cloud_stop_scope(
            db, session, workspace_id, project_id, connection_id, body.resource_id, REGISTER_MANAGEMENT,
        )
        try:
            reviewed = require_native_ownership(resource, production_cloud.reviewed_ownership(resource), now())
            observed = reviewed_aws_adapter().inspect_instance(binding, body.resource_id)
        except (ValueError, PermissionError):
            raise HTTPException(403, "Current independent lab ownership review is required.") from None
        if (observed.instance_id, observed.account_id, observed.region) != (resource.resource_id, resource.account_id, resource.region):
            raise HTTPException(409, "Observed AWS identity does not match the reviewed resource.")
        db.rollback()
        latest_revision, _, _, latest_grant, _, _ = cloud_stop_scope(
            db, session, workspace_id, project_id, connection_id, body.resource_id, REGISTER_MANAGEMENT,
        )
        if (latest_revision != revision or latest_grant != grant
                or production_cloud.reviewed_ownership(resource) != reviewed or reviewed.valid_until <= now()):
            raise HTTPException(409, "Management review or authorization changed during registration.")
        registration_operation = identifier()
        reserve_cloud_resources(db, [resource.canonical_id], workspace_id, project_id, registration_operation,
                                "registration", session.user_id, now() + 30)
        db.add(CloudOwnershipRecord(
            canonical_id=resource.canonical_id, ownership_json=reviewed.model_dump_json(), connection_revision=revision,
            registration_grant_id=grant.grant_id, registration_grant_revision=grant.revision, registered_by=session.user_id,
        ))
        try:
            record_audit(db, workspace_id, session.user_id, REGISTER_MANAGEMENT, resource.canonical_id,
                         "allowed", "Registered independently reviewed non-production ownership.")
            release_cloud_reservation(db, registration_operation, workspace_id, project_id, "registration")
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Existing management registration requires a reviewed transition.") from None
        return reviewed

    def cloud_stop_details(op):
        envelope = json.loads(op.payload_json)
        return {"operation_id": op.id, "status": op.status, "digest": op.operation_digest,
                "intent": envelope["intent"], "receipt": json.loads(op.result_json)}

    def summarize_cloud_stop(details):
        return CloudStopToolResult(
            operation_id=details["operation_id"], status=details["status"],
            resource_id=details["intent"]["resource"]["resource_id"],
            observed_state=details["receipt"].get("observed_state"),
            attribution=details["receipt"].get("attribution"),
        )

    def cloud_operation(db, operation_id, workspace_id, project_id):
        row = db.get(ConnectorOperation, operation_id, populate_existing=True)
        if (not row or row.capability_id != STOP_INSTANCE or row.workspace_id != workspace_id
                or row.project_id != project_id):
            raise HTTPException(404, "EC2 stop operation not found.")
        if json.loads(row.payload_json).get("execution_mode", "controlled") != cloud_mode:
            raise HTTPException(404, "EC2 stop operation not found.")
        return row

    def validate_cloud_stop(db, actor, intent, approved_digest):
        resource = intent.resource
        revision, current, binding, grant, control, policy_revision = cloud_stop_scope(
            db, actor, resource.workspace_id, resource.project_id, resource.connection_id, resource.resource_id,
        )
        if (actor.user_id != intent.actor_id or revision != intent.connection_revision or current != resource
                or (grant.grant_id, grant.revision) != (intent.grant_id, intent.grant_revision)
                or policy_revision != intent.policy_revision):
            raise HTTPException(409, "EC2 stop scope or policy changed.")
        try:
            ownership = require_native_ownership(resource, ownership_for_stop(db, actor, resource, revision), now())
            quote = quote_for_stop(
                resource, instance_type=intent.cost.instance_type,
                maximum=intent.cost.approved_maximum, horizon_hours=intent.cost.horizon_hours,
                now=now(), expires_at=intent.cost.expires_at,
            )
            authorize_stop(intent, approved_digest, actor_role="owner", now=now(), control=control)
        except (ValueError, PermissionError):
            raise HTTPException(403, "Current ownership, pricing and exact approval are required.") from None
        if ownership != intent.ownership or quote != intent.cost:
            raise HTTPException(409, "EC2 stop ownership or cost evidence changed.")
        return binding

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/controlled-stop")
    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/stop")
    def prepare_cloud_stop(workspace_id: str, project_id: str, connection_id: str, body: CloudStopRequest,
                           session=Depends(auth), db=Depends(get_db)):
        return prepare_stop_operation(db, session, workspace_id, project_id, connection_id, body)

    def prepare_stop_operation(db, session, workspace_id, project_id, connection_id, body, *, conversation_id=None):
        revision, resource, binding, grant, control, policy_revision = cloud_stop_scope(
            db, session, workspace_id, project_id, connection_id, body.resource_id,
        )
        if control["max_autonomy"] not in {"L2", "L3", "L4"}:
            raise HTTPException(403, "Approved cloud mutations are disabled by workspace policy.")
        actor_id = session.user_id
        try:
            ownership = require_native_ownership(resource, ownership_for_stop(db, session, resource, revision), now())
            observed = reviewed_aws_adapter().inspect_instance(binding, body.resource_id)
            if observed.state != "running":
                raise PermissionError("Expected a running instance.")
            deadline = min(now() + 300, ownership.valid_until)
            price = quote_for_stop(
                resource, instance_type=observed.instance_type,
                maximum=body.maximum_incremental_usd, horizon_hours=body.horizon_hours,
                now=now(), expires_at=deadline,
            )
        except (PermissionError, ValueError):
            raise HTTPException(403, "Current native ownership, running state and reviewed pricing are required.") from None
        intent = CloudStopIntent(
            resource=resource, actor_id=actor_id, connection_revision=revision, grant_id=grant.grant_id,
            grant_revision=grant.revision, ownership=ownership, cost=price,
            policy_revision=policy_revision, deadline=deadline,
        )
        validate_cloud_stop(db, session, intent, intent.digest())
        operation_id = identifier()
        row = ConnectorOperation(
            id=operation_id, workspace_id=workspace_id, project_id=project_id, connector_id="aws",
            instance_id=connection_id, capability_id=STOP_INSTANCE, actor_id=actor_id, operation_digest=intent.digest(),
            idempotency_key=digest(f"{STOP_INSTANCE}:{resource.canonical_id}:{ownership.revision}"),
            payload_json=plans.canonical({"intent": intent.model_dump(mode="json"), "execution_mode": cloud_mode,
                                         "conversation_id": conversation_id}),
            deadline=deadline, status="PENDING", created_at=now(), updated_at=now(),
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "An operation already exists for this resource ownership revision.") from None
        return cloud_stop_details(row)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/controlled-stop/{operation_id}/approve")
    @router.post("/workspaces/{workspace_id}/projects/{project_id}/aws/stop/{operation_id}/approve")
    def approve_cloud_stop(workspace_id: str, project_id: str, operation_id: str, body: MCPMutationApproveInput,
                           session=Depends(auth), db=Depends(get_db)):
        operation = cloud_operation(db, operation_id, workspace_id, project_id)
        envelope = json.loads(operation.payload_json)
        intent = CloudStopIntent.model_validate_json(plans.canonical(envelope["intent"]))
        validate_cloud_stop(db, session, intent, body.operation_digest)
        envelope.update(approval_digest=body.operation_digest, approver_id=session.user_id, approved_at=now())
        changed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == operation_id, ConnectorOperation.status == "PENDING",
            ConnectorOperation.operation_digest == body.operation_digest, ConnectorOperation.deadline > now(),
        ).values(status="QUEUED", payload_json=plans.canonical(envelope), updated_at=now()))
        if not changed.rowcount:
            raise HTTPException(409, "EC2 stop proposal is no longer pending.")
        record_audit(db, workspace_id, session.user_id, "aws.ec2.stop.approve", operation_id, "allowed", body.operation_digest)
        db.commit()
        return cloud_stop_details(operation)

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/aws/controlled-stop/{operation_id}")
    @router.get("/workspaces/{workspace_id}/projects/{project_id}/aws/stop/{operation_id}")
    def get_cloud_stop(workspace_id: str, project_id: str, operation_id: str, session=Depends(auth), db=Depends(get_db)):
        operation = cloud_operation(db, operation_id, workspace_id, project_id)
        intent = CloudStopIntent.model_validate_json(plans.canonical(json.loads(operation.payload_json)["intent"]))
        resource = intent.resource
        cloud_stop_scope(db, session, workspace_id, project_id, resource.connection_id, resource.resource_id)
        return cloud_stop_details(operation)

    def get_conversation_cloud_stop(db, actor, workspace_id, project_id, connection_id, conversation_id, operation_id):
        operation = cloud_operation(db, operation_id, workspace_id, project_id)
        envelope = json.loads(operation.payload_json)
        if (envelope.get("conversation_id") != conversation_id or operation.actor_id != actor.user_id
                or operation.instance_id != connection_id):
            raise HTTPException(404, "EC2 stop is unavailable in this conversation.")
        resource = envelope["intent"]["resource"]
        cloud_stop_scope(db, actor, workspace_id, project_id, connection_id, resource["resource_id"])
        return cloud_stop_details(operation)

    @router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/cloud-stops")
    def conversation_cloud_stops(workspace_id: str, conversation_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        conversation = owned_conversation(db, session, workspace_id, conversation_id)
        if not conversation.project_id or cloud_authority is None:
            return []
        scope = plans.canonical({"conversation_id": conversation_id})[1:-1]
        rows = db.scalars(select(ConnectorOperation).where(
            ConnectorOperation.workspace_id == workspace_id, ConnectorOperation.project_id == conversation.project_id,
            ConnectorOperation.actor_id == session.user_id, ConnectorOperation.capability_id == STOP_INSTANCE,
            ConnectorOperation.payload_json.contains(scope, autoescape=True),
        ).order_by(ConnectorOperation.created_at.desc()).limit(10))
        visible = []
        for row in rows:
            try:
                visible.append(get_conversation_cloud_stop(
                    db, session, workspace_id, conversation.project_id, row.instance_id, conversation_id, row.id,
                ))
            except HTTPException:
                continue
        return visible

    def run_controlled_cloud_stop(operation_id: str, worker_id: str, *, reconcile=False):
        if cloud_authority is None or worker_id != cloud_authority.worker_id:
            raise PermissionError("Unrecognized cloud worker.")
        with factory() as db:
            operation = db.get(ConnectorOperation, operation_id)
            if not operation or operation.capability_id != STOP_INSTANCE:
                raise LookupError("Controlled cloud operation not found.")
            envelope = json.loads(operation.payload_json)
            if envelope.get("execution_mode", "controlled") != cloud_mode:
                raise LookupError("Cloud operation belongs to another execution mode.")
            intent = CloudStopIntent.model_validate_json(plans.canonical(envelope["intent"]))
            actor = SimpleNamespace(user_id=operation.actor_id)
            resource = intent.resource
            receipt = json.loads(operation.result_json)
            if reconcile:
                if operation.status not in {"DISPATCH_INTENT", "RECONCILIATION_REQUIRED"}:
                    return cloud_stop_details(operation)
                claim_status = operation.status
                if claim_status == "DISPATCH_INTENT" and receipt.get("lease_expires_at", 0) > now():
                    return cloud_stop_details(operation)
                _, _, binding, _, _, _ = cloud_stop_scope(db, actor, resource.workspace_id, resource.project_id,
                                                          resource.connection_id, resource.resource_id)
            else:
                if operation.status != "QUEUED":
                    return cloud_stop_details(operation)
                if envelope.get("approver_id") != actor.user_id:
                    raise PermissionError("The controlled operation has no owner approval.")
                approval = envelope.get("approval_digest", "")
                binding = validate_cloud_stop(db, actor, intent, approval)
                observed = reviewed_aws_adapter().inspect_instance(binding, resource.resource_id)
                if observed.state != intent.precondition or observed.instance_type != intent.cost.instance_type:
                    raise PermissionError("The instance state or type changed after approval.")
                db.rollback()
                validate_cloud_stop(db, actor, intent, approval)
                receipt = {"worker_id": worker_id, "lease_expires_at": now() + 60, "provider_accepted": False}
                claimed = db.execute(update(ConnectorOperation).where(
                    ConnectorOperation.id == operation_id, ConnectorOperation.status == "QUEUED",
                    ConnectorOperation.operation_digest == approval, ConnectorOperation.deadline > now(),
                ).values(status="DISPATCH_INTENT", result_json=plans.canonical(receipt), updated_at=now()))
                if not claimed.rowcount:
                    db.rollback()
                    return cloud_stop_details(operation)
                reserve_cloud_resources(db, [resource.canonical_id], resource.workspace_id, resource.project_id,
                                        operation_id, "native", worker_id, receipt["lease_expires_at"])
                db.commit()
                claim_status = "DISPATCH_INTENT"
                try:
                    binding = validate_cloud_stop(db, actor, intent, approval)
                    reservation = db.get(CloudResourceReservation, resource.canonical_id, populate_existing=True)
                    if (reservation is None or reservation.operation_id != operation_id
                            or reservation.worker_id != worker_id or reservation.authority != "native"
                            or (reservation.workspace_id, reservation.project_id) != (resource.workspace_id, resource.project_id)
                            or reservation.lease_expires_at <= now()):
                        raise HTTPException(409, "The EC2 stop reservation changed before dispatch.")
                except HTTPException:
                    db.rollback()
                    db.execute(update(ConnectorOperation).where(
                        ConnectorOperation.id == operation_id, ConnectorOperation.status == claim_status,
                    ).values(status="BLOCKED_BEFORE_DISPATCH", updated_at=now()))
                    release_cloud_reservation(db, operation_id, resource.workspace_id, resource.project_id, "native")
                    db.commit()
                    return cloud_stop_details(operation)
                try:
                    if production_cloud is not None:
                        reviewed_aws_adapter().stop_instance(binding, resource.resource_id, deadline=intent.deadline)
                    else:
                        controlled_cloud.stop(resource)
                    receipt["provider_accepted"] = True
                except Exception:
                    receipt["dispatch_response"] = "UNKNOWN"
            try:
                observed = reviewed_aws_adapter().inspect_instance(binding, resource.resource_id)
                cloud_stop_scope(db, actor, resource.workspace_id, resource.project_id, resource.connection_id, resource.resource_id)
                receipt["observed_state"] = observed.state
            except Exception:
                receipt["observed_state"] = "UNKNOWN"
            verified = receipt["observed_state"] == intent.postcondition
            receipt["attribution"] = (
                "ACCEPTED_REQUEST_AND_STATE_OBSERVED" if verified and receipt.get("provider_accepted")
                else "STATE_OBSERVED_ATTRIBUTION_UNKNOWN" if verified else "UNRESOLVED"
            )
            written = db.execute(update(ConnectorOperation).where(
                ConnectorOperation.id == operation_id, ConnectorOperation.status == claim_status,
            ).values(status="VERIFIED" if verified else "RECONCILIATION_REQUIRED",
                     result_json=plans.canonical(receipt), updated_at=now()))
            if written.rowcount and verified:
                release_cloud_reservation(db, operation_id, resource.workspace_id, resource.project_id, "native")
            db.commit()
            return cloud_stop_details(operation)

    app.state.run_controlled_cloud_stop = run_controlled_cloud_stop
    app.state.run_cloud_stop = run_controlled_cloud_stop

    def pending_cloud_stop_ids(worker_id: str, *, reconcile=False):
        if cloud_authority is None or worker_id != cloud_authority.worker_id:
            raise PermissionError("Unrecognized cloud worker.")
        with factory() as db:
            query = select(ConnectorOperation).where(ConnectorOperation.capability_id == STOP_INSTANCE)
            if reconcile:
                query = query.where(ConnectorOperation.status.in_(("DISPATCH_INTENT", "RECONCILIATION_REQUIRED")))
            else:
                query = query.where(ConnectorOperation.status == "QUEUED", ConnectorOperation.deadline > now())
            candidates = db.scalars(query.order_by(ConnectorOperation.updated_at, ConnectorOperation.id).limit(20))
            return tuple(
                row.id for row in candidates
                if json.loads(row.payload_json).get("execution_mode", "controlled") == cloud_mode
                and (row.status != "DISPATCH_INTENT" or json.loads(row.result_json).get("lease_expires_at", 0) <= now())
            )

    app.state.pending_cloud_stop_ids = pending_cloud_stop_ids

    def _v31_broker_credential_version(row, view):
        if not view.credential_ref:
            raise PermissionError("Connection has no stored credential reference.")
        return credential_broker.credential_version(
            view.credential_ref,
            workspace_id=view.workspace_id,
            owner_id=view.owner_id,
            connection_id=view.connection_id,
            provider_id=row.provider_id,
        )

    def _v31_connection_row_for_update(db, connection_id: str, *, workspace_id: str | None = None):
        """Read a connection row, taking SELECT ... FOR UPDATE on PostgreSQL.

        SQLite has no row-level lock semantics; callers rely on conditional UPDATE
        predicates (id, revision, status) and checked row counts there.
        """
        stmt = select(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.id == connection_id)
        if workspace_id is not None:
            stmt = stmt.where(SelfServiceConnectionRecord.workspace_id == workspace_id)
        stmt = stmt.execution_options(populate_existing=True)
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        return db.scalar(stmt)

    def _v31_cas_connection(
        db,
        *,
        connection_id: str,
        workspace_id: str,
        expected_revision: int,
        expected_status: str,
        new_status: str,
        connection_json: str,
        row=None,
        extra_columns: dict[str, object] | None = None,
    ) -> bool:
        """Conditional UPDATE requiring exactly one row with expected revision and status.

        Every successful transition increments revision by one monotonically. A zero
        row count rolls back the transaction and returns False; callers must never treat
        a failed CAS as success. SQL execution failures roll back and re-raise.
        """
        table = SelfServiceConnectionRecord.__table__
        values: dict[str, object] = {
            "revision": expected_revision + 1,
            "status": new_status,
            "connection_json": connection_json,
            "updated_at": now(),
        }
        if extra_columns:
            values.update(extra_columns)
        try:
            result = db.execute(
                update(table)
                .where(
                    table.c.id == connection_id,
                    table.c.workspace_id == workspace_id,
                    table.c.revision == expected_revision,
                    table.c.status == expected_status,
                )
                .values(**values)
            )
        except Exception:
            db.rollback()
            raise
        if result.rowcount != 1:
            db.rollback()
            return False
        if row is not None:
            try:
                db.expire(row)
            except Exception:
                pass
        return True

    def _v31_mark_rotation_degraded(db, row, view, *, keep_pending: bool) -> bool:
        """Persist DEGRADED via CAS; returns False on CAS conflict or write failure."""
        pending = view.rotation_pending
        desired_pending = pending if keep_pending else None
        pending_matches = (
            (desired_pending is None and pending is None)
            or (desired_pending is not None and pending is not None
                and pending.model_dump(mode="json") == desired_pending.model_dump(mode="json"))
        )
        if (row.status == "DEGRADED" and view.status == "DEGRADED" and view.health_status == "degraded"
                and pending_matches and view.revision == row.revision):
            return True
        new_view = view.model_copy(deep=True)
        new_view.status = "DEGRADED"
        new_view.health_status = "degraded"
        new_view.rotation_pending = (
            CredentialRotationPending.model_validate(desired_pending.model_dump(mode="json"))
            if desired_pending is not None else None
        )
        new_revision = row.revision + 1
        new_view.revision = new_revision
        try:
            ok = _v31_cas_connection(
                db,
                connection_id=row.id,
                workspace_id=row.workspace_id,
                expected_revision=row.revision,
                expected_status=row.status,
                new_status="DEGRADED",
                connection_json=new_view.model_dump_json(),
                row=row,
            )
        except Exception:
            return False
        if not ok:
            return False
        view.status = new_view.status
        view.health_status = new_view.health_status
        view.rotation_pending = new_view.rotation_pending
        view.revision = new_revision
        return True

    def _v31_reconcile_rotation_state(db, row, view, *, allow_repair: bool = True) -> str:
        if view.revocation_pending:
            return "revocation_pending"
        if view.status == "REVOKED" or row.status == "REVOKED" or view.health_status == "revoked":
            if view.rotation_pending is not None and allow_repair:
                new_view = view.model_copy(deep=True)
                new_view.status = "REVOKED"
                new_view.health_status = "revoked"
                new_view.rotation_pending = None
                new_revision = row.revision + 1
                new_view.revision = new_revision
                try:
                    ok = _v31_cas_connection(
                        db,
                        connection_id=row.id,
                        workspace_id=row.workspace_id,
                        expected_revision=row.revision,
                        expected_status=row.status,
                        new_status="REVOKED",
                        connection_json=new_view.model_dump_json(),
                        row=row,
                    )
                except Exception:
                    return "failed_closed"
                if not ok:
                    return "failed_closed"
                view.status = "REVOKED"
                view.health_status = "revoked"
                view.rotation_pending = None
                view.revision = new_revision
                return "cleared_revoked"
            return "revoked"
        if view.auth_strategy not in BROKER_ROTATION_AUTH_STRATEGIES or not view.credential_ref:
            if view.rotation_pending is not None:
                if allow_repair:
                    _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
                return "failed_closed"
            return "none"
        pending = view.rotation_pending
        if pending is None:
            if view.credential_version is None:
                return "none"
            try:
                broker_version = _v31_broker_credential_version(row, view)
            except Exception as exc:
                logger.warning(
                    "v31.credential.reconcile_unavailable workspace_id=%s connection_id=%s "
                    "outcome=failed_closed error_class=%s",
                    row.workspace_id, row.id, type(exc).__name__,
                )
                if not allow_repair:
                    return "failed_closed"
                _v31_mark_rotation_degraded(db, row, view, keep_pending=False)
                return "failed_closed"
            if broker_version != view.credential_version:
                if not allow_repair:
                    return "failed_closed"
                _v31_mark_rotation_degraded(db, row, view, keep_pending=False)
                return "failed_closed"
            return "consistent"
        if not allow_repair:
            return "failed_closed"
        if not pending.rotation_id:
            _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
            return "failed_closed"
        try:
            broker_version = _v31_broker_credential_version(row, view)
        except Exception as exc:
            logger.warning(
                "v31.credential.reconcile_unavailable workspace_id=%s connection_id=%s "
                "outcome=failed_closed error_class=%s",
                row.workspace_id, row.id, type(exc).__name__,
            )
            _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
            return "failed_closed"
        eligible_previous = (
            pending.previous_status == "CONNECTED"
            and pending.previous_health_status == "healthy"
        )
        if broker_version == pending.expected_version:
            if not eligible_previous:
                _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
                return "failed_closed"
            new_view = view.model_copy(deep=True)
            new_view.status = pending.previous_status
            new_view.health_status = pending.previous_health_status
            new_view.rotation_pending = None
            new_view.credential_version = broker_version
            new_revision = row.revision + 1
            new_view.revision = new_revision
            try:
                ok = _v31_cas_connection(
                    db,
                    connection_id=row.id,
                    workspace_id=row.workspace_id,
                    expected_revision=row.revision,
                    expected_status=row.status,
                    new_status=new_view.status,
                    connection_json=new_view.model_dump_json(),
                    row=row,
                )
            except Exception:
                return "failed_closed"
            if not ok:
                return "failed_closed"
            view.status = new_view.status
            view.health_status = new_view.health_status
            view.rotation_pending = None
            view.credential_version = broker_version
            view.revision = new_revision
            return "repaired_rollback"
        if broker_version == pending.expected_version + 1:
            if (not eligible_previous or row.status != "DEGRADED" or view.status != "DEGRADED"
                    or view.health_status != "degraded"):
                _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
                return "failed_closed"
            new_view = view.model_copy(deep=True)
            new_view.status = "CONNECTED"
            new_view.health_status = "healthy"
            new_view.rotation_pending = None
            new_view.credential_version = broker_version
            new_revision = row.revision + 1
            new_view.revision = new_revision
            try:
                ok = _v31_cas_connection(
                    db,
                    connection_id=row.id,
                    workspace_id=row.workspace_id,
                    expected_revision=row.revision,
                    expected_status=row.status,
                    new_status="CONNECTED",
                    connection_json=new_view.model_dump_json(),
                    row=row,
                )
            except Exception:
                return "failed_closed"
            if not ok:
                return "failed_closed"
            view.status = "CONNECTED"
            view.health_status = "healthy"
            view.rotation_pending = None
            view.credential_version = broker_version
            view.revision = new_revision
            return "repaired_forward"
        _v31_mark_rotation_degraded(db, row, view, keep_pending=True)
        return "reconciliation_required"

    def _v31_restore_pre_rotation(
        *,
        connection_id: str,
        workspace_id: str,
        expected_version: int,
        pending_revision: int,
        rotation_id: str,
        previous_status: str,
        previous_health_status: str,
        actor_id: str,
    ) -> bool:
        try:
            with factory() as restore_db:
                current = _v31_connection_row_for_update(restore_db, connection_id, workspace_id=workspace_id)
                if current is None or current.workspace_id != workspace_id:
                    return False
                if current.revision != pending_revision or current.status != "DEGRADED":
                    return False
                try:
                    current_view = SelfServiceConnectionView.model_validate_json(current.connection_json)
                except ValueError:
                    return False
                if current_view.revocation_pending:
                    return False
                current_pending = current_view.rotation_pending
                if (current_pending is None or not current_pending.rotation_id
                        or current_pending.rotation_id != rotation_id
                        or current_pending.expected_version != expected_version
                        or current_pending.previous_status != previous_status
                        or current_pending.previous_health_status != previous_health_status):
                    return False
                if previous_status != "CONNECTED" or previous_health_status != "healthy":
                    return False
                try:
                    confirmed_version = _v31_broker_credential_version(current, current_view)
                except Exception:
                    return False
                if confirmed_version != expected_version:
                    return False
                restored_view = current_view.model_copy(deep=True)
                restored_view.status = previous_status
                restored_view.health_status = previous_health_status
                restored_view.rotation_pending = None
                restored_view.credential_version = expected_version
                restored_view.revision = pending_revision + 1
                try:
                    ok = _v31_cas_connection(
                        restore_db,
                        connection_id=connection_id,
                        workspace_id=workspace_id,
                        expected_revision=pending_revision,
                        expected_status="DEGRADED",
                        new_status=previous_status,
                        connection_json=restored_view.model_dump_json(),
                        row=current,
                    )
                except Exception:
                    return False
                if not ok:
                    return False
                record_audit(restore_db, workspace_id, actor_id, "connection.v31.rotate", connection_id,
                             "denied", "rotation_rejected_restored")
                restore_db.commit()
            return True
        except Exception:
            return False

    def _v31_record_compensation_failure(
        db, *, workspace_id: str, actor_id: str, connection_id: str, rotation_id: str, broker_failure: str,
    ) -> None:
        try:
            record_audit(db, workspace_id, actor_id, "connection.v31.rotate", connection_id, "denied",
                         f"compensation_failed:{broker_failure}:rotation_id={rotation_id}")
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    def _v31_reconcile_after_final_commit_failure(
        connection_id: str,
        *,
        workspace_id: str,
        actor_id: str,
        expected_version: int,
        broker_version: int,
        rotation_id: str,
        pending_revision: int,
    ) -> int | None:
        try:
            with factory() as fresh_db:
                fresh_row = _v31_connection_row_for_update(fresh_db, connection_id, workspace_id=workspace_id)
                if fresh_row is None or fresh_row.workspace_id != workspace_id:
                    return None
                try:
                    fresh_view = SelfServiceConnectionView.model_validate_json(fresh_row.connection_json)
                except ValueError:
                    return None
                pending = fresh_view.rotation_pending
                if (pending is None or not pending.rotation_id or pending.rotation_id != rotation_id
                        or pending.expected_version != expected_version):
                    return None
                outcome = _v31_reconcile_rotation_state(fresh_db, fresh_row, fresh_view, allow_repair=True)
                if outcome == "repaired_forward":
                    record_audit(fresh_db, workspace_id, actor_id, "connection.v31.rotate", connection_id, "allowed",
                                 f"ver={broker_version}:reconciled")
                    fresh_db.commit()
                elif outcome != "consistent":
                    try:
                        fresh_db.rollback()
                    except Exception:
                        pass
                    return None
                with factory() as check_db:
                    check_row = check_db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
                    if check_row is None or check_row.workspace_id != workspace_id:
                        return None
                    check_view = SelfServiceConnectionView.model_validate_json(check_row.connection_json)
                    if (check_view.credential_version == broker_version
                            and check_view.rotation_pending is None
                            and check_view.status == "CONNECTED"
                            and check_view.health_status == "healthy"
                            and check_row.status == "CONNECTED"
                            and check_view.revision == check_row.revision
                            and check_row.revision >= pending_revision + 1):
                        return check_row.revision
                return None
        except Exception:
            return None

    class CredentialRotateBody(BaseModel):
        new_secret: SecretStr
        expected_version: int | None = Field(default=None, gt=0)

    class CustomMcpCreateBody(BaseModel):
        name: str = Field(min_length=2, max_length=80)
        transport: Literal["stdio_reviewed", "streamable_http"] = "streamable_http"
        endpoint_or_command: str = Field(min_length=3, max_length=240)
        ownership_scope: Literal["PERSONAL", "PROJECT", "ORGANIZATION"] = "PROJECT"
        project_id: str | None = None
        discovered_tools: list[dict[str, object]] = Field(default_factory=list)

    class WorkingMemoryWriteBody(BaseModel):
        thread_id: str = Field(default="default", max_length=120)
        conversation_id: str | None = Field(default=None, max_length=64)
        project_id: str | None = Field(default=None, max_length=64)
        repository_id: str | None = Field(default=None, max_length=64)
        note_id: str | None = Field(default=None, max_length=64)
        kind: Literal["objective", "finding", "hypothesis", "next_action", "evidence_ref"] = "finding"
        content: str = Field(min_length=1, max_length=2048)
        evidence_ref: str | None = Field(default=None, max_length=500)

    @router.get("/workspaces/{workspace_id}/connections/v31")
    def list_v31_connections(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(
            select(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.workspace_id == workspace_id).order_by(SelfServiceConnectionRecord.updated_at.desc())
        ).all()
        visible = []
        owner_by_connection = {}
        for r in rows:
            if not connection_visible(db, r, session.user_id):
                continue
            original_json = r.connection_json
            try:
                view = SelfServiceConnectionView.model_validate_json(original_json)
            except ValueError:
                view = None
            if view is not None:
                outcome = _v31_reconcile_rotation_state(db, r, view, allow_repair=True)
                try:
                    current_json = r.connection_json
                except Exception:
                    current_json = original_json
                if current_json != original_json:
                    try:
                        record_audit(
                            db, workspace_id, session.user_id, "connection.v31.credential.reconcile", r.id,
                            "allowed" if outcome in {"repaired_rollback", "repaired_forward", "cleared_revoked"} else "denied",
                            outcome,
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                try:
                    refreshed = db.get(SelfServiceConnectionRecord, r.id, populate_existing=True)
                    if refreshed is not None:
                        r = refreshed
                        data = json.loads(r.connection_json)
                    else:
                        data = json.loads(original_json)
                except Exception:
                    data = json.loads(original_json)
                if outcome in {"failed_closed", "reconciliation_required", "revocation_pending"}:
                    if data.get("status") == "CONNECTED":
                        data["status"] = "DEGRADED"
                    if data.get("health_status") == "healthy":
                        data["health_status"] = "degraded"
            else:
                try:
                    data = json.loads(original_json)
                except (TypeError, ValueError):
                    data = {"connection_id": r.id, "workspace_id": workspace_id, "owner_id": r.owner_id}
                if data.get("rotation_pending") is not None or data.get("revocation_pending") is True:
                    data["status"] = "DEGRADED"
                    data["health_status"] = "degraded"
                elif data.get("status") == "CONNECTED":
                    data["status"] = "DEGRADED"
                if data.get("health_status") == "healthy":
                    data["health_status"] = "degraded"
            owner_by_connection[r.id] = r.owner_id
            if data.get("auth_strategy") == "oauth2_pkce":
                data.pop("credential_ref", None)
            if r.owner_id != session.user_id:
                data.pop("credential_ref", None)
                aws_role = data.get("aws_role")
                if isinstance(aws_role, dict):
                    aws_role.pop("external_id", None)
                for identity_key in ("azure_identity", "gcp_identity", "kube_identity"):
                    identity = data.get(identity_key)
                    if isinstance(identity, dict):
                        identity.pop("credential_ref", None)
            visible.append(data)
        if not visible:
            return {"connections": [], "grants": []}
        grants = db.scalars(
            select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.status == "ACTIVE",
                ResourceGrantRecord.connection_id.in_(set(owner_by_connection)),
            )
        ).all()
        visible_grants = [
            json.loads(g.grant_json) for g in grants
            if g.actor_id == session.user_id or owner_by_connection.get(g.connection_id) == session.user_id
        ]
        return {"connections": visible, "grants": visible_grants}

    @router.get("/workspaces/{workspace_id}/connections/v31/providers")
    def list_v31_providers(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        return {"providers": generic_provider_metadata()}

    def _v31_record_create_compensation_failure(
        *,
        workspace_id: str,
        actor_id: str,
        connection_id: str,
        credential_ref: str,
        provider_id: str,
        owner_id: str,
        reason: str,
    ) -> None:
        detail = json.dumps({
            "connection_id": connection_id,
            "credential_ref": credential_ref,
            "provider_id": provider_id,
            "workspace_id": workspace_id,
            "owner_id": owner_id,
            "reason": reason,
        }, sort_keys=True)
        try:
            with factory() as audit_db:
                record_audit(
                    audit_db, workspace_id, actor_id,
                    "connection.v31.create.compensation_failed",
                    connection_id, "denied", detail,
                )
                audit_db.commit()
        except Exception as exc:
            logger.warning(
                "connection.v31.create.compensation_audit_failed connection_id=%s "
                "provider_id=%s workspace_id=%s owner_id=%s reason=%s error=%s",
                connection_id, provider_id, workspace_id, owner_id, reason, type(exc).__name__,
            )

    def _v31_compensate_create_secret(
        *,
        workspace_id: str,
        actor_id: str,
        connection_id: str,
        credential_ref: str,
        provider_id: str,
        owner_id: str,
        reason: str,
    ) -> None:
        try:
            credential_broker.revoke_secret(
                credential_ref, workspace_id=workspace_id, owner_id=owner_id,
            )
        except Exception as exc:
            _v31_record_create_compensation_failure(
                workspace_id=workspace_id,
                actor_id=actor_id,
                connection_id=connection_id,
                credential_ref=credential_ref,
                provider_id=provider_id,
                owner_id=owner_id,
                reason=f"{reason}:revoke_failed:{type(exc).__name__}",
            )

    @router.post("/workspaces/{workspace_id}/connections/v31")
    def create_v31_connection(workspace_id: str, body: SelfServiceConnectBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if body.project_id:
            project_in_workspace(db, workspace_id, body.project_id)
        conn_id = f"conn_{secrets.token_hex(6)}"
        cred_ref = None
        cred_version = None
        if body.secret is not None:
            try:
                cred_ref = credential_broker.store_secret(
                    workspace_id=workspace_id, owner_id=session.user_id, connection_id=conn_id,
                    provider_id=body.provider_id, plaintext_secret=body.secret.get_secret_value(),
                )
                cred_version = credential_broker.credential_version(
                    cred_ref, workspace_id=workspace_id, owner_id=session.user_id,
                    connection_id=conn_id, provider_id=body.provider_id,
                )
            except ValueError:
                if cred_ref:
                    _v31_compensate_create_secret(
                        workspace_id=workspace_id, actor_id=session.user_id, connection_id=conn_id,
                        credential_ref=cred_ref, provider_id=body.provider_id, owner_id=session.user_id,
                        reason="credential_invalid",
                    )
                raise HTTPException(422, "Credential value is invalid.") from None
            except PermissionError:
                if cred_ref:
                    _v31_compensate_create_secret(
                        workspace_id=workspace_id, actor_id=session.user_id, connection_id=conn_id,
                        credential_ref=cred_ref, provider_id=body.provider_id, owner_id=session.user_id,
                        reason="credential_storage_unavailable",
                    )
                raise HTTPException(409, "Credential storage is unavailable for this connection.") from None
            except Exception:
                if cred_ref:
                    _v31_compensate_create_secret(
                        workspace_id=workspace_id, actor_id=session.user_id, connection_id=conn_id,
                        credential_ref=cred_ref, provider_id=body.provider_id, owner_id=session.user_id,
                        reason="credential_error",
                    )
                raise HTTPException(503, "Credential storage is temporarily unavailable.") from None
        view = SelfServiceConnectionView(
            connection_id=conn_id, provider_id=body.provider_id, display_name=body.display_name,
            owner_id=session.user_id, workspace_id=workspace_id, project_id=body.project_id,
            ownership_scope=body.ownership_scope, route=body.route, auth_strategy=body.auth_strategy,
            credential_ref=cred_ref, credential_version=cred_version,
            status="CONNECTED" if cred_ref else "AUTHENTICATION_REQUIRED",
            health_status="healthy" if cred_ref else "unknown",
            authorized_resources=body.resources,
        )
        try:
            db.add(SelfServiceConnectionRecord(
                id=conn_id, workspace_id=workspace_id, project_id=body.project_id, owner_id=session.user_id,
                provider_id=body.provider_id, ownership_scope=body.ownership_scope, route=body.route,
                credential_ref=cred_ref, status=view.status, revision=1, connection_json=view.model_dump_json(), updated_at=now(),
            ))
            db.flush()
            for res_id in body.resources:
                gid = f"rg_{secrets.token_hex(6)}"
                gview = ResourceGrantView(
                    grant_id=gid, connection_id=conn_id, workspace_id=workspace_id, project_id=body.project_id,
                    actor_id=session.user_id, provider_id=body.provider_id, resource_id=res_id,
                    permitted_operations=(
                        ["gitlab.read", "gitlab.pipeline.inspect", "gitlab.pipeline.triage", "gitlab.pipeline.run"]
                        if body.provider_id == "gitlab"
                        else ["azure_devops.read", "azure.build.inspect", "azure.pipeline.triage", "azure.pipeline.run"]
                        if body.provider_id == "azure_devops"
                        else ["container_registry.read", "container.image.build", "container.image.push"]
                        if body.provider_id == "container_registry"
                        else ["ssh.read", "ssh.connection.verify", "ssh.environment.discover", "ssh.project.inspect", "ssh.file.read", "ssh.service.inspect", "ssh.file.write"]
                        if body.provider_id == "ssh"
                        else [f"{body.provider_id}.read"]
                    ),
                )
                db.add(ResourceGrantRecord(
                    id=gid, connection_id=conn_id, workspace_id=workspace_id, project_id=body.project_id,
                    actor_id=session.user_id, resource_id=res_id, status="ACTIVE", grant_json=gview.model_dump_json(), updated_at=now(),
                ))
            record_audit(db, workspace_id, session.user_id, "connection.v31.create", conn_id, "allowed", f"{body.provider_id}:{body.ownership_scope}")
            db.commit()
        except HTTPException:
            db.rollback()
            if cred_ref:
                _v31_compensate_create_secret(
                    workspace_id=workspace_id, actor_id=session.user_id, connection_id=conn_id,
                    credential_ref=cred_ref, provider_id=body.provider_id, owner_id=session.user_id,
                    reason="persistence_http_error",
                )
            raise
        except Exception:
            db.rollback()
            if cred_ref:
                _v31_compensate_create_secret(
                    workspace_id=workspace_id, actor_id=session.user_id, connection_id=conn_id,
                    credential_ref=cred_ref, provider_id=body.provider_id, owner_id=session.user_id,
                    reason="persistence_failed",
                )
            raise HTTPException(503, "Connection could not be persisted.") from None
        return view.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/connections/v31/compensation/reconcile")
    def reconcile_v31_creation_compensation(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        member = membership(db, session, workspace_id)
        if member.role not in {"owner", "admin"}:
            raise HTTPException(403, "Only workspace owners or admins may reconcile credential compensation.")
        failed_events = db.scalars(
            select(AuditEvent).where(
                AuditEvent.workspace_id == workspace_id,
                AuditEvent.action == "connection.v31.create.compensation_failed",
            ).order_by(AuditEvent.id.asc())
        ).all()
        reconciled_events = db.scalars(
            select(AuditEvent).where(
                AuditEvent.workspace_id == workspace_id,
                AuditEvent.action == "connection.v31.create.compensation_reconciled",
            ).order_by(AuditEvent.id.asc())
        ).all()
        reconciled_connections = set()
        reconciled_refs = set()
        for event in reconciled_events:
            reconciled_connections.add(event.target)
            try:
                detail = json.loads(event.detail)
            except (TypeError, ValueError):
                continue
            if isinstance(detail, dict) and detail.get("credential_ref"):
                reconciled_refs.add((event.target, str(detail.get("credential_ref"))))
        summary = {
            "workspace_id": workspace_id,
            "scanned": 0,
            "already_reconciled": [],
            "revoked": [],
            "already_absent": [],
            "skipped_live_connection": [],
            "failed": [],
            "invalid_metadata": [],
            "counts": {},
        }
        seen_pairs = set()
        for event in failed_events:
            summary["scanned"] += 1
            connection_id = event.target
            try:
                detail = json.loads(event.detail)
            except (TypeError, ValueError):
                detail = None
            if (not isinstance(detail, dict)
                    or detail.get("connection_id") != connection_id
                    or detail.get("workspace_id") != workspace_id
                    or not detail.get("credential_ref")
                    or not detail.get("owner_id")
                    or not detail.get("provider_id")):
                if connection_id not in summary["invalid_metadata"]:
                    summary["invalid_metadata"].append(connection_id)
                continue
            credential_ref = str(detail["credential_ref"])
            owner_id = str(detail["owner_id"])
            pair = (connection_id, credential_ref)
            if pair in reconciled_refs or connection_id in reconciled_connections:
                if connection_id not in summary["already_reconciled"]:
                    summary["already_reconciled"].append(connection_id)
                continue
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if db.get(SelfServiceConnectionRecord, connection_id) is not None:
                if connection_id not in summary["skipped_live_connection"]:
                    summary["skipped_live_connection"].append(connection_id)
                record_audit(
                    db, workspace_id, session.user_id,
                    "connection.v31.create.compensation_reconcile",
                    connection_id, "denied",
                    json.dumps({
                        "connection_id": connection_id,
                        "credential_ref": credential_ref,
                        "provider_id": detail.get("provider_id"),
                        "workspace_id": workspace_id,
                        "owner_id": owner_id,
                        "outcome": "skipped_live_connection",
                    }, sort_keys=True),
                )
                try:
                    db.commit()
                except Exception:
                    db.rollback()
                continue
            try:
                credential_broker.revoke_secret(credential_ref, workspace_id=workspace_id, owner_id=owner_id)
                outcome = "revoked"
            except KeyError:
                outcome = "already_absent"
            except Exception as exc:
                if connection_id not in summary["failed"]:
                    summary["failed"].append(connection_id)
                record_audit(
                    db, workspace_id, session.user_id,
                    "connection.v31.create.compensation_reconcile",
                    connection_id, "denied",
                    json.dumps({
                        "connection_id": connection_id,
                        "credential_ref": credential_ref,
                        "provider_id": detail.get("provider_id"),
                        "workspace_id": workspace_id,
                        "owner_id": owner_id,
                        "outcome": f"failed:{type(exc).__name__}",
                    }, sort_keys=True),
                )
                try:
                    db.commit()
                except Exception:
                    db.rollback()
                continue
            record_audit(
                db, workspace_id, session.user_id,
                "connection.v31.create.compensation_reconciled",
                connection_id, "allowed",
                json.dumps({
                    "connection_id": connection_id,
                    "credential_ref": credential_ref,
                    "provider_id": detail.get("provider_id"),
                    "workspace_id": workspace_id,
                    "owner_id": owner_id,
                    "outcome": outcome,
                }, sort_keys=True),
            )
            try:
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(503, "Compensation reconciliation could not be recorded.") from None
            reconciled_connections.add(connection_id)
            reconciled_refs.add(pair)
            summary[outcome].append(connection_id)
        summary["counts"] = {
            key: len(summary[key])
            for key in (
                "already_reconciled", "revoked", "already_absent",
                "skipped_live_connection", "failed", "invalid_metadata",
            )
        }
        summary["counts"]["scanned"] = summary["scanned"]
        return summary

    @router.post("/workspaces/{workspace_id}/connections/v31/{connection_id}/rotate")
    def rotate_v31_connection(workspace_id: str, connection_id: str, body: CredentialRotateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
        if not row or row.workspace_id != workspace_id:
            raise HTTPException(404, "Connection not found.")
        if row.owner_id != session.user_id:
            raise HTTPException(403, "Only connection owner may rotate credentials.")
        try:
            view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        except ValueError:
            raise HTTPException(409, "Credential state requires reconciliation before rotation.") from None
        if view.auth_strategy == "oauth2_pkce":
            raise HTTPException(409, "Reauthorize this account with its provider in Connectors.")
        if view.auth_strategy not in BROKER_ROTATION_AUTH_STRATEGIES:
            raise HTTPException(409, "Credential rotation is not supported for this authentication strategy.")
        if not row.credential_ref or not view.credential_ref:
            raise HTTPException(409, "Connection has no stored credential reference.")
        if view.status == "REVOKED" or row.status == "REVOKED" or view.health_status == "revoked":
            raise HTTPException(409, "Connection is revoked.")
        if view.revocation_pending:
            raise HTTPException(409, "Connection revocation is pending; retry revocation to completion.")
        if (view.rotation_pending is not None or row.status != "CONNECTED"
                or view.status != "CONNECTED" or view.health_status != "healthy"):
            raise HTTPException(409, "Connection must be connected and healthy before credential rotation.")

        original_json = row.connection_json
        reconcile_outcome = _v31_reconcile_rotation_state(db, row, view, allow_repair=True)
        try:
            current_json = row.connection_json
        except Exception:
            current_json = original_json
        if current_json != original_json:
            try:
                record_audit(
                    db, workspace_id, session.user_id, "connection.v31.credential.reconcile", connection_id,
                    "allowed" if reconcile_outcome in {"repaired_rollback", "repaired_forward", "cleared_revoked"} else "denied",
                    reconcile_outcome,
                )
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(409, "Credential state could not be reconciled.") from None
        if reconcile_outcome in {"repaired_rollback", "repaired_forward"}:
            row = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
            if not row or row.workspace_id != workspace_id:
                raise HTTPException(404, "Connection not found.")
            try:
                view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            except ValueError:
                raise HTTPException(409, "Credential state requires reconciliation before rotation.") from None
        elif reconcile_outcome == "failed_closed":
            raise HTTPException(409, "Credential state requires reconciliation before rotation.")
        elif reconcile_outcome == "reconciliation_required":
            raise HTTPException(409, "Credential version state requires manual reconciliation before rotation.")
        elif reconcile_outcome == "revocation_pending":
            raise HTTPException(409, "Connection revocation is pending; retry revocation to completion.")
        elif reconcile_outcome in {"cleared_revoked", "revoked"}:
            raise HTTPException(409, "Connection is revoked.")

        if view.status == "REVOKED" or row.status == "REVOKED" or view.health_status == "revoked":
            raise HTTPException(409, "Connection is revoked.")
        if view.revocation_pending:
            raise HTTPException(409, "Connection revocation is pending; retry revocation to completion.")
        if view.auth_strategy not in BROKER_ROTATION_AUTH_STRATEGIES:
            raise HTTPException(409, "Credential rotation is not supported for this authentication strategy.")
        if not row.credential_ref or not view.credential_ref:
            raise HTTPException(409, "Connection has no stored credential reference.")
        if (row.status != "CONNECTED" or view.status != "CONNECTED" or view.health_status != "healthy"
                or view.rotation_pending is not None):
            raise HTTPException(409, "Connection must be connected and healthy before credential rotation.")

        explicit_expected = body.expected_version
        if explicit_expected is not None and view.credential_version is not None and explicit_expected != view.credential_version:
            raise HTTPException(409, "Stale credential rotation denied.")
        new_secret_value = body.new_secret.get_secret_value()
        if not new_secret_value.strip():
            raise HTTPException(422, "Credential secret cannot be empty.")

        try:
            broker_current = _v31_broker_credential_version(row, view)
        except Exception as exc:
            logger.warning(
                "v31.credential.rotate_unavailable workspace_id=%s connection_id=%s "
                "outcome=failed_closed error_class=%s",
                workspace_id, connection_id, type(exc).__name__,
            )
            degraded = _v31_mark_rotation_degraded(db, row, view, keep_pending=False)
            if degraded:
                try:
                    record_audit(db, workspace_id, session.user_id, "connection.v31.rotate", connection_id, "denied",
                                 "credential_unavailable")
                    db.commit()
                except Exception:
                    db.rollback()
            raise HTTPException(409, "Credential is unavailable for rotation.") from None
        if explicit_expected is not None and explicit_expected != broker_current:
            raise HTTPException(409, "Stale credential rotation denied.")
        expected = explicit_expected if explicit_expected is not None else (
            view.credential_version if view.credential_version is not None else broker_current
        )
        if broker_current != expected:
            degraded = _v31_mark_rotation_degraded(db, row, view, keep_pending=False)
            if degraded:
                try:
                    record_audit(db, workspace_id, session.user_id, "connection.v31.rotate", connection_id, "denied",
                                 "version_mismatch")
                    db.commit()
                except Exception:
                    db.rollback()
            raise HTTPException(409, "Credential version mismatch requires reconciliation.")

        observed_revision = row.revision
        observed_status = row.status
        previous_status = view.status
        previous_health_status = view.health_status
        credential_ref = row.credential_ref
        rotation_id = secrets.token_hex(16)
        pending_view = view.model_copy(deep=True)
        pending_view.rotation_pending = CredentialRotationPending(
            expected_version=expected,
            previous_status=previous_status,
            previous_health_status=previous_health_status,
            rotation_id=rotation_id,
        )
        pending_view.status = "DEGRADED"
        pending_view.health_status = "degraded"
        pending_view.revision = observed_revision + 1
        try:
            pending_ok = _v31_cas_connection(
                db,
                connection_id=connection_id,
                workspace_id=workspace_id,
                expected_revision=observed_revision,
                expected_status=observed_status,
                new_status="DEGRADED",
                connection_json=pending_view.model_dump_json(),
                row=row,
            )
        except Exception:
            db.rollback()
            raise HTTPException(503, "Credential rotation could not be started.") from None
        if not pending_ok:
            raise HTTPException(409, "Credential rotation conflicted with another update.")
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise HTTPException(503, "Credential rotation could not be started.") from None
        pending_revision = observed_revision + 1
        view = pending_view

        broker_ver = None
        broker_failure = None
        try:
            broker_ver = credential_broker.rotate_secret(
                credential_ref, workspace_id=workspace_id, owner_id=session.user_id,
                connection_id=connection_id, new_plaintext_secret=new_secret_value,
                expected_version=expected,
            )
        except PermissionError:
            broker_failure = "conflict"
        except (ValueError, KeyError):
            broker_failure = "invalid"
        except Exception:
            broker_failure = "unavailable"
        if broker_failure is not None:
            broker_unchanged = False
            try:
                broker_unchanged = _v31_broker_credential_version(row, view) == expected
            except Exception:
                broker_unchanged = False
            if broker_unchanged:
                restored = _v31_restore_pre_rotation(
                    connection_id=connection_id,
                    workspace_id=workspace_id,
                    expected_version=expected,
                    pending_revision=pending_revision,
                    rotation_id=rotation_id,
                    previous_status=previous_status,
                    previous_health_status=previous_health_status,
                    actor_id=session.user_id,
                )
                if not restored:
                    _v31_record_compensation_failure(
                        db,
                        workspace_id=workspace_id,
                        actor_id=session.user_id,
                        connection_id=connection_id,
                        rotation_id=rotation_id,
                        broker_failure=broker_failure,
                    )
            if broker_failure == "invalid":
                raise HTTPException(422, "Credential rotation input is invalid.")
            if broker_failure == "unavailable":
                raise HTTPException(503, "Credential rotation is temporarily unavailable.")
            raise HTTPException(409, "Credential rotation denied.")
        if not isinstance(broker_ver, int) or broker_ver != expected + 1:
            raise HTTPException(409, "Credential rotation returned an invalid version.")

        final_revision = None
        try:
            try:
                db.rollback()
            except Exception:
                pass
            current = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
            if current is None or current.workspace_id != workspace_id:
                raise HTTPException(409, "Credential state changed before rotation could be finalized.")
            try:
                current_view = SelfServiceConnectionView.model_validate_json(current.connection_json)
            except ValueError:
                raise HTTPException(409, "Credential state changed before rotation could be finalized.") from None
            current_pending = current_view.rotation_pending
            if (current.revision != pending_revision or current.status != "DEGRADED"
                    or current_pending is None or not current_pending.rotation_id
                    or current_pending.rotation_id != rotation_id
                    or current_pending.expected_version != expected):
                db.rollback()
                raise HTTPException(409, "Credential state changed before rotation could be finalized.")
            try:
                verified_broker_version = _v31_broker_credential_version(current, current_view)
            except Exception:
                db.rollback()
                raise HTTPException(503, "Credential rotation version could not be verified; reconciliation is required.") from None
            if verified_broker_version != broker_ver or verified_broker_version != expected + 1:
                db.rollback()
                raise HTTPException(409, "Credential rotation version could not be verified.")
            final_view = current_view.model_copy(deep=True)
            final_view.revision = pending_revision + 1
            final_view.credential_version = verified_broker_version
            final_view.status = "CONNECTED"
            final_view.health_status = "healthy"
            final_view.rotation_pending = None
            cas_ok = _v31_cas_connection(
                db,
                connection_id=connection_id,
                workspace_id=workspace_id,
                expected_revision=pending_revision,
                expected_status="DEGRADED",
                new_status="CONNECTED",
                connection_json=final_view.model_dump_json(),
                row=current,
            )
            if not cas_ok:
                raise HTTPException(409, "Credential state changed before rotation could be finalized.")
            record_audit(db, workspace_id, session.user_id, "connection.v31.rotate", connection_id, "allowed", f"ver={broker_ver}")
            db.commit()
            final_revision = pending_revision + 1
        except HTTPException:
            try:
                db.rollback()
            except Exception:
                pass
            raise
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            recovered_revision = _v31_reconcile_after_final_commit_failure(
                connection_id,
                workspace_id=workspace_id,
                actor_id=session.user_id,
                expected_version=expected,
                broker_version=broker_ver,
                rotation_id=rotation_id,
                pending_revision=pending_revision,
            )
            if recovered_revision is None:
                raise HTTPException(503, "Credential rotation completed but could not be recorded; reconciliation is required.") from None
            final_revision = recovered_revision
        return {
            "connection_id": connection_id,
            "secret_version": broker_ver,
            "credential_version": broker_ver,
            "revision": final_revision,
        }

    @router.post("/workspaces/{workspace_id}/connections/v31/{connection_id}/revoke")
    def revoke_v31_connection(workspace_id: str, connection_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        actor_id = session.user_id

        def _record_revoke_audit(decision: str, detail: str) -> None:
            try:
                with factory() as audit_db:
                    record_audit(
                        audit_db, workspace_id, actor_id, "connection.v31.revoke",
                        connection_id, decision, detail,
                    )
                    audit_db.commit()
            except Exception as exc:
                logger.warning(
                    "connection.v31.revoke.audit_failed connection_id=%s decision=%s detail=%s error=%s",
                    connection_id, decision, detail, type(exc).__name__,
                )

        def _ensure_grants_revoked() -> None:
            db.execute(update(ResourceGrantRecord).where(
                ResourceGrantRecord.connection_id == connection_id
            ).values(status="REVOKED", updated_at=now()))

        def _upstream_composio_revoke(old_cred_ref: str) -> str:
            upstream_status = "not_applicable"
            if old_cred_ref:
                from foundation.v3.composio_adapter import (
                    ComposioUnavailable,
                )
                mgr = get_app_composio_session_manager(app.state)
                removed = mgr.invalidate(workspace_id=workspace_id, connected_account_id=old_cred_ref)
                get_app_managed_metrics(app.state).increment(
                    "mercurivops_managed_session_evictions_total",
                    amount=removed, reason="connection_revoke",
                )
                try:
                    adapter = create_composio_adapter_for_app(
                        app.state,
                        session_manager=mgr,
                        metrics=get_app_managed_metrics(app.state),
                    )
                    up_res = adapter.disconnect_account(
                        workspace_id=workspace_id,
                        user_id=actor_id,
                        connected_account_id=old_cred_ref,
                    )
                    upstream_status = str(up_res.get("status") or "revoked")
                    record_audit(
                        db, workspace_id, actor_id, "connection.v31.upstream_revoke",
                        connection_id, "allowed", upstream_status,
                    )
                except ComposioUnavailable:
                    upstream_status = "unavailable"
                    record_audit(
                        db, workspace_id, actor_id, "connection.v31.upstream_revoke",
                        connection_id, "unavailable", "upstream_unavailable",
                    )
                except ComposioDenied:
                    upstream_status = "unavailable"
                    get_app_managed_metrics(app.state).emit_alert(
                        "managed_upstream_revoke_denied",
                        severity="warning",
                        detail="Upstream revocation skipped due to execution configuration.",
                        mode=effective_execution_mode_label(),
                    )
                    record_audit(
                        db, workspace_id, actor_id, "connection.v31.upstream_revoke",
                        connection_id, "unavailable", "upstream_blocked_configuration",
                    )
                db.commit()
            return upstream_status

        def _is_revoked_state(row, view) -> bool:
            return (
                row.status == "REVOKED"
                or view.status == "REVOKED"
                or view.health_status == "revoked"
            )

        def _idempotent_revoked_response(*, composio_old_cred_ref: str | None = None) -> dict[str, str]:
            try:
                _ensure_grants_revoked()
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(503, "Connection revocation state could not be verified.") from None
            upstream_status = "not_applicable"
            if composio_old_cred_ref is not None:
                upstream_status = _upstream_composio_revoke(composio_old_cred_ref)
            return {
                "connection_id": connection_id,
                "status": "REVOKED",
                "upstream_revocation": upstream_status,
            }

        probe = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
        if not probe or probe.workspace_id != workspace_id:
            raise HTTPException(404, "Connection not found.")
        if probe.owner_id != actor_id:
            db.rollback()
            raise HTTPException(403, "Only connection owner may revoke personal or owned connections.")
        try:
            probe_view = SelfServiceConnectionView.model_validate_json(probe.connection_json)
        except ValueError:
            db.rollback()
            raise HTTPException(409, "Connection state could not be revoked safely.") from None
        try:
            db.rollback()
        except Exception:
            pass

        if probe_view.auth_strategy == "composio_managed":
            composio_revoked = False
            old_cred_ref = probe.credential_ref
            for _attempt in range(3):
                try:
                    db.rollback()
                except Exception:
                    pass
                row = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
                if not row or row.workspace_id != workspace_id:
                    raise HTTPException(404, "Connection not found.")
                if row.owner_id != actor_id:
                    db.rollback()
                    raise HTTPException(403, "Only connection owner may revoke personal or owned connections.")
                try:
                    view = SelfServiceConnectionView.model_validate_json(row.connection_json)
                except ValueError:
                    db.rollback()
                    raise HTTPException(409, "Connection state could not be revoked safely.") from None
                old_cred_ref = row.credential_ref
                if _is_revoked_state(row, view):
                    db.rollback()
                    return _idempotent_revoked_response(composio_old_cred_ref=old_cred_ref or "")
                revoke_view = view.model_copy(deep=True)
                revoke_view.credential_ref = ""
                revoke_view.status = "REVOKED"
                revoke_view.health_status = "revoked"
                revoke_view.rotation_pending = None
                revoke_view.revocation_pending = False
                revoke_view.revision = row.revision + 1
                try:
                    ok = _v31_cas_connection(
                        db,
                        connection_id=connection_id,
                        workspace_id=workspace_id,
                        expected_revision=row.revision,
                        expected_status=row.status,
                        new_status="REVOKED",
                        connection_json=revoke_view.model_dump_json(),
                        row=row,
                        extra_columns={"credential_ref": ""},
                    )
                except Exception:
                    db.rollback()
                    raise HTTPException(503, "Connection could not be revoked safely.") from None
                if not ok:
                    continue
                try:
                    _ensure_grants_revoked()
                    record_audit(
                        db, workspace_id, actor_id, "connection.v31.revoke",
                        connection_id, "allowed", "revoked",
                    )
                    db.commit()
                except Exception:
                    db.rollback()
                    raise HTTPException(503, "Connection could not be revoked safely.") from None
                composio_revoked = True
                break
            if not composio_revoked:
                _record_revoke_audit("denied", "revocation_finalize_conflict")
                raise HTTPException(409, "Connection state changed during revocation; retry.")
            upstream_status = _upstream_composio_revoke(old_cred_ref or "")
            return {
                "connection_id": connection_id,
                "status": "REVOKED",
                "upstream_revocation": upstream_status,
            }

        credential_ref = None
        pending_ready = False
        for _attempt in range(3):
            try:
                db.rollback()
            except Exception:
                pass
            row = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
            if not row or row.workspace_id != workspace_id:
                raise HTTPException(404, "Connection not found.")
            if row.owner_id != actor_id:
                db.rollback()
                raise HTTPException(403, "Only connection owner may revoke personal or owned connections.")
            try:
                view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            except ValueError:
                db.rollback()
                raise HTTPException(409, "Connection state could not be revoked safely.") from None
            if _is_revoked_state(row, view):
                db.rollback()
                return _idempotent_revoked_response()
            credential_ref = row.credential_ref
            canonical_pending = (
                view.revocation_pending is True
                and row.status == "DEGRADED"
                and view.status == "DEGRADED"
                and view.health_status == "degraded"
                and view.rotation_pending is None
                and view.revision == row.revision
            )
            if canonical_pending:
                pending_ready = True
                break
            pending_view = view.model_copy(deep=True)
            pending_view.status = "DEGRADED"
            pending_view.health_status = "degraded"
            pending_view.rotation_pending = None
            pending_view.revocation_pending = True
            pending_view.revision = row.revision + 1
            try:
                ok = _v31_cas_connection(
                    db,
                    connection_id=connection_id,
                    workspace_id=workspace_id,
                    expected_revision=row.revision,
                    expected_status=row.status,
                    new_status="DEGRADED",
                    connection_json=pending_view.model_dump_json(),
                    row=row,
                )
            except Exception:
                db.rollback()
                raise HTTPException(503, "Connection revocation could not be started.") from None
            if not ok:
                continue
            try:
                db.commit()
            except Exception:
                db.rollback()
                raise HTTPException(503, "Connection revocation could not be started.") from None
            pending_ready = True
            break
        if not pending_ready:
            raise HTTPException(409, "Connection state changed during revocation; retry.")
        try:
            db.rollback()
        except Exception:
            pass

        if credential_ref:
            try:
                credential_broker.revoke_secret(
                    credential_ref, workspace_id=workspace_id, owner_id=actor_id,
                )
            except KeyError:
                pass
            except PermissionError:
                _record_revoke_audit("denied", "revocation_unconfirmed:permission")
                raise HTTPException(
                    409,
                    "Connection credential revocation was not confirmed; revocation remains pending.",
                ) from None
            except Exception as exc:
                _record_revoke_audit("denied", f"revocation_unconfirmed:{type(exc).__name__}")
                raise HTTPException(
                    503,
                    "Connection credential revocation was not confirmed; revocation remains pending.",
                ) from None

        final_status = 409
        for _attempt in range(3):
            try:
                db.rollback()
            except Exception:
                pass
            current = _v31_connection_row_for_update(db, connection_id, workspace_id=workspace_id)
            if not current or current.workspace_id != workspace_id:
                db.rollback()
                final_status = 409
                break
            if current.owner_id != actor_id:
                db.rollback()
                raise HTTPException(403, "Only connection owner may revoke personal or owned connections.")
            try:
                current_view = SelfServiceConnectionView.model_validate_json(current.connection_json)
            except ValueError:
                db.rollback()
                final_status = 409
                continue
            if _is_revoked_state(current, current_view):
                return _idempotent_revoked_response()
            if not (
                current.status == "DEGRADED"
                and current_view.status == "DEGRADED"
                and current_view.health_status == "degraded"
                and current_view.revocation_pending is True
                and current_view.rotation_pending is None
                and current_view.revision == current.revision
            ):
                db.rollback()
                final_status = 409
                continue
            final_view = current_view.model_copy(deep=True)
            final_view.status = "REVOKED"
            final_view.health_status = "revoked"
            final_view.rotation_pending = None
            final_view.revocation_pending = False
            final_view.revision = current.revision + 1
            try:
                cas_ok = _v31_cas_connection(
                    db,
                    connection_id=connection_id,
                    workspace_id=workspace_id,
                    expected_revision=current.revision,
                    expected_status=current.status,
                    new_status="REVOKED",
                    connection_json=final_view.model_dump_json(),
                    row=current,
                )
            except Exception:
                db.rollback()
                final_status = 503
                continue
            if not cas_ok:
                final_status = 409
                continue
            try:
                _ensure_grants_revoked()
                record_audit(
                    db, workspace_id, actor_id, "connection.v31.revoke",
                    connection_id, "allowed", "revoked",
                )
                db.commit()
            except Exception:
                db.rollback()
                final_status = 503
                continue
            return {
                "connection_id": connection_id,
                "status": "REVOKED",
                "upstream_revocation": "not_applicable",
            }
        _record_revoke_audit("denied", "revocation_finalize_conflict")
        raise HTTPException(
            final_status,
            "Connection revocation could not be finalized; revocation remains pending. Retry.",
        )

    class ConnectionShareBody(BaseModel):
        subject_scope: Literal["USER", "PROJECT", "ORGANIZATION"] = "USER"
        grantee_user_id: str | None = None
        project_id: str | None = None
        resource_id: str = Field(min_length=1, max_length=512)
        permitted_operations: list[str] = Field(min_length=1)
        expires_at: int | None = None

    def _owner_active_source_grant(db, row, resource_id):
        rows = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == row.id,
            ResourceGrantRecord.workspace_id == row.workspace_id,
            ResourceGrantRecord.actor_id == row.owner_id,
            ResourceGrantRecord.resource_id == resource_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).order_by(ResourceGrantRecord.updated_at.desc())).all()
        ts = now()
        for gr in rows:
            grant = ResourceGrantView.model_validate_json(gr.grant_json)
            if (grant.status == "ACTIVE" and grant.actor_id == row.owner_id
                    and grant.resource_id == resource_id
                    and (grant.expires_at is None or ts < grant.expires_at)):
                return grant
        return None

    @router.post("/workspaces/{workspace_id}/connections/v31/{connection_id}/share")
    def share_v31_connection(workspace_id: str, connection_id: str, body: ConnectionShareBody,
                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = db.get(SelfServiceConnectionRecord, connection_id)
        if not row or row.workspace_id != workspace_id:
            raise HTTPException(404, "Connection not found.")
        if row.owner_id != session.user_id:
            raise HTTPException(403, "Only the connection owner may share it.")
        if row.status != "CONNECTED":
            raise HTTPException(409, "Only a connected account can be shared.")
        target_project_id = body.project_id if body.project_id is not None else row.project_id
        if body.subject_scope == "USER":
            if not body.grantee_user_id or current_membership(db, body.grantee_user_id, workspace_id) is None:
                raise HTTPException(404, "Grantee is not a workspace member.")
            grant_actor_id = body.grantee_user_id
        elif body.subject_scope == "PROJECT":
            if not target_project_id:
                raise HTTPException(422, "Select a project for project-scoped sharing.")
            grant_actor_id = f"project:{target_project_id}"
        else:
            target_project_id = None
            grant_actor_id = f"workspace:{workspace_id}"
        if target_project_id is not None:
            project_in_workspace(db, workspace_id, target_project_id)
        source = _owner_active_source_grant(db, row, body.resource_id)
        if source is None:
            raise HTTPException(409, "No active owner grant exists for this resource.")
        if source.project_id is not None and target_project_id != source.project_id:
            raise HTTPException(403, "Sharing cannot exceed the source project scope.")
        requested_operations = sorted(set(body.permitted_operations))
        if not set(requested_operations) <= set(source.permitted_operations):
            raise HTTPException(403, "Requested operations exceed the owner active grant.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        desired_scope = view.ownership_scope
        if body.subject_scope == "ORGANIZATION" or (target_project_id is not None and target_project_id != row.project_id):
            desired_scope = "ORGANIZATION"
        elif desired_scope == "PERSONAL":
            desired_scope = "PROJECT"
        if desired_scope != view.ownership_scope:
            row.ownership_scope = desired_scope
            row.revision += 1
            row.updated_at = now()
            view.ownership_scope = desired_scope
            view.revision = row.revision
            row.connection_json = view.model_dump_json()
        share_id = "rgs_" + digest(
            f"{connection_id}:{body.subject_scope}:{grant_actor_id}:{target_project_id}:{body.resource_id}:"
            f"{','.join(requested_operations)}:{body.expires_at}"
        )[:32]
        existing = db.get(ResourceGrantRecord, share_id, populate_existing=True)
        if existing is not None:
            existing_grant = ResourceGrantView.model_validate_json(existing.grant_json)
            if existing.status == "ACTIVE":
                db.commit()
                return existing_grant.model_dump(mode="json")
            raise HTTPException(409, "A revoked share cannot be recreated; create a new grant.")
        grant = ResourceGrantView(
            grant_id=share_id, connection_id=connection_id, workspace_id=workspace_id,
            project_id=target_project_id, organization_id=view.organization_id,
            actor_id=grant_actor_id, provider_id=row.provider_id, resource_id=body.resource_id,
            resource_label=source.resource_label,
            permitted_operations=requested_operations, expires_at=min(
                value for value in (body.expires_at, source.expires_at) if value is not None
            ) if source.expires_at is not None or body.expires_at is not None else None,
            granted_by=session.user_id, source_grant_id=source.grant_id, subject_scope=body.subject_scope,
        )
        db.add(ResourceGrantRecord(
            id=share_id, connection_id=connection_id, workspace_id=workspace_id,
            project_id=target_project_id, actor_id=grant_actor_id, resource_id=body.resource_id,
            status="ACTIVE", grant_json=grant.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "connection.v31.share", share_id, "allowed",
                     f"{grant_actor_id}:{view.ownership_scope}:{body.resource_id}")
        db.commit()
        return grant.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/connections/v31/{connection_id}/shares")
    def list_v31_shares(workspace_id: str, connection_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = db.get(SelfServiceConnectionRecord, connection_id)
        if not row or row.workspace_id != workspace_id:
            raise HTTPException(404, "Connection not found.")
        if row.owner_id != session.user_id:
            raise HTTPException(403, "Only the connection owner may review shares.")
        rows = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.workspace_id == workspace_id,
        ).order_by(ResourceGrantRecord.updated_at.desc())).all()
        return {"shares": [json.loads(r.grant_json) for r in rows]}

    @router.post("/workspaces/{workspace_id}/connections/v31/{connection_id}/shares/{grant_id}/revoke")
    def revoke_v31_share(workspace_id: str, connection_id: str, grant_id: str,
                         session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = db.get(SelfServiceConnectionRecord, connection_id)
        if not row or row.workspace_id != workspace_id:
            raise HTTPException(404, "Connection not found.")
        if row.owner_id != session.user_id:
            raise HTTPException(403, "Only the connection owner may revoke shares.")
        grant_row = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if (grant_row is None or grant_row.connection_id != connection_id
                or grant_row.workspace_id != workspace_id):
            raise HTTPException(404, "Share not found.")
        grant = ResourceGrantView.model_validate_json(grant_row.grant_json)
        if grant.granted_by != session.user_id:
            raise HTTPException(404, "Share not found.")
        if grant_row.status == "ACTIVE":
            grant.status = "REVOKED"
            grant.revision += 1
            grant_row.status = "REVOKED"
            grant_row.grant_json = grant.model_dump_json()
            grant_row.updated_at = now()
            record_audit(db, workspace_id, session.user_id, "connection.v31.share.revoke", grant_id,
                         "allowed", grant.resource_id)
            db.commit()
            removed = get_app_composio_session_manager(app.state).invalidate(
                workspace_id=workspace_id,
                connected_account_id=row.credential_ref or None,
            )
            get_app_managed_metrics(app.state).increment(
                "mercurivops_managed_session_evictions_total",
                amount=removed, reason="share_revoke",
            )
        return grant.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/connections/v31/mcp")
    def list_custom_mcp_servers(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(CustomMcpServerRecord).where(CustomMcpServerRecord.workspace_id == workspace_id, CustomMcpServerRecord.owner_id == session.user_id).order_by(CustomMcpServerRecord.updated_at.desc())).all()
        return {"servers": [json.loads(r.server_json) for r in rows]}

    @router.post("/workspaces/{workspace_id}/connections/v31/mcp")
    def onboard_custom_mcp_server(workspace_id: str, body: CustomMcpCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        if body.project_id:
            project_in_workspace(db, workspace_id, body.project_id)
        sid = f"mcp_{secrets.token_hex(6)}"
        # Discovered tools enter quarantine (REVIEW_REQUIRED), never EXECUTABLE
        view = CustomMcpServerView(
            server_id=sid, workspace_id=workspace_id, project_id=body.project_id, owner_id=session.user_id,
            name=body.name, transport=body.transport, endpoint_or_command=body.endpoint_or_command,
            ownership_scope=body.ownership_scope, status="REVIEW_REQUIRED", discovered_tools=body.discovered_tools,
            granted_tools=[],
        )
        db.add(CustomMcpServerRecord(
            id=sid, workspace_id=workspace_id, project_id=body.project_id, owner_id=session.user_id,
            name=body.name, status=view.status, server_json=view.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "mcp.custom.onboard", sid, "allowed", "REVIEW_REQUIRED")
        db.commit()
        return view.model_dump(mode="json")

    def _resolve_working_memory_scope(db, session, workspace_id, project_id=None, repository_id=None,
                                      conversation_id=None, thread_id="default"):
        if conversation_id:
            conversation = owned_conversation(db, session, workspace_id, conversation_id)
            if not project_id and not repository_id:
                project_id = conversation.project_id
                repository_id = conversation.repository_id
        if project_id:
            project_in_workspace(db, workspace_id, project_id)
        if repository_id:
            repo_row = db.get(Repository, repository_id)
            if (repo_row is None or repo_row.workspace_id != workspace_id
                    or (repo_row.connected_by and repo_row.connected_by != session.user_id)):
                raise HTTPException(404, "Repository not found.")
        scope = _working_memory_scope(project_id, repository_id)
        return {
            "project_id": project_id,
            "repository_id": repository_id,
            "conversation_id": conversation_id,
            "thread_id": str(conversation_id or thread_id or "default"),
            "scope": scope,
        }

    def _working_memory_query(db, session, workspace_id, resolved):
        return db.scalars(
            select(WorkingMemoryRecord).where(
                WorkingMemoryRecord.workspace_id == workspace_id,
                WorkingMemoryRecord.project_id == resolved["scope"],
                WorkingMemoryRecord.thread_id == resolved["thread_id"],
                WorkingMemoryRecord.user_id == session.user_id,
            ).order_by(WorkingMemoryRecord.updated_at.desc())
        )

    def _working_memory_view(row, resolved):
        if row is None:
            return {
                "memory_id": None, "entries": [], "authoritative": False,
                "scope": resolved["scope"], "thread_id": resolved["thread_id"],
            }
        try:
            parsed = json.loads(row.memory_json)
        except Exception:
            parsed = None
        view = chat_contract.sanitize_payload(parsed) if isinstance(parsed, dict) else {}
        view.setdefault("memory_id", row.id)
        view.setdefault("entries", [])
        view["authoritative"] = False
        view["scope"] = resolved["scope"]
        view["thread_id"] = resolved["thread_id"]
        if row.conversation_id:
            view["conversation_id"] = row.conversation_id
        if row.repository_id:
            view["repository_id"] = row.repository_id
        return view

    def _upsert_working_memory(db, session, workspace_id, resolved, body):
        if body.evidence_ref and not github.safe_text(str(body.evidence_ref)):
            raise HTTPException(422, "Evidence reference contains credential-like text.")
        row = _working_memory_query(db, session, workspace_id, resolved).first()
        mem = None
        if row is not None:
            try:
                mem = AgentWorkingMemory.model_validate_json(row.memory_json)
            except Exception:
                mem = None
        if mem is None:
            mem = AgentWorkingMemory(
                memory_id=f"mem_{secrets.token_hex(6)}",
                workspace_id=workspace_id,
                project_id=resolved["scope"],
                conversation_id=resolved["conversation_id"],
                thread_id=resolved["thread_id"],
            )
        try:
            mem.add_or_update(kind=body.kind, content=body.content, note_id=body.note_id,
                              evidence_ref=body.evidence_ref)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if row is None:
            db.add(WorkingMemoryRecord(
                id=mem.memory_id,
                workspace_id=workspace_id,
                project_id=resolved["scope"],
                conversation_id=resolved["conversation_id"],
                repository_id=resolved["repository_id"],
                user_id=session.user_id,
                thread_id=resolved["thread_id"],
                revision=mem.revision,
                memory_json=mem.model_dump_json(),
                updated_at=now(),
            ))
        else:
            row.revision = mem.revision
            row.memory_json = mem.model_dump_json()
            if resolved["conversation_id"]:
                row.conversation_id = resolved["conversation_id"]
            if resolved["repository_id"]:
                row.repository_id = resolved["repository_id"]
            row.updated_at = now()
        db.commit()
        return mem, resolved

    def _cleared_working_memory(db, session, workspace_id, resolved):
        outcome = db.execute(
            delete(WorkingMemoryRecord).where(
                WorkingMemoryRecord.workspace_id == workspace_id,
                WorkingMemoryRecord.project_id == resolved["scope"],
                WorkingMemoryRecord.thread_id == resolved["thread_id"],
                WorkingMemoryRecord.user_id == session.user_id,
            )
        )
        record_audit(
            db, workspace_id, session.user_id, "working_memory.clear",
            resolved["scope"], "allowed", f"thread={resolved['thread_id']} cleared={outcome.rowcount}",
            conversation_id=resolved["conversation_id"],
        )
        db.commit()
        return {
            "cleared": max(0, int(outcome.rowcount or 0)),
            "scope": resolved["scope"],
            "thread_id": resolved["thread_id"],
            "entries": [],
            "authoritative": False,
        }

    @router.get("/workspaces/{workspace_id}/working-memory")
    def get_workspace_working_memory(workspace_id: str, project_id: str | None = None,
                                     repository_id: str | None = None, conversation_id: str | None = None,
                                     thread_id: str = "default", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, project_id, repository_id, conversation_id, thread_id,
        )
        row = _working_memory_query(db, session, workspace_id, resolved).first()
        return _working_memory_view(row, resolved)

    @router.post("/workspaces/{workspace_id}/working-memory")
    def upsert_workspace_working_memory(workspace_id: str, body: WorkingMemoryWriteBody,
                                        session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, body.project_id, body.repository_id, body.conversation_id, body.thread_id,
        )
        mem, resolved = _upsert_working_memory(db, session, workspace_id, resolved, body)
        view = mem.model_dump(mode="json")
        view.update(scope=resolved["scope"], thread_id=resolved["thread_id"])
        return view

    @router.delete("/workspaces/{workspace_id}/working-memory")
    def clear_workspace_working_memory(workspace_id: str, project_id: str | None = None,
                                       repository_id: str | None = None, conversation_id: str | None = None,
                                       thread_id: str = "default", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, project_id, repository_id, conversation_id, thread_id,
        )
        return _cleared_working_memory(db, session, workspace_id, resolved)

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/working-memory")
    def get_working_memory(workspace_id: str, project_id: str, thread_id: str = "default",
                           conversation_id: str | None = None, repository_id: str | None = None,
                           session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, project_id, repository_id, conversation_id, thread_id,
        )
        row = _working_memory_query(db, session, workspace_id, resolved).first()
        return _working_memory_view(row, resolved)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/working-memory")
    def upsert_working_memory(workspace_id: str, project_id: str, body: WorkingMemoryWriteBody,
                              session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, project_id, body.repository_id, body.conversation_id, body.thread_id,
        )
        mem, resolved = _upsert_working_memory(db, session, workspace_id, resolved, body)
        view = mem.model_dump(mode="json")
        view.update(scope=resolved["scope"], thread_id=resolved["thread_id"])
        return view

    @router.delete("/workspaces/{workspace_id}/projects/{project_id}/working-memory")
    def clear_working_memory(workspace_id: str, project_id: str, thread_id: str = "default",
                             conversation_id: str | None = None, repository_id: str | None = None,
                             session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        resolved = _resolve_working_memory_scope(
            db, session, workspace_id, project_id, repository_id, conversation_id, thread_id,
        )
        return _cleared_working_memory(db, session, workspace_id, resolved)

    class GitLabProposalCreateBody(BaseModel):
        instance_url: str = "https://gitlab.example.test"
        project_path: str = "acme/platform-api"
        ref: str = "main"
        variables: dict[str, str] = Field(default_factory=dict)

    class GitLabExecuteBody(BaseModel):
        operation_id: str = Field(default="op_gl_default", min_length=4, max_length=80)

    class AzureProposalCreateBody(BaseModel):
        org_url: str = "https://dev.azure.com/acme-org"
        az_project: str = "CorePlatform"
        pipeline_id: int = 12
        branch_ref: str = "refs/heads/main"
        parameters: dict[str, str] = Field(default_factory=dict)

    class AzureExecuteBody(BaseModel):
        operation_id: str = Field(default="op_az_default", min_length=4, max_length=80)

    class ReconcileOperationBody(BaseModel):
        provider: Literal["jenkins", "github", "gitlab", "azure_devops", "container", "tool_install", "ssh", "iac"]
        proposal_id: str
        target_ref: str = "main"

    def _gitlab_engine_for(
        db,
        workspace_id: str,
        project_id: str,
        *,
        actor_id: str | None = None,
        actor_role: str = "owner",
        operation_id: str = "gitlab.pipeline.run",
    ) -> tuple[GitLabExecutionEngine, str]:
        ctrl = workspace_control(db, workspace_id)
        v31_res = _resolve_v31_provider_credentials(
            db,
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_role=actor_role,
            provider_id="gitlab",
            project_id=project_id,
            operation_id=operation_id,
            kill_switch_state=ctrl["kill_switch_state"],
        )
        harness = getattr(app.state, "gitlab_harness", None)
        if harness is not None:
            if harness.revoked:
                raise HTTPException(403, "GitLab connection or grant is revoked.")
            eng = getattr(app.state, "gitlab_engine", None)
            if eng is None:
                client = LiveGitLabHttpClient(
                    instance_url=harness.instance_url,
                    token=harness.expected_token,
                    transport=harness,
                    allow_insecure_test_transport=True,
                )
                eng = GitLabExecutionEngine(client)
                app.state.gitlab_engine = eng
            return eng, harness.project_path
        if v31_res is not None:
            conn_view, secret = v31_res
            instance_url = conn_view.endpoints[0] if conn_view.endpoints else "https://gitlab.com"
            return GitLabExecutionEngine(LiveGitLabHttpClient(instance_url=instance_url, token=secret)), "acme/platform-api"
        raise HTTPException(409, "No authorized GitLab CI/CD connection is configured for this workspace.")

    def _azure_engine_for(
        db,
        workspace_id: str,
        project_id: str,
        *,
        actor_id: str | None = None,
        actor_role: str = "owner",
        operation_id: str = "azure.pipeline.run",
    ) -> tuple[AzureDevOpsExecutionEngine, str]:
        ctrl = workspace_control(db, workspace_id)
        v31_res = _resolve_v31_provider_credentials(
            db,
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_role=actor_role,
            provider_id="azure_devops",
            project_id=project_id,
            operation_id=operation_id,
            kill_switch_state=ctrl["kill_switch_state"],
        )
        harness = getattr(app.state, "azure_harness", None)
        if harness is not None:
            if harness.revoked:
                raise HTTPException(403, "Azure DevOps connection or grant is revoked.")
            eng = getattr(app.state, "azure_engine", None)
            if eng is None:
                client = LiveAzureDevOpsHttpClient(
                    org_url=harness.org_url,
                    pat_or_token=harness.expected_pat,
                    transport=harness,
                    allow_insecure_test_transport=True,
                )
                eng = AzureDevOpsExecutionEngine(client)
                app.state.azure_engine = eng
            return eng, harness.az_project
        if v31_res is not None:
            conn_view, secret = v31_res
            org_url = conn_view.endpoints[0] if conn_view.endpoints else "https://dev.azure.com/org"
            return AzureDevOpsExecutionEngine(LiveAzureDevOpsHttpClient(org_url=org_url, pat_or_token=secret)), "CorePlatform"
        raise HTTPException(409, "No authorized Azure DevOps connection is configured for this workspace.")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/gitlab/status")
    def gitlab_project_status(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "gitlab_harness", None)
        if harness is None:
            v31_row = db.scalars(
                select(SelfServiceConnectionRecord).where(
                    SelfServiceConnectionRecord.workspace_id == workspace_id,
                    SelfServiceConnectionRecord.provider_id == "gitlab",
                )
            ).first()
            return {"connected": bool(v31_row and v31_row.status != "REVOKED"), "mode": "live_not_configured" if not v31_row else "v31_broker", "pipelines": []}
        eng, default_path = _gitlab_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="gitlab.read")
        pipelines = eng.client.list_pipelines(default_path)
        return {"connected": True, "mode": "controlled_http_harness", "project_path": default_path, "pipelines": pipelines}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals")
    def create_gitlab_proposal(workspace_id: str, project_id: str, body: GitLabProposalCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        pid = f"glp_{secrets.token_hex(6)}"
        prop = prepare_gitlab_pipeline_proposal(
            proposal_id=pid,
            workspace_id=workspace_id,
            project_id=project_id,
            instance_url=body.instance_url,
            project_path=body.project_path,
            ref=body.ref,
            variables=body.variables,
        )
        db.add(GitLabProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            instance_url=prop.instance_url, project_path=prop.project_path, ref=prop.ref,
            digest=prop.digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals/{proposal_id}/approve")
    def approve_gitlab_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(GitLabProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitLab pipeline proposal not found.")
        prop = GitLabPipelineProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_gitlab_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "gitlab.pipeline.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals/{proposal_id}/execute")
    def execute_gitlab_proposal(workspace_id: str, project_id: str, proposal_id: str, body: GitLabExecuteBody, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(GitLabProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitLab pipeline proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before triggering GitLab pipelines.")
        existing_op = scoped_operation(db, GitLabOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        claimed = db.execute(
            update(GitLabProposalRecord)
            .where(GitLabProposalRecord.id == proposal_id, GitLabProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = GitLabPipelineProposal.model_validate_json(row.proposal_json)
        env = GitLabApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            eng, _ = _gitlab_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role)
            res = eng.trigger_pipeline(
                proposal=prop, approval=env, operation_id=body.operation_id,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                row.status = "BLOCKED"
                db.commit()
            raise
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(GitLabOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            project_path=prop.project_path, operation_type="gitlab.pipeline.run",
            state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "gitlab.pipeline.run", f"{prop.project_path}#{res.provider_evidence.get('build_id', '')}", "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/gitlab/pipelines/{pipeline_id}/evidence")
    def gitlab_pipeline_evidence(workspace_id: str, project_id: str, pipeline_id: int, project_path: str = "acme/platform-api", session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, _ = _gitlab_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="gitlab.pipeline.inspect")
        pipe = eng.inspect_pipeline(project_path, pipeline_id)
        jobs = eng.client.list_pipeline_jobs(project_path, pipeline_id)
        trace = eng.read_job_trace(project_path, int(jobs[0]["id"])) if jobs else None
        tests = eng.inspect_test_report(project_path, pipeline_id)
        artifacts = eng.inspect_job_artifacts(project_path, pipeline_id)
        return {
            "pipeline": pipe.model_dump(mode="json"),
            "jobs": jobs,
            "trace": trace.model_dump(mode="json") if trace else None,
            "tests": tests.model_dump(mode="json"),
            "artifacts": [a.model_dump(mode="json") for a in artifacts],
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/gitlab/pipelines/{pipeline_id}/triage")
    def gitlab_pipeline_triage(workspace_id: str, project_id: str, pipeline_id: int, project_path: str = "acme/platform-api", session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, _ = _gitlab_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="gitlab.pipeline.triage")
        jobs = eng.client.list_pipeline_jobs(project_path, pipeline_id)
        failing = next((j for j in jobs if j.get("status") == "failed"), jobs[0] if jobs else {"id": 0, "name": "unknown"})
        trace = eng.read_job_trace(project_path, int(failing["id"]))
        tests = eng.inspect_test_report(project_path, pipeline_id)
        triage = triage_gitlab_failure(
            project_path=project_path, pipeline_id=pipeline_id,
            job_id=int(failing["id"]), job_name=str(failing.get("name", "job")),
            redacted_trace=trace.excerpt, test_summary=tests,
        )
        return triage.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/status")
    def azure_project_status(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "azure_harness", None)
        if harness is None:
            v31_row = db.scalars(
                select(SelfServiceConnectionRecord).where(
                    SelfServiceConnectionRecord.workspace_id == workspace_id,
                    SelfServiceConnectionRecord.provider_id == "azure_devops",
                )
            ).first()
            return {"connected": bool(v31_row and v31_row.status != "REVOKED"), "mode": "live_not_configured" if not v31_row else "v31_broker", "pipelines": []}
        eng, az_project = _azure_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="azure_devops.read")
        pipelines = eng.client.list_pipelines(az_project)
        return {"connected": True, "mode": "controlled_http_harness", "az_project": az_project, "pipelines": pipelines}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals")
    def create_azure_proposal(workspace_id: str, project_id: str, body: AzureProposalCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        pid = f"azp_{secrets.token_hex(6)}"
        prop = prepare_azure_pipeline_proposal(
            proposal_id=pid,
            workspace_id=workspace_id,
            project_id=project_id,
            org_url=body.org_url,
            az_project=body.az_project,
            pipeline_id=body.pipeline_id,
            branch_ref=body.branch_ref,
            parameters=body.parameters,
        )
        db.add(AzureDevOpsProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            org_url=prop.org_url, az_project=prop.az_project, pipeline_id=prop.pipeline_id,
            branch_ref=prop.branch_ref, digest=prop.digest, status="PROPOSED",
            proposal_json=prop.model_dump_json(), created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals/{proposal_id}/approve")
    def approve_azure_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(AzureDevOpsProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Azure Pipeline proposal not found.")
        prop = AzurePipelineProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_azure_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "azure.pipeline.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals/{proposal_id}/execute")
    def execute_azure_proposal(workspace_id: str, project_id: str, proposal_id: str, body: AzureExecuteBody, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(AzureDevOpsProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Azure Pipeline proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before queuing Azure Pipelines.")
        existing_op = scoped_operation(db, AzureDevOpsOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        claimed = db.execute(
            update(AzureDevOpsProposalRecord)
            .where(AzureDevOpsProposalRecord.id == proposal_id, AzureDevOpsProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = AzurePipelineProposal.model_validate_json(row.proposal_json)
        env = AzureApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            eng, _ = _azure_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role)
            res = eng.run_pipeline(
                proposal=prop, approval=env, operation_id=body.operation_id,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                row.status = "BLOCKED"
                db.commit()
            raise
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(AzureDevOpsOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            az_project=prop.az_project, pipeline_id=prop.pipeline_id,
            operation_type="azure.pipeline.run", state=res.state,
            receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "azure.pipeline.run", f"{prop.az_project}#{res.provider_evidence.get('build_id', '')}", "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/builds/{build_id}/evidence")
    def azure_build_evidence(workspace_id: str, project_id: str, build_id: int, az_project: str = "CorePlatform", session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, _ = _azure_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="azure.build.inspect")
        build = eng.inspect_build(az_project, build_id)
        timeline = eng.client.get_build_timeline(az_project, build_id)
        logs = eng.read_build_logs(az_project, build_id)
        tests = eng.inspect_test_results(az_project, build_id)
        artifacts = eng.inspect_artifacts(az_project, build_id)
        return {
            "build": build.model_dump(mode="json"),
            "timeline": timeline,
            "logs": logs.model_dump(mode="json"),
            "tests": tests.model_dump(mode="json"),
            "artifacts": [a.model_dump(mode="json") for a in artifacts],
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/azure-devops/builds/{build_id}/triage")
    def azure_build_triage(workspace_id: str, project_id: str, build_id: int, az_project: str = "CorePlatform", pipeline_id: int = 12, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng, _ = _azure_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="azure.pipeline.triage")
        timeline = eng.client.get_build_timeline(az_project, build_id)
        logs = eng.read_build_logs(az_project, build_id)
        tests = eng.inspect_test_results(az_project, build_id)
        triage = triage_azure_build_failure(
            az_project=az_project, pipeline_id=pipeline_id, build_id=build_id,
            timeline=timeline, redacted_log=logs.excerpt, test_summary=tests,
        )
        return triage.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/operations/{operation_id}/reconcile")
    def reconcile_stuck_operation(workspace_id: str, project_id: str, operation_id: str, body: ReconcileOperationBody, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        if body.provider == "iac":
            row = db.get(IacProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "IaC proposal not found.")
            prop = IacApplyProposal.model_validate_json(row.proposal_json)
            eng = _iac_engine_for(prop.engine)
            rec = eng.reconcile_apply_operation(proposal=prop, operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(IacOperationRecord, operation_id) is None:
                db.add(IacOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    engine=prop.engine, saved_plan_sha256=prop.plan_summary.saved_plan_sha256,
                    state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "ssh":
            row = db.get(SshProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "SSH proposal not found.")
            prop = SshOperationProposal.model_validate_json(row.proposal_json)
            conn_rec = db.get(SshConnectionRecord, row.connection_id)
            if not conn_rec or conn_rec.workspace_id != workspace_id or conn_rec.owner_id != session.user_id or conn_rec.revoked:
                raise HTTPException(404, "SSH connection not found.")
            conn_cfg = SshConnectionConfig.model_validate_json(conn_rec.config_json)
            eng = _ssh_engine_for(conn_cfg)
            rec = eng.reconcile_remote_operation(conn=conn_cfg, proposal=prop, operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(SshOperationRecord, operation_id) is None:
                db.add(SshOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    connection_id=conn_cfg.connection_id, ssh_operation_id=prop.operation_id,
                    state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "tool_install":
            row = db.get(ToolInstallProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "Tool installation proposal not found.")
            prop = ToolInstallProposal.model_validate_json(row.proposal_json)
            harness = getattr(app.state, "tool_install_harness", None)
            if harness is None:
                raise HTTPException(409, "No authorized Local Agent tool installation harness is connected.")
            eng = ToolInstallationEngine(harness)
            rec = eng.reconcile_install_operation(proposal=prop, operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(ToolInstallOperationRecord, operation_id) is None:
                db.add(ToolInstallOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    device_id=prop.device_id, tool_id=prop.tool_id, exact_version=prop.exact_version,
                    state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "container":
            row = db.get(ContainerProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "Container proposal not found.")
            eng = _container_engine_for("docker")
            rec = eng.reconcile_build_operation(image_tag=row.target_ref, runtime_kind="docker", operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(ContainerOperationRecord, operation_id) is None:
                db.add(ContainerOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    runtime_kind="docker", operation_type="container.image.build",
                    target_ref=row.target_ref, state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "gitlab":
            row = db.get(GitLabProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "GitLab proposal not found.")
            eng, default_path = _gitlab_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role, operation_id="gitlab.read")
            rec = eng.reconcile_pipeline_operation(project_path=default_path, ref=body.target_ref, operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(GitLabOperationRecord, operation_id) is None:
                db.add(GitLabOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    project_path=default_path, operation_type="gitlab.pipeline.run",
                    state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "azure_devops":
            row = db.get(AzureDevOpsProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "Azure proposal not found.")
            eng, az_proj = _azure_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role)
            rec = eng.reconcile_run_operation(az_project=az_proj, pipeline_id=row.pipeline_id, operation_id=operation_id)
            row.status = "EXECUTED" if rec.verified else "RECONCILIATION_REQUIRED"
            row.updated_at = now()
            if db.get(AzureDevOpsOperationRecord, operation_id) is None:
                db.add(AzureDevOpsOperationRecord(
                    id=operation_id, workspace_id=workspace_id, project_id=project_id,
                    az_project=az_proj, pipeline_id=row.pipeline_id, operation_type="azure.pipeline.run",
                    state=rec.state, receipt_json=rec.model_dump_json(), updated_at=now(),
                ))
            db.commit()
            return rec.model_dump(mode="json")
        if body.provider == "jenkins":
            row = db.get(JenkinsProposalRecord, body.proposal_id)
            if not row or row.workspace_id != workspace_id or row.project_id != project_id:
                raise HTTPException(404, "Jenkins proposal not found.")
            eng, _conn = _jenkins_engine_for(db, workspace_id, project_id, actor_id=session.user_id, actor_role=m.role)
            builds = eng.client.get_job_info(row.job_path).get("builds", [])
            if builds:
                bnum = int(builds[0]["number"])
                binfo = eng.inspect_build(row.job_path, bnum)
                row.status = "EXECUTED" if str(binfo.result).upper() == "SUCCESS" else "RECONCILIATION_REQUIRED"
                db.commit()
                return {"operation_id": operation_id, "provider": "jenkins", "state": "SUCCEEDED" if row.status == "EXECUTED" else "RECONCILIATION_REQUIRED", "build_number": bnum}
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            return {"operation_id": operation_id, "provider": "jenkins", "state": "RECONCILIATION_REQUIRED", "build_number": None}
        row = db.get(GitHubProposalRecord, body.proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "GitHub proposal not found.")
        row.status = "RECONCILIATION_REQUIRED"
        db.commit()
        return {"operation_id": operation_id, "provider": "github", "state": "RECONCILIATION_REQUIRED"}

    def claim_provider_delivery(db, provider, delivery_id):
        db.add(ProviderWebhookDelivery(provider=provider, delivery_id=delivery_id, received_at=now()))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Webhook delivery already processed.") from None

    @router.post("/webhooks/gitlab")
    async def gitlab_webhook_endpoint(request: Request, db=Depends(get_db)):
        expected = os.getenv("MERCURIVOPS_GITLAB_WEBHOOK_SECRET")
        if not expected:
            raise HTTPException(503, "GitLab webhook authentication is unavailable.")
        token = request.headers.get("X-Gitlab-Token")
        delivery_id = request.headers.get("X-Gitlab-Event-UUID", "")
        if not delivery_id or len(delivery_id) > 256:
            raise HTTPException(400, "GitLab webhook delivery ID is required.")
        ok, reason = verify_gitlab_webhook(expected_secret=expected, received_token=token, delivery_id=delivery_id, seen_deliveries=set())
        if not ok:
            raise HTTPException(401 if "Invalid" in reason or "Missing" in reason else 409, reason)
        payload = await request.json()
        claim_provider_delivery(db, "gitlab", delivery_id)
        return {"accepted": True, "delivery_id": delivery_id, "object_kind": payload.get("object_kind", "pipeline")}

    @router.post("/webhooks/azure-devops")
    async def azure_webhook_endpoint(request: Request, db=Depends(get_db)):
        expected = os.getenv("MERCURIVOPS_AZURE_WEBHOOK_SECRET")
        if not expected:
            raise HTTPException(503, "Azure webhook authentication is unavailable.")
        sig = request.headers.get("X-MercurivOps-Hook-Signature")
        auth_hdr = request.headers.get("Authorization")
        delivery_id = request.headers.get("X-Azure-Delivery-Id", "")
        body_bytes = await request.body()
        ok, reason = verify_azure_service_hook(
            expected_secret=expected,
            body_bytes=body_bytes,
            received_signature=sig,
            authorization_header=auth_hdr,
            delivery_id=delivery_id,
            seen_deliveries=set(),
        )
        if not ok:
            raise HTTPException(401 if "Invalid" in reason or "Missing" in reason else 409, reason)
        payload = json.loads(body_bytes.decode("utf-8") or "{}")
        if not isinstance(payload, dict):
            raise HTTPException(400, "Azure webhook payload must be an object.")
        delivery_id = payload.get("id") or delivery_id
        if not isinstance(delivery_id, str) or not delivery_id or len(delivery_id) > 256:
            raise HTTPException(400, "Azure webhook delivery ID is required.")
        deduplication_id = (
            hashlib.sha256(body_bytes).hexdigest() if reason == "verified_custom_trusted_relay_hmac" else delivery_id
        )
        claim_provider_delivery(db, "azure_devops", deduplication_id)
        return {"accepted": True, "delivery_id": delivery_id, "auth_mechanism": reason, "event_type": payload.get("eventType", "build.complete")}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/m53-handoff")
    def get_m53_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return {
            "target_milestone": "M53",
            "title": "Governed Docker & Podman Container Build, Verification & Registry Integration",
            "ci_providers_ready": ["github", "jenkins", "gitlab", "azure_devops"],
            "credential_broker_active": True,
            "adaptive_harness_profiles": ["ADAPTIVE", "STRUCTURED", "WORKFLOW", "BASELINE_LEGACY"],
            "external_gates_preserved": True,
        }

    class ContainerAuditBody(BaseModel):
        dockerfile: str = ""
        compose_yaml: str = ""

    class ContainerBuildProposalBody(BaseModel):
        runtime_kind: Literal["docker", "podman"] = "docker"
        context_path: str = "."
        dockerfile_path: str = "Dockerfile"
        image_tag: str = "mercurivops/api:m53"
        build_args: dict[str, str] = Field(default_factory=dict)

    class ContainerPushProposalBody(BaseModel):
        runtime_kind: Literal["docker", "podman"] = "docker"
        source_image_tag: str
        source_digest: str
        target_registry_ref: str

    class ContainerExecuteBody(BaseModel):
        operation_id: str = Field(default="op_cnt_default", min_length=4, max_length=80)

    def _container_engine_for(
        runtime_kind: Literal["docker", "podman"] = "docker",
        *,
        require_device_for_mutation: bool = False,
    ) -> ContainerExecutionEngine:
        harness = getattr(app.state, "container_harness", None)
        if harness is not None:
            if harness.revoked:
                raise HTTPException(403, "Container runtime connection is revoked.")
            eng = getattr(app.state, "container_engine", None)
            if eng is None:
                eng = ContainerExecutionEngine(harness)
                app.state.container_engine = eng
            return eng
        if require_device_for_mutation:
            raise HTTPException(409, "Container execution requires dispatch to an enrolled Local Agent device. Backend host execution is blocked.")
        return ContainerExecutionEngine(LiveContainerCliAdapter(runtime_kind=runtime_kind))

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/containers/status")
    def container_project_status(workspace_id: str, project_id: str, runtime_kind: Literal["docker", "podman"] = "docker", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "container_harness", None)
        eng = _container_engine_for(runtime_kind)
        info = eng.inspect_runtime()
        return {
            "connected": info.available,
            "mode": "controlled_container_harness" if harness is not None else "live_cli",
            "runtime": info.model_dump(mode="json"),
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/audit")
    def container_audit_endpoint(workspace_id: str, project_id: str, body: ContainerAuditBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        df_findings = [f.model_dump(mode="json") for f in audit_dockerfile(body.dockerfile)] if body.dockerfile.strip() else []
        dc_findings = [f.model_dump(mode="json") for f in audit_compose_yaml(body.compose_yaml)] if body.compose_yaml.strip() else []
        return {
            "dockerfile_findings": df_findings,
            "compose_findings": dc_findings,
            "high_severity_count": sum(1 for f in df_findings + dc_findings if f["severity"] == "HIGH"),
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/proposals")
    def create_container_build_proposal(workspace_id: str, project_id: str, body: ContainerBuildProposalBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        pid = f"cnp_{secrets.token_hex(6)}"
        try:
            prop = prepare_container_build_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                runtime_kind=body.runtime_kind, context_path=body.context_path,
                dockerfile_path=body.dockerfile_path, image_tag=body.image_tag, build_args=body.build_args,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(ContainerProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            proposal_kind="build", runtime_kind=prop.runtime_kind, target_ref=prop.image_tag,
            digest=prop.digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/proposals/{proposal_id}/approve")
    def approve_container_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(ContainerProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Container proposal not found.")
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_container_approval(
                proposal_id=row.id, proposal_digest=row.digest,
                approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, f"container.{row.proposal_kind}.approve", proposal_id, "allowed", row.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/proposals/{proposal_id}/execute")
    def execute_container_build_proposal(workspace_id: str, project_id: str, proposal_id: str, body: ContainerExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(ContainerProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id or row.proposal_kind != "build":
            raise HTTPException(404, "Container build proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before building container images.")
        existing_op = scoped_operation(db, ContainerOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        eng = _container_engine_for(row.runtime_kind, require_device_for_mutation=True)
        claimed = db.execute(
            update(ContainerProposalRecord)
            .where(ContainerProposalRecord.id == proposal_id, ContainerProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = ContainerBuildProposal.model_validate_json(row.proposal_json)
        env = ContainerApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            res = eng.build_image(
                proposal=prop, approval=env, operation_id=body.operation_id,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                row.status = "BLOCKED"
                db.commit()
            raise
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(ContainerOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            runtime_kind=prop.runtime_kind, operation_type="container.image.build",
            target_ref=prop.image_tag, state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "container.image.build", prop.image_tag, "allowed", res.digest or res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/push/proposals")
    def create_container_push_proposal(workspace_id: str, project_id: str, body: ContainerPushProposalBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        pid = f"cpush_{secrets.token_hex(6)}"
        allow_test = getattr(app.state, "container_harness", None) is not None
        try:
            prop = prepare_container_push_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                runtime_kind=body.runtime_kind, source_image_tag=body.source_image_tag,
                source_digest=body.source_digest, target_registry_ref=body.target_registry_ref,
                allow_insecure_test_transport=allow_test,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(ContainerProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            proposal_kind="push", runtime_kind=prop.runtime_kind, target_ref=prop.target_registry_ref,
            digest=prop.digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/push/proposals/{proposal_id}/execute")
    def execute_container_push_proposal(workspace_id: str, project_id: str, proposal_id: str, body: ContainerExecuteBody, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(ContainerProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id or row.proposal_kind != "push":
            raise HTTPException(404, "Container push proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before pushing container images.")
        existing_op = scoped_operation(db, ContainerOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        eng = _container_engine_for(row.runtime_kind, require_device_for_mutation=True)
        ctrl = workspace_control(db, workspace_id)
        v31_res = _resolve_v31_provider_credentials(
            db, workspace_id=workspace_id, actor_id=session.user_id, actor_role=m.role,
            provider_id="container_registry", project_id=project_id,
            operation_id="container.image.push", kill_switch_state=ctrl["kill_switch_state"],
        )
        if v31_res is None:
            raise HTTPException(409, "No authorized v3.1 container_registry connection is configured for registry push.")
        _conn_view, secret = v31_res
        claimed = db.execute(
            update(ContainerProposalRecord)
            .where(ContainerProposalRecord.id == proposal_id, ContainerProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = ContainerPushProposal.model_validate_json(row.proposal_json)
        env = ContainerApprovalEnvelope.model_validate_json(row.approval_json)
        try:
            res = eng.push_image(
                proposal=prop, approval=env, operation_id=body.operation_id,
                brokered_registry_secret=secret,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError, KeyError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(ContainerOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            runtime_kind=prop.runtime_kind, operation_type="container.image.push",
            target_ref=prop.target_registry_ref, state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "container.image.push", prop.target_registry_ref, "allowed", res.pushed_digest or res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/containers/builds/{build_id}/logs")
    def container_build_logs_endpoint(workspace_id: str, project_id: str, build_id: str, runtime_kind: Literal["docker", "podman"] = "docker", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng = _container_engine_for(runtime_kind)
        return eng.read_build_logs(build_id)

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/containers/builds/{build_id}/triage")
    def container_build_triage_endpoint(workspace_id: str, project_id: str, build_id: str, runtime_kind: Literal["docker", "podman"] = "docker", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        eng = _container_engine_for(runtime_kind)
        logs = eng.read_build_logs(build_id)
        return triage_container_build_failure(build_id=build_id, redacted_log=logs["excerpt"]).model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/m54-handoff")
    def get_m54_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return {
            "target_milestone": "M54",
            "title": "Governed Kubernetes Manifest Verification, Dry-Run & Cluster Execution",
            "container_runtimes_ready": ["docker", "podman"],
            "ci_providers_ready": ["github", "jenkins", "gitlab", "azure_devops"],
            "credential_broker_active": True,
            "external_gates_preserved": True,
        }

    class ToolInstallProposalBody(BaseModel):
        device_id: str | None = None
        tool_id: str = "opentofu"
        exact_version: str = "1.8.8"
        strategy: Literal["PORTABLE_BINARY", "WINGET", "PROJECT_VENV"] = "PORTABLE_BINARY"
        destination_dir: str | None = None
        expected_sha256: str = ""
        official_metadata: OfficialReleaseMetadataEvidence | None = None
        provenance_status: Literal[
            "PUBLISHER_SIGNATURE_VERIFIED",
            "OFFICIAL_METADATA_HASH_MATCHED",
            "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN",
            "PENDING_METADATA_VERIFICATION",
            "TRANSPORT_AUTHENTICATED",
            "INTEGRITY_UNKNOWN",
            "PROVENANCE_UNKNOWN",
        ] = "PENDING_METADATA_VERIFICATION"
        source_override: str | None = None

    class ToolInstallExecuteBody(BaseModel):
        operation_id: str = Field(default="op_tool_default", min_length=4, max_length=80)

    def _active_enrolled_device(db, workspace_id: str, device_id: str | None = None) -> EnrolledDevice:
        q = select(EnrolledDevice).where(
            EnrolledDevice.workspace_id == workspace_id,
            EnrolledDevice.status.in_(("online", "active")),
        )
        if device_id:
            q = q.where(EnrolledDevice.id == device_id)
        dev = db.scalars(q).first()
        if dev is None:
            raise HTTPException(
                409,
                "No active enrolled Local Agent device is authorized for tool installation; backend host execution is blocked.",
            )
        return dev

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/tools/readiness")
    def project_tools_readiness(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        dev = db.scalars(
            select(EnrolledDevice).where(EnrolledDevice.workspace_id == workspace_id, EnrolledDevice.status.in_(("online", "active")))
        ).first()
        inv = getattr(app.state, "tool_inventory_override", None)
        if inv is None:
            from services.local_agent.env_inventory import collect_environment_inventory
            inv = collect_environment_inventory()
        file_paths = getattr(app.state, "project_file_paths_override", None) or ["pyproject.toml", "Dockerfile", "infra/main.tf"]
        reqs = detect_project_tool_requirements(file_paths)
        assessments = evaluate_environment_readiness(inventory=inv, requirements=reqs)
        installed_receipts = db.scalars(
            select(ToolInstallOperationRecord).where(
                ToolInstallOperationRecord.workspace_id == workspace_id,
                ToolInstallOperationRecord.project_id == project_id,
                ToolInstallOperationRecord.state == "SUCCEEDED",
            )
        ).all()
        return {
            "authorized_device_id": dev.id if dev else None,
            "device_authorized": dev is not None,
            "os": inv.get("os", "windows"),
            "arch": inv.get("arch", "AMD64"),
            "assessments": [a.model_dump(mode="json") for a in assessments],
            "installed_receipts": [json.loads(r.receipt_json) for r in installed_receipts],
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/tools/proposals")
    def create_tool_install_proposal(workspace_id: str, project_id: str, body: ToolInstallProposalBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        dev = _active_enrolled_device(db, workspace_id, body.device_id)
        harness = getattr(app.state, "tool_install_harness", None)
        sha = body.expected_sha256
        official_meta = body.official_metadata
        if harness is None:
            if official_meta is not None:
                raise HTTPException(400, "Official release evidence must come from the server's trusted metadata resolver.")
            if body.source_override is not None:
                raise HTTPException(400, "Production downloads must use the reviewed package source.")
            resolver = getattr(app.state, "official_tool_metadata_resolver", None)
            if resolver is not None:
                official_meta = resolver(tool_id=body.tool_id, exact_version=body.exact_version,
                                         platform="windows", arch="AMD64")
                if official_meta is not None:
                    try:
                        official_meta = OfficialReleaseMetadataEvidence.model_validate(official_meta)
                    except ValidationError:
                        raise HTTPException(503, "Trusted release metadata failed validation.") from None
                    if not official_meta.is_fresh(now()):
                        raise HTTPException(409, "Trusted release metadata is stale.")
                    sha = sha or official_meta.expected_sha256
        if not sha and harness is not None:
            _raw, sha = StatefulToolInstallHarness.build_synthetic_tool_zip(tool_id=body.tool_id, version=body.exact_version)
            if official_meta is None and body.tool_id in CANONICAL_TOOL_CATALOGUE:
                cat = CANONICAL_TOOL_CATALOGUE[body.tool_id]
                official_meta = OfficialReleaseMetadataEvidence(
                    publisher=cat.publisher,
                    official_source_url=cat.official_source,
                    package_id=body.tool_id,
                    exact_version=body.exact_version,
                    platform="windows",
                    arch="AMD64",
                    expected_sha256=sha,
                    metadata_source_url=cat.official_source,
                    retrieved_at=str(now()),
                    evidence_digest=hashlib.sha256(f"{body.tool_id}:{body.exact_version}:{sha}".encode()).hexdigest(),
                    verification_method="controlled_harness_official_fixture",
                )
        if not sha:
            raise HTTPException(400, "expected_sha256 is required for governed tool installation proposals.")
        if len(sha.strip()) != 64 or any(c not in "0123456789abcdefABCDEF" for c in sha.strip()):
            raise HTTPException(400, "expected_sha256 must be a valid 64-character hex digest.")
        # Provenance is computed strictly from authenticated official metadata; bare 64-hex digests are rejected
        computed_provenance, prov_reason = evaluate_tool_provenance(
            tool_id=body.tool_id,
            exact_version=body.exact_version,
            supplied_sha256=sha,
            official_metadata=official_meta,
        )
        if computed_provenance != "PENDING_ARTIFACT_VERIFICATION":
            raise HTTPException(400, f"Provenance verification failed ({computed_provenance}): {prov_reason}")
        dest_dir = body.destination_dir or (
            str(harness.tools_root / body.tool_id / body.exact_version) if harness is not None else f"~/.mercurivops/tools/{body.tool_id}/{body.exact_version}"
        )
        pid = f"tlp_{secrets.token_hex(6)}"
        try:
            prop = prepare_tool_install_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                device_id=dev.id, tool_id=body.tool_id, exact_version=body.exact_version,
                strategy=body.strategy, destination_dir=dest_dir, expected_sha256=sha,
                provenance_status=computed_provenance, source_override=body.source_override,
                allow_insecure_test_transport=(harness is not None),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(ToolInstallProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            device_id=prop.device_id, tool_id=prop.tool_id, exact_version=prop.exact_version,
            strategy=prop.strategy, digest=prop.digest, status="PROPOSED",
            proposal_json=prop.model_dump_json(), created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/tools/proposals/{proposal_id}/approve")
    def approve_tool_install_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(ToolInstallProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Tool installation proposal not found.")
        prop = ToolInstallProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_tool_install_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "tools.install.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/tools/proposals/{proposal_id}/execute")
    def execute_tool_install_proposal(workspace_id: str, project_id: str, proposal_id: str, body: ToolInstallExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(ToolInstallProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Tool installation proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before installing tools.")
        existing_op = scoped_operation(db, ToolInstallOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        dev = _active_enrolled_device(db, workspace_id, row.device_id)
        harness = getattr(app.state, "tool_install_harness", None)
        if harness is None:
            raise HTTPException(409, "Local Agent runtime installation dispatch requires an active Local Agent worker connection.")
        claimed = db.execute(
            update(ToolInstallProposalRecord)
            .where(ToolInstallProposalRecord.id == proposal_id, ToolInstallProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = ToolInstallProposal.model_validate_json(row.proposal_json)
        env = ToolApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            eng = ToolInstallationEngine(harness)
            res = eng.install_tool(
                proposal=prop, approval=env, operation_id=body.operation_id,
                active_device_id=dev.id, kill_switch_state=ctrl["kill_switch_state"],
                max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(ToolInstallOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            device_id=prop.device_id, tool_id=prop.tool_id, exact_version=prop.exact_version,
            state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "tools.install.execute", f"{prop.tool_id}@{prop.exact_version}", "allowed", res.installed_sha256 or res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/m55-handoff")
    def get_m55_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return {
            "target_milestone": "M55",
            "title": "Governed SSH and Remote Engineering",
            "local_agent_device_gate_enforced": True,
            "tool_recipes_ready": ["git", "python", "node", "opentofu", "kubectl", "helm"],
            "credential_broker_active": True,
            "ssh_operations_implemented": False,
            "external_gates_preserved": True,
        }

    class SshConnectionCreateBody(BaseModel):
        host: str = Field(min_length=2, max_length=253)
        port: int = Field(default=22, ge=1, le=65535)
        username: str = Field(min_length=1, max_length=32)
        auth_method: Literal["private_key_brokered", "device_local_key", "password_brokered"] = "private_key_brokered"
        route: Literal["DIRECT_BACKEND", "LOCAL_AGENT"] = "DIRECT_BACKEND"
        device_id: str | None = None
        authorized_root: str = "/srv/app"
        algorithm: Literal["ssh-ed25519", "ecdsa-sha2-nistp256", "rsa-sha2-512"] = "ssh-ed25519"
        fingerprint_sha256: str = Field(min_length=10, max_length=128)
        public_key_line: str = ""
        private_key_or_secret: SecretStr | None = None

    class SshInspectBody(BaseModel):
        connection_id: str | None = None
        operation_id: Literal["ssh.connection.verify", "ssh.environment.discover", "ssh.project.inspect", "ssh.file.read", "ssh.service.inspect"] = "ssh.environment.discover"
        args: dict[str, str] = Field(default_factory=dict)

    class SshProposalCreateBody(BaseModel):
        connection_id: str | None = None
        operation_id: Literal["ssh.file.write", "ssh.command.run"] = "ssh.file.write"
        args: dict[str, str] = Field(default_factory=dict)
        expected_base_sha256: str | None = None

    class SshExecuteBody(BaseModel):
        operation_id: str = Field(default="op_ssh_default", min_length=4, max_length=80)

    def _ssh_engine_for(conn_cfg: SshConnectionConfig) -> SshExecutionEngine:
        harness = getattr(app.state, "ssh_harness", None)
        if harness is not None:
            if harness.revoked:
                raise HTTPException(403, "SSH connection is revoked.")
            eng = getattr(app.state, "ssh_engine", None)
            if eng is None:
                eng = SshExecutionEngine(harness)
                app.state.ssh_engine = eng
            return eng
        if conn_cfg.route == "LOCAL_AGENT":
            raise HTTPException(409, "This SSH operation requires Local Agent dispatch.")
        return SshExecutionEngine(LiveOpenSSHAdapter(allow_private_via_local_agent=False))

    @router.post("/workspaces/{workspace_id}/ssh/connections")
    def create_ssh_connection(workspace_id: str, body: SshConnectionCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        harness = getattr(app.state, "ssh_harness", None)
        try:
            clean_host, clean_port = validate_ssh_destination(
                body.host, body.port, route=body.route, allow_insecure_test_transport=(harness is not None),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if body.route == "LOCAL_AGENT":
            dev = _active_enrolled_device(db, workspace_id, body.device_id)
            dev_id = dev.id
        else:
            dev_id = None
        cid = f"sshc_{secrets.token_hex(6)}"
        cred_ref = None
        if body.private_key_or_secret is not None and body.private_key_or_secret.get_secret_value().strip():
            cred_ref = credential_broker.store_secret(
                workspace_id=workspace_id, owner_id=session.user_id, connection_id=cid,
                provider_id="ssh", plaintext_secret=body.private_key_or_secret.get_secret_value(),
            )
        cfg = SshConnectionConfig(
            connection_id=cid, workspace_id=workspace_id, owner_id=session.user_id,
            host=clean_host, port=clean_port, username=body.username,
            auth_method=body.auth_method, route=body.route, device_id=dev_id,
            authorized_root=body.authorized_root,
            host_identity=SshHostIdentity(
                host=clean_host, port=clean_port, algorithm=body.algorithm,
                fingerprint_sha256=body.fingerprint_sha256, public_key_line=body.public_key_line,
            ),
            host_verified=True, revoked=False,
        )
        db.add(SshConnectionRecord(
            id=cid, workspace_id=workspace_id, owner_id=session.user_id,
            host=clean_host, port=clean_port, username=body.username, route=body.route,
            device_id=dev_id, authorized_root=body.authorized_root, credential_ref=cred_ref,
            host_fingerprint=body.fingerprint_sha256, host_verified=True, revoked=False,
            config_json=cfg.model_dump_json(), created_at=now(), updated_at=now(),
        ))
        cview = SelfServiceConnectionView(
            connection_id=cid, workspace_id=workspace_id, project_id=None, owner_id=session.user_id,
            provider_id="ssh", display_name=f"{body.username}@{clean_host}:{clean_port}",
            ownership_scope="PERSONAL", route="LOCAL_AGENT" if body.route == "LOCAL_AGENT" else "DIRECT_PROVIDER",
            auth_strategy=body.auth_method, status="CONNECTED", health_status="healthy",
            credential_ref=cred_ref, endpoints=[f"{clean_host}:{clean_port}"],
        )
        db.add(SelfServiceConnectionRecord(
            id=cid, workspace_id=workspace_id, project_id=None, owner_id=session.user_id,
            provider_id="ssh", ownership_scope="PERSONAL", status="CONNECTED",
            credential_ref=cred_ref, connection_json=cview.model_dump_json(), updated_at=now(),
        ))
        db.flush()
        gid = f"rg_{secrets.token_hex(6)}"
        gview = ResourceGrantView(
            grant_id=gid, connection_id=cid, workspace_id=workspace_id, project_id=None,
            actor_id=session.user_id, provider_id="ssh", resource_id=f"{clean_host}:{body.authorized_root}",
            permitted_operations=["ssh.read", "ssh.connection.verify", "ssh.environment.discover", "ssh.project.inspect", "ssh.file.read", "ssh.service.inspect", "ssh.file.write"],
        )
        db.add(ResourceGrantRecord(
            id=gid, connection_id=cid, workspace_id=workspace_id, project_id=None,
            actor_id=session.user_id, resource_id=gview.resource_id, status="ACTIVE",
            grant_json=gview.model_dump_json(), updated_at=now(),
        ))
        record_audit(db, workspace_id, session.user_id, "ssh.connection.create", cid, "allowed", body.fingerprint_sha256)
        db.commit()
        return cfg.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/ssh/connections")
    def list_ssh_connections(workspace_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        rows = db.scalars(select(SshConnectionRecord).where(SshConnectionRecord.workspace_id == workspace_id, SshConnectionRecord.owner_id == session.user_id).order_by(SshConnectionRecord.updated_at.desc())).all()
        return {"connections": [json.loads(r.config_json) for r in rows]}

    @router.post("/workspaces/{workspace_id}/ssh/connections/{connection_id}/revoke")
    def revoke_ssh_connection(workspace_id: str, connection_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        row = db.get(SshConnectionRecord, connection_id)
        if not row or row.workspace_id != workspace_id or row.owner_id != session.user_id:
            raise HTTPException(404, "SSH connection not found.")
        row.revoked = True
        cfg = SshConnectionConfig.model_validate_json(row.config_json)
        cfg.revoked = True
        row.config_json = cfg.model_dump_json()
        row.updated_at = now()
        v31_row = db.get(SelfServiceConnectionRecord, connection_id)
        if v31_row:
            v31_row.status = "REVOKED"
            v31_row.updated_at = now()
            view = SelfServiceConnectionView.model_validate_json(v31_row.connection_json)
            view.status = "REVOKED"
            view.health_status = "revoked"
            view.revision += 1
            v31_row.revision = view.revision
            v31_row.connection_json = view.model_dump_json()
        if row.credential_ref:
            credential_broker.revoke_secret(row.credential_ref, workspace_id=workspace_id, owner_id=session.user_id)
        db.execute(update(ResourceGrantRecord).where(ResourceGrantRecord.connection_id == connection_id).values(status="REVOKED", updated_at=now()))
        record_audit(db, workspace_id, session.user_id, "ssh.connection.revoke", connection_id, "allowed", "revoked")
        db.commit()
        return {"connection_id": connection_id, "revoked": True}

    def _resolve_ssh_connection(db, workspace_id: str, connection_id: str | None, *, actor_id: str, operation_id="ssh.read") -> SshConnectionRecord:
        if connection_id:
            row = db.get(SshConnectionRecord, connection_id)
        else:
            row = db.scalars(
                select(SshConnectionRecord).where(SshConnectionRecord.workspace_id == workspace_id, SshConnectionRecord.owner_id == actor_id, ~SshConnectionRecord.revoked)
                .order_by(SshConnectionRecord.updated_at.desc())
            ).first()
        if not row or row.workspace_id != workspace_id or row.owner_id != actor_id:
            raise HTTPException(404, "No SSH connection configured for this workspace.")
        if row.revoked:
            raise HTTPException(403, "SSH connection is revoked.")
        member = current_membership(db, actor_id, workspace_id)
        if not member:
            raise HTTPException(404, "SSH connection not found.")
        canonical = db.get(SelfServiceConnectionRecord, row.id, populate_existing=True)
        if canonical is None:
            if production_persistence:
                raise HTTPException(409, "Migrate this SSH connection before production use.")
            return row
        view = SelfServiceConnectionView.model_validate_json(canonical.connection_json)
        grant, _ = find_active_grant(db, connection_id=row.id, workspace_id=workspace_id, project_id=None,
            actor_id=actor_id, resource_id=f"{row.host}:{row.authorized_root}", operation_id=operation_id)
        if not check_resource_authority(db, actor_id=actor_id, workspace_id=workspace_id,
                connection=view, grant=grant, operation_id=operation_id)[0]:
            raise HTTPException(403, "Current SSH resource authorization is unavailable.")
        return row

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/ssh/status")
    def ssh_project_status(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        rows = db.scalars(select(SshConnectionRecord).where(SshConnectionRecord.workspace_id == workspace_id, SshConnectionRecord.owner_id == session.user_id).order_by(SshConnectionRecord.updated_at.desc())).all()
        active = next((r for r in rows if not r.revoked), None)
        return {
            "connected": active is not None,
            "mode": "controlled_ssh_harness" if getattr(app.state, "ssh_harness", None) is not None else "live_openssh",
            "active_connection": json.loads(active.config_json) if active else None,
        }

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ssh/inspect")
    def ssh_inspect_endpoint(workspace_id: str, project_id: str, body: SshInspectBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        row = _resolve_ssh_connection(db, workspace_id, body.connection_id, actor_id=session.user_id)
        cfg = SshConnectionConfig.model_validate_json(row.config_json)
        ctrl = workspace_control(db, workspace_id)
        eng = _ssh_engine_for(cfg)
        try:
            return eng.run_read_operation(
                conn=cfg, operation_id=body.operation_id, args=body.args, kill_switch_state=ctrl["kill_switch_state"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except (ValueError, KeyError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from None

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals")
    def create_ssh_proposal(workspace_id: str, project_id: str, body: SshProposalCreateBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        row = _resolve_ssh_connection(db, workspace_id, body.connection_id, actor_id=session.user_id)
        cfg = SshConnectionConfig.model_validate_json(row.config_json)
        pid = f"sshp_{secrets.token_hex(6)}"
        try:
            prop = prepare_ssh_operation_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                conn=cfg, operation_id=body.operation_id, args=body.args,
                expected_base_sha256=body.expected_base_sha256,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(SshProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            connection_id=cfg.connection_id, operation_id=prop.operation_id,
            digest=prop.digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals/{proposal_id}/approve")
    def approve_ssh_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(SshProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "SSH proposal not found.")
        prop = SshOperationProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_ssh_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "ssh.operation.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals/{proposal_id}/execute")
    def execute_ssh_proposal(workspace_id: str, project_id: str, proposal_id: str, body: SshExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(SshProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "SSH proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before executing remote SSH operations.")
        existing_op = scoped_operation(db, SshOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        prop = SshOperationProposal.model_validate_json(row.proposal_json)
        conn_rec = _resolve_ssh_connection(db, workspace_id, row.connection_id, actor_id=session.user_id, operation_id=prop.operation_id)
        cfg = SshConnectionConfig.model_validate_json(conn_rec.config_json)
        secret = None
        if cfg.auth_method == "private_key_brokered":
            if not conn_rec.credential_ref:
                raise HTTPException(409, "No brokered SSH private key is stored for this connection.")
            try:
                _h, secret = credential_broker.resolve_for_execution(
                    conn_rec.credential_ref, workspace_id=workspace_id,
                    owner_id=conn_rec.owner_id, connection_id=cfg.connection_id, provider_id="ssh",
                )
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
        claimed = db.execute(
            update(SshProposalRecord)
            .where(SshProposalRecord.id == proposal_id, SshProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = SshOperationProposal.model_validate_json(row.proposal_json)
        env = SshApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            eng = _ssh_engine_for(cfg)
            res = eng.execute_proposal(
                conn=cfg, proposal=prop, approval=env, operation_id=body.operation_id,
                brokered_secret=secret, kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError, KeyError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(SshOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            connection_id=cfg.connection_id, ssh_operation_id=prop.operation_id,
            state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, prop.operation_id, f"{cfg.host}:{prop.args.get('path', '')}", "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/m56-handoff")
    def get_m56_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return {
            "target_milestone": "M56",
            "title": "Governed Terraform, OpenTofu and Ansible Engineering",
            "ssh_remote_foundation_ready": True,
            "host_key_pinning_enforced": True,
            "iac_operations_implemented": False,
            "external_gates_preserved": True,
        }

    class IacAuditBody(BaseModel):
        tf_content: str = ""

    class IacPlanBody(BaseModel):
        engine: Literal["terraform", "opentofu"] = "opentofu"
        config_content: str = 'resource "null_resource" "app" {}\n'
        workspace_name: str = "default"
        create_count: int = 2
        update_count: int = 0
        delete_count: int = 0
        replace_count: int = 0
        estimated_cost_usd: float | None = None

    class IacApproveBody(BaseModel):
        allow_destructive: bool = False

    class IacExecuteBody(BaseModel):
        operation_id: str = Field(default="op_iac_default", min_length=4, max_length=80)
        current_config_digest: str | None = None

    class AnsibleProposalBody(BaseModel):
        playbook_yaml: str
        target_hosts: list[str]
        authorized_root: str = "/srv/app"

    class AnsibleExecuteBody(BaseModel):
        operation_id: str = Field(default="op_ans_default", min_length=4, max_length=80)

    def _iac_engine_for(engine: Literal["terraform", "opentofu"] = "opentofu") -> IacExecutionEngine:
        harness = getattr(app.state, "iac_harness", None)
        if harness is not None:
            if harness.revoked:
                raise HTTPException(403, "IaC connection or grant is revoked.")
            eng = getattr(app.state, "iac_engine", None)
            if eng is None or eng.adapter.engine != engine:
                harness.engine = engine
                eng = IacExecutionEngine(harness)
                app.state.iac_engine = eng
            return eng
        raise HTTPException(409, "IaC execution requires a scoped worker dispatch or controlled harness.")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/iac/status")
    def iac_project_status(workspace_id: str, project_id: str, engine: Literal["terraform", "opentofu"] = "opentofu", session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "iac_harness", None)
        if harness is not None:
            return {
                "ready": not harness.revoked,
                "mode": "controlled_iac_harness",
                "engine": engine,
                "state": harness.state.model_dump(mode="json"),
            }
        return {"ready": False, "mode": "live_cli_not_installed", "engine": engine, "state": None}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/iac/audit")
    def iac_audit_endpoint(workspace_id: str, project_id: str, body: IacAuditBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        findings = [f.model_dump(mode="json") for f in audit_iac_configuration(body.tf_content)]
        return {"findings": findings, "blocking_count": sum(1 for f in findings if f["blocking"])}

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/iac/plan")
    def iac_plan_endpoint(workspace_id: str, project_id: str, body: IacPlanBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        harness = getattr(app.state, "iac_harness", None)
        if harness is None:
            raise HTTPException(409, "No authorized IaC harness or Local Agent IaC CLI is available for planning.")
        cfg_digest = hashlib.sha256(body.config_content.encode("utf-8")).hexdigest()
        lock_digest = hashlib.sha256(b"lockfile-v1").hexdigest()
        try:
            summary = harness.create_saved_plan(
                config_content=body.config_content,
                create_count=body.create_count,
                update_count=body.update_count,
                delete_count=body.delete_count,
                replace_count=body.replace_count,
                estimated_cost_usd=body.estimated_cost_usd,
            )
            pid = f"iacp_{secrets.token_hex(6)}"
            prop = prepare_iac_apply_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                device_id=None, engine=body.engine, engine_version=harness.engine_version,
                config_digest=cfg_digest, lockfile_digest=lock_digest,
                backend_identity="local", workspace_name=body.workspace_name,
                plan_summary=summary, state_serial_at_plan=harness.state.serial,
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(IacProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            engine=prop.engine, saved_plan_sha256=summary.saved_plan_sha256,
            config_digest=cfg_digest, digest=prop.digest, status="PROPOSED",
            proposal_json=prop.model_dump_json(), created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/iac/proposals/{proposal_id}/approve")
    def approve_iac_proposal(workspace_id: str, project_id: str, proposal_id: str, body: IacApproveBody | None = None, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(IacProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "IaC proposal not found.")
        prop = IacApplyProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_iac_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
                allow_destructive=bool(body and body.allow_destructive),
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "iac.plan.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/iac/proposals/{proposal_id}/execute")
    def execute_iac_proposal(workspace_id: str, project_id: str, proposal_id: str, body: IacExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(IacProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "IaC proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before applying an IaC plan.")
        existing_op = scoped_operation(db, IacOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            if (production_cloud is not None or azure_authority is not None) and (
                existing_op.engine != row.engine or existing_op.saved_plan_sha256 != row.saved_plan_sha256
            ):
                raise HTTPException(409, "The operation receipt belongs to a different saved plan.")
            return json.loads(existing_op.receipt_json)
        prop = IacApplyProposal.model_validate_json(row.proposal_json)
        eng = _iac_engine_for(prop.engine)
        reservation_id = digest(plans.canonical([proposal_id, body.operation_id]))
        if production_cloud is not None or azure_authority is not None:
            targets = set()
            for configured, canonical in ((production_cloud, is_canonical_instance_arn), (azure_authority, is_azure_vm_key)):
                if configured is None:
                    continue
                reviewed = configured.iac_targets(
                    workspace_id, project_id, prop.plan_summary.saved_plan_sha256, prop.state_serial_at_plan,
                )
                if reviewed is None or any(not canonical(item) for item in reviewed):
                    raise HTTPException(409, "Reviewed canonical IaC targets are required before dispatch.")
                targets.update(reviewed)
            for arn in targets:
                registered = db.get(CloudOwnershipRecord, arn)
                if registered:
                    ownership = CloudOwnership.model_validate_json(registered.ownership_json)
                    if ((ownership.resource.workspace_id, ownership.resource.project_id) != (workspace_id, project_id)
                            or ownership.classification != "IAC_MANAGED"):
                        raise HTTPException(409, "Reviewed IaC targets conflict with registered resource ownership.")
            reserve_cloud_resources(db, targets, workspace_id, project_id, reservation_id, "iac", "iac-apply", now() + 300)
        claimed = db.execute(
            update(IacProposalRecord)
            .where(IacProposalRecord.id == proposal_id, IacProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        if not claimed.rowcount:
            db.rollback()
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        db.commit()
        env = IacApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            res = eng.apply_plan(
                proposal=prop, approval=env, operation_id=body.operation_id,
                current_config_digest=body.current_config_digest or prop.config_digest,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except HTTPException as exc:
            if exc.status_code == 403:
                row.status = "BLOCKED"
                release_cloud_reservation(db, reservation_id, workspace_id, project_id, "iac")
                db.commit()
            raise
        except PermissionError as exc:
            row.status = "BLOCKED"
            release_cloud_reservation(db, reservation_id, workspace_id, project_id, "iac")
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError, KeyError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(IacOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            engine=prop.engine, saved_plan_sha256=prop.plan_summary.saved_plan_sha256,
            state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        if res.verified:
            release_cloud_reservation(db, reservation_id, workspace_id, project_id, "iac")
        record_audit(db, workspace_id, session.user_id, "iac.plan.apply", prop.plan_summary.saved_plan_sha256[:12], "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals")
    def create_ansible_proposal(workspace_id: str, project_id: str, body: AnsibleProposalBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        ssh_rows = db.scalars(
            select(SshConnectionRecord).where(SshConnectionRecord.workspace_id == workspace_id, SshConnectionRecord.owner_id == session.user_id, ~SshConnectionRecord.revoked)
        ).all()
        auth_identities = {
            r.host.lower(): SshConnectionConfig.model_validate_json(r.config_json).host_identity
            for r in ssh_rows if r.host_verified
        }
        pid = f"ansp_{secrets.token_hex(6)}"
        try:
            prop = prepare_ansible_proposal(
                proposal_id=pid, workspace_id=workspace_id, project_id=project_id,
                playbook_yaml=body.playbook_yaml, target_hosts=body.target_hosts,
                authorized_ssh_identities=auth_identities, authorized_root=body.authorized_root,
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        db.add(AnsibleProposalRecord(
            id=pid, workspace_id=workspace_id, project_id=project_id,
            playbook_digest=prop.playbook_digest, digest=prop.digest, status="PROPOSED",
            playbook_yaml=body.playbook_yaml, proposal_json=prop.model_dump_json(),
            created_by=session.user_id, created_at=now(), updated_at=now(),
        ))
        db.commit()
        return prop.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals/{proposal_id}/approve")
    def approve_ansible_proposal(workspace_id: str, project_id: str, proposal_id: str, session=Depends(auth), db=Depends(get_db)):
        m = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(AnsibleProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Ansible proposal not found.")
        prop = AnsibleExecutionProposal.model_validate_json(row.proposal_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            env = issue_ansible_approval(
                proposal=prop, approved_by=session.user_id, approver_role=m.role,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        row.approval_json = env.model_dump_json()
        row.status = "APPROVED"
        row.updated_at = now()
        record_audit(db, workspace_id, session.user_id, "ansible.playbook.approve", proposal_id, "allowed", prop.digest)
        db.commit()
        return env.model_dump(mode="json")

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals/{proposal_id}/execute")
    def execute_ansible_proposal(workspace_id: str, project_id: str, proposal_id: str, body: AnsibleExecuteBody, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        row = db.get(AnsibleProposalRecord, proposal_id)
        if not row or row.workspace_id != workspace_id or row.project_id != project_id:
            raise HTTPException(404, "Ansible proposal not found.")
        if not row.approval_json:
            raise HTTPException(409, "Explicit owner approval is required before executing Ansible playbooks.")
        existing_op = scoped_operation(db, AnsibleOperationRecord, body.operation_id, workspace_id, project_id)
        if existing_op is not None:
            return json.loads(existing_op.receipt_json)
        harness = getattr(app.state, "ansible_harness", None)
        if harness is None:
            raise HTTPException(409, "No authorized Linux Ansible controller or controlled harness is available.")
        ssh_rows = db.scalars(
            select(SshConnectionRecord).where(SshConnectionRecord.workspace_id == workspace_id, SshConnectionRecord.owner_id == session.user_id, ~SshConnectionRecord.revoked)
        ).all()
        pinned = {
            r.host.lower(): SshConnectionConfig.model_validate_json(r.config_json).host_identity
            for r in ssh_rows if r.host_verified
        }
        claimed = db.execute(
            update(AnsibleProposalRecord)
            .where(AnsibleProposalRecord.id == proposal_id, AnsibleProposalRecord.status == "APPROVED")
            .values(status="EXECUTING")
        )
        db.commit()
        if not claimed.rowcount:
            db.refresh(row)
            raise HTTPException(409, f"Proposal '{proposal_id}' cannot be executed from state '{row.status}'.")
        prop = AnsibleExecutionProposal.model_validate_json(row.proposal_json)
        env = AnsibleApprovalEnvelope.model_validate_json(row.approval_json)
        ctrl = workspace_control(db, workspace_id)
        try:
            eng = AnsibleExecutionEngine(harness)
            res = eng.run_playbook(
                proposal=prop, approval=env, operation_id=body.operation_id,
                playbook_yaml=row.playbook_yaml, pinned_identities=pinned, presented_identities=pinned,
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
            )
        except PermissionError as exc:
            row.status = "BLOCKED"
            db.commit()
            raise HTTPException(403, str(exc)) from None
        except (ValueError, RuntimeError, KeyError) as exc:
            row.status = "RECONCILIATION_REQUIRED"
            db.commit()
            raise HTTPException(409, str(exc)) from None
        db.add(AnsibleOperationRecord(
            id=res.operation_id, workspace_id=workspace_id, project_id=project_id,
            state=res.state, receipt_json=res.model_dump_json(), updated_at=now(),
        ))
        row.status = "EXECUTED" if res.verified else res.state
        record_audit(db, workspace_id, session.user_id, "ansible.playbook.run", ",".join(prop.target_hosts), "allowed", res.state)
        db.commit()
        return res.model_dump(mode="json")

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/m57-handoff")
    def get_m57_handoff(workspace_id: str, project_id: str, session=Depends(auth), db=Depends(get_db)):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return {
            "target_milestone": "M57",
            "title": "Governed AWS Engineering Integration",
            "iac_foundation_ready": True,
            "ansible_foundation_ready": True,
            "aws_operations_implemented": False,
            "external_gates_preserved": True,
        }

    install_identity_routes(router, app=app, factory=factory, auth=auth, get_db=get_db, membership=membership,
                            seal=seal, unseal=unseal, origin=ORIGIN, cookie_name=COOKIE, password_digest=password_digest)
    install_worker_boundaries(app, production=production_persistence)
    app.include_router(router)
    app.include_router(router, prefix="/api/v1")
    return app


app = create_app()
