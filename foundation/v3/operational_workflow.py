"""M61 operational composition: run the real M42-M49 engineering workflow and hand its output to governed local deployment."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation
from foundation.v3.local_deployment import LocalProcessIdentity, LocalProcessProposal

PROVIDER = "operational"
COMPOSE = "operational.compose"
PREPARE = "local.deployment.prepare"
RECEIPT = "local.deployment.receipt"
CLEANUP = "local.deployment.cleanup"


class DeploymentStrategy(Contract):
    strategy: Literal["local_process", "container", "kubernetes", "unsupported"]
    rationale: str = Field(min_length=1)
    executable: bool
    blocked_reason: str | None = None


class SourceEvidence(Contract):
    framework: str
    entry_point: str
    runtime: str
    health_path: str
    expected_marker: str
    source_digest: str
    files: tuple[str, ...] = ()


class EngineeringRecords(Contract):
    source_revision: str
    requirements_revision: int
    recommended_candidate_id: str | None = None
    decision_id: str | None = None
    artifact_bundle_id: str | None = None
    workflow_status: str


class OperationalWorkflowRecord(Contract):
    workflow_id: str
    workspace_id: str
    project_id: str
    source: SourceEvidence
    constraints: dict = Field(default_factory=dict)
    engineering: EngineeringRecords
    strategy: DeploymentStrategy
    proposal: LocalProcessProposal | None = None
    status: Literal["EXECUTION_READY", "BLOCKED"] = "EXECUTION_READY"


def _digest(content: str) -> str:
    return sha256(content.encode()).hexdigest()


def onboard_source(source_dir: str) -> SourceEvidence:
    return _read_source(source_dir)[0]


def _read_source(source_dir: str) -> tuple[SourceEvidence, dict[str, str]]:
    root = Path(source_dir)
    app_file = root / "app.py"
    if not app_file.is_file():
        raise ValueError("The reference application must expose app.py.")
    app_content = app_file.read_text(encoding="utf-8")
    files: dict[str, str] = {"app.py": app_content}
    requirements = root / "requirements.txt"
    if requirements.is_file():
        files["requirements.txt"] = requirements.read_text(encoding="utf-8")
    framework = "fastapi" if "from fastapi import FastAPI" in app_content else "unknown"
    health_path = "/health" if '"/health"' in app_content else "/"
    marker = "lab-sample-app" if "lab-sample-app" in app_content else "app"
    runtime = files.get("requirements.txt", "python")
    source = SourceEvidence(
        framework=framework, entry_point="app.py", runtime=runtime, health_path=health_path,
        expected_marker=marker, source_digest=_digest(app_content), files=tuple(sorted(files)),
    )
    return source, files


def _run_engineering(workspace_id: str, project_id: str, files: dict[str, str]) -> EngineeringRecords:
    from foundation.v3.incremental_indexer import IncrementalProjectIndexer
    from foundation.v3.recommendation_workflow import (
        EngineeringRecommendationRequest,
        orchestrate_engineering_workflow,
    )

    docs = [{"path": p, "text": t, "sha": sha256(t.encode()).hexdigest()[:12]} for p, t in sorted(files.items())]
    snapshot = IncrementalProjectIndexer().index(
        docs, project_id=project_id, workspace_id=workspace_id, revision="rev-m61",
    )
    result, _receipts = orchestrate_engineering_workflow(
        snapshot,
        request=EngineeringRecommendationRequest(
            workspace_id=workspace_id, project_id=project_id,
            user_message="Deploy this reference application.", intent="full_recommendation",
        ),
    )
    return EngineeringRecords(
        source_revision=result.source_revision, requirements_revision=result.requirements_revision,
        recommended_candidate_id=result.recommended_candidate_id, decision_id=result.decision_id,
        artifact_bundle_id=result.artifact_bundle_id, workflow_status=result.status,
    )


def select_deployment_strategy(source: SourceEvidence, constraints: dict, engineering: EngineeringRecords) -> DeploymentStrategy:
    if constraints.get("deployment") == "container-only":
        if constraints.get("container_runtime_available"):
            return DeploymentStrategy(
                strategy="container", rationale="Explicit container-only requirement with an available runtime.", executable=True,
            )
        return DeploymentStrategy(
            strategy="container", rationale="Explicit container-only requirement, but no container runtime is available.",
            executable=False, blocked_reason="container_runtime_unavailable",
        )
    if source.framework == "fastapi" and engineering.workflow_status in {"RECOMMENDED", "CONDITIONAL", "PARTIAL"}:
        return DeploymentStrategy(
            strategy="local_process", rationale="Lightweight FastAPI application selected by the engineering workflow.",
            executable=True,
        )
    if engineering.workflow_status == "BLOCKED" or engineering.workflow_status == "FAILED":
        return DeploymentStrategy(strategy="unsupported", rationale="Engineering workflow could not recommend an eligible strategy.",
                                  executable=False, blocked_reason=engineering.workflow_status.lower())
    return DeploymentStrategy(strategy="local_process", rationale="Process deployment.", executable=True)


def compose_operational_workflow(*, workflow_id, workspace_id, project_id, source_dir, constraints,
                                 now, working_dir, port=8765, python_exe=".venv-agent/Scripts/python.exe") -> OperationalWorkflowRecord:
    source, files = _read_source(source_dir)
    engineering = _run_engineering(workspace_id, project_id, files)
    strategy = select_deployment_strategy(source, constraints, engineering)
    proposal = None
    if strategy.strategy == "local_process" and strategy.executable:
        import json
        import secrets
        from hashlib import sha256
        engineering_digest = sha256(
            ":".join([
                source.source_digest, str(engineering.requirements_revision),
                engineering.recommended_candidate_id or "", engineering.decision_id or "",
                engineering.artifact_bundle_id or "", engineering.workflow_status,
                json.dumps(constraints, sort_keys=True, separators=(",", ":")),
                strategy.strategy,
            ]).encode()
        ).hexdigest()
        identity = LocalProcessIdentity(
            workspace_id=workspace_id, project_id=project_id, source_digest=source.source_digest,
            working_dir=working_dir, command=["-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
            port=port, health_path=source.health_path, expected_marker=source.expected_marker,
            deployment_id=secrets.token_hex(16), engineering_digest=engineering_digest,
        )
        proposal = LocalProcessProposal(
            identity=identity, actor_id="", policy_revision="", deadline=now + 300,
        )
    return OperationalWorkflowRecord(
        workflow_id=workflow_id, workspace_id=workspace_id, project_id=project_id, source=source,
        constraints=constraints, engineering=engineering, strategy=strategy, proposal=proposal,
        status="EXECUTION_READY" if strategy.executable and proposal is not None else "BLOCKED",
    )


class OperationalComposeInput(Contract):
    constraints: dict = Field(default_factory=dict)
    port: int = Field(default=8765, ge=1024, le=65535)


class OperationalReceiptInput(Contract):
    operation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


def register_operational(registry):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Operational deployment workflow", technology="operational",
        provider=PROVIDER, category="deployment", mechanism="internal_service",
        description="Compose the repository-to-deployment workflow and prepare the governed local deployment.",
        environments=("control_plane",), authentication_methods=("reviewed_local",),
        minimum_compatibility="Operational workflow v1", maturity="T3", trust="first_party",
    )

    def compose_handler(arguments, context):
        handler, workspace_id, project_id = context
        return handler(workspace_id, project_id, arguments.model_dump())

    def prepare_handler(arguments, context):
        handler, _workspace_id, _project_id = context
        return handler(arguments)

    def receipt_handler(arguments, context):
        handler, _workspace_id, _project_id = context
        return handler(arguments.operation_id)

    compose_op = RegisteredOperation(
        OperationContract(
            capability_id=COMPOSE, connector_id=PROVIDER, name="Compose the operational deployment workflow",
            environment="control_plane", required_permissions=("project:read",), risk="R0", max_autonomy="L0",
            mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=120,
            max_response_bytes=8192, verification="Engineering workflow and deployment strategy", maturity="T3",
        ), OperationalComposeInput, OperationalWorkflowRecord, compose_handler,
    )
    prepare_op = RegisteredOperation(
        OperationContract(
            capability_id=PREPARE, connector_id=PROVIDER, name="Prepare the governed local deployment",
            environment="control_plane", required_permissions=("project:read",), risk="R2", max_autonomy="L2",
            mutates_state=True, supports_dry_run=False, approval="step", idempotency="operation_record", timeout_seconds=60,
            max_response_bytes=4096, verification="Exact governed deployment proposal", maturity="T3",
        ), LocalProcessIdentity, LocalProcessProposal, prepare_handler,
    )
    receipt_op = RegisteredOperation(
        OperationContract(
            capability_id=RECEIPT, connector_id=PROVIDER, name="Retrieve the local deployment receipt",
            environment="control_plane", required_permissions=("project:read",), risk="R0", max_autonomy="L0",
            mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=30,
            max_response_bytes=4096, verification="Durable deployment receipt", maturity="T3",
        ), OperationalReceiptInput, Contract, receipt_handler,
    )
    cleanup_op = RegisteredOperation(
        OperationContract(
            capability_id=CLEANUP, connector_id=PROVIDER, name="Authorized local deployment cleanup",
            environment="control_plane", required_permissions=("project:read",), risk="R2", max_autonomy="L2",
            mutates_state=True, supports_dry_run=False, approval="step", idempotency="operation_record", timeout_seconds=30,
            max_response_bytes=2048, verification="Owned process termination only", maturity="T3",
        ), OperationalReceiptInput, Contract, receipt_handler,
    )
    registry.register(definition, (compose_op, prepare_op, receipt_op, cleanup_op))
