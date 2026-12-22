"""Managed integration routes (Composio Sessions API) with canonical MercurivOps authorization & resume (P3.1)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import uuid
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update

from foundation.agent_runtime.chat_contract import sanitize_payload, serialize_turn_result
from foundation.store import (
    AccountOAuthAttempt,
    AgentRun,
    ChatMessage,
    GraphRunEvent,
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
    create_composio_adapter_for_app,
    effective_execution_mode_label,
    get_app_composio_session_manager,
    validate_repository_full_name,
)
from foundation.v3.connection_broker import (
    ResourceGrantView,
    SelfServiceConnectionView,
    check_resource_authority,
)
from foundation.v3.managed_observability import get_app_managed_metrics

READ_OP = "github.account.repository.read"
MANAGED_REPO_RESOURCE_PREFIX = "github-repository:managed:"
_MANAGED_REPO_RESOURCE_RE = re.compile(r"^github-repository:managed:([1-9][0-9]*)$")


def canonical_managed_resource_id(repository_id: int) -> str:
    return f"{MANAGED_REPO_RESOURCE_PREFIX}{repository_id}"


def parse_managed_resource_id(resource_id: str | None) -> int | None:
    match = _MANAGED_REPO_RESOURCE_RE.match(resource_id or "")
    return int(match.group(1)) if match else None


def _parse_run_json(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _append_run_event(db, run_id: str, kind: str, payload: dict[str, Any] | None = None) -> None:
    try:
        max_seq = db.scalar(select(func.max(GraphRunEvent.sequence)).where(GraphRunEvent.run_id == run_id))
        db.add(GraphRunEvent(
            run_id=run_id,
            sequence=int(max_seq or 0) + 1,
            kind=kind[:80],
            timestamp_ms=int(time.time() * 1000),
            payload_json=json.dumps(sanitize_payload({"phase": kind, **(payload or {})})),
        ))
        db.flush()
    except Exception:
        return


def _mirror_run_events(db, source_run_id: str | None, target_run_id: str) -> None:
    if not source_run_id or source_run_id == target_run_id:
        return
    try:
        source_rows = db.scalars(select(GraphRunEvent).where(
            GraphRunEvent.run_id == source_run_id,
        ).order_by(GraphRunEvent.sequence.asc())).all()
        if not source_rows:
            return
        max_seq = db.scalar(select(func.max(GraphRunEvent.sequence)).where(GraphRunEvent.run_id == target_run_id))
        next_seq = int(max_seq or 0) + 1
        for row in source_rows:
            db.add(GraphRunEvent(
                run_id=target_run_id,
                sequence=next_seq,
                kind=row.kind,
                timestamp_ms=row.timestamp_ms,
                payload_json=row.payload_json,
            ))
            next_seq += 1
    except Exception:
        return


def canonical_managed_grant_label(grant_json: str, *, resource_id: str | None = None) -> str | None:
    try:
        gv = ResourceGrantView.model_validate_json(grant_json)
    except ValueError:
        return None
    if gv.provider_id != "github" or parse_managed_resource_id(gv.resource_id) is None:
        return None
    if resource_id is not None and gv.resource_id != resource_id:
        return None
    try:
        return validate_repository_full_name(gv.resource_label or "")
    except ValueError:
        return None


def canonical_managed_grant_identity(gv: ResourceGrantView) -> tuple[int, str] | None:
    repository_id = parse_managed_resource_id(gv.resource_id)
    if repository_id is None or repository_id <= 0 or gv.provider_id != "github":
        return None
    try:
        label = validate_repository_full_name(gv.resource_label or "")
    except ValueError:
        return None
    return repository_id, label


class ConnectLinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    callback_url: str = Field(min_length=8, max_length=512)
    run_id: str | None = Field(default=None, max_length=64)
    thread_id: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=64)
    auth_config_id: str | None = Field(default=None, max_length=128)


class ManagedRepoGrantBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_full_name: str = Field(min_length=3, max_length=256)

    @field_validator("repository_full_name")
    @classmethod
    def _validate_repository_full_name(cls, value: str) -> str:
        return validate_repository_full_name(value)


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


RESUMING_LEASE_SECONDS = 60


class ResumeReconcileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["reopen_interrupt", "mark_failed"]
    reason: str = Field(default="operator_reconciliation", min_length=3, max_length=256)


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


MANAGED_CALLBACK_PATH = "/api/v1/managed-integrations/callback"
_MANAGED_CALLBACK_ATTEMPT_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ManagedCallbackUrlError(ValueError):
    """Raised when a managed OAuth callback URL violates the trusted-origin contract."""


class ManagedCallbackConfigError(ManagedCallbackUrlError):
    """Raised when the trusted MercurivOps public API origin is not configured safely."""


class ManagedCallbackStateError(ValueError):
    """Raised when a provider-supplied OAuth state does not match the stored attempt."""


def _reject_unsafe_url_chars(raw: str, *, label: str) -> None:
    if not raw or raw != raw.strip():
        raise ManagedCallbackUrlError(f"{label} contains leading or trailing whitespace.")
    for ch in raw:
        if ord(ch) < 0x20 or ord(ch) >= 0x7f or ch in {" ", "\t", "\r", "\n", "\\"}:
            raise ManagedCallbackUrlError(f"{label} contains invalid characters.")


def _explicit_port(parts) -> int | None:
    netloc = parts.netloc
    if netloc.startswith("["):
        end = netloc.find("]")
        if end == -1:
            raise ManagedCallbackUrlError("Ambiguous host/port combination.")
        rest = netloc[end + 1:]
        if rest and not rest.startswith(":"):
            raise ManagedCallbackUrlError("Ambiguous host/port combination.")
        port_part = rest[1:] if rest.startswith(":") else None
    else:
        if netloc.count(":") > 1:
            raise ManagedCallbackUrlError("Ambiguous host/port combination.")
        port_part = netloc.rsplit(":", 1)[1] if ":" in netloc else None
    if port_part is None:
        return None
    if not port_part.isascii() or not port_part.isdigit():
        raise ManagedCallbackUrlError("Ambiguous host/port combination.")
    if len(port_part) > 1 and port_part.startswith("0"):
        raise ManagedCallbackUrlError("Ambiguous host/port combination.")
    port = int(port_part)
    if not (1 <= port <= 65535):
        raise ManagedCallbackUrlError("Ambiguous host/port combination.")
    return port


def _validated_hostname(parts, *, label: str) -> str:
    try:
        host = parts.hostname
    except ValueError:
        raise ManagedCallbackUrlError(f"{label} is malformed.") from None
    if not host:
        raise ManagedCallbackUrlError(f"{label} is missing a host.")
    host_lower = host.lower()
    if "%" in host_lower or "@" in host_lower or host_lower.endswith("."):
        raise ManagedCallbackUrlError(f"{label} has an ambiguous host.")
    if host_lower in _LOOPBACK_HOSTS:
        return host_lower
    if not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*",
        host_lower,
    ):
        raise ManagedCallbackUrlError(f"{label} has an invalid host.")
    return host_lower


def _trusted_callback_origin() -> tuple[str, str, int | None, str, str]:
    raw = os.getenv("MERCURIVOPS_PUBLIC_API", "")
    if not isinstance(raw, str) or not raw.strip():
        raise ManagedCallbackConfigError("MercurivOps public API origin is not configured.")
    raw = raw.strip()
    try:
        _reject_unsafe_url_chars(raw, label="Configured public API origin")
        if raw.startswith("//") or "#" in raw or "?" in raw:
            raise ManagedCallbackUrlError("Configured public API origin is ambiguous.")
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in {"https", "http"}:
            raise ManagedCallbackUrlError("Configured public API origin uses an unsupported scheme.")
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise ManagedCallbackUrlError("Configured public API origin contains ambiguous credentials.")
        host = _validated_hostname(parts, label="Configured public API origin")
        port = _explicit_port(parts)
    except ManagedCallbackUrlError as exc:
        raise ManagedCallbackConfigError(str(exc)) from None
    except ValueError:
        raise ManagedCallbackConfigError("Configured public API origin is malformed.") from None
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ManagedCallbackConfigError("Configured HTTP public API origin must be loopback.")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ManagedCallbackConfigError("Configured public API origin must not include a path, query, or fragment.")
    return scheme, host, port, parts.netloc.lower(), f"{scheme}://{parts.netloc}"


def trusted_managed_public_api_base() -> str:
    return _trusted_callback_origin()[4]


def validate_managed_callback_url(url: str, *, attempt_id: str | None = None) -> str:
    """Constrain managed OAuth callback URLs to the explicitly configured trusted origin."""
    if not isinstance(url, str):
        raise ManagedCallbackUrlError("Callback URL must be a string.")
    _reject_unsafe_url_chars(url, label="Callback URL")
    if url.startswith("//"):
        raise ManagedCallbackUrlError("Callback URL must be absolute and use the configured trusted origin.")
    origin_scheme, origin_host, origin_port, origin_netloc, _base = _trusted_callback_origin()
    if "#" in url:
        raise ManagedCallbackUrlError("Callback URL must not include a fragment.")
    try:
        parts = urlsplit(url)
        cand_scheme = parts.scheme.lower()
        cand_port = _explicit_port(parts)
        cand_host = _validated_hostname(parts, label="Callback URL")
    except ManagedCallbackUrlError:
        raise
    except ValueError:
        raise ManagedCallbackUrlError("Callback URL is malformed.") from None
    if cand_scheme != origin_scheme:
        raise ManagedCallbackUrlError("Callback URL must use the configured trusted origin.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ManagedCallbackUrlError("Callback URL contains ambiguous credentials.")
    if cand_host != origin_host or cand_port != origin_port or parts.netloc.lower() != origin_netloc:
        raise ManagedCallbackUrlError("Callback URL must match the configured trusted host and port.")
    if parts.path != MANAGED_CALLBACK_PATH:
        raise ManagedCallbackUrlError("Callback URL must target the managed authorization callback path.")
    if parts.query:
        if url.count("?") != 1:
            raise ManagedCallbackUrlError("Callback URL query is ambiguous.")
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        keys = [key for key, _value in pairs]
        if len(pairs) != 1 or len(set(keys)) != 1 or keys[0] != "attempt_id":
            raise ManagedCallbackUrlError("Callback URL query is not permitted.")
        supplied = pairs[0][1]
        if not _MANAGED_CALLBACK_ATTEMPT_RE.fullmatch(supplied):
            raise ManagedCallbackUrlError("Callback URL attempt binding is malformed.")
        if attempt_id is not None and not hmac.compare_digest(supplied, attempt_id):
            raise ManagedCallbackUrlError("Callback URL attempt binding does not match.")
    elif "?" in url:
        raise ManagedCallbackUrlError("Callback URL query is ambiguous.")
    return url


def validate_managed_callback_state(attempt: AccountOAuthAttempt, state: str | None) -> str:
    """Validate provider-supplied OAuth state against the stored one-time state hash.

    The managed provider link contract currently returns the bare callback URL and
    does not supply an OAuth `state` parameter. When state is absent this function
    makes that explicit with `state_unavailable`; when it is supplied, it must
    match the stored hash in constant time.
    """
    if state is None:
        return "state_unavailable"
    stored = str(attempt.state_hash or "")
    if not stored or not hmac.compare_digest(_digest(str(state)), stored):
        raise ManagedCallbackStateError("Authorization state mismatch.")
    return "state_verified"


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

    def _state_epoch_for(workspace_id: str, connected_account_id: str) -> str:
        from sqlalchemy.exc import SQLAlchemyError

        from foundation.store import WorkspaceControl
        try:
            with factory() as db:
                ctrl_row = db.get(WorkspaceControl, workspace_id)
                ks = ctrl_row.kill_switch_state if ctrl_row is not None else "normal"
                ks_ts = ctrl_row.updated_at if ctrl_row is not None else 0
                if ks == "emergency_halt":
                    raise ComposioDenied("Execution blocked by emergency_halt.")
                conn_rows = db.scalars(
                    select(SelfServiceConnectionRecord)
                    .where(
                        SelfServiceConnectionRecord.workspace_id == workspace_id,
                        SelfServiceConnectionRecord.credential_ref == connected_account_id,
                    )
                    .order_by(SelfServiceConnectionRecord.id)
                ).all()
                if not conn_rows or any(r.status != "CONNECTED" for r in conn_rows):
                    raise ComposioDenied("Managed connection is unavailable or revoked.")
                conn_parts = [f"{r.id}:{r.status}:{r.revision}:{r.updated_at}" for r in conn_rows]
                all_grants = db.scalars(
                    select(ResourceGrantRecord)
                    .where(
                        ResourceGrantRecord.workspace_id == workspace_id,
                        ResourceGrantRecord.connection_id.in_([r.id for r in conn_rows]),
                    )
                    .order_by(ResourceGrantRecord.id)
                ).all()
                grant_parts: list[str] = []
                for g in all_grants:
                    try:
                        g_rev = ResourceGrantView.model_validate_json(g.grant_json).revision
                    except ValueError:
                        g_rev = -1
                    grant_parts.append(f"{g.id}:{g.status}:{g_rev}:{g.updated_at}")
                raw_epoch = f"{ks}:{ks_ts}|{'/'.join(conn_parts)}|{'/'.join(grant_parts)}"
                return hashlib.sha256(raw_epoch.encode("utf-8")).hexdigest()[:24]
        except (ComposioDenied, ComposioUnavailable):
            raise
        except (SQLAlchemyError, Exception):
            raise ComposioUnavailable("Authorization state could not be verified; failing closed.") from None

    def _adapter() -> ComposioSessionAdapter:
        return create_composio_adapter_for_app(
            app.state,
            session_manager=get_app_composio_session_manager(app.state),
            state_epoch_fn=_state_epoch_for,
            metrics=get_app_managed_metrics(app.state),
        )

    def _metrics():
        return get_app_managed_metrics(app.state)

    def _record_detached_audit(workspace_id: str, actor_id: str, action: str,
                               target: str, decision: str, detail: str) -> None:
        """Persist a failure audit event independently of a rolled-back request transaction."""
        try:
            with factory() as audit_db:
                audit(audit_db, workspace_id, actor_id, action, target, decision, detail)
                audit_db.commit()
        except Exception:
            pass

    def _tool_metric_label(tool_slug: str) -> str:
        return tool_slug if tool_slug in ALLOWED_GITHUB_READ_TOOLS else "other"

    def _tool_audit_detail(tool_slug: str, *, mode: str | None = None,
                           session_id: str | None = None, purpose: str | None = None,
                           reason: str | None = None) -> str:
        detail = f"{tool_slug}|mode={mode or effective_execution_mode_label()}"
        if session_id:
            detail = f"{detail}|session={session_id}"
        if purpose:
            detail = f"{detail}|purpose={purpose}"
        if reason:
            safe = str(reason).replace("\n", " ").replace("\r", " ")[:160]
            detail = f"{detail}|reason={safe}"
        return detail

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
        try:
            if callback_url:
                cb = validate_managed_callback_url(callback_url, attempt_id=attempt_id)
            else:
                cb = validate_managed_callback_url(
                    f"{trusted_managed_public_api_base()}{MANAGED_CALLBACK_PATH}?attempt_id={attempt_id}",
                    attempt_id=attempt_id,
                )
        except ManagedCallbackConfigError as exc:
            _record_detached_audit(
                workspace_id, user_id, "managed.auth.denied", attempt_id,
                "denied", f"toolkit={toolkit}|reason=callback_origin_unconfigured",
            )
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="requested", outcome="denied", purpose="in_chat_auth",
            )
            raise HTTPException(503, str(exc)) from None
        except ManagedCallbackUrlError as exc:
            _record_detached_audit(
                workspace_id, user_id, "managed.auth.denied", attempt_id,
                "denied", f"toolkit={toolkit}|reason=callback_url_invalid",
            )
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="requested", outcome="denied", purpose="in_chat_auth",
            )
            raise HTTPException(400, str(exc)) from None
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
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="requested", outcome="unavailable", purpose="in_chat_auth",
            )
            _record_detached_audit(
                workspace_id, user_id, "managed.auth.unavailable", attempt_id,
                "unavailable", f"toolkit={toolkit}|reason=connect_link_unavailable",
            )
            raise HTTPException(503, str(exc)) from None
        except ComposioDenied as exc:
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="requested", outcome="denied", purpose="in_chat_auth",
            )
            _record_detached_audit(
                workspace_id, user_id, "managed.auth.denied", attempt_id,
                "denied", f"toolkit={toolkit}|reason=connect_link_denied",
            )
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
        _metrics().increment(
            "mercurivops_managed_auth_events_total",
            event="requested", outcome="allowed", purpose="in_chat_auth",
        )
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

    def create_in_chat_grant_requirement(
        db,
        *,
        workspace_id: str,
        user_id: str,
        session_id: str,
        toolkit: str = "github",
        resource_id: str | None = None,
        connection_id: str | None = None,
        run_id: str | None = None,
        thread_id: str | None = None,
        conversation_id: str | None = None,
    ) -> ManagedAuthRequirement:
        """Create a local (non-OAuth) attempt for an already-connected account that still needs a repository grant."""
        conn_id = None
        query = select(SelfServiceConnectionRecord).where(
            SelfServiceConnectionRecord.workspace_id == workspace_id,
            SelfServiceConnectionRecord.owner_id == user_id,
            SelfServiceConnectionRecord.provider_id == toolkit,
            SelfServiceConnectionRecord.status == "CONNECTED",
        )
        if connection_id:
            query = query.where(SelfServiceConnectionRecord.id == connection_id)
        rows = db.scalars(
            query.order_by(SelfServiceConnectionRecord.updated_at.desc())
            .execution_options(populate_existing=True)
        ).all()
        for row in rows:
            try:
                conn_view = SelfServiceConnectionView.model_validate_json(row.connection_json)
            except ValueError:
                continue
            if (
                conn_view.connection_id == row.id
                and conn_view.workspace_id == workspace_id
                and conn_view.owner_id == row.owner_id
                and conn_view.provider_id == toolkit
                and conn_view.auth_strategy == "composio_managed"
                and conn_view.status == "CONNECTED"
                and conn_view.health_status not in {"revoked", "degraded"}
                and conn_view.rotation_pending is None
                and not conn_view.revocation_pending
                and row.credential_ref
                and conn_view.credential_ref
                and str(row.credential_ref) == str(conn_view.credential_ref)
            ):
                conn_id = row.id
                break
        if not conn_id:
            raise HTTPException(409, "AUTH_REQUIRED: Connect your GitHub account before granting repository access.")
        attempt_id = build_managed_auth_attempt_id()
        try:
            cb = validate_managed_callback_url(
                f"{trusted_managed_public_api_base()}{MANAGED_CALLBACK_PATH}?attempt_id={attempt_id}",
                attempt_id=attempt_id,
            )
        except ManagedCallbackConfigError as exc:
            raise HTTPException(503, str(exc)) from None
        except ManagedCallbackUrlError as exc:
            raise HTTPException(400, str(exc)) from None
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
            status="connected",
            encrypted_payload=json.dumps({
                "purpose": "in_chat_grant",
                "connection_id": conn_id,
                "resource_id": resource_id,
                "run_id": run_id,
                "thread_id": thread_id,
                "conversation_id": conversation_id,
            }),
        ))
        audit(db, workspace_id, user_id, "managed.grant.required", attempt_id, "allowed", f"toolkit={toolkit}|connection={conn_id}")
        _metrics().increment(
            "mercurivops_managed_auth_events_total",
            event="requested", outcome="allowed", purpose="in_chat_grant",
        )
        return ManagedAuthRequirement(
            requirement="RESOURCE_GRANT_REQUIRED",
            provider_id=toolkit,
            toolkit=toolkit,
            purpose="in_chat_grant",
            authorize_url=None,
            attempt_id=attempt_id,
            expires_at=expires,
            workspace_id=workspace_id,
            user_id=user_id,
            run_id=run_id,
            thread_id=thread_id,
            message="Grant repository access to continue this CI investigation.",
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
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="completed", outcome="denied", purpose="in_chat_auth",
            )
            _record_detached_audit(
                attempt.workspace_id, actor_user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit}|reason=account_verification_denied",
            )
            raise HTTPException(403, str(exc)) from None
        except ComposioUnavailable as exc:
            db.rollback()
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="completed", outcome="unavailable", purpose="in_chat_auth",
            )
            _record_detached_audit(
                attempt.workspace_id, actor_user_id, "managed.auth.unavailable", attempt.id,
                "unavailable", f"toolkit={toolkit}|reason=account_verification_unavailable",
            )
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
        _metrics().increment(
            "mercurivops_managed_auth_events_total",
            event="completed", outcome="allowed", purpose="in_chat_auth",
        )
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
        state: Annotated[str | None, Query(max_length=256)] = None,
        db=database,
    ):
        attempt = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        now = int(time.time())
        if not attempt or not attempt.provider_id.startswith("composio:") or attempt.expires <= now:
            raise HTTPException(400, "Managed authorization request is invalid or expired.")
        toolkit_key = attempt.provider_id.split(":", 1)[1] if ":" in attempt.provider_id else attempt.provider_id
        try:
            validate_managed_callback_url(attempt.callback_uri, attempt_id=attempt.id)
        except ManagedCallbackUrlError as exc:
            _record_detached_audit(
                attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_uri_invalid",
            )
            raise HTTPException(400, str(exc)) from None
        try:
            validate_managed_callback_state(attempt, state)
        except ManagedCallbackStateError as exc:
            _record_detached_audit(
                attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_state_mismatch",
            )
            raise HTTPException(400, str(exc)) from None
        sess = db.get(Session, attempt.session_id)
        if not sess or sess.user_id != attempt.user_id or sess.expires <= now:
            raise HTTPException(400, "The initiating session is no longer active.")
        if status and status.lower() in {"failed", "error", "cancelled", "denied"}:
            if attempt.status != "pending":
                safe_status = re.sub(r"[^A-Za-z0-9_-]", "_", str(attempt.status or "unknown"))[:32]
                _record_detached_audit(
                    attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                    "denied", f"toolkit={toolkit_key}|reason=callback_attempt_{safe_status}",
                )
                raise HTTPException(409, f"Authorization attempt already finalized (status={attempt.status}).")
            attempt.status = "cancelled"
            attempt.encrypted_payload = None
            audit(
                db, attempt.workspace_id, attempt.user_id, "managed.auth.cancelled", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_status_{status.lower()[:32]}",
            )
            db.commit()
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="cancelled", outcome="denied", purpose="in_chat_auth",
            )
            return HTMLResponse("<html><body><h2>Authorization cancelled</h2><p>Return to MercurivOps.</p></body></html>")
        if attempt.status == "connected":
            _record_detached_audit(
                attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_reused",
            )
            raise HTTPException(409, "Authorization attempt already consumed.")
        if attempt.status != "pending":
            safe_status = re.sub(r"[^A-Za-z0-9_-]", "_", str(attempt.status or "unknown"))[:32]
            _record_detached_audit(
                attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_attempt_{safe_status}",
            )
            raise HTTPException(409, f"Authorization attempt already finalized (status={attempt.status}).")
        try:
            _finalize_managed_attempt(db, attempt=attempt, actor_user_id=attempt.user_id)
        except HTTPException as exc:
            if exc.status_code == 409:
                _record_detached_audit(
                    attempt.workspace_id, attempt.user_id, "managed.auth.denied", attempt.id,
                    "denied", f"toolkit={toolkit_key}|reason=callback_reused",
                )
            raise
        return HTMLResponse("<html><body><h2>Authorization received</h2><p>You can close this tab and return to MercurivOps.</p></body></html>")

    @router.post("/workspaces/{workspace_id}/managed-integrations/attempts/{attempt_id}/complete")
    def complete_managed_auth(workspace_id: str, attempt_id: str, session=authenticated, db=database):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=True)
        attempt = db.get(AccountOAuthAttempt, attempt_id, populate_existing=True)
        if (not attempt or attempt.workspace_id != workspace_id or attempt.user_id != session.user_id
                or not attempt.provider_id.startswith("composio:")):
            raise HTTPException(404, "Managed authorization attempt not found.")
        toolkit_key = attempt.provider_id.split(":", 1)[1] if ":" in attempt.provider_id else attempt.provider_id
        try:
            validate_managed_callback_url(attempt.callback_uri, attempt_id=attempt.id)
        except ManagedCallbackUrlError as exc:
            _record_detached_audit(
                attempt.workspace_id, session.user_id, "managed.auth.denied", attempt.id,
                "denied", f"toolkit={toolkit_key}|reason=callback_uri_invalid",
            )
            raise HTTPException(400, str(exc)) from None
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
            audit(db, workspace_id, session.user_id, "managed.auth.cancelled", attempt.id, "denied", "reason=user_cancelled")
            db.commit()
            _metrics().increment(
                "mercurivops_managed_auth_events_total",
                event="cancelled", outcome="denied", purpose="in_chat_auth",
            )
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
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        mode = effective_execution_mode_label()
        if (
            view.auth_strategy != "composio_managed"
            or row.provider_id != "github"
            or view.provider_id != "github"
            or not row.credential_ref
        ):
            audit(db, workspace_id, session.user_id, "managed.repository.grant_denied", connection_id, "denied", "invalid_connection")
            db.commit()
            _metrics().increment(
                "mercurivops_managed_repository_grant_events_total",
                event="grant", outcome="invalid_connection",
            )
            raise HTTPException(403, "Invalid managed connection state.")
        try:
            identity = _adapter().verify_repository_access(
                workspace_id=workspace_id,
                user_id=session.user_id,
                connected_account_id=row.credential_ref,
                repository_full_name=body.repository_full_name,
                toolkit="github",
            )
        except ComposioDenied as exc:
            session_id = getattr(exc, "session_id", None)
            detail = f"mode={mode}"
            if session_id:
                detail = f"{detail}|session={session_id}"
            detail = f"{detail}|reason={str(exc)[:160]}"
            audit(db, workspace_id, session.user_id, "managed.repository.grant_denied", connection_id, "denied", detail)
            db.commit()
            _metrics().increment(
                "mercurivops_managed_repository_grant_events_total",
                event="verification", outcome="denied",
            )
            raise HTTPException(403, str(exc)) from None
        except ComposioUnavailable as exc:
            session_id = getattr(exc, "session_id", None)
            detail = f"mode={mode}"
            if session_id:
                detail = f"{detail}|session={session_id}"
            detail = f"{detail}|reason={str(exc)[:160]}"
            audit(db, workspace_id, session.user_id, "managed.repository.grant_unavailable", connection_id, "unavailable", detail)
            db.commit()
            _metrics().increment(
                "mercurivops_managed_repository_grant_events_total",
                event="verification", outcome="unavailable",
            )
            raise HTTPException(503, str(exc)) from None
        audit(
            db, workspace_id, session.user_id, "managed.tool.executed", connection_id, "allowed",
            _tool_audit_detail(
                "GITHUB_GET_A_REPOSITORY", mode=mode,
                session_id=identity.session_id, purpose="repository_verification",
            ),
        )
        db.commit()
        _metrics().increment(
            "mercurivops_managed_tool_executions_total",
            tool="GITHUB_GET_A_REPOSITORY", mode=mode, outcome="executed",
        )
        _metrics().increment(
            "mercurivops_managed_repository_grant_events_total",
            event="verification", outcome="allowed",
        )
        if (
            identity.connected_account_id != row.credential_ref
            or identity.toolkit != "github"
            or identity.external_account_id != (view.external_account_id or "")
        ):
            audit(db, workspace_id, session.user_id, "managed.repository.grant_denied", connection_id, "denied", "identity_conflict")
            db.commit()
            _metrics().increment(
                "mercurivops_managed_repository_grant_events_total",
                event="grant", outcome="conflict",
            )
            raise HTTPException(403, "Managed connection identity conflicts with provider-observed account.")
        resource = canonical_managed_resource_id(identity.repository_id)
        canonical_label = identity.full_name
        existing = db.scalar(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.actor_id == session.user_id,
            ResourceGrantRecord.resource_id == resource,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True))
        if existing is not None:
            existing_label = canonical_managed_grant_label(existing.grant_json, resource_id=resource)
            if existing_label is None or existing_label.lower() != canonical_label.lower():
                audit(db, workspace_id, session.user_id, "managed.repository.grant_conflict", existing.id, "denied", resource)
                db.commit()
                _metrics().increment(
                    "mercurivops_managed_repository_grant_events_total",
                    event="grant", outcome="conflict",
                )
                raise HTTPException(409, "Existing repository grant conflicts with provider-observed identity.")
            _metrics().increment(
                "mercurivops_managed_repository_grant_events_total",
                event="grant", outcome="existing",
            )
            return {
                "grant_id": existing.id,
                "resource_id": resource,
                "repository_full_name": existing_label,
                "status": "ACTIVE",
            }
        grant_id = "rg_cmp_" + uuid.uuid4().hex[:24]
        grant = ResourceGrantView(
            grant_id=grant_id,
            connection_id=connection_id,
            workspace_id=workspace_id,
            actor_id=session.user_id,
            provider_id="github",
            resource_id=resource,
            resource_label=canonical_label,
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
        _metrics().increment(
            "mercurivops_managed_repository_grant_events_total",
            event="grant", outcome="granted",
        )
        return {
            "grant_id": grant_id,
            "resource_id": resource,
            "repository_full_name": canonical_label,
            "status": "ACTIVE",
        }

    def _authorize_managed_repo(db, *, workspace_id: str, user_id: str, connection_id: str, resource_id: str):
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if not row or row.workspace_id != workspace_id or row.status != "CONNECTED":
            raise HTTPException(403, "Managed connection is unavailable or revoked.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if (
            view.auth_strategy != "composio_managed"
            or row.provider_id != "github"
            or view.provider_id != "github"
            or not row.credential_ref
        ):
            raise HTTPException(403, "Invalid managed connection state.")
        if parse_managed_resource_id(resource_id) is None:
            raise HTTPException(403, "Repository grant identity is unverified; re-grant the repository.")
        grants = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.resource_id == resource_id,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True)).all()
        for stored in grants:
            if canonical_managed_grant_label(stored.grant_json, resource_id=resource_id) is None:
                continue
            gv = ResourceGrantView.model_validate_json(stored.grant_json)
            if check_resource_authority(
                db, actor_id=user_id, workspace_id=workspace_id,
                connection=view, grant=gv, operation_id=READ_OP,
            )[0]:
                return row, view, gv
        raise HTTPException(403, "Repository read grant is missing, unverified, or revoked.")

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
        grant_identity = canonical_managed_grant_identity(gv)
        if grant_identity is None:
            raise HTTPException(403, "Repository grant identity is unverified; re-grant the repository.")
        expected_repository_id, canonical_label = grant_identity
        mode = effective_execution_mode_label()
        tool_label = _tool_metric_label(body.tool_slug)
        try:
            res = _adapter().execute_governed_tool(
                workspace_id=workspace_id,
                user_id=session.user_id,
                connected_account_id=row.credential_ref,
                tool_slug=body.tool_slug,
                arguments=body.arguments,
                authorized_repository_full_name=canonical_label,
                expected_repository_id=expected_repository_id,
            )
        except ComposioDenied as exc:
            detail = _tool_audit_detail(
                body.tool_slug, mode=mode, session_id=getattr(exc, "session_id", None),
            )
            audit(
                db,
                workspace_id,
                session.user_id,
                "managed.tool.denied",
                connection_id,
                "denied",
                detail,
            )
            db.commit()
            _metrics().increment(
                "mercurivops_managed_tool_denials_total", tool=tool_label, mode=mode,
            )
            _metrics().increment(
                "mercurivops_managed_tool_executions_total",
                tool=tool_label, mode=mode, outcome="denied",
            )
            raise HTTPException(403, str(exc)) from None
        except ComposioUnavailable as exc:
            detail = _tool_audit_detail(
                body.tool_slug, mode=mode, session_id=getattr(exc, "session_id", None),
                reason=str(exc),
            )
            audit(
                db,
                workspace_id,
                session.user_id,
                "managed.tool.unavailable",
                connection_id,
                "unavailable",
                detail,
            )
            db.commit()
            _metrics().increment(
                "mercurivops_managed_tool_unavailable_total", tool=tool_label, mode=mode,
            )
            _metrics().increment(
                "mercurivops_managed_tool_executions_total",
                tool=tool_label, mode=mode, outcome="unavailable",
            )
            raise HTTPException(503, str(exc)) from None
        execution_mode = res.get("execution_mode", mode)
        detail = _tool_audit_detail(
            body.tool_slug, mode=execution_mode, session_id=res.get("session_id"),
        )
        audit(db, workspace_id, session.user_id, "managed.tool.executed", connection_id, "allowed", detail)
        db.commit()
        _metrics().increment(
            "mercurivops_managed_tool_executions_total",
            tool=tool_label, mode=execution_mode, outcome="executed",
        )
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
                active_grants = db.scalars(select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id.in_(conn_ids),
                    ResourceGrantRecord.status == "ACTIVE",
                )).all()
                has_grant = any(
                    canonical_managed_grant_label(g.grant_json, resource_id=g.resource_id) is not None
                    for g in active_grants
                )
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
        def _resolve_managed_connection(
            db, *, workspace_id: str, user_id: str, toolkit: str = "github", connection_id: str | None = None
        ) -> tuple[str | None, str | None, str | None]:
            """Return (conn_id, requirement, reason) failing closed on ambiguous or invalid connections."""
            if connection_id:
                row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
                if not row or row.workspace_id != workspace_id or row.owner_id != user_id or row.provider_id != toolkit:
                    return None, "AUTH_REQUIRED", "Managed connection was not found in this workspace."
                if row.status != "CONNECTED":
                    return None, "AUTH_REQUIRED", "Managed connection is disconnected or revoked."
                try:
                    view = SelfServiceConnectionView.model_validate_json(row.connection_json)
                except ValueError:
                    return None, "AUTH_REQUIRED", "Managed connection record is invalid."
                if view.auth_strategy != "composio_managed" or not row.credential_ref:
                    return None, "AUTH_REQUIRED", "Managed connection is not active."
                return row.id, None, None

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
            if not managed:
                return None, "AUTH_REQUIRED", "Connect your GitHub account to continue."
            if len(managed) > 1:
                return None, "ACCOUNT_SELECTION_REQUIRED", "Multiple connected accounts exist; select a specific account."
            return managed[0].id, None, None

        def _resolve_managed_grant(
            db, *, workspace_id: str, user_id: str, connection_id: str, resource_id: str | None = None
        ) -> tuple[str | None, str | None, str | None]:
            """Return (resource_id, requirement, reason) failing closed on ambiguous or unverified grants."""
            if resource_id:
                return resource_id, None, None
            grants = db.scalars(select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.connection_id == connection_id,
                ResourceGrantRecord.actor_id == user_id,
                ResourceGrantRecord.status == "ACTIVE",
            )).all()
            valid: list[str] = []
            for g in grants:
                try:
                    gv = ResourceGrantView.model_validate_json(g.grant_json)
                except ValueError:
                    continue
                if canonical_managed_grant_identity(gv) is not None and g.resource_id not in valid:
                    valid.append(g.resource_id)
            if not valid:
                return None, "RESOURCE_GRANT_REQUIRED", "Select a repository grant to continue."
            if len(valid) > 1:
                return None, "RESOURCE_GRANT_REQUIRED", "Multiple repository grants exist; select a specific repository."
            return valid[0], None, None

        with factory() as db:
            conn_id, conn_req, conn_reason = _resolve_managed_connection(
                db, workspace_id=workspace_id, user_id=user_id, toolkit=toolkit, connection_id=connection_id
            )
            if conn_req or not conn_id:
                return {"requirement": conn_req or "AUTH_REQUIRED", "reason": conn_reason or "Connect your GitHub account to continue."}

            res_id, grant_req, grant_reason = _resolve_managed_grant(
                db, workspace_id=workspace_id, user_id=user_id, connection_id=conn_id, resource_id=resource_id
            )
            if grant_req or not res_id:
                return {"requirement": grant_req or "RESOURCE_GRANT_REQUIRED", "reason": grant_reason or "Select a repository grant to continue."}

            try:
                row, _view, gv = _authorize_managed_repo(
                    db, workspace_id=workspace_id, user_id=user_id,
                    connection_id=conn_id, resource_id=res_id,
                )
            except HTTPException as exc:
                return {"status": "denied", "reason": exc.detail}
            grant_identity = canonical_managed_grant_identity(gv)
            if grant_identity is None:
                return {"status": "denied", "reason": "Repository grant identity is unverified; re-grant the repository."}
            expected_repository_id, canonical_label = grant_identity
            mode = effective_execution_mode_label()
            tool_label = _tool_metric_label(tool_slug)
            try:
                res = _adapter().execute_governed_tool(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    connected_account_id=row.credential_ref,
                    tool_slug=tool_slug,
                    arguments=arguments,
                    authorized_repository_full_name=canonical_label,
                    expected_repository_id=expected_repository_id,
                )
            except ComposioDenied as exc:
                detail = _tool_audit_detail(
                    tool_slug, mode=mode, session_id=getattr(exc, "session_id", None),
                )
                audit(
                    db,
                    workspace_id,
                    user_id,
                    "managed.tool.denied",
                    conn_id,
                    "denied",
                    detail,
                )
                db.commit()
                _metrics().increment(
                    "mercurivops_managed_tool_denials_total", tool=tool_label, mode=mode,
                )
                _metrics().increment(
                    "mercurivops_managed_tool_executions_total",
                    tool=tool_label, mode=mode, outcome="denied",
                )
                return {"status": "denied", "reason": str(exc)}
            except ComposioUnavailable as exc:
                detail = _tool_audit_detail(
                    tool_slug, mode=mode, session_id=getattr(exc, "session_id", None),
                    reason=str(exc),
                )
                audit(
                    db,
                    workspace_id,
                    user_id,
                    "managed.tool.unavailable",
                    conn_id,
                    "unavailable",
                    detail,
                )
                db.commit()
                _metrics().increment(
                    "mercurivops_managed_tool_unavailable_total", tool=tool_label, mode=mode,
                )
                _metrics().increment(
                    "mercurivops_managed_tool_executions_total",
                    tool=tool_label, mode=mode, outcome="unavailable",
                )
                return {"status": "unavailable", "reason": str(exc)}
            execution_mode = res.get("execution_mode", mode)
            detail = _tool_audit_detail(
                tool_slug, mode=execution_mode, session_id=res.get("session_id"),
            )
            audit(db, workspace_id, user_id, "managed.tool.executed", conn_id, "allowed", detail)
            db.commit()
            _metrics().increment(
                "mercurivops_managed_tool_executions_total",
                tool=tool_label, mode=execution_mode, outcome="executed",
            )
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
        if run is None:
            raise HTTPException(409, "No interrupted run is awaiting authorization on this thread.")
        now_ts = int(time.time())
        if run.status == "RESUMING":
            prior_meta = _parse_run_json(run.result_json)
            exp = prior_meta.get("lease_expires_at") if isinstance(prior_meta, dict) else None
            if isinstance(exp, int) and exp > now_ts:
                raise HTTPException(409, "Interrupted run is already being resumed.")
            reconcile_payload = json.dumps({
                **prior_meta,
                "phase": "RECONCILIATION_REQUIRED",
                "prior_resume_token": prior_meta.get("resume_token"),
                "external_action_attempted": bool(prior_meta.get("external_action_attempted")),
                "recovered_at": now_ts,
                "reason": "Previous resume worker crashed or lease expired; manual reconciliation required.",
                "reconciled": False,
            }, sort_keys=True)
            fenced = db.execute(
                update(AgentRun)
                .where(AgentRun.id == run.id, AgentRun.status == "RESUMING", AgentRun.result_json == run.result_json)
                .values(status="RECONCILIATION_REQUIRED", result_json=reconcile_payload)
            )
            if fenced.rowcount == 1:
                _append_run_event(db, run.id, "failed", {"reason": "resuming_lease_expired", "reconciliation_required": True})
                audit(db, workspace_id, session.user_id, "managed.run.stranded_reconciliation_required", run.id, "denied", "resuming_lease_expired")
                db.commit()
            raise HTTPException(409, "RECONCILIATION_REQUIRED: Previous resume attempt was interrupted; manual reconciliation required.")
        if run.status != "INTERRUPTED":
            raise HTTPException(409, "No interrupted run is awaiting authorization on this thread.")
        prior_meta = _parse_run_json(run.result_json)

        if not body.cancel:
            # Verify connection & grant unambiguously before resuming the suspended LangGraph checkpoint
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
                if len(managed) > 1:
                    raise HTTPException(409, "ACCOUNT_SELECTION_REQUIRED: Multiple connected GitHub accounts exist; select a specific account before resuming.")
                conn_id = managed[0].id if managed else None
            if not conn_id:
                raise HTTPException(409, "AUTH_REQUIRED: Connect your GitHub account before resuming.")

            res_id = body.resource_id
            if not res_id:
                grants = db.scalars(select(ResourceGrantRecord).where(
                    ResourceGrantRecord.workspace_id == workspace_id,
                    ResourceGrantRecord.connection_id == conn_id,
                    ResourceGrantRecord.actor_id == session.user_id,
                    ResourceGrantRecord.status == "ACTIVE",
                )).all()
                valid_grants: list[str] = []
                for g in grants:
                    try:
                        gv_check = ResourceGrantView.model_validate_json(g.grant_json)
                    except ValueError:
                        continue
                    if canonical_managed_grant_identity(gv_check) is not None and g.resource_id not in valid_grants:
                        valid_grants.append(g.resource_id)
                if len(valid_grants) > 1:
                    raise HTTPException(409, "RESOURCE_GRANT_REQUIRED: Multiple repository grants exist; select a specific repository before resuming.")
                res_id = valid_grants[0] if valid_grants else None
            if not res_id:
                raise HTTPException(409, "RESOURCE_GRANT_REQUIRED: Select a repository before resuming.")
            _row, _view, gv = _authorize_managed_repo(
                db, workspace_id=workspace_id, user_id=session.user_id,
                connection_id=conn_id, resource_id=res_id,
            )
            if canonical_managed_grant_identity(gv) is None:
                raise HTTPException(403, "Repository grant identity is unverified; re-grant the repository.")
        else:
            conn_id = body.connection_id
            res_id = body.resource_id

        if resume_graph_fn is None:
            raise HTTPException(500, "Agent checkpoint resume handler is not configured.")
        resume_token = uuid.uuid4().hex
        claimed_json = json.dumps({
            **prior_meta,
            "phase": "RESUMING",
            "resume_token": resume_token,
            "started_at": now_ts,
            "lease_expires_at": now_ts + RESUMING_LEASE_SECONDS,
            "external_action_attempted": False,
            "connection_id": conn_id,
            "resource_id": res_id,
        }, sort_keys=True)
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run.id, AgentRun.status == "INTERRUPTED")
            .values(status="RESUMING", result_json=claimed_json)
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
                run_id=run.id,
                resume_value={
                    "type": "cancel" if body.cancel else "authorized",
                    "connection_id": conn_id,
                    "resource_id": res_id,
                },
            )
        except Exception:
            failed_json = json.dumps({
                **prior_meta,
                "phase": "FAILED",
                "resume_token": resume_token,
                "reason": "Resume execution failed before completion.",
                "reconciled": False,
            }, sort_keys=True)
            db.execute(
                update(AgentRun)
                .where(AgentRun.id == run.id, AgentRun.status == "RESUMING", AgentRun.result_json == claimed_json)
                .values(status="FAILED", result_json=failed_json)
            )
            _append_run_event(db, run.id, "failed", {"reason": "resume_execution_failed", "resume_token": resume_token})
            audit(db, workspace_id, session.user_id, "managed.run.resume_failed", run.id, "failed", res_id or "error")
            db.commit()
            raise
        final_status = "CANCELLED" if (body.cancel or agent_res.cancelled) else ("INTERRUPTED" if agent_res.interrupted else "COMPLETED")
        cancelled_flag = final_status == "CANCELLED"
        provenance = getattr(agent_res, "provenance", None)
        if not isinstance(provenance, dict):
            provenance = prior_meta.get("provenance") if isinstance(prior_meta.get("provenance"), dict) else {}
        serialized = serialize_turn_result(agent_res, extra={
            "run_id": agent_res.run_id or run.id,
            "resumed": True,
            "resume_token": resume_token,
            "resume_run_id": agent_res.run_id,
            "phase": final_status,
            "status": final_status,
            "cancelled": cancelled_flag,
            "connection_id": conn_id,
            "resource_id": res_id,
            "provenance": provenance,
            "model_resolution": getattr(agent_res, "model_resolution", None) or prior_meta.get("model_resolution"),
        })
        final_json = json.dumps({**prior_meta, **serialized}, sort_keys=True)
        finalized = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run.id, AgentRun.status == "RESUMING", AgentRun.result_json == claimed_json)
            .values(status=final_status, result_json=final_json)
        )
        if finalized.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Stale resume worker fenced; run state already updated.")
        _mirror_run_events(db, agent_res.run_id, run.id)
        if agent_res.run_id and agent_res.run_id != run.id:
            try:
                child_run = db.get(AgentRun, agent_res.run_id)
                if child_run is not None:
                    child_run.status = final_status
                    child_run.result_json = final_json
                    child_run.summary = "deepagents " + final_status.lower()
            except Exception:
                pass
        if final_status in {"COMPLETED", "CANCELLED", "INTERRUPTED"} and agent_res.run_id != run.id:
            _append_run_event(db, run.id, "managed_phase", {"phase": final_status.lower(), "resume_run_id": agent_res.run_id})
        msg_run_id = None
        if agent_res.run_id:
            try:
                if db.get(AgentRun, agent_res.run_id) is not None:
                    existing_msg = db.scalar(select(ChatMessage.id).where(ChatMessage.run_id == agent_res.run_id))
                    if existing_msg is None:
                        msg_run_id = agent_res.run_id
            except Exception:
                msg_run_id = None
        provenance_json = json.dumps(sanitize_payload(provenance), sort_keys=True) if provenance else None
        commit_value = provenance.get("commit_sha") if isinstance(provenance.get("commit_sha"), str) else None
        db.add(ChatMessage(
            workspace_id=workspace_id,
            user_id=session.user_id,
            conversation_id=conv.id,
            repository_id=conv.repository_id,
            project_id=conv.project_id,
            role="assistant",
            text=agent_res.answer,
            commit_sha=commit_value,
            provenance_json=provenance_json,
            run_id=msg_run_id,
        ))
        audit(
            db, workspace_id, session.user_id,
            "managed.run.cancelled" if cancelled_flag else "managed.run.resumed",
            run.id, "allowed", res_id or "cancelled",
        )
        db.commit()
        return {
            "status": final_status,
            "thread_id": agent_res.thread_id,
            "run_id": run.id,
            "resume_run_id": agent_res.run_id,
            "answer": agent_res.answer,
            "tool_calls": agent_res.tool_calls,
            "interrupted": agent_res.interrupted,
            "verification_status": getattr(agent_res, "verification_status", None),
            "verification_reasons": getattr(agent_res, "verification_reasons", []),
            "verification_checks": getattr(agent_res, "verification_checks", []),
            "unverified_claims": getattr(agent_res, "unverified_claims", []),
            "workflow_results": getattr(agent_res, "workflow_results", []),
            "delegations": getattr(agent_res, "delegations", []),
            "delegation_records": getattr(agent_res, "delegation_records", []),
            "drafted_plans": getattr(agent_res, "drafted_plans", []),
            "runtime_engine": getattr(agent_res, "runtime_engine", None),
            "model_mode": getattr(agent_res, "model_mode", None),
            "model_resolution": getattr(agent_res, "model_resolution", None) or prior_meta.get("model_resolution"),
            "task_contract": getattr(agent_res, "task_contract", None),
            "re_grounding_applied": bool(prior_meta.get("re_grounding_applied")) if isinstance(prior_meta, dict) else False,
            "provenance": provenance,
        }

    @router.post("/workspaces/{workspace_id}/runs/{run_id}/reconcile")
    def reconcile_stranded_run(
        workspace_id: str,
        run_id: str,
        body: ResumeReconcileBody,
        session=authenticated,
        db=database,
    ):
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        run = db.get(AgentRun, run_id, populate_existing=True)
        if run is None or run.workspace_id != workspace_id or run.user_id != session.user_id:
            raise HTTPException(404, "Run not found.")
        now_ts = int(time.time())
        prior_json = run.result_json
        try:
            meta = json.loads(prior_json) if prior_json else {}
        except Exception:
            meta = {}
        if run.status == "RESUMING":
            exp = meta.get("lease_expires_at") if isinstance(meta, dict) else None
            if isinstance(exp, int) and exp > now_ts:
                raise HTTPException(409, "Run lease is still active.")
        elif run.status != "RECONCILIATION_REQUIRED":
            raise HTTPException(409, "Run is not awaiting reconciliation.")
        if body.action == "reopen_interrupt" and isinstance(meta, dict) and meta.get("external_action_attempted"):
            raise HTTPException(409, "Cannot reopen a run when an external action may have occurred; resolve as failed.")
        target_status = "INTERRUPTED" if body.action == "reopen_interrupt" else "FAILED"
        next_json = json.dumps({
            **(meta if isinstance(meta, dict) else {}),
            "phase": target_status,
            "reconciled": True,
            "reconciled_by": session.user_id,
            "reconciled_at": now_ts,
            "action": body.action,
            "reason": body.reason,
            "prior_resume_token": (meta.get("prior_resume_token") or meta.get("resume_token")) if isinstance(meta, dict) else None,
        }, sort_keys=True)
        updated = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run.id, AgentRun.status == run.status, AgentRun.result_json == prior_json)
            .values(status=target_status, result_json=next_json)
        )
        if updated.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Concurrent run modification detected; retry reconciliation.")
        _append_run_event(db, run.id, "managed_phase", {
            "phase": target_status.lower(), "action": body.action, "reconciled": True,
        })
        audit(db, workspace_id, session.user_id, "managed.run.reconciled", run.id, "allowed", f"{body.action}:{body.reason[:120]}")
        db.commit()
        return {"run_id": run.id, "status": target_status, "action": body.action, "reason": body.reason}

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
        attempt_was_connected = status_norm == "connected"
        active_managed_connection = False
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
                    active_managed_connection = True
                    grant = db.scalar(select(ResourceGrantRecord).where(
                        ResourceGrantRecord.workspace_id == workspace_id,
                        ResourceGrantRecord.connection_id == conn.id,
                        ResourceGrantRecord.actor_id == session.user_id,
                        ResourceGrantRecord.status == "ACTIVE",
                    ).execution_options(populate_existing=True))
                    if grant is not None and canonical_managed_grant_label(
                        grant.grant_json, resource_id=grant.resource_id
                    ) is not None:
                        grant_ready = True
                    break
        if attempt_was_connected and not active_managed_connection:
            status_norm = "revoked"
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
            if canonical_managed_grant_label(g.grant_json, resource_id=g.resource_id) is None:
                continue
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
