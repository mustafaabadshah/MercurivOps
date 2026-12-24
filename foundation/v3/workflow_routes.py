"""Authenticated HTTP routes for P7.1 engineering workflow integration.

Routes only record workflow state and human decisions. No execute route exists and
no GitHub write operation is invoked from this module.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from foundation.v3.workflow_integration import (
    WorkflowDependencies,
    WorkflowIntegrationError,
    approve_workflow,
    get_workflow_detail,
    list_candidate_workflow_runs,
    list_workflows,
    normalize_workflow_run_id,
    reject_workflow,
    resume_workflow,
    start_workflow,
)


class WorkflowStartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str | None = Field(default=None, max_length=2000)
    run_id: str | None = Field(default=None, max_length=64)
    base_branch: str | None = Field(default=None, max_length=256)
    evidence_paths: list[str] | None = Field(default=None, max_length=12)
    repository_id: str | None = Field(default=None, max_length=64)

    @field_validator("run_id", mode="before")
    @classmethod
    def _validate_run_id(cls, value: Any) -> str | None:
        try:
            return normalize_workflow_run_id(value)
        except WorkflowIntegrationError as exc:
            raise ValueError(exc.message) from None


class WorkflowApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)
    approved_operations: list[str] | None = Field(default=None, max_length=16)
    plan_id: str | None = Field(default=None, max_length=64)
    plan_revision: int | None = Field(default=None, ge=1, le=1_000_000)
    plan_digest: str | None = Field(default=None, max_length=128)


class WorkflowRejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)


def install_engineering_workflow_routes(
    router: APIRouter,
    *,
    app: Any,
    auth: Any,
    membership: Any,
    project_in_workspace: Any,
    get_db: Any,
    record_audit: Any,
    verify_audit_chain: Any,
    github_engine_for: Any,
) -> None:
    def _deps() -> WorkflowDependencies:
        return WorkflowDependencies(
            github_engine_for=github_engine_for,
            audit_recorder=getattr(app.state, "workflow_audit_recorder", None) or record_audit,
            verify_workspace_chain=verify_audit_chain,
            app_state=app.state,
        )

    def _normalize_idempotency_key(raw: str | None) -> str | None:
        if raw is None:
            return None
        cleaned = raw.strip()
        if not cleaned or len(cleaned) > 128:
            raise WorkflowIntegrationError(
                "Idempotency-Key must be 1..128 non-whitespace characters.",
                status_code=422,
                code="INVALID_IDEMPOTENCY_KEY",
            )
        return cleaned

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/workflows")
    def start_project_workflow(
        workspace_id: str,
        project_id: str,
        response: Response,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
        body: WorkflowStartBody | None = None,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        member = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        key = _normalize_idempotency_key(idempotency_key)
        payload = body.model_dump() if body is not None else {}
        view, status_code = start_workflow(
            db,
            app.state,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            actor_id=session.user_id,
            actor_role=member.role,
            payload=payload,
            idempotency_key=key,
        )
        response.status_code = status_code
        return view

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/workflows")
    def list_project_workflows(
        workspace_id: str,
        project_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
        limit: int = Query(default=50, ge=1, le=100),
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return list_workflows(
            db,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            limit=limit,
        )

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/workflows/runs")
    def list_project_workflow_runs(
        workspace_id: str,
        project_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
        limit: int = Query(default=20, ge=1, le=50),
        repository_id: str | None = Query(default=None, max_length=64),
    ):
        member = membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return list_candidate_workflow_runs(
            db,
            app.state,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            actor_id=session.user_id,
            actor_role=member.role,
            repository_id=repository_id,
            limit=limit,
        )

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/workflows/{workflow_id}")
    def get_project_workflow(
        workspace_id: str,
        project_id: str,
        workflow_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
    ):
        membership(db, session, workspace_id)
        project_in_workspace(db, workspace_id, project_id)
        return get_workflow_detail(
            db,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            workflow_id=workflow_id,
        )

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/workflows/{workflow_id}/resume")
    def resume_project_workflow(
        workspace_id: str,
        project_id: str,
        workflow_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
    ):
        member = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        return resume_workflow(
            db,
            app.state,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            workflow_id=workflow_id,
            actor_id=session.user_id,
            actor_role=member.role,
        )

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/workflows/{workflow_id}/approve")
    def approve_project_workflow(
        workspace_id: str,
        project_id: str,
        workflow_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
        body: WorkflowApproveBody | None = None,
    ):
        member = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        return approve_workflow(
            db,
            app.state,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            workflow_id=workflow_id,
            actor_id=session.user_id,
            actor_role=member.role,
            reason=body.reason if body is not None else None,
            approved_operations=body.approved_operations if body is not None else None,
            plan_id=body.plan_id if body is not None else None,
            plan_revision=body.plan_revision if body is not None else None,
            plan_digest=body.plan_digest if body is not None else None,
            principal=getattr(session, "principal", None),
        )

    @router.post("/workspaces/{workspace_id}/projects/{project_id}/workflows/{workflow_id}/reject")
    def reject_project_workflow(
        workspace_id: str,
        project_id: str,
        workflow_id: str,
        session: Annotated[Any, Depends(auth)],
        db: Annotated[Any, Depends(get_db)],
        body: WorkflowRejectBody | None = None,
    ):
        member = membership(db, session, workspace_id, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        return reject_workflow(
            db,
            app.state,
            _deps(),
            workspace_id=workspace_id,
            project_id=project_id,
            workflow_id=workflow_id,
            actor_id=session.user_id,
            actor_role=member.role,
            reason=body.reason if body is not None else None,
            principal=getattr(session, "principal", None),
        )
