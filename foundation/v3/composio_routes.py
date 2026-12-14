"""Managed integration routes (Composio Sessions API) with canonical MercurivOps authorization & resume (P3.1)."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from foundation.store import (
    AccountOAuthAttempt,
    AgentRun,
    ChatMessage,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    Session,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    ALLOWED_MANAGED_TOOLKITS,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    ManagedAuthRequirement,
    build_managed_auth_attempt_id,
)
from foundation.v3.connection_broker import (
    ResourceGrantView,
    SelfServiceConnectionView,
    check_resource_authority,
)

READ_OP = "github.account.repository.read"


class ConnectLinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    callback_url: str = Field(min_length=8, max_length=512)
    run_id: str | None = Field(default=None, max_length=64)
    thread_id: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=64)
    auth_config_id: str | None = Field(default=None, max_length=128)


class ManagedRepoGrantBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    installation_id: int = Field(gt=0)
    repository_id: int = Field(gt=0)
    repository_full_name: str = Field(min_length=3, max_length=256)


class ManagedToolExecuteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_slug: str = Field(min_length=1, max_length=128)
    resource_id: str = Field(min_length=1, max_length=256)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ResumeManagedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: str = Field(min_length=1, max_length=128)
    connection_id: str | None = Field(default=None, max_length=64)
    resource_id: str | None = Field(default=None, max_length=256)
    cancel: bool = False


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def install_composio_routes(
    router,
    *,
    app,
    factory,
    auth,
    membership,
    get_db,
    enforce_control,
    audit,
    owned_conversation,
    resume_graph_fn=None,
):
    authenticated, database = Depends(auth), Depends(get_db)

    def _adapter() -> ComposioSessionAdapter:
        return ComposioSessionAdapter(transport=getattr(app.state, "composio_transport", None))

    def create_in_chat_auth_requirement(
        db,
        *,
        workspace_id: str,
        user_id: str,
        session_id: str,
        toolkit: str = "github",
        run_id: str | None = None,
        thread_id: str | None = None,
        conversation_id: str | None = None,
        callback_url: str | None = None,
    ) -> ManagedAuthRequirement:
        attempt_id = build_managed_auth_attempt_id()
        cb = callback_url or f"{os.getenv('MERCURIVOPS_PUBLIC_API', 'http://127.0.0.1:8100').rstrip('/')}/api/v1/managed-integrations/callback?attempt_id={attempt_id}"
        auth_cfg = os.getenv(f"COMPOSIO_{toolkit.upper()}_AUTH_CONFIG_ID", "").strip() or None
        try:
            link = _adapter().create_connect_link(
                workspace_id=workspace_id,
                user_id=user_id,
                toolkit=toolkit,
                callback_url=cb,
                auth_config_id=auth_cfg,
            )
        except ComposioUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        except ComposioDenied as exc:
            raise HTTPException(403, str(exc)) from None

        expires = int(time.time()) + 600
        db.add(AccountOAuthAttempt(
            id=attempt_id,
            workspace_id=workspace_id,
            user_id=user_id,
            session_id=session_id,
            provider_id=f"composio:{toolkit}",
            state_hash=_digest(attempt_id),
            callback_uri=cb,
            expires=expires,
            status="pending",
            encrypted_payload=json.dumps({
                "pending_account_id": link["pending_account_id"],
                "composio_user_id": link["composio_user_id"],
                "run_id": run_id,
                "thread_id": thread_id,
                "conversation_id": conversation_id,
                "purpose": "in_chat_auth",
            }),
        ))
        audit(db, workspace_id, user_id, "managed.auth.requested", attempt_id, "allowed", toolkit)
        return ManagedAuthRequirement(
            requirement="AUTH_REQUIRED",
            provider_id=toolkit,
            toolkit=toolkit,
            purpose="in_chat_auth",
            authorize_url=link["authorize_url"],
            attempt_id=attempt_id,
            expires_at=expires,
            workspace_id=workspace_id,
            user_id=user_id,
            run_id=run_id,
            thread_id=thread_id,
            message="Connect your GitHub account to continue this CI investigation.",
        )

    @router.post("/workspaces/{workspace_id}/managed-integrations/{toolkit}/connect-link", status_code=201)
    def create_connect_link_route(
        workspace_id: str,
        toolkit: str,
        body: ConnectLinkBody,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        if toolkit not in ALLOWED_MANAGED_TOOLKITS:
            raise HTTPException(400, f"Toolkit '{toolkit}' is not supported.")
        req = create_in_chat_auth_requirement(
            db,
            workspace_id=workspace_id,
            user_id=session.user_id,
            session_id=session.id,
            toolkit=toolkit,
            run_id=body.run_id,
            thread_id=body.thread_id,
            conversation_id=body.conversation_id,
            callback_url=body.callback_url,
        )
        db.commit()
        return req.model_dump(mode="json")

    def _finalize_managed_attempt(db, *, attempt: AccountOAuthAttempt, actor_user_id: str) -> dict[str, Any]:
        claimed = db.execute(
            update(AccountOAuthAttempt)
            .where(
                AccountOAuthAttempt.id == attempt.id,
                AccountOAuthAttempt.status == "pending",
                AccountOAuthAttempt.expires > int(time.time()),
            )
            .values(status="connected")
        ).rowcount
        if not claimed:
            raise HTTPException(409, "Authorization attempt already consumed.")

        meta = json.loads(attempt.encrypted_payload or "{}")
        toolkit = attempt.provider_id.split(":", 1)[1]
        pending_account_id = meta.get("pending_account_id", "")
        try:
            verified = _adapter().verify_connected_account(
                workspace_id=attempt.workspace_id,
                user_id=actor_user_id,
                connected_account_id=pending_account_id,
                toolkit=toolkit,
            )
        except ComposioDenied as exc:
            db.rollback()
            raise HTTPException(403, str(exc)) from None
        except ComposioUnavailable as exc:
            db.rollback()
            raise HTTPException(503, str(exc)) from None

        conn_id = f"conn_cmp_{_digest(f'{attempt.workspace_id}:{actor_user_id}:{toolkit}:{verified.external_account_id}')[:20]}"
        existing = db.get(SelfServiceConnectionRecord, conn_id, populate_existing=True)
        now_ts = int(time.time())
        if existing is None:
            view = SelfServiceConnectionView(
                connection_id=conn_id,
                provider_id=toolkit,
                display_name=f"{verified.display_name} (Composio)",
                owner_id=actor_user_id,
                workspace_id=attempt.workspace_id,
                ownership_scope="PERSONAL",
                route="DIRECT_PROVIDER",
                auth_strategy="composio_managed",
                external_account_id=verified.external_account_id,
                credential_ref=verified.connected_account_id,
                status="CONNECTED",
                health_status="healthy",
                verified_at=str(now_ts),
            )
            db.add(SelfServiceConnectionRecord(
                id=conn_id,
                workspace_id=attempt.workspace_id,
                owner_id=actor_user_id,
                provider_id=toolkit,
                ownership_scope="PERSONAL",
                route="DIRECT_PROVIDER",
                credential_ref=verified.connected_account_id,
                status="CONNECTED",
                revision=1,
                connection_json=view.model_dump_json(),
                updated_at=now_ts,
            ))
        else:
            view = SelfServiceConnectionView.model_validate_json(existing.connection_json)
            view.status = "CONNECTED"
            view.health_status = "healthy"
            view.credential_ref = verified.connected_account_id
            view.revision += 1
            existing.status = "CONNECTED"
            existing.credential_ref = verified.connected_account_id
            existing.revision = view.revision
            existing.connection_json = view.model_dump_json()
            existing.updated_at = now_ts
        attempt.encrypted_payload = None
        audit(db, attempt.workspace_id, actor_user_id, "managed.auth.completed", conn_id, "allowed", verified.external_account_id)
        db.commit()
        return {
            "status": "connected",
            "connection_id": conn_id,
            "connected_account_id": verified.connected_account_id,
            "external_account_id": verified.external_account_id,
            "display_name": verified.display_name,
            "thread_id": meta.get("thread_id"),
            "run_id": meta.get("run_id"),
        }

    @router.get("/managed-integrations/callback", include_in_schema=False)
    def managed_oauth_callback(
        attempt_id: Annotated[str, Query(min_length=8, max_length=64)] = ...,
        status: Annotated[str | None, Query(max_length=32)] = None,
        db=database,
    ):
        attempt = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        if not attempt or not attempt.provider_id.startswith("composio:") or attempt.expires <= int(time.time()):
            raise HTTPException(400, "Managed authorization request is invalid or expired.")
        sess = db.get(Session, attempt.session_id)
        if not sess or sess.user_id != attempt.user_id or sess.expires <= int(time.time()):
            raise HTTPException(400, "The initiating session is no longer active.")
        if status and status.lower() in {"failed", "error", "cancelled", "denied"}:
            attempt.status = "cancelled"
            attempt.encrypted_payload = None
            db.commit()
            return HTMLResponse("<html><body><h2>Authorization cancelled</h2><p>Return to MercurivOps.</p></body></html>")
        if attempt.status == "connected":
            return HTMLResponse("<html><body><h2>Authorization received</h2><p>Return to MercurivOps to continue.</p></body></html>")
        if attempt.status != "pending":
            raise HTTPException(409, f"Authorization attempt already finalized (status={attempt.status}).")
        _finalize_managed_attempt(db, attempt=attempt, actor_user_id=attempt.user_id)
        return HTMLResponse("<html><body><h2>Authorization received</h2><p>You can close this tab and return to MercurivOps.</p></body></html>")

    @router.post("/workspaces/{workspace_id}/managed-integrations/attempts/{attempt_id}/complete")
    def complete_managed_auth(workspace_id: str, attempt_id: str, session=authenticated, db=database):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        attempt = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        if (not attempt or attempt.workspace_id != workspace_id or attempt.user_id != session.user_id
                or not attempt.provider_id.startswith("composio:")):
            raise HTTPException(404, "Managed authorization attempt not found.")
        if attempt.expires <= int(time.time()):
            raise HTTPException(409, "Authorization attempt expired. Start a new connection.")
        if attempt.status != "pending":
            raise HTTPException(409, f"Authorization attempt already finalized (status={attempt.status}).")
        return _finalize_managed_attempt(db, attempt=attempt, actor_user_id=session.user_id)

    @router.post("/workspaces/{workspace_id}/managed-integrations/attempts/{attempt_id}/cancel")
    def cancel_managed_auth(workspace_id: str, attempt_id: str, session=authenticated, db=database):
        membership(db, session, workspace_id)
        attempt = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        if not attempt or attempt.workspace_id != workspace_id or attempt.user_id != session.user_id:
            raise HTTPException(404, "Managed authorization attempt not found.")
        if attempt.status == "pending":
            attempt.status = "cancelled"
            attempt.encrypted_payload = None
            db.commit()
        return {"status": attempt.status}

    @router.post("/workspaces/{workspace_id}/managed-integrations/{connection_id}/repositories/grant", status_code=201)
    def grant_managed_repository(
        workspace_id: str,
        connection_id: str,
        body: ManagedRepoGrantBody,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if not row or row.workspace_id != workspace_id or row.owner_id != session.user_id or row.status != "CONNECTED":
            raise HTTPException(404, "Managed connection not found.")
        resource = f"github-repository:{body.installation_id}:{body.repository_id}"
        existing = db.scalar(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.actor_id == session.user_id,
            ResourceGrantRecord.resource_id == resource,
            ResourceGrantRecord.status == "ACTIVE",
        ))
        if existing is not None:
            return {"grant_id": existing.id, "resource_id": resource, "status": "ACTIVE"}
        grant_id = "rg_cmp_" + uuid.uuid4().hex[:24]
        grant = ResourceGrantView(
            grant_id=grant_id,
            connection_id=connection_id,
            workspace_id=workspace_id,
            actor_id=session.user_id,
            provider_id=row.provider_id,
            resource_id=resource,
            resource_label=body.repository_full_name,
            permitted_operations=[READ_OP],
            granted_by=session.user_id,
            subject_scope="USER",
        )
        db.add(ResourceGrantRecord(
            id=grant_id,
            connection_id=connection_id,
            workspace_id=workspace_id,
            actor_id=session.user_id,
            resource_id=resource,
            status="ACTIVE",
            grant_json=grant.model_dump_json(),
            updated_at=int(time.time()),
        ))
        audit(db, workspace_id, session.user_id, "managed.repository.granted", grant_id, "allowed", resource)
        db.commit()
        return {"grant_id": grant_id, "resource_id": resource, "repository_full_name": body.repository_full_name, "status": "ACTIVE"}

    def _authorize_managed_repo(db, *, workspace_id: str, user_id: str, connection_id: str, resource_id: str):
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if not row or row.workspace_id != workspace_id or row.status != "CONNECTED":
            raise HTTPException(403, "Managed connection is unavailable or revoked.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.auth_strategy != "composio_managed" or not row.credential_ref:
            raise HTTPException(403, "Invalid managed connection state.")
        grants = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.resource_id == resource_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True)).all()
        for stored in grants:
            gv = ResourceGrantView.model_validate_json(stored.grant_json)
            if check_resource_authority(
                db, actor_id=user_id, workspace_id=workspace_id,
                connection=view, grant=gv, operation_id=READ_OP,
            )[0]:
                return row, view, gv
        raise HTTPException(403, "Repository read grant is missing or revoked.")

    @router.post("/workspaces/{workspace_id}/managed-integrations/{connection_id}/execute")
    def execute_managed_tool_route(
        workspace_id: str,
        connection_id: str,
        body: ManagedToolExecuteBody,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        row, _view, gv = _authorize_managed_repo(
            db, workspace_id=workspace_id, user_id=session.user_id,
            connection_id=connection_id, resource_id=body.resource_id,
        )
        try:
            res = _adapter().execute_governed_tool(
                workspace_id=workspace_id,
                user_id=session.user_id,
                connected_account_id=row.credential_ref,
                tool_slug=body.tool_slug,
                arguments=body.arguments,
                authorized_repository_full_name=gv.resource_label or body.resource_id,
            )
        except ComposioDenied as exc:
            raise HTTPException(403, str(exc)) from None
        except ComposioUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        audit(db, workspace_id, session.user_id, "managed.tool.executed", connection_id, "allowed", body.tool_slug)
        db.commit()
        return res

    def managed_discovery_for_user(workspace_id: str, user_id: str, technology: str = "") -> list[dict[str, Any]]:
        tech = technology.strip().lower()
        if tech and tech not in {"github", "ci", "cicd", "git"}:
            return []
        from foundation.v3.composio_adapter import ALLOWED_GITHUB_READ_TOOLS
        with factory() as db:
            conn_rows = db.scalars(select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.owner_id == user_id,
                SelfServiceConnectionRecord.provider_id == "github",
                SelfServiceConnectionRecord.status == "CONNECTED",
            )).all()
            managed_conns = [
                r for r in conn_rows
                if SelfServiceConnectionView.model_validate_json(r.connection_json).auth_strategy == "composio_managed"
            ]
            has_grant = False
            if managed_conns:
                conn_ids = [r.id for r in managed_conns]
                has_grant = db.scalar(select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id.in_(conn_ids),
                    ResourceGrantRecord.status == "ACTIVE",
                )) is not None
        status = "connected" if has_grant else ("grant_required" if managed_conns else "auth_required")
        return [
            {
                "capability_id": f"composio.github.{slug.lower()}",
                "toolkit": "github",
                "tool_slug": slug,
                "technology": "github",
                "mechanism": "composio_managed",
                "status": status,
                "mutates_state": False,
            }
            for slug in sorted(ALLOWED_GITHUB_READ_TOOLS)
        ]

    def managed_execute_for_user(
        workspace_id: str,
        user_id: str,
        toolkit: str,
        tool_slug: str,
        arguments: dict[str, Any],
        connection_id: str | None = None,
        resource_id: str | None = None,
    ) -> dict[str, Any]:
        if toolkit not in ALLOWED_MANAGED_TOOLKITS:
            return {"status": "denied", "reason": f"Toolkit '{toolkit}' is not authorized."}
        with factory() as db:
            conn_id = connection_id
            if not conn_id:
                rows = db.scalars(select(SelfServiceConnectionRecord).where(
                    SelfServiceConnectionRecord.workspace_id == workspace_id,
                    SelfServiceConnectionRecord.owner_id == user_id,
                    SelfServiceConnectionRecord.provider_id == toolkit,
                    SelfServiceConnectionRecord.status == "CONNECTED",
                ).order_by(SelfServiceConnectionRecord.updated_at.desc())).all()
                managed = [
                    r for r in rows
                    if SelfServiceConnectionView.model_validate_json(r.connection_json).auth_strategy == "composio_managed"
                ]
                if len(managed) > 1:
                    return {"requirement": "ACCOUNT_SELECTION_REQUIRED", "reason": "Multiple connected accounts exist; select one."}
                conn_id = managed[0].id if managed else None
            if not conn_id:
                return {"requirement": "AUTH_REQUIRED", "reason": "Connect your GitHub account to continue."}

            res_id = resource_id
            if not res_id:
                g = db.scalar(select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id == conn_id,
                    ResourceGrantRecord.actor_id == user_id,
                    ResourceGrantRecord.status == "ACTIVE",
                ))
                res_id = g.resource_id if g else None
            if not res_id:
                return {"requirement": "RESOURCE_GRANT_REQUIRED", "reason": "Select a repository grant to continue."}

            try:
                row, _view, gv = _authorize_managed_repo(
                    db, workspace_id=workspace_id, user_id=user_id,
                    connection_id=conn_id, resource_id=res_id,
                )
            except HTTPException as exc:
                return {"status": "denied", "reason": exc.detail}
            try:
                res = _adapter().execute_governed_tool(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    connected_account_id=row.credential_ref,
                    tool_slug=tool_slug,
                    arguments=arguments,
                    authorized_repository_full_name=gv.resource_label or res_id,
                )
            except ComposioDenied as exc:
                return {"status": "denied", "reason": str(exc)}
            except ComposioUnavailable as exc:
                return {"status": "unavailable", "reason": str(exc)}
            audit(db, workspace_id, user_id, "managed.tool.executed", conn_id, "allowed", tool_slug)
            db.commit()
            return res

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/resume-managed")
    def resume_managed_conversation(
        workspace_id: str,
        conversation_id: str,
        body: ResumeManagedBody,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        conv = owned_conversation(db, session, workspace_id, conversation_id)
        run = db.scalar(select(AgentRun).where(
            AgentRun.workspace_id == workspace_id,
            AgentRun.user_id == session.user_id,
            AgentRun.conversation_id == conv.id,
            AgentRun.thread_id == body.thread_id,
        ).order_by(AgentRun.created_at.desc()))
        if run is None or run.status != "INTERRUPTED":
            raise HTTPException(409, "No interrupted run is awaiting authorization on this thread.")

        if not body.cancel:
            # Verify connection & grant before resuming the suspended LangGraph checkpoint
            conn_id = body.connection_id
            if not conn_id:
                rows = db.scalars(select(SelfServiceConnectionRecord).where(
                    SelfServiceConnectionRecord.workspace_id == workspace_id,
                    SelfServiceConnectionRecord.owner_id == session.user_id,
                    SelfServiceConnectionRecord.provider_id == "github",
                    SelfServiceConnectionRecord.status == "CONNECTED",
                ).order_by(SelfServiceConnectionRecord.updated_at.desc())).all()
                managed = [
                    r for r in rows
                    if SelfServiceConnectionView.model_validate_json(r.connection_json).auth_strategy == "composio_managed"
                ]
                conn_id = managed[0].id if managed else None
            if not conn_id:
                raise HTTPException(409, "AUTH_REQUIRED: Connect your GitHub account before resuming.")

            res_id = body.resource_id
            if not res_id:
                g = db.scalar(select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id == conn_id,
                    ResourceGrantRecord.actor_id == session.user_id,
                    ResourceGrantRecord.status == "ACTIVE",
                ))
                res_id = g.resource_id if g else None
            if not res_id:
                raise HTTPException(409, "RESOURCE_GRANT_REQUIRED: Select a repository before resuming.")
            _authorize_managed_repo(
                db, workspace_id=workspace_id, user_id=session.user_id,
                connection_id=conn_id, resource_id=res_id,
            )
        else:
            conn_id = body.connection_id
            res_id = body.resource_id

        if resume_graph_fn is None:
            raise HTTPException(500, "Agent checkpoint resume handler is not configured.")
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run.id, AgentRun.status == "INTERRUPTED")
            .values(status="RESUMING")
        )
        db.commit()
        if claimed.rowcount != 1:
            raise HTTPException(409, "Interrupted run is already being resumed or no longer awaiting authorization.")
        try:
            agent_res = resume_graph_fn(
                db,
                session=session,
                workspace_id=workspace_id,
                conversation=conv,
                thread_id=body.thread_id,
                resume_value={
                    "type": "cancel" if body.cancel else "authorized",
                    "connection_id": conn_id,
                    "resource_id": res_id,
                },
            )
        except Exception:
            db.execute(
                update(AgentRun)
                .where(AgentRun.id == run.id, AgentRun.status == "RESUMING")
                .values(status="FAILED")
            )
            audit(db, workspace_id, session.user_id, "managed.run.resume_failed", run.id, "failed", res_id or "error")
            db.commit()
            raise
        run = db.get(AgentRun, run.id, populate_existing=True) or run
        run.status = "CANCELLED" if (body.cancel or agent_res.cancelled) else ("INTERRUPTED" if agent_res.interrupted else "COMPLETED")
        run.result_json = json.dumps({"answer": agent_res.answer, "resumed": True, "tool_calls": agent_res.tool_calls})
        db.add(ChatMessage(
            workspace_id=workspace_id,
            user_id=session.user_id,
            conversation_id=conv.id,
            role="assistant",
            text=agent_res.answer,
        ))
        audit(
            db, workspace_id, session.user_id,
            "managed.run.cancelled" if body.cancel else "managed.run.resumed",
            run.id, "allowed", res_id or "cancelled",
        )
        db.commit()
        return {
            "status": run.status,
            "thread_id": agent_res.thread_id,
            "run_id": run.id,
            "answer": agent_res.answer,
            "tool_calls": agent_res.tool_calls,
            "interrupted": agent_res.interrupted,
        }

    @router.get("/workspaces/{workspace_id}/managed-integrations/attempts/{attempt_id}/status")
    def managed_attempt_status(
        workspace_id: str,
        attempt_id: str,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        row = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        if not row or row.workspace_id != workspace_id or row.user_id != session.user_id:
            raise HTTPException(404, "Managed authorization attempt not found.")
        now = int(time.time())
        status_norm = row.status.lower()
        if status_norm == "pending" and row.expires <= now:
            row.status = "expired"
            db.commit()
            status_norm = "expired"
        toolkit = row.provider_id.split(":", 1)[1] if ":" in row.provider_id else row.provider_id
        conn_id = None
        grant_ready = False
        if status_norm in {"pending", "connected"}:
            conns = db.scalars(select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == workspace_id,
                SelfServiceConnectionRecord.owner_id == session.user_id,
                SelfServiceConnectionRecord.provider_id == toolkit,
                SelfServiceConnectionRecord.status == "CONNECTED",
            ).order_by(SelfServiceConnectionRecord.updated_at.desc()).execution_options(populate_existing=True)).all()
            for conn in conns:
                view = SelfServiceConnectionView.model_validate_json(conn.connection_json)
                if view.auth_strategy == "composio_managed" and conn.credential_ref:
                    conn_id = conn.id
                    status_norm = "connected"
                    grant = db.scalar(select(ResourceGrantRecord).where(
                        ResourceGrantRecord.workspace_id == workspace_id,
                        ResourceGrantRecord.connection_id == conn.id,
                        ResourceGrantRecord.actor_id == session.user_id,
                        ResourceGrantRecord.status == "ACTIVE",
                    ).execution_options(populate_existing=True))
                    if grant is not None:
                        grant_ready = True
                    break
        return {
            "attempt_id": row.id,
            "provider_id": toolkit,
            "status": status_norm,
            "connection_id": conn_id,
            "grant_ready": grant_ready,
            "can_auto_resume": status_norm == "connected" and grant_ready and conn_id is not None,
        }

    @router.get("/workspaces/{workspace_id}/managed-integrations/catalog")
    def managed_integrations_catalog(
        workspace_id: str,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        conns = db.scalars(select(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.workspace_id == workspace_id,
            SelfServiceConnectionRecord.owner_id == session.user_id,
        ).order_by(SelfServiceConnectionRecord.updated_at.desc()).execution_options(populate_existing=True)).all()
        grants = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.actor_id == session.user_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True)).all()
        grant_by_conn: dict[str, list[str]] = {}
        for g in grants:
            grant_by_conn.setdefault(g.connection_id, []).append(g.resource_id)

        toolkits = []
        for toolkit in sorted(ALLOWED_MANAGED_TOOLKITS):
            tk_conns = []
            for conn in conns:
                if conn.provider_id != toolkit:
                    continue
                view = SelfServiceConnectionView.model_validate_json(conn.connection_json)
                if view.auth_strategy != "composio_managed":
                    continue
                tk_conns.append({
                    "connection_id": conn.id,
                    "display_name": view.display_name,
                    "status": conn.status,
                    "external_account_id": view.external_account_id,
                    "granted_resources": grant_by_conn.get(conn.id, []),
                })
            supported_ops = sorted(ALLOWED_GITHUB_READ_TOOLS) if toolkit == "github" else []
            toolkits.append({
                "toolkit": toolkit,
                "auth_strategy": "composio_managed",
                "required_auth": True,
                "connected_accounts": tk_conns,
                "supported_operations": supported_ops,
                "ready": any(c["status"] == "CONNECTED" and len(c["granted_resources"]) > 0 for c in tk_conns),
            })
        return {"toolkits": toolkits}

    return type(
        "ComposioRoutes",
        (),
        {
            "create_in_chat_auth_requirement": staticmethod(create_in_chat_auth_requirement),
            "managed_discovery_for_user": staticmethod(managed_discovery_for_user),
            "managed_execute_for_user": staticmethod(managed_execute_for_user),
        },
    )()
