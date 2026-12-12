"""Platform identity, explicit linking and conservative account lifecycle routes."""

import hmac
import json
import secrets
import time
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from foundation.authorization import current_membership
from foundation.identity import active_user, credential_current, digest
from foundation.oidc import IdentityProviderError, OIDCConfig, sha256
from foundation.store import (
    ApiToken,
    ChatMessage,
    Conversation,
    EnrolledDevice,
    ExternalIdentity,
    IdentityAudit,
    IdentityLoginAttempt,
    Member,
    Organization,
    OrganizationMember,
    Session,
    User,
    Workspace,
)

FLOW_COOKIE = "mvo_identity_flow"


def timestamp():
    return int(time.time())


def identity_audit(db, user_id, actor_id, action, target):
    db.add(
        IdentityAudit(
            id=secrets.token_hex(16),
            user_id=user_id,
            actor_id=actor_id,
            action=action,
            target=target,
            created_at=timestamp(),
        )
    )


def recent_session(db, session):
    principal = session.principal
    if (
        principal.kind != "human"
        or not isinstance(session, Session)
        or session.created_at < timestamp() - 300
        or not credential_current(db, principal)
    ):
        raise HTTPException(403, "Sign in again before changing account security.")


class LifecycleChange(BaseModel):
    status: str = Field(pattern=r"^(DEACTIVATED|SUSPENDED|DELETION_REQUESTED)$")


class PasswordChange(BaseModel):
    current_password: SecretStr = Field(min_length=12, max_length=128)
    new_password: SecretStr = Field(min_length=12, max_length=128)


class OrganizationInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MembershipChange(BaseModel):
    role: str = Field(pattern=r"^(owner|admin|member|viewer)$")
    status: str = Field(default="ACTIVE", pattern=r"^(ACTIVE|REVOKED)$")


def install_identity_routes(
    router, *, app, factory, auth, get_db, membership, seal, unseal, origin, cookie_name, password_digest
):
    authenticated = Depends(auth)
    database = Depends(get_db)
    methods = app.state.authentication_methods
    config = OIDCConfig.from_environment() if "oidc" in methods else None
    app.state.oidc_config = config
    if config and not config.redirect_uri.endswith(("/auth/oidc/callback", "/api/v1/auth/oidc/callback")):
        raise IdentityProviderError("Configure the fixed identity callback route.")

    def revoke_credentials(db, user_id):
        db.execute(delete(Session).where(Session.user_id == user_id))
        db.execute(update(ApiToken).where(ApiToken.created_by == user_id).values(revoked=True))
        db.execute(update(EnrolledDevice).where(EnrolledDevice.enrolled_by == user_id).values(status="revoked"))

    def client():
        return httpx.Client(
            transport=getattr(app.state, "identity_transport", None), timeout=8, follow_redirects=False, trust_env=False
        )

    @router.get("/auth/methods")
    def auth_methods():
        return {
            "password": "local" in methods,
            "github": "github" in methods,
            "oidc": config is not None,
            "native_oidc": False,
        }

    def begin(db, *, session=None):
        if config is None:
            raise HTTPException(404, "This sign-in method is unavailable.")
        if session is not None:
            recent_session(db, session)
            if session.principal.channel != "web":
                raise HTTPException(409, "Use the web workspace to link an identity.")
        try:
            with client() as provider:
                metadata = config.discovery(provider)
        except (httpx.HTTPError, ValueError, TypeError):
            raise HTTPException(503, "The identity provider is unavailable.") from None
        state, browser, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
        db.execute(delete(IdentityLoginAttempt).where(IdentityLoginAttempt.expires_at <= timestamp()))
        db.add(
            IdentityLoginAttempt(
                id=sha256(state),
                browser_hash=sha256(browser),
                nonce_hash=sha256(nonce),
                verifier_ciphertext=seal(verifier),
                config_digest=config.fingerprint,
                expires_at=timestamp() + 600,
                purpose="link" if session else "login",
                user_id=session.user_id if session else None,
                session_id=session.id if session else None,
            )
        )
        db.commit()
        response = RedirectResponse(
            config.authorization_url(metadata, state=state, nonce=nonce, verifier=verifier), status_code=303
        )
        response.set_cookie(FLOW_COOKIE, browser, secure=True, httponly=True, samesite="none", max_age=600, path="/")
        return response

    @router.post("/auth/oidc/start")
    def start_oidc(db=database):
        return begin(db)

    @router.post("/account/identities/link")
    def link_identity(session=authenticated, db=database):
        return begin(db, session=session)

    @router.post("/auth/oidc/callback")
    async def oidc_callback(request: Request, db=database):
        if config is None:
            raise HTTPException(404, "This sign-in method is unavailable.")
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/x-www-form-urlencoded":
            raise HTTPException(400, "Invalid identity response.")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 8192:
                raise HTTPException(400, "Invalid identity response.")
        try:
            fields = parse_qs(body.decode("utf-8"), strict_parsing=True, max_num_fields=10)
            state, code = fields["state"], fields["code"]
            if len(state) != 1 or len(code) != 1 or len(state[0]) > 128 or not 1 <= len(code[0]) <= 4096:
                raise ValueError("Invalid response.")
            state, code = state[0], code[0]
        except (ValueError, KeyError, UnicodeDecodeError):
            raise HTTPException(400, "Invalid identity response.") from None
        return await run_in_threadpool(complete_oidc, sha256(request.cookies.get(FLOW_COOKIE, "")), state, code, db)

    def complete_oidc(browser_hash, state, code, db):
        attempt = db.get(IdentityLoginAttempt, sha256(state))
        if not attempt:
            raise HTTPException(400, "Expired or invalid identity response.")
        snapshot = {column.name: getattr(attempt, column.name) for column in IdentityLoginAttempt.__table__.columns}
        # The browser-bound delete consumes state across processes before exchange.
        if not db.execute(
            delete(IdentityLoginAttempt)
            .where(
                IdentityLoginAttempt.id == attempt.id,
                IdentityLoginAttempt.browser_hash == browser_hash,
                IdentityLoginAttempt.expires_at > timestamp(),
                IdentityLoginAttempt.config_digest == config.fingerprint,
            )
            .execution_options(synchronize_session=False)
        ).rowcount:
            db.rollback()
            raise HTTPException(400, "Expired or invalid identity response.")
        db.commit()
        attempt = SimpleNamespace(**snapshot)
        try:
            with client() as provider:
                metadata = config.discovery(provider)
                claims = config.exchange(
                    provider,
                    metadata,
                    code=code,
                    verifier=unseal(attempt.verifier_ciphertext),
                    nonce_hash=attempt.nonce_hash,
                )
        except (httpx.HTTPError, ValueError, TypeError):
            raise HTTPException(400, "Identity validation failed. Start sign-in again.") from None
        linked = db.scalar(
            select(ExternalIdentity).where(
                ExternalIdentity.issuer == config.issuer, ExternalIdentity.subject == claims["sub"]
            )
        )
        if attempt.purpose == "link":
            original = db.get(Session, attempt.session_id, populate_existing=True)
            user = active_user(db, attempt.user_id)
            if (
                not original
                or original.user_id != user.id
                or original.expires <= timestamp()
                or original.auth_version != user.auth_version
                or original.created_at < timestamp() - 900
            ):
                raise HTTPException(403, "Sign in again before linking an identity.")
            if linked is not None and linked.user_id != user.id:
                raise HTTPException(409, "This identity could not be linked.")
        elif attempt.purpose == "login":
            user = active_user(db, linked.user_id) if linked else None
            if user is None:
                user = User(
                    id=secrets.token_hex(16),
                    identity="oidc:" + sha256(json.dumps([config.issuer, claims["sub"]])),
                    label=str(claims.get("name") or "Your account")[:120],
                    password=None,
                )
                db.add(user)
                db.flush()
        else:
            raise HTTPException(400, "Invalid identity response.")
        if linked is None:
            linked = ExternalIdentity(
                id=secrets.token_hex(16),
                user_id=user.id,
                issuer=config.issuer,
                subject=claims["sub"],
                created_at=timestamp(),
            )
            db.add(linked)
            identity_audit(db, user.id, user.id, "identity.link", linked.id)
        response = RedirectResponse(origin, status_code=303)
        response.delete_cookie(FLOW_COOKIE, secure=True, httponly=True, samesite="none")
        if attempt.purpose == "login":
            raw = secrets.token_urlsafe(32)
            db.add(
                Session(
                    id=digest(raw),
                    user_id=user.id,
                    expires=timestamp() + 86400,
                    github_token=None,
                    auth_method="oidc",
                    created_at=timestamp(),
                    auth_version=user.auth_version,
                )
            )
            response.set_cookie(cookie_name, raw, max_age=86400, secure=True, httponly=True, samesite="lax")
            identity_audit(db, user.id, user.id, "session.oidc.create", "web")
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Identity changed during sign-in. Start again.") from None
        return response

    @router.get("/account/identities")
    def identities(session=authenticated, db=database):
        rows = db.scalars(select(ExternalIdentity).where(ExternalIdentity.user_id == session.user_id))
        return [{"id": row.id, "issuer": row.issuer, "created_at": row.created_at} for row in rows]

    @router.delete("/account/identities/{identity_id}")
    def unlink_identity(identity_id: str, session=authenticated, db=database):
        recent_session(db, session)
        user = db.scalar(select(User).where(User.id == session.user_id).with_for_update())
        row = db.get(ExternalIdentity, identity_id)
        if not row or row.user_id != user.id:
            raise HTTPException(404, "Identity not found.")
        remaining = list(
            db.scalars(
                select(ExternalIdentity).where(ExternalIdentity.user_id == user.id, ExternalIdentity.id != row.id)
            )
        )
        password_usable = "local" in methods and bool(user.password)
        oidc_usable = config and any(item.issuer == config.issuer for item in remaining)
        if not password_usable and not oidc_usable:
            raise HTTPException(409, "Add another sign-in method before removing this identity.")
        db.delete(row)
        user.auth_version += 1
        revoke_credentials(db, user.id)
        identity_audit(db, user.id, user.id, "identity.unlink", identity_id)
        db.commit()
        return {"removed": True, "reauthentication_required": True}

    @router.get("/account/status")
    def account_status(session=authenticated, db=database):
        return {"status": active_user(db, session.user_id).status}

    @router.post("/account/status")
    def change_account_status(body: LifecycleChange, session=authenticated, db=database):
        recent_session(db, session)
        memberships = list(
            db.scalars(
                select(OrganizationMember).where(
                    OrganizationMember.user_id == session.user_id, OrganizationMember.status == "ACTIVE"
                )
            )
        )
        for item in sorted(memberships, key=lambda m: m.organization_id):
            organization = db.scalar(
                select(Organization).where(Organization.id == item.organization_id).with_for_update()
            )
            if organization.kind != "PERSONAL" and item.role == "owner":
                others = db.scalar(
                    select(OrganizationMember.user_id)
                    .join(User, User.id == OrganizationMember.user_id)
                    .where(
                        OrganizationMember.organization_id == item.organization_id,
                        OrganizationMember.user_id != session.user_id,
                        OrganizationMember.role == "owner",
                        OrganizationMember.status == "ACTIVE",
                        User.status == "ACTIVE",
                    )
                )
                if not others:
                    raise HTTPException(409, "Transfer organization ownership before closing this account.")
            if organization.kind != "PERSONAL":
                for owned in db.scalars(
                    select(Member)
                    .join(Workspace)
                    .where(
                        Member.user_id == session.user_id,
                        Member.role == "owner",
                        Member.status == "ACTIVE",
                        Workspace.organization_id == organization.id,
                    )
                ):
                    others = db.scalars(
                        select(Member).where(
                            Member.workspace_id == owned.workspace_id,
                            Member.user_id != session.user_id,
                            Member.role == "owner",
                            Member.status == "ACTIVE",
                        )
                    )
                    if not any(current_membership(db, other.user_id, owned.workspace_id) for other in others):
                        raise HTTPException(409, "Transfer workspace ownership before closing this account.")
        user = db.scalar(
            select(User).where(User.id == session.user_id).with_for_update().execution_options(populate_existing=True)
        )
        if not credential_current(db, session.principal):
            raise HTTPException(401, "Sign in to continue.")
        user.status = body.status
        user.auth_version += 1
        revoke_credentials(db, user.id)
        identity_audit(db, user.id, user.id, "account." + body.status.lower(), user.id)
        db.commit()
        return {"status": user.status, "sessions_revoked": True, "data_deleted": False}

    @router.post("/account/password")
    def change_password(body: PasswordChange, session=authenticated, db=database):
        recent_session(db, session)
        user = db.scalar(
            select(User).where(User.id == session.user_id).with_for_update().execution_options(populate_existing=True)
        )
        if "local" not in methods or not user.password or not user.identity.startswith("email:"):
            raise HTTPException(409, "Manage sign-in with your identity provider.")
        salt, expected = user.password.split(":")
        if not hmac.compare_digest(password_digest(body.current_password.get_secret_value(), salt), expected):
            raise HTTPException(403, "The current password could not be verified.")
        salt = secrets.token_hex(16)
        user.password = salt + ":" + password_digest(body.new_password.get_secret_value(), salt)
        user.auth_version += 1
        revoke_credentials(db, user.id)
        identity_audit(db, user.id, user.id, "account.password.change", user.id)
        db.commit()
        return {"changed": True, "reauthentication_required": True}

    @router.get("/account/export")
    def export_account(session=authenticated, db=database):
        user = active_user(db, session.user_id)
        conversations = []
        for row in db.scalars(select(Conversation).where(Conversation.user_id == user.id)):
            if not current_membership(db, user.id, row.workspace_id):
                continue
            messages = db.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.user_id == user.id,
                    ChatMessage.workspace_id == row.workspace_id,
                    ChatMessage.conversation_id == row.id,
                )
                .order_by(ChatMessage.id)
            )
            conversations.append(
                {"id": row.id, "title": row.title, "messages": [{"role": m.role, "text": m.text} for m in messages]}
            )
        return {
            "account": {"id": user.id, "name": user.label, "status": user.status},
            "conversations": conversations,
            "scope": "platform_account_and_currently_authorized_personal_conversations",
            "full_system_export": False,
        }

    @router.post("/organizations", status_code=201)
    def create_organization(body: OrganizationInput, session=authenticated, db=database):
        row = Organization(id=secrets.token_hex(16), name=body.name.strip(), kind="TEAM")
        if not row.name:
            raise HTTPException(422, "Enter an organization name.")
        db.add(row)
        db.flush()
        db.add(OrganizationMember(organization_id=row.id, user_id=session.user_id, role="owner"))
        identity_audit(db, session.user_id, session.user_id, "organization.create", row.id)
        db.commit()
        return {"id": row.id, "name": row.name}

    @router.put("/workspaces/{workspace_id}/members/{user_id}")
    def change_member(workspace_id: str, user_id: str, body: MembershipChange, session=authenticated, db=database):
        membership(db, session, workspace_id, owner=True)
        workspace = db.get(Workspace, workspace_id)
        db.scalar(select(Organization).where(Organization.id == workspace.organization_id).with_for_update())
        db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
        membership(db, session, workspace_id, owner=True)
        target = active_user(db, user_id)
        org_member = db.get(OrganizationMember, (workspace.organization_id, user_id), populate_existing=True)
        if not org_member or org_member.status != "ACTIVE":
            raise HTTPException(404, "Member not found.")
        member = db.get(Member, (workspace_id, user_id), populate_existing=True)
        if member and member.role == "owner" and (body.role != "owner" or body.status != "ACTIVE"):
            others = [
                m
                for m in db.scalars(
                    select(Member).where(
                        Member.workspace_id == workspace_id,
                        Member.user_id != user_id,
                        Member.role == "owner",
                        Member.status == "ACTIVE",
                    )
                )
                if current_membership(db, m.user_id, workspace_id)
            ]
            if not others:
                raise HTTPException(409, "Transfer workspace ownership before removing its final owner.")
        if member is None:
            member = Member(workspace_id=workspace_id, user_id=target.id, role=body.role, status=body.status)
            db.add(member)
        else:
            member.role, member.status = body.role, body.status
        identity_audit(db, user_id, session.user_id, "workspace.membership.change", workspace_id)
        db.commit()
        return {"role": member.role, "status": member.status}

    @router.put("/organizations/{organization_id}/members/{user_id}")
    def change_org_member(
        organization_id: str, user_id: str, body: MembershipChange, session=authenticated, db=database
    ):
        organization = db.scalar(select(Organization).where(Organization.id == organization_id).with_for_update())
        actor = db.get(OrganizationMember, (organization_id, session.user_id), populate_existing=True)
        if not organization or not actor or actor.status != "ACTIVE" or actor.role != "owner":
            raise HTTPException(404, "Organization not found.")
        if not credential_current(db, session.principal):
            raise HTTPException(401, "Sign in to continue.")
        if organization.kind == "PERSONAL" and user_id != session.user_id:
            raise HTTPException(403, "Personal organizations cannot share membership.")
        active_user(db, user_id)
        member = db.get(OrganizationMember, (organization_id, user_id), populate_existing=True)
        if member and (body.role != "owner" or body.status != "ACTIVE"):
            if member.role == "owner":
                others = db.scalar(
                    select(OrganizationMember.user_id)
                    .join(User, User.id == OrganizationMember.user_id)
                    .where(
                        OrganizationMember.organization_id == organization_id,
                        OrganizationMember.user_id != user_id,
                        OrganizationMember.role == "owner",
                        OrganizationMember.status == "ACTIVE",
                        User.status == "ACTIVE",
                    )
                )
                if not others:
                    raise HTTPException(409, "Transfer organization ownership before removing its final owner.")
            if body.status != "ACTIVE":
                for owned in db.scalars(
                    select(Member)
                    .join(Workspace)
                    .where(
                        Member.user_id == user_id,
                        Member.role == "owner",
                        Member.status == "ACTIVE",
                        Workspace.organization_id == organization_id,
                    )
                ):
                    if not any(
                        current_membership(db, m.user_id, owned.workspace_id)
                        for m in db.scalars(
                            select(Member).where(
                                Member.workspace_id == owned.workspace_id,
                                Member.user_id != user_id,
                                Member.role == "owner",
                                Member.status == "ACTIVE",
                            )
                        )
                    ):
                        raise HTTPException(409, "Transfer workspace ownership before removing this membership.")
        if member is None:
            member = OrganizationMember(
                organization_id=organization_id, user_id=user_id, role=body.role, status=body.status
            )
            db.add(member)
        else:
            member.role, member.status = body.role, body.status
        identity_audit(db, user_id, session.user_id, "organization.membership.change", organization_id)
        db.commit()
        return {"role": member.role, "status": member.status}
