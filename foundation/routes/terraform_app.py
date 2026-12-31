"""Terraform for the app on this computer: make a plan, approve that exact plan, apply it, check it.

The plan and its approval are kept in the same records as other infrastructure plans. The approval covers a digest
of everything the owner was shown, and can be used once.
"""
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from foundation.execution.local_app import AppRunError
from foundation.execution.terraform_app import RESOURCE
from foundation.store import IacOperationRecord, IacProposalRecord
from foundation.v3.iac_engineering import (
    IacApplyProposal,
    IacApplyVerification,
    IacPlanSummary,
    issue_iac_approval,
    prepare_iac_apply_proposal,
)

logger = logging.getLogger(__name__)
_last: dict[str, dict[str, str]] = {}  # the last result, by app; the plans themselves are in the database


class PlanRequest(BaseModel):
    commit: str = Field(default="", pattern=r"^([0-9a-f]{40})?$")
    remove: bool = False


class PlanApproval(BaseModel):
    proposal: str = Field(pattern=r"^tfap_[0-9a-f]{12}$")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    replaces: bool = False  # the owner was told that the running app is replaced or removed


def _replaces(plan: dict[str, Any]) -> bool:
    return bool(plan["takes_over"] or plan["action"] in ("replace", "delete"))


def _proposal(plan: dict[str, Any], version: str, workspace_id: str, project_id: str) -> IacApplyProposal:
    kind = plan["action"]
    summary = IacPlanSummary(
        engine="terraform", saved_plan_sha256=plan["sha256"], create_count=int(kind == "create"),
        update_count=int(kind == "update"), delete_count=int(kind == "delete"), replace_count=int(kind == "replace"),
        noop_count=int(kind == "none"), destructive_actions=[f"replace or remove {RESOURCE}"] if _replaces(plan) else [],
        risk_level="MEDIUM" if _replaces(plan) else "LOW", estimated_monthly_cost_usd=0.0, cost_unknown=False)
    return prepare_iac_apply_proposal(
        proposal_id=f"tfap_{secrets.token_hex(6)}", workspace_id=workspace_id, project_id=project_id, device_id=None,
        engine="terraform", engine_version=version,
        config_digest=hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest(),
        lockfile_digest=plan["lock"], backend_identity="local", workspace_name="default", plan_summary=summary,
        state_serial_at_plan=plan["serial"])


def install_terraform_app_routes(
    router: APIRouter,
    *,
    base: str,
    auth: Callable,
    get_db: Callable,
    authorize_read: Callable,
    authorize_owner: Callable,
    record_audit: Callable,
    session_factory: Callable,
    control: Callable[[Any, str], dict[str, str]],
    require_place: Callable[[], None],
    key_for: Callable[[str, str], str],
    head_of: Callable,
    building: Callable[[str], bool],
    start: Callable,
    app_factory: Callable[[str], Any],
    terraform: Callable[[str, Any], Any],
    no_settings: Callable[..., None],
) -> None:
    """``start`` runs one job at a time and is shared with the Run button, so the two never work at once."""

    def open_plan(db, workspace_id: str, project_id: str) -> IacProposalRecord | None:
        return db.scalar(select(IacProposalRecord).where(
            IacProposalRecord.workspace_id == workspace_id, IacProposalRecord.project_id == project_id,
            IacProposalRecord.id.like("tfap_%"), IacProposalRecord.status.in_(("PROPOSED", "APPROVED")),
        ).limit(1))  # a new plan closes the earlier one, so there is at most one

    def job(key: str, action: Callable[[], dict[str, str]]) -> Callable[[Any], dict[str, Any]]:
        def run(_app: Any) -> dict[str, Any]:
            try:
                result = action()
            except AppRunError as error:
                result = {"state": "FAILED", "detail": str(error)}
            except Exception:
                logger.exception("terraform_app.failed key=%s", key)
                result = {"state": "FAILED", "detail": "Terraform stopped unexpectedly. See the server log."}
            _last[key] = result
            return {**result, "own": True}
        return run

    @router.get(base + "/terraform")
    def terraform_status(workspace_id: str, project_id: str,
                         session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_read(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        app = app_factory(key)
        try:
            version = terraform(key, app).version()
            found = app.current()
        except AppRunError as error:
            return {"state": "UNAVAILABLE", "detail": str(error), "version": "", "manages": False, "plan": None}
        last = _last.get(key, {})
        row = open_plan(db, workspace_id, project_id)
        state = "WORKING" if building(key, "app.terraform") else last.get("state", "")
        plan = None
        if row and state != "WORKING":
            if row.status == "PROPOSED":
                kept = json.loads(row.proposal_json)["app_plan"]
                plan = {"id": row.id, "digest": row.digest, "replaces": _replaces(kept),
                        **{name: kept[name] for name in ("action", "commit", "port", "remove", "takes_over")}}
            elif row.status == "APPROVED":
                state, last = "INTERRUPTED", {"detail": "MercurivOps stopped during the work. Make a new plan."}
        return {"state": state if version else "NOT_INSTALLED", "detail": last.get("detail", ""), "version": version,
                "manages": bool(found and found["managed_by"] == "terraform"), "plan": plan}

    @router.post(base + "/terraform/plan", status_code=202)
    def terraform_plan(workspace_id: str, project_id: str, body: PlanRequest,
                       session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Build the version when needed and save a plan. The running app is not touched."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        engine = installation_id = repository_id = None
        label = project_id
        if not body.remove:
            no_settings(db, workspace_id, project_id, "Terraform")
            engine, installation_id, repository_id, repo = head_of(db, session, workspace_id, project_id)
            if body.commit != repo["head_commit"]:
                raise HTTPException(409, "The branch has a newer commit than the one shown. Look again.")
            label = f"{repo['full_name']}@{body.commit}"

        def action() -> dict[str, str]:
            app = app_factory(key)
            tool = terraform(key, app)
            version = tool.version()
            if not version:
                raise AppRunError("Terraform is not installed on this computer.")
            if not body.remove and not app.has(body.commit):
                try:
                    files = engine.provider.read_source_tree(installation_id, repository_id, body.commit)
                except (ValueError, PermissionError) as error:
                    raise AppRunError(str(error)) from None
                app.build(files, body.commit, newest=True)
            if not body.remove:
                app.refuse_worker(body.commit, "Terraform")
            plan = tool.plan(body.commit, remove=body.remove)
            found = _proposal(plan, version, workspace_id, project_id)
            at = int(time.time())
            nothing = plan["action"] == "none" and not plan["takes_over"]
            with session_factory() as own:
                own.execute(update(IacProposalRecord).where(
                    IacProposalRecord.workspace_id == workspace_id, IacProposalRecord.project_id == project_id,
                    IacProposalRecord.id.like("tfap_%"), IacProposalRecord.status.in_(("PROPOSED", "APPROVED")),
                ).values(status="REPLACED", updated_at=at))
                own.add(IacProposalRecord(
                    id=found.proposal_id, workspace_id=workspace_id, project_id=project_id, engine="terraform",
                    saved_plan_sha256=plan["sha256"], config_digest=found.config_digest, digest=found.digest,
                    status="NO_CHANGES" if nothing else "PROPOSED",
                    proposal_json=json.dumps({**found.model_dump(mode="json"), "app_plan": plan}),
                    created_by=actor_id, created_at=at, updated_at=at))
                own.commit()
            if nothing:
                return {"state": "NO_CHANGES", "detail": "Terraform finds nothing to change."}
            return {"state": "PLANNED", "detail": ""}

        started = start(db, workspace_id, actor_id, key, label, job(key, action), "app.terraform.plan")
        return started

    @router.post(base + "/terraform/apply", status_code=202)
    def terraform_apply(workspace_id: str, project_id: str, body: PlanApproval,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """The owner's approval of one saved plan. Only that file is applied."""
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        key = key_for(workspace_id, project_id)
        row = db.get(IacProposalRecord, body.proposal)
        if not row or (row.workspace_id, row.project_id) != (workspace_id, project_id):
            raise HTTPException(404, "This plan was not found.")
        if row.status != "PROPOSED" or row.digest != body.digest:
            raise HTTPException(409, "This plan is no longer the current one. Make a new plan.")
        kept = json.loads(row.proposal_json)
        plan = kept["app_plan"]
        if _replaces(plan) and not body.replaces:
            raise HTTPException(409, "This plan replaces or removes the running app. Approve that too.")
        if not plan["remove"]:
            _engine, _installation, _repository, repo = head_of(db, session, workspace_id, project_id)
            if plan["commit"] != repo["head_commit"]:
                raise HTTPException(409, "The branch has a newer commit than this plan. Make a new plan.")
        ctrl = control(db, workspace_id)
        proposal = IacApplyProposal.model_validate(kept)
        try:
            approval = issue_iac_approval(
                proposal=proposal, approved_by=actor_id, approver_role="owner",  # authorize_owner checked the role
                kill_switch_state=ctrl["kill_switch_state"], max_autonomy=ctrl["max_autonomy"],
                allow_destructive=body.replaces)
        except PermissionError as error:
            raise HTTPException(403, str(error)) from None

        def finish(state: str, detail: str) -> None:
            at = int(time.time())
            worked = state in ("HEALTHY", "REMOVED")
            receipt = IacApplyVerification(
                operation_id=f"iaco_{proposal.proposal_id[5:]}", engine="terraform", verified=worked,
                state="SUCCEEDED" if worked else "FAILED" if state == "FAILED" else "RECONCILIATION_REQUIRED",
                saved_plan_sha256=plan["sha256"], evidence_summary=detail or state)
            with session_factory() as own:
                own.get(IacProposalRecord, proposal.proposal_id).status = receipt.state
                own.add(IacOperationRecord(
                    id=receipt.operation_id, workspace_id=workspace_id, project_id=project_id, engine="terraform",
                    saved_plan_sha256=plan["sha256"], state=receipt.state, receipt_json=receipt.model_dump_json(),
                    updated_at=at))
                own.commit()

        def action() -> dict[str, str]:
            try:
                result = terraform(key, app_factory(key)).apply(plan)
            except AppRunError as error:
                result = {"state": "FAILED", "detail": str(error)}
            except Exception:
                logger.exception("terraform_app.apply_failed key=%s", key)
                result = {"state": "UNCONFIRMED", "detail": "The work stopped unexpectedly. See the server log."}
            finish(result["state"], result["detail"])
            return result

        # Saved together with the audit record that ``start`` writes, and undone if another job is running.
        claimed = db.execute(update(IacProposalRecord).where(
            IacProposalRecord.id == body.proposal, IacProposalRecord.status == "PROPOSED",
        ).values(status="APPROVED", approval_json=approval.model_dump_json(), updated_at=int(time.time())))
        if claimed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "This plan was already used. Make a new plan.")
        try:
            return start(db, workspace_id, actor_id, key, f"{body.proposal} {row.digest}", job(key, action),
                         "app.terraform.approve")
        except HTTPException:
            db.rollback()
            raise
