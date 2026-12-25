"""Opaque platform credential resolution, independent of connected accounts."""

import hashlib
import json
import os
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select

from foundation.authorization import Principal, authorize
from foundation.persistence import PersistenceUnavailable
from foundation.store import ApiToken, Session, User


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def allowed_methods(*, production=False, origin=None):
    configured = os.getenv("MERCURIVOPS_AUTH_METHODS")
    if production and not configured:
        raise PersistenceUnavailable("Explicit production authentication methods are required.")
    methods = frozenset((configured or "local,github").split(","))
    if not methods or not methods <= {"local", "github", "oidc"}:
        raise PersistenceUnavailable("Unsupported authentication configuration.")
    if production:
        url = urlsplit(origin or "")
        if (
            url.scheme != "https"
            or not url.netloc
            or url.username
            or url.query
            or url.fragment
            or url.path not in {"", "/"}
        ):
            raise PersistenceUnavailable("Production authentication requires an exact HTTPS application origin.")
        if "github" in methods:
            raise PersistenceUnavailable(
                "Legacy GitHub platform login is development-only; account connectors remain separate."
            )
    return methods


def active_user(db, user_id):
    user = db.get(User, user_id, populate_existing=True)
    if user is None or user.status != "ACTIVE":
        raise HTTPException(401, "Sign in to continue.")
    return user


def resolve_authentication(db, request, *, cookie_name, route_scopes, methods, production=False):
    header = request.headers.get("authorization", "")
    raw_cookie = request.cookies.get(cookie_name)
    current = int(time.time())
    if header:
        if not header.startswith("Bearer ") or not header[7:].strip():
            raise HTTPException(401, "Invalid authentication credential.")
        raw = header[7:].strip()
        token = db.scalar(
            select(ApiToken).where(ApiToken.token_hash == digest(raw)).execution_options(populate_existing=True)
        )
        if token is not None:
            if production and token.expires_at is None:
                raise HTTPException(401, "Replace this API token with an expiring credential.")
            if token.revoked or (token.expires_at is not None and token.expires_at <= current):
                raise HTTPException(401, "Invalid authentication credential.")
            active_user(db, token.created_by)
            if request.path_params.get("workspace_id") not in {None, token.workspace_id}:
                raise HTTPException(404, "Workspace not found.")
            route = request.scope["route"].path.removeprefix("/api/v1")
            required = route_scopes.get((request.method, route))
            try:
                scopes = json.loads(token.scopes)
            except (TypeError, ValueError):
                scopes = []
            if not required or not isinstance(scopes, list) or required not in scopes:
                raise HTTPException(403, "API token is not authorized for this operation.")
            principal = Principal(
                token.created_by,
                "api:" + token.id,
                kind="service",
                credential_id=token.id,
                authentication_method="api_token",
                channel="api",
                expires_at=token.expires_at,
                scoped_workspace_id=token.workspace_id,
            )
            record = SimpleNamespace(
                user_id=token.created_by, github_token=None, scoped_workspace_id=token.workspace_id
            )
        else:
            record = db.get(Session, digest("native-session:" + raw), populate_existing=True)
            principal = None
            if record is not None:
                principal = Principal(
                    record.user_id,
                    record.user_id,
                    credential_id=record.id,
                    authentication_method=record.auth_method,
                    channel="native",
                    expires_at=record.expires,
                )
        if raw_cookie:
            cookie = db.get(Session, digest(raw_cookie), populate_existing=True)
            if cookie and cookie.expires > current and principal and cookie.user_id != principal.user_id:
                raise HTTPException(401, "Conflicting authenticated identities.")
    else:
        record = db.get(Session, digest(raw_cookie or ""), populate_existing=True)
        principal = (
            Principal(
                record.user_id,
                record.user_id,
                credential_id=record.id,
                authentication_method=record.auth_method,
                channel="web",
                expires_at=record.expires,
            )
            if record
            else None
        )
    if principal is None or (principal.expires_at is not None and principal.expires_at <= current):
        raise HTTPException(401, "Sign in to continue.")
    user = active_user(db, principal.user_id)
    if principal.kind == "human" and (record.auth_version != user.auth_version or record.auth_method not in methods):
        raise HTTPException(401, "Sign in to continue.")
    workspace_id = request.path_params.get("workspace_id")
    if workspace_id:
        path = request.url.path.rstrip("/")
        read = request.method in {"GET", "HEAD", "OPTIONS"} or path.endswith(("/chat", "/search"))
        decision = authorize(
            db, principal, workspace_id=workspace_id, action="workspace.read" if read else "workspace.write"
        )
        if not decision.allowed:
            raise HTTPException(404, "Workspace not found.")
    record.principal = principal
    request.state.principal = principal
    return record


def bind_session_principal(db, record, *, methods):
    """Attach a Principal to a stored session reloaded outside request authentication.

    Applies the same expiry, account, credential-version and sign-in method checks as a request.
    """
    if record is None or record.expires <= int(time.time()):
        raise HTTPException(401, "Sign in to continue.")
    user = active_user(db, record.user_id)
    if record.auth_version != user.auth_version or record.auth_method not in methods:
        raise HTTPException(401, "Sign in to continue.")
    record.principal = Principal(
        record.user_id,
        record.user_id,
        credential_id=record.id,
        authentication_method=record.auth_method,
        expires_at=record.expires,
    )
    return record


def credential_current(db, principal):
    """Recheck before an agent/tool consequential boundary; never reuse a decision."""
    try:
        user = active_user(db, principal.user_id)
    except HTTPException:
        return False
    if principal.kind == "service":
        token = db.get(ApiToken, principal.credential_id, populate_existing=True)
        return bool(
            token
            and token.created_by == user.id
            and not token.revoked
            and (token.expires_at is None or token.expires_at > int(time.time()))
        )
    row = db.get(Session, principal.credential_id, populate_existing=True)
    return bool(
        row and row.user_id == user.id and row.expires > int(time.time()) and row.auth_version == user.auth_version
    )
