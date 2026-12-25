"""Account authorization shared by web sessions and the native transport."""

import hashlib
import json
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Annotated

import httpx
from cryptography.fernet import InvalidToken
from fastapi import Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from foundation.store import AccountOAuthAttempt, Member, ResourceGrantRecord, SelfServiceConnectionRecord, Session
from foundation.v3.account_oauth import PROVIDERS, AccountToken, config_for
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView, check_resource_authority
from foundation.v3.credential_http import credential_http
from foundation.v3.gitlab_account_connector import CAPABILITY_ID


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def account_key(workspace_id: str, user_id: str, provider: str) -> str:
    return "conn_" + _digest(f"oauth:{workspace_id}:{user_id}:{provider}")[:28]


def _now() -> int:
    return int(time.time())


def _client(app) -> httpx.Client:
    return httpx.Client(transport=getattr(app.state, "account_oauth_transport", None), timeout=8,
                        follow_redirects=False, trust_env=False)


def _owner_credential(broker, row):
    if row is None or row.status != "CONNECTED" or not row.credential_ref:
        raise HTTPException(409, "Connect or reconnect this account in Connectors.")
    try:
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        handle, raw = broker.resolve_for_execution(row.credential_ref, workspace_id=row.workspace_id,
            owner_id=row.owner_id, connection_id=row.id, provider_id=row.provider_id,
            expected_version=view.credential_version)
        return handle.secret_version, AccountToken.model_validate_json(raw)
    except (PermissionError, ValueError):
        raise HTTPException(409, "Connect or reconnect this account in Connectors.") from None


def _owner_token(broker, row) -> AccountToken:
    return _owner_credential(broker, row)[1]


def account_access_token(app, factory, broker, row) -> str:
    if row is None:
        raise HTTPException(409, "Connect or reconnect this account in Connectors.")
    with factory.begin() as writer:
        # A same-value update serializes refresh across workers on both supported database engines.
        locked = writer.execute(update(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.id == row.id, SelfServiceConnectionRecord.status == "CONNECTED",
            SelfServiceConnectionRecord.workspace_id == row.workspace_id,
            SelfServiceConnectionRecord.owner_id == row.owner_id,
            SelfServiceConnectionRecord.provider_id == row.provider_id,
        ).values(updated_at=SelfServiceConnectionRecord.updated_at)).rowcount
        current = writer.get(SelfServiceConnectionRecord, row.id) if locked else None
        version, token = _owner_credential(broker, current)
        view = SelfServiceConnectionView.model_validate_json(current.connection_json)
        if token.expires_at is None or token.expires_at > _now() + 30:
            return token.access_token
        config = config_for(current.provider_id)
        if not config or not token.refresh_token:
            raise HTTPException(409, "Account authorization expired. Reconnect it in Connectors.")
        try:
            with credential_http(), _client(app) as client:
                refreshed = config.exchange(client, grant_type="refresh_token", refresh_token=token.refresh_token)
                refreshed_identity, _ = config.read_identity(client, refreshed)
                if refreshed_identity != view.external_account_id:
                    raise ValueError("Provider identity changed.")
            if refreshed.refresh_token is None:
                refreshed.refresh_token = token.refresh_token
            next_version = broker.rotate_secret(current.credential_ref, workspace_id=current.workspace_id, owner_id=current.owner_id,
                connection_id=current.id, new_plaintext_secret=refreshed.model_dump_json(), expected_version=version)
            view.credential_version = next_version
            current.connection_json = view.model_dump_json()
        except httpx.RequestError:
            raise HTTPException(503, "The provider could not refresh the account. Try again.") from None
        except httpx.HTTPStatusError as error:
            if error.response.status_code >= 500 or error.response.status_code == 429:
                raise HTTPException(503, "The provider could not refresh the account. Try again.") from None
            raise HTTPException(409, "Account authorization expired. Reconnect it in Connectors.") from None
        except (ValueError, PermissionError):
            raise HTTPException(409, "Account authorization expired. Reconnect it in Connectors.") from None
        return refreshed.access_token


def authorize_gitlab_projects(db, workspace_id, actor, role, control):
    row = db.get(SelfServiceConnectionRecord, account_key(workspace_id, actor.user_id, "gitlab"), populate_existing=True)
    if row is None or row.status != "CONNECTED" or not row.credential_ref:
        raise HTTPException(409, "Connect or reconnect your GitLab account in Connectors.")
    grant_row = db.get(ResourceGrantRecord, "rg_" + row.id, populate_existing=True)
    if not grant_row or grant_row.status != "ACTIVE":
        raise HTTPException(403, "GitLab account project access is unavailable.")
    view = SelfServiceConnectionView.model_validate_json(row.connection_json)
    grant = ResourceGrantView.model_validate_json(grant_row.grant_json)
    allowed, _ = check_resource_authority(db, actor_id=actor.user_id, actor_role=role, workspace_id=workspace_id,
        connection=view, grant=grant, operation_id=CAPABILITY_ID, kill_switch_state=control["kill_switch_state"])
    if not allowed or grant.resource_id != f"gitlab-account:{view.external_account_id}":
        raise HTTPException(403, "GitLab account project access is unavailable.")
    return row


def read_gitlab_projects(app, factory, broker, row, limit):
    token = account_access_token(app, factory, broker, row)
    try:
        with credential_http(), _client(app) as client:
            response = client.get("https://gitlab.com/api/v4/projects", params={"membership": "true", "per_page": limit},
                                  headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status()
            projects = response.json()
        if not isinstance(projects, list):
            raise ValueError("Invalid project list.")
        return [{"id": item["id"], "name": item["path_with_namespace"][:512]} for item in projects[:limit]
                if isinstance(item, dict) and type(item.get("id")) is int and isinstance(item.get("path_with_namespace"), str)]
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "GitLab projects could not be listed.") from None


def install_account_oauth(router, *, app, factory, broker, auth, membership, get_db, enforce_control,
                          credential_store_configured, seal, unseal, audit, bind_session):
    base = "/workspaces/{workspace_id}/account-authorization"
    authenticated = Depends(auth)
    database = Depends(get_db)

    def configured(provider: str):
        return config_for(provider) if credential_store_configured and broker.security_status()["available"] else None

    def sealed_reference(reference, purpose):
        return seal(json.dumps({"version": 2, "reference": reference, "purpose": purpose}))

    def reference_from(payload, purpose):
        try:
            data = json.loads(unseal(payload))
            if (data.get("version") != 2 or data.get("purpose") != purpose
                    or not re.fullmatch(r"cred_[a-f0-9]{32}", data.get("reference", ""))):
                raise ValueError("Unsupported authorization handoff")
            return data["reference"]
        except (ValueError, TypeError, AttributeError, InvalidToken):
            raise HTTPException(400, "Authorization state requires a new connection attempt.") from None

    @router.get(base)
    def authorization_options(workspace_id: str, session=authenticated, db=database):
        membership(db, session, workspace_id)
        return {provider: bool(configured(provider)) for provider in PROVIDERS}

    @router.post(base + "/{provider}/start", status_code=201)
    def start(workspace_id: str, provider: str, additional: bool = False, session=authenticated, db=database):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        config = configured(provider)
        if config is None:
            raise HTTPException(503, "This provider needs platform registration before sign-in is available.")
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        attempt = AccountOAuthAttempt(id=secrets.token_hex(24), state_hash=_digest(state), workspace_id=workspace_id,
                                      user_id=session.user_id, session_id=session.id, provider_id=provider,
                                      callback_uri=config.callback, expires=_now() + 600, status="pending",
                                      encrypted_payload=None)
        reference = broker.store_secret(workspace_id=workspace_id, owner_id=session.user_id,
            connection_id=attempt.id, provider_id=provider,
            plaintext_secret=json.dumps({"verifier": verifier, "additional": additional}),
            purpose="oauth-verifier", expires_at=attempt.expires)
        attempt.encrypted_payload = sealed_reference(reference, "oauth-verifier")
        db.execute(delete(AccountOAuthAttempt).where(AccountOAuthAttempt.expires <= _now()))
        db.add(attempt)
        result = {"id": attempt.id, "url": config.authorization_url(state, verifier), "expires_at": attempt.expires}
        db.commit()
        return result

    @router.get("/account-authorization/{provider}/callback", include_in_schema=False)
    def callback(provider: str, state: Annotated[str, Query(min_length=43, max_length=128)],
                 code: Annotated[str | None, Query(min_length=1, max_length=2048)] = None,
                 error: Annotated[str | None, Query(max_length=128)] = None, db=database):
        config = configured(provider)
        attempt = db.scalar(select(AccountOAuthAttempt).where(AccountOAuthAttempt.state_hash == _digest(state)))
        if (not attempt or not config or attempt.provider_id != provider or attempt.callback_uri != config.callback
                or attempt.expires <= _now() or attempt.status != "pending"):
            raise HTTPException(400, "Authorization request is invalid, expired, or already used.")
        session = db.get(Session, attempt.session_id)
        if not session or session.user_id != attempt.user_id or session.expires <= _now():
            raise HTTPException(400, "The initiating session is unavailable.")
        bind_session(db, session)
        membership(db, session, attempt.workspace_id)
        enforce_control(db, attempt.workspace_id, mutating=True)
        reference = reference_from(attempt.encrypted_payload, "oauth-verifier")
        attempt_id = attempt.id
        claimed = db.execute(update(AccountOAuthAttempt).where(AccountOAuthAttempt.id == attempt_id,
            AccountOAuthAttempt.status == "pending", AccountOAuthAttempt.expires > _now(),
        ).values(status="processing", encrypted_payload=None)).rowcount
        db.commit()
        if not claimed:
            raise HTTPException(400, "Authorization request is unavailable or already used.")
        status, payload, result_ref = "denied", None, None
        try:
            verifier = broker.take_secret(reference, workspace_id=attempt.workspace_id, owner_id=attempt.user_id,
                connection_id=attempt_id, provider_id=provider, purpose="oauth-verifier")
            try:
                handoff = json.loads(verifier)
            except ValueError:
                # Existing one-use handoffs issued before this version can still settle.
                handoff = {"verifier": verifier, "additional": False}
            if (not isinstance(handoff, dict) or not isinstance(handoff.get("verifier"), str)
                    or type(handoff.get("additional")) is not bool):
                raise ValueError("Invalid authorization handoff")
            verifier = handoff["verifier"]
            if code and not error:
                with credential_http(), _client(app) as client:
                    token = config.exchange(client, grant_type="authorization_code", code=code, code_verifier=verifier)
                    identity, label = config.read_identity(client, token)
                result_ref = broker.store_secret(workspace_id=attempt.workspace_id, owner_id=attempt.user_id,
                    connection_id=attempt_id, provider_id=provider, purpose="oauth-result", expires_at=attempt.expires,
                    plaintext_secret=json.dumps({"identity": identity, "label": label, "token": token.model_dump(),
                                                "additional": handoff["additional"]}))
                payload = sealed_reference(result_ref, "oauth-result")
                status = "ready"
        except (httpx.HTTPError, ValueError, PermissionError):
            status = "failed"
        settled = db.execute(update(AccountOAuthAttempt).where(AccountOAuthAttempt.id == attempt_id,
                   AccountOAuthAttempt.status == "processing").values(status=status, encrypted_payload=payload)).rowcount
        db.commit()
        if not settled:
            if result_ref:
                broker.revoke_secret(result_ref, workspace_id=attempt.workspace_id, owner_id=attempt.user_id)
            status = "cancelled"
        title = "Authorization received" if status == "ready" else "Authorization did not complete"
        return HTMLResponse(f"<!doctype html><html lang=en><meta charset=utf-8><title>{title}</title>"
                            f"<main><h1>{title}</h1><p>Return to MercurivOps Connectors and close this tab.</p></main></html>",
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                     "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"})

    def owned_attempt(db, session, workspace_id, attempt_id):
        membership(db, session, workspace_id)
        attempt = db.get(AccountOAuthAttempt, attempt_id)
        if not attempt or (attempt.workspace_id, attempt.user_id, attempt.session_id) != (workspace_id, session.user_id, session.id):
            raise HTTPException(404, "Authorization request not found.")
        return attempt

    @router.post(base + "/attempts/{attempt_id}/cancel")
    def cancel(workspace_id: str, attempt_id: str, session=authenticated, db=database):
        attempt = owned_attempt(db, session, workspace_id, attempt_id)
        if attempt.status in {"pending", "ready"} and attempt.encrypted_payload:
            purpose = "oauth-verifier" if attempt.status == "pending" else "oauth-result"
            reference = reference_from(attempt.encrypted_payload, purpose)
            broker.revoke_secret(reference, workspace_id=workspace_id, owner_id=session.user_id)
        cancelled = db.execute(update(AccountOAuthAttempt).where(AccountOAuthAttempt.id == attempt.id,
                   AccountOAuthAttempt.status.in_(("pending", "processing", "ready")))
                   .values(status="cancelled", encrypted_payload=None)).rowcount
        status = "cancelled" if cancelled else db.get(AccountOAuthAttempt, attempt_id, populate_existing=True).status
        db.commit()
        return {"status": status}

    @router.post(base + "/attempts/{attempt_id}/complete")
    def complete(workspace_id: str, attempt_id: str, session=authenticated, db=database):
        attempt = owned_attempt(db, session, workspace_id, attempt_id)
        if attempt.expires <= _now():
            return {"status": "expired"}
        if attempt.status != "ready":
            return {"status": attempt.status}
        enforce_control(db, workspace_id, mutating=True)
        # The callback may run in an unprivileged system browser. Only the original session can adopt it.
        reference = reference_from(attempt.encrypted_payload, "oauth-result")
        claimed = db.execute(update(AccountOAuthAttempt).where(AccountOAuthAttempt.id == attempt.id,
            AccountOAuthAttempt.status == "ready", AccountOAuthAttempt.expires > _now(),
        ).values(status="connected", encrypted_payload=None)).rowcount
        if not claimed:
            return {"status": "processing"}
        try:
            payload = json.loads(broker.take_secret(reference, workspace_id=workspace_id, owner_id=session.user_id,
                connection_id=attempt.id, provider_id=attempt.provider_id, purpose="oauth-result"))
            config = configured(attempt.provider_id)
            if config is None:
                raise PermissionError("Credential infrastructure unavailable")
            with credential_http(), _client(app) as client:
                current_identity, _ = config.read_identity(client, AccountToken.model_validate(payload["token"]))
            if current_identity != payload["identity"]:
                raise PermissionError("Provider account changed")
        except (httpx.HTTPError, ValueError, PermissionError, KeyError):
            db.rollback()
            db.execute(update(AccountOAuthAttempt).where(AccountOAuthAttempt.id == attempt.id)
                       .values(status="failed", encrypted_payload=None))
            db.commit()
            raise HTTPException(409, "Account authorization must be repeated; no account was linked.") from None
        connection_id = account_key(workspace_id, session.user_id, attempt.provider_id)
        # Serialize identity adoption even when two attempts would choose different account keys.
        db.execute(update(Member).where(Member.workspace_id == workspace_id, Member.user_id == session.user_id)
                   .values(status=Member.status))
        accounts = db.scalars(select(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.workspace_id == workspace_id,
            SelfServiceConnectionRecord.owner_id == session.user_id,
            SelfServiceConnectionRecord.provider_id == attempt.provider_id,
        )).all()
        matching = [item for item in accounts
                    if SelfServiceConnectionView.model_validate_json(item.connection_json).external_account_id == payload["identity"]]
        if len(matching) > 1:
            raise HTTPException(409, "Duplicate account identity requires administrator reconciliation.")
        if matching:
            connection_id = matching[0].id
        elif payload.get("additional"):
            connection_id = "conn_" + _digest(f"oauth:{workspace_id}:{session.user_id}:{attempt.provider_id}:{payload['identity']}")[:28]
        db.execute(update(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.id == connection_id)
                   .values(updated_at=SelfServiceConnectionRecord.updated_at))
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if row is not None and row.status == "CONNECTED":
            existing = SelfServiceConnectionView.model_validate_json(row.connection_json)
            if existing.external_account_id != payload["identity"]:
                raise HTTPException(409, "Disconnect the existing account before switching identities.")
        previous_ref = row.credential_ref if row else None
        previous_view = SelfServiceConnectionView.model_validate_json(row.connection_json) if row else None
        ref = broker.store_secret(workspace_id=workspace_id, owner_id=session.user_id, connection_id=connection_id,
                                 provider_id=attempt.provider_id, plaintext_secret=AccountToken.model_validate(payload["token"]).model_dump_json())
        try:
            view = SelfServiceConnectionView(connection_id=connection_id, provider_id=attempt.provider_id,
                display_name=payload["label"], external_account_id=payload["identity"], owner_id=session.user_id,
                workspace_id=workspace_id, auth_strategy="oauth2_pkce", status="CONNECTED", health_status="healthy",
                project_id=row.project_id if row else None, ownership_scope=row.ownership_scope if row else "PERSONAL",
                organization_id=previous_view.organization_id if previous_view else None,
                credential_ref=ref, verified_at=datetime.now(UTC).isoformat(), revision=row.revision + 1 if row else 1)
            view.credential_version = broker.credential_version(ref, workspace_id=workspace_id,
                owner_id=session.user_id, connection_id=connection_id, provider_id=attempt.provider_id)
            if row is None:
                row = SelfServiceConnectionRecord(id=connection_id, workspace_id=workspace_id, owner_id=session.user_id,
                                                  provider_id=attempt.provider_id)
                db.add(row)
            row.connection_json, row.status, row.updated_at = view.model_dump_json(), view.status, _now()
            row.revision, row.credential_ref = view.revision, ref
            if attempt.provider_id == "gitlab":
                db.flush()
                grant = ResourceGrantView(grant_id="rg_" + row.id, connection_id=row.id, workspace_id=workspace_id,
                    actor_id=session.user_id, provider_id="gitlab", resource_id=f"gitlab-account:{view.external_account_id}",
                    granted_by=session.user_id, permitted_operations=[CAPABILITY_ID], revision=row.revision, subject_scope="USER")
                db.merge(ResourceGrantRecord(id=grant.grant_id, connection_id=row.id, workspace_id=workspace_id,
                    actor_id=session.user_id, resource_id=grant.resource_id, status="ACTIVE", grant_json=grant.model_dump_json(),
                    updated_at=_now()))
            audit(db, workspace_id, session.user_id, "connection.oauth.connected", connection_id, "allowed", attempt.provider_id)
            db.commit()
        except Exception as exc:
            db.rollback()
            broker.revoke_secret(ref, workspace_id=workspace_id, owner_id=session.user_id)
            if isinstance(exc, IntegrityError):
                raise HTTPException(409, "The account changed during authorization. Try again.") from None
            raise
        if previous_ref:
            broker.revoke_secret(previous_ref, workspace_id=workspace_id, owner_id=session.user_id)
        return {"status": "connected"}

    @router.get(base + "/gitlab/projects")
    def gitlab_projects(workspace_id: str, session=authenticated, db=database):
        member = membership(db, session, workspace_id)
        control = enforce_control(db, workspace_id, mutating=False)
        row = authorize_gitlab_projects(db, workspace_id, session, member.role, control)
        return read_gitlab_projects(app, factory, broker, row, 25)
