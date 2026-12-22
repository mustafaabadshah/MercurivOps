"""Controlled Composio Sessions API adapter with MercurivOps identity, allowlist, and grant governance (P3.1)."""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from foundation.v3.credential_http import credential_http, sanitize_http_text
from foundation.v3.github_engineering import redact_ci_logs
from foundation.v3.managed_observability import ManagedExecutionMetrics

COMPOSIO_API_BASE = "https://backend.composio.dev/api/v3"

EXECUTION_MODE_DIRECT = "direct"
EXECUTION_MODE_SESSION = "session"
VALID_COMPOSIO_EXECUTION_MODES = frozenset({EXECUTION_MODE_DIRECT, EXECUTION_MODE_SESSION})
DEFAULT_SESSION_TTL_SECONDS = 300.0

TRANSPORT_CLASS_LIVE_HTTP = "live_http"
TRANSPORT_CLASS_INJECTED = "injected_transport"
TRANSPORT_CLASS_APPROVED_FIXTURE = "approved_fixture"
TRANSPORT_CLASS_CUSTOM_FACTORY = "custom_factory"
VALID_TRANSPORT_CLASSIFICATIONS = frozenset({
    TRANSPORT_CLASS_LIVE_HTTP,
    TRANSPORT_CLASS_INJECTED,
    TRANSPORT_CLASS_APPROVED_FIXTURE,
    TRANSPORT_CLASS_CUSTOM_FACTORY,
})
PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE = "PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE"
PROVIDER_CONFIG_BLOCKED_CUSTOM_FACTORY = "PROVIDER_CONFIG_BLOCKED_CUSTOM_FACTORY"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

ALLOWED_MANAGED_TOOLKITS = frozenset({"github"})

EXCLUDED_META_TOOLS = frozenset({
    "COMPOSIO_MANAGE_CONNECTIONS",
    "COMPOSIO_SEARCH_TOOLS",
    "COMPOSIO_MULTI_EXECUTE_TOOL",
    "COMPOSIO_REMOTE_WORKBENCH",
    "COMPOSIO_RAW_HTTP",
})

ALLOWED_GITHUB_READ_TOOLS = frozenset({
    "GITHUB_GET_A_REPOSITORY",
    "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    "GITHUB_GET_A_COMMIT",
    "GITHUB_GET_REPOSITORY_CONTENT",
    "GITHUB_LIST_PULL_REQUESTS",
})

LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING = (
    "LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING"
)
LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED = (
    "LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED"
)
LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED = (
    "LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED"
)

REPOSITORY_TARGET_OWNER_REPO = "owner_repo"
REPOSITORY_TARGET_REPOSITORY = "repository"
_MANAGED_GITHUB_TARGET_FORMS = frozenset({
    REPOSITORY_TARGET_OWNER_REPO,
    REPOSITORY_TARGET_REPOSITORY,
})


@dataclass(frozen=True)
class ManagedToolArgumentSchema:
    """Pinned governed-tool argument contract; unknown keys and shapes fail closed."""

    allowed_arguments: frozenset[str]
    target_forms: frozenset[str]
    required_non_target: frozenset[str] = frozenset()
    required_one_of_non_target: tuple[frozenset[str], ...] = ()
    allow_nested_objects_or_lists: bool = False
    argument_constraints: dict[str, tuple[Any, ...]] = field(default_factory=dict)


_GITHUB_INT64_MAX = 9_223_372_036_854_775_807


MANAGED_GITHUB_TOOL_SCHEMAS: dict[str, ManagedToolArgumentSchema] = {
    "GITHUB_GET_A_REPOSITORY": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({"owner", "repo", "repository"}),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
    ),
    "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({
            "owner", "repo", "repository", "actor", "branch", "event", "status",
            "per_page", "page", "created", "exclude_pull_requests", "head_sha",
            "check_suite_id",
        }),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
        argument_constraints={
            "actor": ("non_empty_string", 256),
            "branch": ("non_empty_string", 256),
            "event": ("non_empty_string", 256),
            "status": ("non_empty_string", 128),
            "per_page": ("int_range", 1, 100),
            "page": ("int_range", 1, 1_000_000),
            "created": ("non_empty_string", 256),
            "exclude_pull_requests": ("boolean",),
            "head_sha": ("sha_string",),
            "check_suite_id": ("int_range", 1, _GITHUB_INT64_MAX),
        },
    ),
    "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({
            "owner", "repo", "repository", "run_id", "filter", "per_page", "page",
        }),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
        required_non_target=frozenset({"run_id"}),
        argument_constraints={
            "run_id": ("int_range", 1, _GITHUB_INT64_MAX),
            "filter": ("enum", frozenset({"latest", "all"})),
            "per_page": ("int_range", 1, 100),
            "page": ("int_range", 1, 1_000_000),
        },
    ),
    "GITHUB_GET_A_COMMIT": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({
            "owner", "repo", "repository", "ref", "sha", "path", "media_type",
        }),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
        required_one_of_non_target=(frozenset({"ref", "sha"}),),
        argument_constraints={
            "ref": ("non_empty_string", 256),
            "sha": ("sha_string",),
            "path": ("non_empty_string", 1024),
            "media_type": ("non_empty_string", 128),
        },
    ),
    "GITHUB_GET_REPOSITORY_CONTENT": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({
            "owner", "repo", "repository", "path", "ref", "sha",
        }),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
        argument_constraints={
            "path": ("non_empty_string", 1024),
            "ref": ("non_empty_string", 256),
            "sha": ("sha_string",),
        },
    ),
    "GITHUB_LIST_PULL_REQUESTS": ManagedToolArgumentSchema(
        allowed_arguments=frozenset({
            "owner", "repo", "repository", "state", "per_page", "page", "head",
            "base", "sort", "direction", "milestone", "labels", "created", "updated",
        }),
        target_forms=_MANAGED_GITHUB_TARGET_FORMS,
        argument_constraints={
            "state": ("enum", frozenset({"open", "closed", "all"})),
            "per_page": ("int_range", 1, 100),
            "page": ("int_range", 1, 1_000_000),
            "head": ("non_empty_string", 256),
            "base": ("non_empty_string", 256),
            "sort": ("enum", frozenset({"created", "updated", "popularity", "long-running"})),
            "direction": ("enum", frozenset({"asc", "desc"})),
            "milestone": ("positive_int_or_non_empty_string", 256),
            "labels": ("non_empty_string", 1024),
            "created": ("non_empty_string", 256),
            "updated": ("non_empty_string", 256),
        },
    ),
}

RequirementKind = Literal[
    "AUTH_REQUIRED",
    "REAUTH_REQUIRED",
    "ACCOUNT_SELECTION_REQUIRED",
    "RESOURCE_GRANT_REQUIRED",
    "ACTION_APPROVAL_REQUIRED",
]


class ComposioUnavailable(RuntimeError):
    """Raised when managed integration credentials or vendor transport are unavailable."""


class ComposioDenied(PermissionError):
    """Raised when MercurivOps governance or vendor verification rejects an operation."""


BREAK_GLASS_ACK_ENV = "COMPOSIO_BREAK_GLASS_DIRECT_ACK"
_ACK_SAFE_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


@dataclass(frozen=True)
class ManagedExecutionStartupState:
    """Resolved managed execution startup configuration (no secrets retained)."""

    execution_mode: str
    explicitly_configured: bool
    composio_configured: bool
    production: bool
    production_guard_active: bool
    break_glass_ack: str = ""
    direct_mode_blocked: bool = False
    invalid_mode: bool = False


def resolve_execution_mode(raw_mode: str | None = None) -> str:
    """Resolve and validate the managed Composio execution mode."""
    if raw_mode is None:
        raw_mode = os.getenv("COMPOSIO_EXECUTION_MODE", EXECUTION_MODE_DIRECT)
    normalized_mode = raw_mode.strip().lower() if isinstance(raw_mode, str) else ""
    if normalized_mode not in VALID_COMPOSIO_EXECUTION_MODES:
        raise ComposioDenied(
            f"Invalid COMPOSIO_EXECUTION_MODE '{raw_mode}'. Expected one of: {sorted(VALID_COMPOSIO_EXECUTION_MODES)}."
        )
    return normalized_mode


def effective_execution_mode_label() -> str:
    """Return a safe mode label without constructing an adapter (never raises)."""
    raw = os.getenv("COMPOSIO_EXECUTION_MODE", EXECUTION_MODE_DIRECT)
    normalized = raw.strip().lower() if isinstance(raw, str) else ""
    return normalized if normalized in VALID_COMPOSIO_EXECUTION_MODES else "invalid"


def _break_glass_ack(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(BREAK_GLASS_ACK_ENV, "") or "").strip()
    if not raw:
        return ""
    return _ACK_SAFE_RE.sub("-", raw)[:80]


_FIXTURE_REGISTRY_LOCK = threading.Lock()
_APPROVED_FIXTURE_TRANSPORTS: dict[int, Any] = {}


def register_approved_fixture_transport(
    transport: Any,
    *,
    label: str = "controlled-test-fixture",
) -> Any:
    """Explicitly register a controlled in-memory test transport as an approved fixture.

    Only exact registered transport objects are treated as fixtures, and only outside
    production. Arbitrary injected transports remain subject to full live guards.
    """
    if transport is None:
        raise ValueError("Approved fixture transport must not be None.")
    if not callable(getattr(transport, "handle_request", None)):
        raise ValueError("Approved fixture transport must expose a callable handle_request.")
    with _FIXTURE_REGISTRY_LOCK:
        _APPROVED_FIXTURE_TRANSPORTS[id(transport)] = transport
    return transport


def unregister_approved_fixture_transport_for_tests(transport: Any) -> None:
    """Remove an explicitly registered test fixture transport."""
    with _FIXTURE_REGISTRY_LOCK:
        _APPROVED_FIXTURE_TRANSPORTS.pop(id(transport), None)


def is_approved_fixture_transport(transport: Any) -> bool:
    """Return True only for the exact registered fixture transport object."""
    if transport is None:
        return False
    with _FIXTURE_REGISTRY_LOCK:
        return _APPROVED_FIXTURE_TRANSPORTS.get(id(transport)) is transport


@dataclass(frozen=True)
class ManagedProviderConfigResolution:
    """Authoritative secret-free managed-provider configuration classification."""

    classification: str
    execution_mode: str
    execution_mode_explicit: bool
    environment_credential_detected: bool
    constructor_credential_detected: bool
    app_state_credential_detected: bool
    credential_source: str
    credential_configured: bool
    fixture_authorized: bool
    live_capable: bool
    production: bool
    custom_factory_configured: bool
    transport_present: bool
    blocked_code: str | None = None
    blocked_reason: str = ""
    local_vendor_policy_preflight_only: bool = True
    authoritative_vendor_readback: bool = False

    @property
    def requires_live_mode(self) -> bool:
        if self.fixture_authorized:
            return False
        if self.classification in (TRANSPORT_CLASS_INJECTED, TRANSPORT_CLASS_CUSTOM_FACTORY):
            return True
        return bool(self.credential_configured)

    def to_diagnostics(self) -> dict[str, Any]:
        return {
            "classification": self.classification,
            "execution_mode": self.execution_mode,
            "execution_mode_explicit": self.execution_mode_explicit,
            "environment_credential_detected": self.environment_credential_detected,
            "constructor_credential_detected": self.constructor_credential_detected,
            "app_state_credential_detected": self.app_state_credential_detected,
            "credential_source": self.credential_source,
            "credential_configured": self.credential_configured,
            "fixture_authorized": self.fixture_authorized,
            "live_capable": self.live_capable,
            "production": self.production,
            "custom_factory_configured": self.custom_factory_configured,
            "transport_present": self.transport_present,
            "blocked_code": self.blocked_code,
            "blocked_reason": self.blocked_reason,
            "local_vendor_policy_preflight_only": self.local_vendor_policy_preflight_only,
            "authoritative_vendor_readback": self.authoritative_vendor_readback,
            "remaining_external_blockers": ["BLK-01", "BLK-02"],
            "secrets_included": False,
        }


def _app_state_attr(app_state: Any, *names: str) -> Any:
    if app_state is None:
        return None
    for name in names:
        value = getattr(app_state, name, None)
        if value is not None:
            return value
    return None


def _resolve_production_flag(
    production: bool | None,
    app_state: Any,
    env: Mapping[str, str],
) -> bool:
    if production is not None:
        return bool(production)
    state_flag = _app_state_attr(app_state, "production_persistence", "production")
    if isinstance(state_flag, bool):
        return state_flag
    return str(env.get("MERCURIVOPS_PERSISTENCE_MODE", "") or "").strip().lower() == "production"


def resolve_managed_provider_config(
    *,
    api_key: str | None = None,
    transport: Any = None,
    execution_mode: str | None = None,
    environ: Mapping[str, str] | None = None,
    production: bool | None = None,
    app_state: Any = None,
    custom_factory: Any = None,
    include_custom_factory: bool = True,
    default_execution_mode: str = EXECUTION_MODE_DIRECT,
) -> ManagedProviderConfigResolution:
    """Resolve the single authoritative managed-provider configuration (secret-free)."""
    env = os.environ if environ is None else environ
    prod = _resolve_production_flag(production, app_state, env)

    state_transport = _app_state_attr(app_state, "composio_transport", "managed_provider_transport")
    effective_transport = transport if transport is not None else state_transport
    transport_present = effective_transport is not None
    fixture_authorized = bool(
        transport_present and not prod and is_approved_fixture_transport(effective_transport)
    )
    if transport_present:
        classification = (
            TRANSPORT_CLASS_APPROVED_FIXTURE if fixture_authorized else TRANSPORT_CLASS_INJECTED
        )
    else:
        classification = TRANSPORT_CLASS_LIVE_HTTP

    env_raw_key = str(env.get("COMPOSIO_API_KEY", "") or "").strip()
    env_detected = bool(env_raw_key)
    state_raw_key = _app_state_attr(app_state, "composio_api_key", "managed_provider_api_key")
    state_key = str(state_raw_key).strip() if isinstance(state_raw_key, str) else ""
    state_detected = bool(state_key)
    ctor_raw_key = str(api_key).strip() if api_key is not None else ""
    ctor_detected = bool(ctor_raw_key)
    if api_key is not None:
        credential_source = "constructor" if ctor_detected else "none"
        credential_configured = ctor_detected
    elif state_detected:
        credential_source = "app_state"
        credential_configured = True
    elif env_detected:
        credential_source = "environment"
        credential_configured = True
    else:
        credential_source = "none"
        credential_configured = False

    env_mode_raw = env.get("COMPOSIO_EXECUTION_MODE")
    state_mode_raw = _app_state_attr(
        app_state, "workflow_composio_execution_mode", "composio_execution_mode"
    )
    state_mode = str(state_mode_raw).strip() if state_mode_raw is not None else ""
    if execution_mode is not None:
        mode_raw: Any = execution_mode
        mode_explicit = str(execution_mode).strip() != ""
    elif state_mode:
        mode_raw = state_mode
        mode_explicit = True
    elif env_mode_raw is not None and str(env_mode_raw).strip() != "":
        mode_raw = str(env_mode_raw)
        mode_explicit = True
    else:
        mode_raw = default_execution_mode
        mode_explicit = False

    normalized_mode = mode_raw.strip().lower() if isinstance(mode_raw, str) else ""
    blocked_code: str | None = None
    blocked_reason = ""
    if normalized_mode not in VALID_COMPOSIO_EXECUTION_MODES:
        normalized_mode = "invalid"
        blocked_code = PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE
        blocked_reason = (
            f"Invalid COMPOSIO_EXECUTION_MODE '{mode_raw}'. "
            f"Expected one of: {sorted(VALID_COMPOSIO_EXECUTION_MODES)}."
        )

    raw_factory = (
        custom_factory
        if custom_factory is not None
        else _app_state_attr(app_state, "workflow_managed_adapter_factory", "composio_adapter_factory")
    )
    custom_factory_configured = bool(include_custom_factory and raw_factory is not None)
    if custom_factory_configured:
        classification = TRANSPORT_CLASS_CUSTOM_FACTORY
        fixture_authorized = False
        if blocked_code is None and not callable(raw_factory):
            blocked_code = PROVIDER_CONFIG_BLOCKED_CUSTOM_FACTORY
            blocked_reason = "Configured managed adapter factory is not callable; failing closed."

    live_capable = classification != TRANSPORT_CLASS_APPROVED_FIXTURE and not fixture_authorized
    return ManagedProviderConfigResolution(
        classification=classification,
        execution_mode=normalized_mode,
        execution_mode_explicit=mode_explicit,
        environment_credential_detected=env_detected,
        constructor_credential_detected=ctor_detected,
        app_state_credential_detected=state_detected,
        credential_source=credential_source,
        credential_configured=credential_configured,
        fixture_authorized=fixture_authorized,
        live_capable=live_capable,
        production=prod,
        custom_factory_configured=custom_factory_configured,
        transport_present=transport_present,
        blocked_code=blocked_code,
        blocked_reason=blocked_reason,
        local_vendor_policy_preflight_only=True,
        authoritative_vendor_readback=False,
    )


def resolve_app_managed_provider_config(
    app_state: Any,
    *,
    api_key: str | None = None,
    transport: Any = None,
    execution_mode: str | None = None,
    environ: Mapping[str, str] | None = None,
    production: bool | None = None,
    custom_factory: Any = None,
    include_custom_factory: bool = True,
    default_execution_mode: str = EXECUTION_MODE_DIRECT,
) -> ManagedProviderConfigResolution:
    """Resolve managed-provider configuration from FastAPI app.state and environment."""
    return resolve_managed_provider_config(
        api_key=api_key,
        transport=transport,
        execution_mode=execution_mode,
        environ=environ,
        production=production,
        app_state=app_state,
        custom_factory=custom_factory,
        include_custom_factory=include_custom_factory,
        default_execution_mode=default_execution_mode,
    )


def managed_provider_available(
    app_state: Any,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return whether a governed managed provider is configured and usable in principle."""
    try:
        resolution = resolve_app_managed_provider_config(app_state, environ=environ)
    except Exception:
        return False
    if resolution.blocked_code is not None:
        return False
    if resolution.fixture_authorized:
        return True
    if resolution.classification == TRANSPORT_CLASS_CUSTOM_FACTORY:
        return True
    if resolution.credential_configured:
        return (
            resolution.execution_mode == EXECUTION_MODE_SESSION
            and resolution.execution_mode_explicit
        )
    return False


def validate_managed_execution_startup(
    *,
    production: bool,
    environ: Mapping[str, str] | None = None,
    live: bool = False,
    api_key: str | None = None,
    transport: Any = None,
    custom_factory: Any = None,
    app_state: Any = None,
    execution_mode: str | None = None,
) -> ManagedExecutionStartupState:
    """Fail-closed production startup guard for managed Composio execution (P6.7L F1).

    In production, direct execution is rejected when explicitly configured or when a
    Composio API key is present (even if COMPOSIO_EXECUTION_MODE was left unset and
    would otherwise default to direct). An explicit, audited break-glass ticket
    reference via COMPOSIO_BREAK_GLASS_DIRECT_ACK is required to start direct mode.
    Invalid mode values always fail production startup. When live=True (non-fixture),
    or when extended provider configuration resolves to a live-capable boundary, only
    an explicitly configured session mode is accepted.
    """
    env = os.environ if environ is None else environ
    extended = any(
        value is not None
        for value in (api_key, transport, custom_factory, app_state, execution_mode)
    )
    resolution = resolve_managed_provider_config(
        api_key=api_key,
        transport=transport,
        execution_mode=execution_mode,
        environ=env,
        production=production,
        app_state=app_state,
        custom_factory=custom_factory,
        include_custom_factory=True,
    )
    if resolution.blocked_code == PROVIDER_CONFIG_BLOCKED_CUSTOM_FACTORY:
        raise ComposioDenied(resolution.blocked_reason)
    live_effective = bool(live or (extended and resolution.requires_live_mode))
    if live_effective:
        if not resolution.execution_mode_explicit:
            raise ComposioDenied(
                "Live managed execution requires explicit COMPOSIO_EXECUTION_MODE=session; "
                "unset mode fails closed."
            )
        if resolution.blocked_code == PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE:
            raise ComposioDenied(
                "Live managed execution requires explicit COMPOSIO_EXECUTION_MODE=session; "
                "invalid mode fails closed."
            )
        if resolution.execution_mode != EXECUTION_MODE_SESSION:
            raise ComposioDenied(
                "Live managed execution requires explicit COMPOSIO_EXECUTION_MODE=session; "
                "inappropriate mode fails closed."
            )
    configured = bool(
        resolution.credential_configured
        or (extended and resolution.fixture_authorized)
        or (extended and resolution.custom_factory_configured)
    )
    if resolution.blocked_code == PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE:
        if production:
            raise ComposioDenied(resolution.blocked_reason)
        return ManagedExecutionStartupState(
            execution_mode="invalid",
            explicitly_configured=resolution.execution_mode_explicit,
            composio_configured=configured,
            production=production,
            production_guard_active=False,
            invalid_mode=True,
        )
    mode = resolution.execution_mode
    if (
        production
        and mode == EXECUTION_MODE_DIRECT
        and (resolution.execution_mode_explicit or configured)
    ):
        ack = _break_glass_ack(env)
        if not ack:
            raise ComposioDenied(
                "Direct Composio execution is blocked in production; set COMPOSIO_EXECUTION_MODE=session "
                f"or use the explicit {BREAK_GLASS_ACK_ENV} break-glass procedure."
            )
        return ManagedExecutionStartupState(
            execution_mode=mode,
            explicitly_configured=resolution.execution_mode_explicit,
            composio_configured=configured,
            production=production,
            production_guard_active=True,
            break_glass_ack=ack,
        )
    return ManagedExecutionStartupState(
        execution_mode=mode,
        explicitly_configured=resolution.execution_mode_explicit,
        composio_configured=configured,
        production=production,
        production_guard_active=production,
    )


class ManagedAuthRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: RequirementKind
    provider_id: str = "github"
    toolkit: str = "github"
    purpose: str
    authorize_url: str | None = None
    attempt_id: str | None = None
    expires_at: int | None = None
    workspace_id: str
    user_id: str
    run_id: str | None = None
    thread_id: str | None = None
    message: str


class ManagedConnectedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connected_account_id: str
    composio_user_id: str
    toolkit: str
    external_account_id: str
    display_name: str
    status: Literal["ACTIVE", "INACTIVE", "EXPIRED", "REVOKED"]


class ManagedRepositoryIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connected_account_id: str
    composio_user_id: str
    toolkit: str
    external_account_id: str
    repository_id: int
    full_name: str
    session_id: str | None = None


@dataclass(frozen=True)
class BoundExecutionIdentity:
    """Immutable server-bound execution context enforced at the final provider boundary."""

    workspace_id: str
    user_id: str
    composio_user_id: str
    connected_account_id: str
    toolkit: str
    external_account_id: str
    repository_id: int
    repository_full_name: str
    tool_slug: str


_ACTIVE_BOUND_IDENTITY: contextvars.ContextVar[BoundExecutionIdentity | str | None] = (
    contextvars.ContextVar("_ACTIVE_BOUND_IDENTITY", default=None)
)
_ACTIVE_SESSION_SCOPE: contextvars.ContextVar[tuple[str, str] | None] = (
    contextvars.ContextVar("_ACTIVE_SESSION_SCOPE", default=None)
)
_LAST_SESSION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_LAST_SESSION_ID", default=None
)


def _attach_session_context(exc: Exception) -> None:
    """Attach the context-local session id to an execution failure for audit context."""
    session_id = _LAST_SESSION_ID.get()
    if session_id and not getattr(exc, "session_id", None):
        try:
            setattr(exc, "session_id", session_id)
        except Exception:
            pass


@dataclass(frozen=True)
class _SessionCacheEntry:
    session_id: str
    workspace_id: str
    user_id: str
    composio_user_id: str
    connected_account_id: str
    auth_config_id: str
    policy_fingerprint: str
    expires_at: float
    state_epoch: str = ""


class ComposioSessionManager:
    """Thread-safe, app-shared session cache scoped by tenant, user, account, auth config, and policy."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, str, str, str, str], _SessionCacheEntry] = {}
        self._key_locks: dict[tuple[str, str, str, str, str, str], threading.Lock] = {}

    def acquire_key_lock(self, key: tuple[str, str, str, str, str, str]) -> threading.Lock:
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def get(
        self,
        key: tuple[str, str, str, str, str, str],
        *,
        now: float | None = None,
        state_epoch: str | None = None,
    ) -> _SessionCacheEntry | None:
        ts = time.time() if now is None else now
        workspace_id, user_id, expected_entity, connected_account_id, _ac, fp = key
        with self._lock:
            cached = self._cache.get(key)
            if (
                cached is not None
                and cached.expires_at > ts
                and cached.policy_fingerprint == fp
                and cached.workspace_id == workspace_id
                and cached.user_id == user_id
                and cached.composio_user_id == expected_entity
                and cached.connected_account_id == connected_account_id
                and (state_epoch is None or cached.state_epoch == state_epoch)
            ):
                return cached
            if cached is not None:
                del self._cache[key]
        return None

    def put(self, key: tuple[str, str, str, str, str, str], entry: _SessionCacheEntry) -> None:
        with self._lock:
            self._cache[key] = entry

    def invalidate(
        self,
        *,
        workspace_id: str | None = None,
        user_id: str | None = None,
        connected_account_id: str | None = None,
        session_id: str | None = None,
    ) -> int:
        removed = 0
        with self._lock:
            to_delete: list[tuple[str, str, str, str, str, str]] = []
            for key, entry in self._cache.items():
                if workspace_id is not None and entry.workspace_id != workspace_id:
                    continue
                if user_id is not None and entry.user_id != user_id:
                    continue
                if connected_account_id is not None and entry.connected_account_id != connected_account_id:
                    continue
                if session_id is not None and entry.session_id != session_id:
                    continue
                to_delete.append(key)
            for key in to_delete:
                del self._cache[key]
                removed += 1
        return removed


_APP_SESSION_MANAGER_LOCK = threading.Lock()


def get_app_composio_session_manager(app_state: Any) -> ComposioSessionManager:
    """Return the shared ComposioSessionManager bound to FastAPI app.state."""
    existing = getattr(app_state, "composio_session_manager", None)
    if isinstance(existing, ComposioSessionManager):
        return existing
    with _APP_SESSION_MANAGER_LOCK:
        existing = getattr(app_state, "composio_session_manager", None)
        if isinstance(existing, ComposioSessionManager):
            return existing
        mgr = ComposioSessionManager()
        setattr(app_state, "composio_session_manager", mgr)
        return mgr


def composio_policy_fingerprint(allowed_tools_by_toolkit: dict[str, frozenset[str]]) -> str:
    """Deterministic fingerprint of the active toolkit/tool allowlist policy."""
    canonical = {
        tk: sorted(tools) for tk, tools in sorted(allowed_tools_by_toolkit.items())
    }
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _bind_canonical_repository_arguments(
    sanitized_arguments: dict[str, Any],
    canonical_full_name: str,
) -> dict[str, Any]:
    """Construct target repository arguments from server-verified canonical identity."""
    if extract_repository_target(sanitized_arguments).lower() != canonical_full_name.lower():
        raise ComposioDenied("Target repository arguments do not match server-verified canonical identity.")
    bound = {k: v for k, v in sanitized_arguments.items() if k not in {"owner", "repo", "repository"}}
    if "repository" in sanitized_arguments:
        bound["repository"] = sanitized_arguments["repository"]
    else:
        bound["owner"] = sanitized_arguments["owner"]
        bound["repo"] = sanitized_arguments["repo"]
    return bound


def _validate_bound_repository_tool_response(
    tool_slug: str,
    raw: dict[str, Any],
    bound_identity: BoundExecutionIdentity,
) -> None:
    """Defense-in-depth response check; does not establish provider-side target binding (BLK-01)."""
    if tool_slug != "GITHUB_GET_A_REPOSITORY":
        return
    data = raw.get("data", raw)
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise ComposioUnavailable("Provider returned malformed repository response evidence.") from None
    if not isinstance(data, dict):
        raise ComposioDenied("Provider returned malformed repository response evidence.")
    repo_id = data.get("id")
    full_name = data.get("full_name")
    if (
        not isinstance(repo_id, int)
        or isinstance(repo_id, bool)
        or repo_id != bound_identity.repository_id
    ):
        raise ComposioDenied(
            "Provider response repository identity does not match the bound canonical repository id."
        )
    if not isinstance(full_name, str) or full_name.lower() != bound_identity.repository_full_name.lower():
        raise ComposioDenied(
            "Provider response repository identity does not match the bound canonical repository name."
        )


def inspect_provider_repository_binding() -> dict[str, Any]:
    """Explicit provider-bound repository identity state (BLK-01)."""
    return {
        "provider_bound_stable_identity": False,
        "provider_native_numeric_repository_id_addressing": False,
        "provider_repository_scoped_credentials": False,
        "provider_side_target_binding": False,
        "numeric_repository_id_forwarded_to_provider": False,
        "application_revalidation_is_defense_in_depth_only": True,
        "live_qualification_permitted": False,
        "blocked_code": LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING,
        "reason": (
            "Pinned Composio GitHub tools address repositories by mutable owner/repo string arguments; "
            "no authoritative provider-native stable numeric repository-ID target binding or "
            "repository-scoped credential contract is established."
        ),
    }


def require_live_provider_repository_binding() -> None:
    """Fail closed at live/non-fixture provider boundaries until stable binding is proven."""
    state = inspect_provider_repository_binding()
    raise ComposioDenied(f"{state['blocked_code']}: {state['reason']}")


def _normalize_vendor_restricted_tools(
    vendor_restricted_tools: Any,
) -> tuple[frozenset[str] | None, str]:
    """Classify vendor restricted-tool evidence without contacting or mutating the vendor."""
    if vendor_restricted_tools is None:
        return None, "unavailable"
    if not isinstance(vendor_restricted_tools, (list, tuple, set, frozenset)):
        return None, "malformed"
    items = list(vendor_restricted_tools)
    if any(not isinstance(item, str) or not item.strip() for item in items):
        return None, "malformed"
    return frozenset(items), "available"


def inspect_composio_tool_policy(
    vendor_restricted_tools: list[str] | tuple[str, ...] | None = None,
    *,
    semantics_verified: bool = False,
) -> dict[str, Any]:
    """Evaluate alignment between server-side allowlist, pinned schemas, and vendor restrictions."""
    schema_tools = frozenset(MANAGED_GITHUB_TOOL_SCHEMAS.keys())
    server_tools = frozenset(ALLOWED_GITHUB_READ_TOOLS)
    missing_schemas = sorted(server_tools - schema_tools)
    extra_schemas = sorted(schema_tools - server_tools)
    meta_overlap = sorted(server_tools & EXCLUDED_META_TOOLS)
    vendor_set, vendor_status = _normalize_vendor_restricted_tools(vendor_restricted_tools)
    vendor_extra = sorted(vendor_set - server_tools) if vendor_set is not None else []
    vendor_missing = sorted(server_tools - vendor_set) if vendor_set is not None and len(vendor_set) > 0 else []
    server_drift = bool(missing_schemas or extra_schemas or meta_overlap)
    vendor_unrestricted = vendor_set is not None and len(vendor_set) == 0
    vendor_drift = bool(vendor_extra or vendor_missing)
    vendor_policy_available = vendor_status == "available"
    vendor_policy_matches = bool(vendor_policy_available and not vendor_unrestricted and not vendor_drift)
    semantics_flag = semantics_verified is True
    blocked_code: str | None = None
    reason = (
        "Vendor restricted tools match the exact six-tool allowlist with verified semantics "
        "(local configuration preflight only; not authoritative vendor readback)."
    )
    if server_drift:
        blocked_code = LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        reason = "Server-side allowlist, pinned schemas, or excluded meta-tools are internally misaligned."
    elif not vendor_policy_available:
        blocked_code = LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        reason = (
            "Vendor restricted tool policy is malformed; live qualification cannot verify the six-tool restriction."
            if vendor_status == "malformed"
            else "Vendor restricted tool policy is unavailable; live qualification cannot verify the six-tool restriction."
        )
    elif vendor_unrestricted:
        blocked_code = LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        reason = (
            "Vendor restricted tool list is empty; empty restriction semantics are not authoritative evidence "
            "of the six-tool read-only allowlist."
        )
    elif vendor_drift:
        blocked_code = LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        reason = "Vendor restricted tools do not match the server-side six-tool read-only allowlist."
    elif not semantics_flag:
        blocked_code = LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        reason = "Vendor restriction semantics are not authoritatively verified."
    permitted = bool(
        vendor_policy_available
        and vendor_policy_matches
        and semantics_flag
        and not server_drift
    )
    if permitted:
        blocked_code = None
    return {
        "server_allowlist": sorted(server_tools),
        "schema_tools": sorted(schema_tools),
        "server_policy_aligned": not server_drift,
        "missing_schemas": missing_schemas,
        "extra_schemas": extra_schemas,
        "meta_overlap": meta_overlap,
        "vendor_restricted_tools": sorted(vendor_set) if vendor_set is not None else None,
        "vendor_unrestricted": vendor_unrestricted,
        "vendor_extra_tools": vendor_extra,
        "vendor_missing_tools": vendor_missing,
        "vendor_policy_aligned": vendor_policy_matches,
        "exact_allowed_tools": sorted(server_tools),
        "vendor_policy_available": vendor_policy_available,
        "vendor_policy_matches_server": vendor_policy_matches,
        "semantics_verified": semantics_flag,
        "live_qualification_permitted": permitted,
        "semantics": "local_configuration_preflight_only",
        "local_preflight_only": True,
        "vendor_side_enforcement": False,
        "authoritative_vendor_readback": False,
        "vendor_verification_claimed": False,
        "remaining_blocker": "BLK-02",
        "blocked_code": blocked_code,
        "reason": reason,
    }


def inspect_vendor_tool_policy_preflight(
    vendor_restricted_tools: list[str] | tuple[str, ...] | None = None,
    *,
    semantics_verified: bool = False,
) -> dict[str, Any]:
    """Explicit local vendor-policy preflight state; never treats empty as aligned."""
    state = inspect_composio_tool_policy(
        vendor_restricted_tools, semantics_verified=semantics_verified
    )
    return {
        "exact_allowed_tools": state["exact_allowed_tools"],
        "server_policy_aligned": state["server_policy_aligned"],
        "vendor_policy_available": state["vendor_policy_available"],
        "vendor_restricted_tools": state["vendor_restricted_tools"],
        "vendor_empty_restriction": state["vendor_unrestricted"],
        "vendor_policy_matches_server": state["vendor_policy_matches_server"],
        "vendor_broader_than_server": bool(state["vendor_extra_tools"]),
        "vendor_missing_tools": state["vendor_missing_tools"],
        "vendor_extra_tools": state["vendor_extra_tools"],
        "semantics_verified": state["semantics_verified"],
        "live_qualification_permitted": state["live_qualification_permitted"],
        "semantics": state["semantics"],
        "local_preflight_only": state["local_preflight_only"],
        "vendor_side_enforcement": state["vendor_side_enforcement"],
        "authoritative_vendor_readback": state["authoritative_vendor_readback"],
        "vendor_verification_claimed": state["vendor_verification_claimed"],
        "remaining_blocker": state["remaining_blocker"],
        "blocked_code": state["blocked_code"],
        "reason": state["reason"],
    }


def validate_vendor_tool_policy_preflight(
    vendor_restricted_tools: list[str] | tuple[str, ...] | None = None,
    *,
    semantics_verified: bool = False,
) -> dict[str, Any]:
    """Fail-closed live qualification preflight for vendor restricted-tool policy."""
    state = inspect_vendor_tool_policy_preflight(
        vendor_restricted_tools, semantics_verified=semantics_verified
    )
    if not state["live_qualification_permitted"]:
        raise ComposioDenied(f"{state['blocked_code']}: {state['reason']}")
    return state


_REPOSITORY_COMPONENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA_COMPONENT_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


def validate_repository_full_name(value: Any) -> str:
    """Require a well-formed canonical GitHub 'owner/repo' repository identifier."""
    if not isinstance(value, str):
        raise ValueError("Repository full name must be a string.")
    if value != value.strip() or not (3 <= len(value) <= 256):
        raise ValueError("Repository full name must be a well-formed 'owner/repo'.")
    parts = value.split("/")
    if len(parts) != 2:
        raise ValueError("Repository full name must contain exactly one '/'.")
    owner, repo = parts
    for part in (owner, repo):
        if not part or part in {".", ".."} or not _REPOSITORY_COMPONENT_RE.match(part):
            raise ValueError("Repository full name must contain safe owner/repository characters.")
    return value


def extract_repository_target(arguments: Any) -> str:
    """Extract exactly one unambiguous repository target from governed tool arguments."""
    if not isinstance(arguments, dict):
        raise ComposioDenied("Managed tool arguments must be an object.")
    has_owner = "owner" in arguments
    has_repo = "repo" in arguments
    has_repository = "repository" in arguments
    if has_owner != has_repo:
        raise ComposioDenied("Repository target arguments must include both 'owner' and 'repo'.")
    if has_owner and has_repo and has_repository:
        raise ComposioDenied(
            "Ambiguous repository target arguments: supply either 'owner' and 'repo' or 'repository', not both."
        )
    candidates: list[str] = []
    if has_owner and has_repo:
        owner, repo = arguments["owner"], arguments["repo"]
        if not isinstance(owner, str) or not isinstance(repo, str) or not owner.strip() or not repo.strip():
            raise ComposioDenied("Repository 'owner' and 'repo' arguments must be non-empty strings.")
        try:
            candidates.append(validate_repository_full_name(f"{owner}/{repo}"))
        except ValueError as exc:
            raise ComposioDenied(str(exc)) from None
    if has_repository:
        repository = arguments["repository"]
        if not isinstance(repository, str) or not repository.strip():
            raise ComposioDenied("Repository target must be a non-empty string.")
        try:
            candidates.append(validate_repository_full_name(repository))
        except ValueError as exc:
            raise ComposioDenied(str(exc)) from None
    if not candidates:
        raise ComposioDenied("Managed tool execution requires an unambiguous repository target.")
    if len(candidates) != 1:
        raise ComposioDenied(
            "Ambiguous repository target arguments: supply either 'owner' and 'repo' or 'repository', not both."
        )
    return candidates[0]


def _validate_argument_constraint(
    tool_slug: str,
    name: str,
    value: Any,
    constraint: tuple[Any, ...],
) -> None:
    kind = constraint[0]
    if kind == "non_empty_string":
        max_len = constraint[1]
        if not isinstance(value, str) or not value.strip() or len(value) > max_len:
            raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' must be a non-empty string.")
        return
    if kind == "sha_string":
        if not isinstance(value, str) or not _SHA_COMPONENT_RE.match(value):
            raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' must be a commit SHA string.")
        return
    if kind == "int_range":
        lower, upper = constraint[1], constraint[2]
        if not isinstance(value, int) or isinstance(value, bool) or not (lower <= value <= upper):
            raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' must be an integer in range.")
        return
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' must be a boolean.")
        return
    if kind == "enum":
        allowed = constraint[1]
        if not isinstance(value, str) or value not in allowed:
            raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' is not an allowed value.")
        return
    if kind == "positive_int_or_non_empty_string":
        max_len = constraint[1]
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return
        if isinstance(value, str) and value.strip() and len(value) <= max_len:
            return
        raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' must be a positive integer or non-empty string.")
    raise ComposioDenied(f"Argument '{name}' for tool '{tool_slug}' has no supported constraint.")


def validate_managed_tool_arguments(tool_slug: Any, arguments: Any) -> tuple[str, dict[str, Any]]:
    """Validate pinned per-tool schema and return the canonical target plus sanitized arguments."""
    if not isinstance(tool_slug, str) or tool_slug not in MANAGED_GITHUB_TOOL_SCHEMAS:
        raise ComposioDenied(
            f"Tool '{tool_slug}' has no pinned governed argument schema or canonical repository identity verifier."
        )
    schema = MANAGED_GITHUB_TOOL_SCHEMAS[tool_slug]
    if not isinstance(arguments, dict):
        raise ComposioDenied("Managed tool arguments must be an object.")
    for key in arguments:
        if not isinstance(key, str) or key not in schema.allowed_arguments:
            raise ComposioDenied(f"Argument '{key}' is not allowed for managed tool '{tool_slug}'.")
    if not schema.allow_nested_objects_or_lists:
        for key, value in arguments.items():
            if isinstance(value, (dict, list, tuple, set)):
                raise ComposioDenied(f"Argument '{key}' must be a scalar for managed tool '{tool_slug}'.")
    for name in sorted(schema.required_non_target):
        if name not in arguments:
            raise ComposioDenied(f"Managed tool '{tool_slug}' requires argument '{name}'.")
    for group in schema.required_one_of_non_target:
        present = [name for name in sorted(group) if name in arguments]
        if len(present) != 1:
            raise ComposioDenied(
                f"Managed tool '{tool_slug}' requires exactly one of {', '.join(sorted(group))}."
            )
    has_owner = "owner" in arguments
    has_repo = "repo" in arguments
    has_repository = "repository" in arguments
    if has_owner != has_repo:
        raise ComposioDenied("Repository target arguments must include both 'owner' and 'repo'.")
    if has_owner and has_repo and has_repository:
        raise ComposioDenied(
            "Ambiguous repository target arguments: supply either 'owner' and 'repo' or 'repository', not both."
        )
    if has_owner and has_repo and REPOSITORY_TARGET_OWNER_REPO not in schema.target_forms:
        raise ComposioDenied(f"Tool '{tool_slug}' does not accept 'owner' and 'repo' target arguments.")
    if has_repository and REPOSITORY_TARGET_REPOSITORY not in schema.target_forms:
        raise ComposioDenied(f"Tool '{tool_slug}' does not accept a 'repository' target argument.")
    requested = extract_repository_target(arguments)
    for name, constraint in schema.argument_constraints.items():
        if name in arguments:
            _validate_argument_constraint(tool_slug, name, arguments[name], constraint)
    sanitized = {name: arguments[name] for name in schema.allowed_arguments if name in arguments}
    return requested, sanitized


def composio_user_id(workspace_id: str, user_id: str) -> str:
    """Derive an immutable server-side vendor entity ID; never accept client-supplied user IDs."""
    digest = hashlib.sha256(f"mercurivops:{workspace_id}:{user_id}".encode()).hexdigest()[:24]
    return f"mvo_{digest}"


def _redact_and_bound_payload(value: Any, *, max_bytes: int = 16384) -> tuple[Any, int, bool]:
    """Recursively redact secrets across nested structures and enforce max_bytes on the returned payload."""
    total_redacted = 0
    any_truncated = False

    def _walk(node: Any) -> Any:
        nonlocal total_redacted, any_truncated
        if isinstance(node, str):
            cleaned, cnt, trunc = redact_ci_logs(node, max_bytes=max_bytes)
            total_redacted += cnt
            any_truncated = any_truncated or trunc
            return cleaned
        if isinstance(node, dict):
            out: dict[Any, Any] = {}
            for k, v in node.items():
                rk = _walk(k) if isinstance(k, str) else k
                out[rk] = _walk(v)
            return out
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        return node

    redacted = _walk(value)
    try:
        serialized = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        serialized = str(redacted)
    if len(serialized.encode("utf-8")) > max_bytes:
        bounded_str, extra_cnt, _ = redact_ci_logs(serialized, max_bytes=max_bytes)
        return bounded_str, total_redacted + extra_cnt, True
    return redacted, total_redacted, any_truncated


def sanitize_vendor_error(exc: Exception) -> str:
    text = sanitize_http_text(str(exc))
    redacted, _, _ = redact_ci_logs(text, max_bytes=300)
    return redacted or "Managed integration request failed."


class ComposioSessionAdapter:
    """Minimal HTTP boundary to Composio Sessions API with strict allowlists and no raw token custody."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = COMPOSIO_API_BASE,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        allowed_toolkits: frozenset[str] | None = None,
        allowed_tools_by_toolkit: dict[str, frozenset[str]] | None = None,
        execution_mode: str | None = None,
        auth_config_ids: dict[str, str] | None = None,
        session_ttl_seconds: float = DEFAULT_SESSION_TTL_SECONDS,
        cache_sessions: bool = True,
        session_manager: ComposioSessionManager | None = None,
        state_epoch_fn: Any = None,
        metrics: ManagedExecutionMetrics | None = None,
        vendor_restricted_tools: list[str] | tuple[str, ...] | None = None,
        vendor_policy_semantics_verified: bool = False,
        app_state: Any = None,
        production: bool | None = None,
        environ: Mapping[str, str] | None = None,
    ):
        env = os.environ if environ is None else environ
        resolution = resolve_app_managed_provider_config(
            app_state,
            api_key=api_key,
            transport=transport,
            execution_mode=execution_mode,
            environ=env,
            production=production,
            custom_factory=None,
            include_custom_factory=False,
        )
        if resolution.blocked_code == PROVIDER_CONFIG_BLOCKED_INVALID_EXECUTION_MODE:
            raise ComposioDenied(resolution.blocked_reason)
        if api_key is not None:
            self._api_key = str(api_key).strip()
        else:
            state_key = _app_state_attr(app_state, "composio_api_key", "managed_provider_api_key")
            if isinstance(state_key, str) and state_key.strip():
                self._api_key = state_key.strip()
            else:
                self._api_key = str(env.get("COMPOSIO_API_KEY", "") or "").strip()
        self._base_url = base_url.rstrip("/")
        self._transport = (
            transport
            if transport is not None
            else _app_state_attr(app_state, "composio_transport", "managed_provider_transport")
        )
        self._timeout = timeout
        self._allowed_toolkits = allowed_toolkits if allowed_toolkits is not None else ALLOWED_MANAGED_TOOLKITS
        self._allowed_tools_by_toolkit = (
            allowed_tools_by_toolkit
            if allowed_tools_by_toolkit is not None
            else {"github": ALLOWED_GITHUB_READ_TOOLS}
        )
        self._execution_mode = resolution.execution_mode
        self._execution_mode_explicit = resolution.execution_mode_explicit
        self._live_boundary = resolution.live_capable
        self._live_mode_blocked = bool(
            self._live_boundary
            and (not self._execution_mode_explicit or self._execution_mode != EXECUTION_MODE_SESSION)
        )
        self._resolution = resolution
        self._vendor_restricted_tools = (
            list(vendor_restricted_tools) if vendor_restricted_tools is not None else None
        )
        self._vendor_policy_semantics_verified = vendor_policy_semantics_verified is True
        self._metrics = metrics if metrics is not None else ManagedExecutionMetrics()
        self._production = resolution.production
        if (
            self._production
            and self._execution_mode == EXECUTION_MODE_DIRECT
            and self._api_key
            and not _break_glass_ack(env)
        ):
            self._metrics.emit_alert(
                "managed_direct_mode_blocked",
                severity="critical",
                detail="Direct mode rejected by adapter production guard.",
                mode=self._execution_mode,
            )
            raise ComposioDenied(
                "Direct Composio execution is blocked in production; configure COMPOSIO_EXECUTION_MODE=session."
            )
        self._auth_config_ids = dict(auth_config_ids) if auth_config_ids else {}
        if not self._auth_config_ids:
            gh_ac = str(env.get("COMPOSIO_GITHUB_AUTH_CONFIG_ID", "") or "").strip()
            if gh_ac:
                self._auth_config_ids["github"] = gh_ac
        self._session_ttl_seconds = max(1.0, float(session_ttl_seconds))
        self._cache_sessions = bool(cache_sessions)
        self._session_manager = session_manager if session_manager is not None else ComposioSessionManager()
        self._state_epoch_fn = state_epoch_fn
        self._session_lock = self._session_manager._lock
        self._session_cache = self._session_manager._cache

    @property
    def execution_mode(self) -> str:
        return self._execution_mode

    @property
    def live_boundary(self) -> bool:
        return self._live_boundary

    @property
    def provider_resolution(self) -> dict[str, Any]:
        return self._resolution.to_diagnostics()

    @property
    def vendor_policy_preflight(self) -> dict[str, Any]:
        return inspect_vendor_tool_policy_preflight(
            self._vendor_restricted_tools,
            semantics_verified=self._vendor_policy_semantics_verified,
        )

    def inspect_live_qualification_preflight(self) -> dict[str, Any]:
        """Explicit fail-closed live qualification state for this adapter instance."""
        vendor_state = self.vendor_policy_preflight
        binding_state = inspect_provider_repository_binding()
        blocked_codes: list[str] = []
        if self._live_boundary and self._live_mode_blocked:
            blocked_codes.append(LIVE_QUALIFICATION_BLOCKED_EXPLICIT_SESSION_MODE_REQUIRED)
        if not vendor_state["live_qualification_permitted"]:
            blocked_codes.append(
                str(vendor_state.get("blocked_code") or LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED)
            )
        blocked_codes.append(str(binding_state["blocked_code"]))
        return {
            "live_boundary": self._live_boundary,
            "transport_classification": self._resolution.classification,
            "fixture_authorized": self._resolution.fixture_authorized,
            "provider_resolution": self._resolution.to_diagnostics(),
            "execution_mode": self._execution_mode,
            "execution_mode_explicit": self._execution_mode_explicit,
            "execution_mode_live_permitted": not self._live_mode_blocked,
            "provider_repository_binding": binding_state,
            "vendor_tool_policy": vendor_state,
            "vendor_policy_local_preflight_only": True,
            "vendor_policy_authoritative_readback": False,
            "remaining_external_blockers": ["BLK-01", "BLK-02"],
            "live_qualification_permitted": False,
            "blocked_codes": blocked_codes,
        }

    def _require_live_execution_mode(self) -> None:
        if self._live_boundary and self._live_mode_blocked:
            raise ComposioDenied(
                "Live managed execution requires explicit COMPOSIO_EXECUTION_MODE=session; "
                "unset, invalid, or inappropriate modes fail closed."
            )

    def _require_vendor_tool_policy_preflight(self) -> dict[str, Any]:
        state = self.vendor_policy_preflight
        if not state["live_qualification_permitted"]:
            raise ComposioDenied(f"{state['blocked_code']}: {state['reason']}")
        return state

    @property
    def policy_fingerprint(self) -> str:
        return composio_policy_fingerprint(self._allowed_tools_by_toolkit)

    def _require_configured(self) -> str:
        if self._api_key:
            return self._api_key
        if self._resolution.fixture_authorized:
            return "controlled-vendor-key"
        raise ComposioUnavailable("COMPOSIO_API_KEY is not configured; live managed integration is unavailable.")

    def ensure_live_boundary_ready(self) -> None:
        """Enforce all live-capable adapter guards before any provider operation."""
        if self._live_boundary:
            self._require_configured()
            self._require_live_execution_mode()
            self._require_vendor_tool_policy_preflight()
            require_live_provider_repository_binding()

    def _raise_for_vendor_status(self, resp: httpx.Response) -> None:
        code = resp.status_code
        if code < 400:
            return
        if code in (401, 403, 404):
            self._metrics.emit_alert(
                "managed_vendor_access_denied",
                severity="warning",
                detail=f"vendor_status={code}",
                mode=self._execution_mode,
            )
            raise ComposioDenied("Managed integration provider denied the request.")
        if code == 429 or code >= 500:
            self._metrics.emit_alert(
                "managed_vendor_unavailable",
                severity="warning",
                detail=f"vendor_status={code}",
                mode=self._execution_mode,
            )
            raise ComposioUnavailable("Managed integration provider is unavailable.")
        if 400 <= code < 500:
            try:
                body_text = resp.text[:1000]
            except Exception:
                body_text = ""
            if "ToolNotInEnabledList" in body_text or "4310" in body_text:
                self._metrics.emit_alert(
                    "managed_vendor_tool_allowlist_rejection",
                    severity="warning",
                    detail=f"vendor_status={code}",
                    mode=self._execution_mode,
                )
            raise ComposioDenied(f"Managed integration provider rejected the request (HTTP {code}).")
        self._metrics.emit_alert(
            "managed_vendor_unavailable",
            severity="warning",
            detail=f"vendor_status={code}",
            mode=self._execution_mode,
        )
        raise ComposioUnavailable(f"Managed integration provider returned an unexpected status (HTTP {code}).")

    def _client(self) -> httpx.Client:
        key = self._require_configured()
        if self._live_boundary:
            self._require_live_execution_mode()
            self._require_vendor_tool_policy_preflight()
            if self._resolution.classification != TRANSPORT_CLASS_LIVE_HTTP:
                require_live_provider_repository_binding()
        return httpx.Client(
            base_url=self._base_url,
            headers={"x-api-key": key, "Accept": "application/json"},
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
        )

    def invalidate_sessions(
        self,
        *,
        workspace_id: str | None = None,
        user_id: str | None = None,
        connected_account_id: str | None = None,
        session_id: str | None = None,
        reason: str = "manual",
    ) -> int:
        """Invalidate cached session entries matching any provided scope filter."""
        removed = 0
        with self._session_lock:
            to_delete: list[tuple[str, str, str, str, str, str]] = []
            for key, entry in self._session_cache.items():
                if workspace_id is not None and entry.workspace_id != workspace_id:
                    continue
                if user_id is not None and entry.user_id != user_id:
                    continue
                if connected_account_id is not None and entry.connected_account_id != connected_account_id:
                    continue
                if session_id is not None and entry.session_id != session_id:
                    continue
                to_delete.append(key)
            for key in to_delete:
                del self._session_cache[key]
                removed += 1
        if removed:
            self._metrics.increment(
                "mercurivops_managed_session_evictions_total",
                amount=removed,
                reason=reason,
            )
        return removed

    def create_session(
        self,
        *,
        workspace_id: str,
        user_id: str,
        toolkits: list[str] | None = None,
        tools_allowlist: list[str] | None = None,
        connected_account_id: str | None = None,
        auth_config_id: str | None = None,
    ) -> dict[str, Any]:
        selected_toolkits = toolkits or ["github"]
        for tk in selected_toolkits:
            if tk not in self._allowed_toolkits:
                raise ComposioDenied(f"Toolkit '{tk}' is not in the authorized managed integration allowlist.")
        allowed_union = frozenset().union(*(self._allowed_tools_by_toolkit.get(tk, frozenset()) for tk in selected_toolkits))
        allowlist = tools_allowlist or sorted(allowed_union)
        for tool in allowlist:
            if tool in EXCLUDED_META_TOOLS or tool not in allowed_union:
                raise ComposioDenied(f"Tool '{tool}' is excluded from governed managed execution.")
        per_toolkit_tools: dict[str, dict[str, list[str]]] = {}
        for tk in selected_toolkits:
            tk_allowed = self._allowed_tools_by_toolkit.get(tk, frozenset())
            tk_tools = sorted(t for t in allowlist if t in tk_allowed)
            per_toolkit_tools[tk] = {"enable": tk_tools}
        entity_id = composio_user_id(workspace_id, user_id)
        payload: dict[str, Any] = {
            "user_id": entity_id,
            "toolkits": {"enable": selected_toolkits},
            "tools": per_toolkit_tools,
            "manage_connections": {"enable": False},
        }
        if connected_account_id:
            payload["connected_accounts"] = {tk: connected_account_id for tk in selected_toolkits}
        resolved_auth_configs: dict[str, str] = {}
        for tk in selected_toolkits:
            ac = auth_config_id or self._auth_config_ids.get(tk, "")
            if ac:
                resolved_auth_configs[tk] = ac
        if resolved_auth_configs:
            payload["auth_configs"] = resolved_auth_configs
        if self._live_boundary:
            self._require_configured()
            self._require_live_execution_mode()
            self._require_vendor_tool_policy_preflight()
        try:
            with credential_http(), self._client() as client:
                resp = client.post("/tool_router/session", json=payload)
                self._raise_for_vendor_status(resp)
                data = resp.json()
        except (ComposioDenied, ComposioUnavailable):
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        if not isinstance(data, dict):
            raise ComposioUnavailable("Vendor returned malformed session response.")
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
            raise ComposioUnavailable("Vendor returned missing or malformed session_id.")
        now = time.time()
        expires_at = now + self._session_ttl_seconds
        raw_exp = data.get("expires_at")
        if isinstance(raw_exp, (int, float)) and raw_exp > 0:
            expires_at = min(expires_at, float(raw_exp))
        return {
            "session_id": session_id,
            "composio_user_id": entity_id,
            "toolkits": selected_toolkits,
            "tools": allowlist,
            "per_toolkit_tools": per_toolkit_tools,
            "connected_account_id": connected_account_id,
            "policy_fingerprint": self.policy_fingerprint,
            "expires_at": expires_at,
        }

    def _current_state_epoch(self, workspace_id: str, connected_account_id: str) -> str:
        if self._state_epoch_fn is None:
            return ""
        try:
            return str(self._state_epoch_fn(workspace_id, connected_account_id))
        except ComposioDenied:
            raise
        except ComposioUnavailable:
            self._metrics.increment(
                "mercurivops_managed_db_fail_closed_total",
                outcome="unavailable",
            )
            self._metrics.emit_alert(
                "managed_authorization_state_unavailable",
                severity="error",
                detail="Authorization state could not be verified; failing closed.",
                mode=self._execution_mode,
            )
            raise
        except Exception:
            self._metrics.increment(
                "mercurivops_managed_db_fail_closed_total",
                outcome="error",
            )
            self._metrics.emit_alert(
                "managed_authorization_state_unavailable",
                severity="error",
                detail="Authorization state lookup failed; failing closed.",
                mode=self._execution_mode,
            )
            raise ComposioUnavailable("Authorization state could not be verified; failing closed.") from None

    def _get_or_create_session(
        self,
        *,
        workspace_id: str,
        user_id: str,
        expected_entity: str,
        connected_account_id: str,
        toolkit: str = "github",
    ) -> _SessionCacheEntry:
        auth_config_id = self._auth_config_ids.get(toolkit, "")
        fp = self.policy_fingerprint
        key = (workspace_id, user_id, expected_entity, connected_account_id, auth_config_id, fp)
        try:
            current_epoch = self._current_state_epoch(workspace_id, connected_account_id)
        except (ComposioDenied, ComposioUnavailable):
            self.invalidate_sessions(
                workspace_id=workspace_id,
                user_id=user_id,
                connected_account_id=connected_account_id,
                reason="state_epoch_failed",
            )
            raise
        if self._cache_sessions:
            cached = self._session_manager.get(key, state_epoch=current_epoch)
            if cached is not None:
                self._metrics.increment("mercurivops_managed_session_reuse_total", outcome="hit")
                return cached
        with self._session_manager.acquire_key_lock(key):
            current_epoch = self._current_state_epoch(workspace_id, connected_account_id)
            if self._cache_sessions:
                cached = self._session_manager.get(key, state_epoch=current_epoch)
                if cached is not None:
                    self._metrics.increment("mercurivops_managed_session_reuse_total", outcome="hit")
                    return cached
            try:
                created = self.create_session(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    toolkits=[toolkit],
                    connected_account_id=connected_account_id,
                    auth_config_id=auth_config_id or None,
                )
            except ComposioDenied:
                self._metrics.increment("mercurivops_managed_session_creations_total", outcome="denied")
                self._metrics.emit_alert(
                    "managed_session_creation_failed",
                    severity="warning",
                    detail="Session creation was denied.",
                    mode=self._execution_mode,
                )
                raise
            except ComposioUnavailable:
                self._metrics.increment("mercurivops_managed_session_creations_total", outcome="unavailable")
                self._metrics.emit_alert(
                    "managed_session_creation_failed",
                    severity="warning",
                    detail="Session creation unavailable.",
                    mode=self._execution_mode,
                )
                raise
            else:
                self._metrics.increment("mercurivops_managed_session_creations_total", outcome="created")
            entry = _SessionCacheEntry(
                session_id=created["session_id"],
                workspace_id=workspace_id,
                user_id=user_id,
                composio_user_id=expected_entity,
                connected_account_id=connected_account_id,
                auth_config_id=auth_config_id,
                policy_fingerprint=fp,
                expires_at=float(created["expires_at"]),
                state_epoch=current_epoch,
            )
            if self._cache_sessions:
                self._session_manager.put(key, entry)
            return entry

    def create_connect_link(
        self,
        *,
        workspace_id: str,
        user_id: str,
        toolkit: str = "github",
        callback_url: str,
        auth_config_id: str | None = None,
    ) -> dict[str, str]:
        if toolkit not in self._allowed_toolkits:
            raise ComposioDenied(f"Toolkit '{toolkit}' is not authorized.")
        entity_id = composio_user_id(workspace_id, user_id)
        payload: dict[str, Any] = {
            "user_id": entity_id,
            "toolkit": toolkit,
            "callback_url": callback_url,
        }
        if auth_config_id:
            payload["auth_config_id"] = auth_config_id
        try:
            with credential_http(), self._client() as client:
                resp = client.post("/connected_accounts/link", json=payload)
                self._raise_for_vendor_status(resp)
                data = resp.json()
        except (ComposioDenied, ComposioUnavailable):
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        redirect_url = str(data.get("redirect_url") or "")
        link_id = str(data.get("connected_account_id") or data.get("id") or "")
        if not redirect_url.startswith("https://") or not link_id:
            raise ComposioUnavailable("Vendor did not return a valid HTTPS authorization link.")
        return {
            "authorize_url": redirect_url,
            "pending_account_id": link_id,
            "composio_user_id": entity_id,
        }

    def verify_connected_account(
        self,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        toolkit: str = "github",
    ) -> ManagedConnectedAccount:
        if toolkit not in self._allowed_toolkits:
            raise ComposioDenied(f"Toolkit '{toolkit}' is not authorized.")
        expected_entity = composio_user_id(workspace_id, user_id)
        try:
            with credential_http(), self._client() as client:
                resp = client.get(f"/connected_accounts/{connected_account_id}")
                self._raise_for_vendor_status(resp)
                data = resp.json()
        except (ComposioDenied, ComposioUnavailable):
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        if not isinstance(data, dict):
            raise ComposioDenied("Provider returned malformed connected account evidence.")
        if str(data.get("user_id") or "") != expected_entity:
            raise ComposioDenied("Connected account does not belong to the current workspace user.")
        raw_tk = data.get("toolkit")
        tk_slug = raw_tk.get("slug") if isinstance(raw_tk, dict) else (raw_tk or toolkit)
        if str(tk_slug or "") != toolkit:
            raise ComposioDenied("Connected account toolkit mismatch.")
        status = str(data.get("status") or "").upper()
        if status != "ACTIVE":
            raise ComposioDenied(f"Connected account is not active (status={status or 'UNKNOWN'}).")
        nested_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        ext_id = str(
            data.get("external_account_id")
            or nested_data.get("displayName")
            or data.get("word_id")
            or data.get("id")
            or connected_account_id
        )
        display_name = str(
            data.get("display_name")
            or nested_data.get("displayName")
            or data.get("alias")
            or ext_id
        )
        if not ext_id:
            raise ComposioDenied("Vendor did not establish an immutable external account identity.")
        return ManagedConnectedAccount(
            connected_account_id=connected_account_id,
            composio_user_id=expected_entity,
            toolkit=toolkit,
            external_account_id=ext_id,
            display_name=display_name,
            status="ACTIVE",
        )

    def disconnect_account(self, *, workspace_id: str, user_id: str, connected_account_id: str) -> dict[str, Any]:
        """Attempt upstream Composio revocation and deletion; never blocks local denial."""
        self.invalidate_sessions(
            workspace_id=workspace_id,
            user_id=user_id,
            connected_account_id=connected_account_id,
            reason="disconnect",
        )
        expected_entity = composio_user_id(workspace_id, user_id)
        upstream_revoked = False
        status = "revoked"
        try:
            with credential_http(), self._client() as client:
                rev = client.post(f"/connected_accounts/{connected_account_id}/revoke")
                if rev.status_code in (200, 204):
                    upstream_revoked = True
                elif rev.status_code == 400:
                    status = "unsupported"
                elif rev.status_code not in (404, 409):
                    rev.raise_for_status()
                resp = client.delete(
                    f"/connected_accounts/{connected_account_id}",
                    params={"user_id": expected_entity, "revoke_on_delete": "true"},
                )
                if resp.status_code in (200, 204):
                    upstream_revoked = upstream_revoked or status != "unsupported"
                elif resp.status_code != 404:
                    resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        return {"upstream_revoked": upstream_revoked, "status": status}

    def _execute_tool_raw(
        self,
        *,
        expected_entity: str,
        connected_account_id: str,
        tool_slug: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if self._live_boundary:
            self._require_configured()
            self._require_live_execution_mode()
            if self._resolution.classification != TRANSPORT_CLASS_LIVE_HTTP:
                self._require_vendor_tool_policy_preflight()
            require_live_provider_repository_binding()
        active = _ACTIVE_BOUND_IDENTITY.get()
        if active == "VERIFY_REPO":
            if tool_slug != "GITHUB_GET_A_REPOSITORY":
                raise ComposioDenied("Verification-only execution is restricted to GITHUB_GET_A_REPOSITORY.")
            scope = _ACTIVE_SESSION_SCOPE.get()
            bound_ws, bound_user = scope if scope is not None else ("", "")
        else:
            if not isinstance(active, BoundExecutionIdentity):
                raise ComposioDenied("Execution requires an immutable bound execution identity.")
            expected_bound_entity = composio_user_id(active.workspace_id, active.user_id)
            if (
                active.composio_user_id != expected_bound_entity
                or expected_entity != active.composio_user_id
                or connected_account_id != active.connected_account_id
                or tool_slug != active.tool_slug
                or active.repository_id <= 0
            ):
                raise ComposioDenied("Final execution boundary rejected mismatched bound identity.")
            target_at_boundary = extract_repository_target(arguments)
            if target_at_boundary.lower() != active.repository_full_name.lower():
                raise ComposioDenied("Final execution boundary rejected mismatched repository target.")
            bound_ws = active.workspace_id
            bound_user = active.user_id

        if self._execution_mode == EXECUTION_MODE_SESSION:
            if not bound_ws or not bound_user:
                raise ComposioDenied("Session execution requires bound workspace and user identity.")
            if composio_user_id(bound_ws, bound_user) != expected_entity:
                raise ComposioDenied("Session execution entity mismatch.")
            session_entry = self._get_or_create_session(
                workspace_id=bound_ws,
                user_id=bound_user,
                expected_entity=expected_entity,
                connected_account_id=connected_account_id,
                toolkit="github",
            )
            _LAST_SESSION_ID.set(session_entry.session_id)
            if session_entry.expires_at <= time.time():
                self.invalidate_sessions(session_id=session_entry.session_id, reason="expired")
                raise ComposioDenied("Composio session expired before execution.")
            if session_entry.policy_fingerprint != self.policy_fingerprint:
                self.invalidate_sessions(session_id=session_entry.session_id, reason="policy_mismatch")
                raise ComposioDenied("Composio session policy fingerprint mismatch.")
            if self._state_epoch_fn is not None:
                try:
                    live_epoch = self._current_state_epoch(bound_ws, connected_account_id)
                except ComposioUnavailable:
                    self.invalidate_sessions(session_id=session_entry.session_id, reason="state_epoch_unavailable")
                    raise
                except ComposioDenied:
                    self.invalidate_sessions(session_id=session_entry.session_id, reason="state_epoch_denied")
                    raise
                if live_epoch != session_entry.state_epoch:
                    self.invalidate_sessions(session_id=session_entry.session_id, reason="state_epoch_mismatch")
                    raise ComposioDenied("Composio session invalidated by concurrent state change.")
            try:
                with credential_http(), self._client() as client:
                    resp = client.post(
                        f"/tool_router/session/{session_entry.session_id}/execute",
                        json={
                            "tool_slug": tool_slug,
                            "arguments": arguments,
                        },
                    )
                    self._raise_for_vendor_status(resp)
                    raw = resp.json()
            except ComposioDenied:
                self._metrics.increment(
                    "mercurivops_managed_vendor_tool_requests_total",
                    outcome="denied",
                    mode=self._execution_mode,
                )
                self.invalidate_sessions(session_id=session_entry.session_id, reason="vendor_denied")
                raise
            except ComposioUnavailable:
                self._metrics.increment(
                    "mercurivops_managed_vendor_tool_requests_total",
                    outcome="unavailable",
                    mode=self._execution_mode,
                )
                self.invalidate_sessions(session_id=session_entry.session_id, reason="vendor_unavailable")
                raise
            except (httpx.HTTPError, ValueError) as exc:
                self._metrics.increment(
                    "mercurivops_managed_vendor_tool_requests_total",
                    outcome="error",
                    mode=self._execution_mode,
                )
                self.invalidate_sessions(session_id=session_entry.session_id, reason="vendor_error")
                raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
            if not isinstance(raw, dict):
                self._metrics.increment(
                    "mercurivops_managed_vendor_tool_requests_total",
                    outcome="malformed",
                    mode=self._execution_mode,
                )
                self.invalidate_sessions(session_id=session_entry.session_id, reason="malformed_response")
                raise ComposioUnavailable("Provider returned a malformed managed tool response.")
            self._metrics.increment(
                "mercurivops_managed_vendor_tool_requests_total",
                outcome="success",
                mode=self._execution_mode,
            )
            _LAST_SESSION_ID.set(session_entry.session_id)
            return raw

        _LAST_SESSION_ID.set(None)
        try:
            with credential_http(), self._client() as client:
                resp = client.post(
                    f"/tools/execute/{tool_slug}",
                    json={
                        "user_id": expected_entity,
                        "connected_account_id": connected_account_id,
                        "arguments": arguments,
                    },
                )
                self._raise_for_vendor_status(resp)
                raw = resp.json()
        except ComposioDenied:
            self._metrics.increment(
                "mercurivops_managed_vendor_tool_requests_total",
                outcome="denied",
                mode=self._execution_mode,
            )
            raise
        except ComposioUnavailable:
            self._metrics.increment(
                "mercurivops_managed_vendor_tool_requests_total",
                outcome="unavailable",
                mode=self._execution_mode,
            )
            raise
        except (httpx.HTTPError, ValueError) as exc:
            self._metrics.increment(
                "mercurivops_managed_vendor_tool_requests_total",
                outcome="error",
                mode=self._execution_mode,
            )
            raise ComposioUnavailable(sanitize_vendor_error(exc)) from None
        if not isinstance(raw, dict):
            self._metrics.increment(
                "mercurivops_managed_vendor_tool_requests_total",
                outcome="malformed",
                mode=self._execution_mode,
            )
            raise ComposioUnavailable("Provider returned a malformed managed tool response.")
        self._metrics.increment(
            "mercurivops_managed_vendor_tool_requests_total",
            outcome="success",
            mode=self._execution_mode,
        )
        return raw

    def verify_repository_access(
        self,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        repository_full_name: str,
        toolkit: str = "github",
    ) -> ManagedRepositoryIdentity:
        """Verify a repository through provider-observed tool evidence bound to the connected account."""
        if toolkit not in self._allowed_toolkits:
            raise ComposioDenied(f"Toolkit '{toolkit}' is not authorized.")
        if toolkit != "github":
            raise ComposioDenied("Provider-observed repository verification is only supported for GitHub.")
        try:
            requested = validate_repository_full_name(repository_full_name)
        except ValueError as exc:
            raise ComposioDenied(str(exc)) from None
        if self._live_boundary:
            self._require_configured()
            self._require_live_execution_mode()
            if self._resolution.classification != TRANSPORT_CLASS_LIVE_HTTP:
                self._require_vendor_tool_policy_preflight()
            require_live_provider_repository_binding()
        verified = self.verify_connected_account(
            workspace_id=workspace_id,
            user_id=user_id,
            connected_account_id=connected_account_id,
            toolkit=toolkit,
        )
        owner, repo = requested.split("/", 1)
        token = _ACTIVE_BOUND_IDENTITY.set("VERIFY_REPO")
        scope_token = _ACTIVE_SESSION_SCOPE.set((workspace_id, user_id))
        session_token = _LAST_SESSION_ID.set(None)
        try:
            try:
                raw = self._execute_tool_raw(
                    expected_entity=verified.composio_user_id,
                    connected_account_id=verified.connected_account_id,
                    tool_slug="GITHUB_GET_A_REPOSITORY",
                    arguments={"owner": owner, "repo": repo},
                )
            except (ComposioDenied, ComposioUnavailable) as exc:
                _attach_session_context(exc)
                raise
            verify_session_id = _LAST_SESSION_ID.get()
        finally:
            _LAST_SESSION_ID.reset(session_token)
            _ACTIVE_SESSION_SCOPE.reset(scope_token)
            _ACTIVE_BOUND_IDENTITY.reset(token)
        data = raw.get("data", raw)
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                raise ComposioUnavailable("Provider returned malformed repository verification evidence.") from None
        if not isinstance(data, dict):
            raise ComposioDenied("Provider did not return canonical repository evidence.")
        repo_id = data.get("id")
        full_name = data.get("full_name")
        if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id <= 0:
            raise ComposioDenied("Provider repository evidence is missing a valid canonical repository id.")
        if not isinstance(full_name, str):
            raise ComposioDenied("Provider repository evidence is missing a canonical full_name.")
        try:
            observed = validate_repository_full_name(full_name)
        except ValueError:
            raise ComposioDenied("Provider returned a malformed canonical repository full_name.") from None
        if observed.lower() != requested.lower():
            raise ComposioDenied("Provider-observed repository identity does not match the requested repository.")
        return ManagedRepositoryIdentity(
            connected_account_id=verified.connected_account_id,
            composio_user_id=verified.composio_user_id,
            toolkit=verified.toolkit,
            external_account_id=verified.external_account_id,
            repository_id=repo_id,
            full_name=observed,
            session_id=verify_session_id,
        )

    def execute_governed_tool(
        self,
        *,
        workspace_id: str,
        user_id: str,
        connected_account_id: str,
        tool_slug: str,
        arguments: dict[str, Any],
        authorized_repository_full_name: str,
        expected_repository_id: int | None = None,
        bound_identity: BoundExecutionIdentity | None = None,
    ) -> dict[str, Any]:
        """Execute a single allowlisted read-only tool bound to an authorized canonical repository identity."""
        allowed_all = frozenset().union(*self._allowed_tools_by_toolkit.values()) if self._allowed_tools_by_toolkit else frozenset()
        if tool_slug in EXCLUDED_META_TOOLS or tool_slug not in allowed_all:
            raise ComposioDenied(f"Tool '{tool_slug}' is blocked by MercurivOps governance.")
        if tool_slug not in MANAGED_GITHUB_TOOL_SCHEMAS or tool_slug not in ALLOWED_GITHUB_READ_TOOLS:
            raise ComposioDenied(
                f"Tool '{tool_slug}' has no pinned governed argument schema or canonical repository identity verifier."
            )
        try:
            authorized = validate_repository_full_name(authorized_repository_full_name)
        except ValueError:
            raise ComposioDenied("Authorized repository grant is not a canonical 'owner/repo' identity.") from None
        requested, sanitized_arguments = validate_managed_tool_arguments(tool_slug, arguments)
        if requested.lower() != authorized.lower():
            raise ComposioDenied(
                f"Repository '{requested}' does not match authorized grant '{authorized}'."
            )
        if (
            not isinstance(expected_repository_id, int)
            or isinstance(expected_repository_id, bool)
            or expected_repository_id <= 0
        ):
            raise ComposioDenied("Authorized repository grant is missing a canonical numeric repository id.")
        if bound_identity is not None:
            if (
                bound_identity.workspace_id != workspace_id
                or bound_identity.user_id != user_id
                or bound_identity.connected_account_id != connected_account_id
                or bound_identity.tool_slug != tool_slug
                or bound_identity.repository_id != expected_repository_id
                or bound_identity.repository_full_name.lower() != authorized.lower()
            ):
                raise ComposioDenied("Caller execution context conflicts with bound execution identity.")
        if self._live_boundary:
            self._require_configured()
            self._require_live_execution_mode()
            if self._resolution.classification != TRANSPORT_CLASS_LIVE_HTTP:
                self._require_vendor_tool_policy_preflight()
            require_live_provider_repository_binding()
        verified_identity = self.verify_repository_access(
            workspace_id=workspace_id,
            user_id=user_id,
            connected_account_id=connected_account_id,
            repository_full_name=authorized,
            toolkit="github",
        )
        if (
            verified_identity.repository_id != expected_repository_id
            or verified_identity.full_name.lower() != authorized.lower()
        ):
            raise ComposioDenied(
                "Provider-observed repository identity does not match the authorized canonical grant."
            )
        final_bound_identity = BoundExecutionIdentity(
            workspace_id=workspace_id,
            user_id=user_id,
            composio_user_id=verified_identity.composio_user_id,
            connected_account_id=verified_identity.connected_account_id,
            toolkit=verified_identity.toolkit,
            external_account_id=verified_identity.external_account_id,
            repository_id=verified_identity.repository_id,
            repository_full_name=verified_identity.full_name,
            tool_slug=tool_slug,
        )
        bound_arguments = _bind_canonical_repository_arguments(
            sanitized_arguments, verified_identity.full_name
        )
        token = _ACTIVE_BOUND_IDENTITY.set(final_bound_identity)
        sess_token = _LAST_SESSION_ID.set(None)
        try:
            try:
                raw = self._execute_tool_raw(
                    expected_entity=final_bound_identity.composio_user_id,
                    connected_account_id=final_bound_identity.connected_account_id,
                    tool_slug=tool_slug,
                    arguments=bound_arguments,
                )
                _validate_bound_repository_tool_response(tool_slug, raw, final_bound_identity)
                used_session_id = _LAST_SESSION_ID.get()
            except (ComposioDenied, ComposioUnavailable) as exc:
                _attach_session_context(exc)
                raise
        finally:
            _LAST_SESSION_ID.reset(sess_token)
            _ACTIVE_BOUND_IDENTITY.reset(token)
        redacted_data, redacted_count, truncated = _redact_and_bound_payload(
            raw.get("data", raw), max_bytes=16384
        )
        result: dict[str, Any] = {
            "tool": tool_slug,
            "connected_account_id": final_bound_identity.connected_account_id,
            "repository": final_bound_identity.repository_full_name,
            "repository_id": final_bound_identity.repository_id,
            "untrusted_content": True,
            "redacted_secrets": redacted_count,
            "truncated": truncated,
            "execution_mode": self._execution_mode,
            "data": redacted_data,
        }
        if used_session_id:
            result["session_id"] = used_session_id
        return result


def build_managed_auth_attempt_id() -> str:
    return f"mauth_{secrets.token_hex(10)}"


def build_stateful_composio_harness(
    *,
    external_account_id: str = "gh_composio_101",
    display_name: str = "composio-engineer",
    repo_full_name: str = "fixture/repository",
    repository_id: int = 31,
    failing_run_id: int = 842,
) -> tuple[httpx.MockTransport, dict[str, Any]]:
    """Explicitly injected controlled Composio HTTP transport for deterministic verification."""
    state: dict[str, Any] = {
        "accounts": {},
        "sessions": {},
        "session_calls": [],
        "tool_calls": [],
        "revoked_accounts": set(),
        "repository_id": repository_id,
        "repo_full_name": repo_full_name,
    }

    def _mock_tool_response(slug: str, args: dict[str, Any], acc_id: str) -> httpx.Response:
        if acc_id in state["revoked_accounts"] or acc_id not in state["accounts"]:
            return httpx.Response(403, json={"detail": "Connected account revoked or missing"})
        acc = state["accounts"][acc_id]
        if acc.get("status") != "ACTIVE":
            return httpx.Response(403, json={"detail": "Connected account is not active"})
        try:
            target = extract_repository_target(args)
        except ComposioDenied:
            return httpx.Response(400, json={"detail": "Missing or invalid repository arguments"})
        allowed = next(
            (
                item
                for item in acc.get("repositories", [])
                if str(item.get("full_name", "")).lower() == target.lower()
            ),
            None,
        )
        if allowed is None:
            return httpx.Response(403, json={"detail": "Connected account cannot access this repository"})
        if slug == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "workflow_runs": [
                            {"id": failing_run_id, "head_sha": "b" * 40, "conclusion": "failure", "name": "CI"}
                        ]
                    }
                },
            )
        if slug == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "jobs": [
                            {
                                "id": 901,
                                "name": "pytest",
                                "conclusion": "failure",
                                "steps": [{"name": "Run tests", "conclusion": "failure"}],
                            }
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": allowed.get("repository_id"),
                    "full_name": allowed.get("full_name"),
                    "default_branch": "main",
                }
            },
        )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/tool_router/session"):
            body = json.loads(request.read().decode("utf-8"))
            sess_id = f"csess_ctrl_{len(state['sessions']) + 1}"
            state["sessions"][sess_id] = {
                "session_id": sess_id,
                "user_id": body.get("user_id"),
                "toolkits": body.get("toolkits", []),
                "tools": body.get("tools", {}),
                "connected_accounts": body.get("connected_accounts", {}),
                "auth_configs": body.get("auth_configs", {}),
                "manage_connections": body.get("manage_connections"),
                "expires_at": time.time() + DEFAULT_SESSION_TTL_SECONDS,
            }
            return httpx.Response(
                200,
                json={
                    "session_id": sess_id,
                    "expires_at": state["sessions"][sess_id]["expires_at"],
                },
            )
        if request.method == "POST" and "/tool_router/session/" in path and path.endswith("/execute"):
            sess_id = path.rsplit("/", 2)[-2]
            sess = state["sessions"].get(sess_id)
            if not sess:
                return httpx.Response(404, json={"detail": "Session not found"})
            if float(sess.get("expires_at", 0.0)) <= time.time():
                return httpx.Response(403, json={"detail": "Session expired"})
            body = json.loads(request.read().decode("utf-8"))
            slug = str(body.get("tool_slug") or "")
            args = body.get("arguments", {}) or {}
            pinned = str((sess.get("connected_accounts") or {}).get("github") or "")
            acc_id = str(body.get("account") or pinned)
            if pinned and acc_id != pinned:
                return httpx.Response(403, json={"detail": "Connected account does not match session binding"})
            gh_tools = ((sess.get("tools") or {}).get("github") or {}).get("enable") or []
            if slug not in gh_tools:
                return httpx.Response(403, json={"detail": f"Tool '{slug}' is not enabled in session"})
            state["session_calls"].append({"session_id": sess_id, "slug": slug, "account": acc_id, "arguments": args})
            return _mock_tool_response(slug, args, acc_id)
        if request.method == "POST" and path.endswith("/connected_accounts/link"):
            body = json.loads(request.read().decode("utf-8"))
            acc_id = f"ca_ctrl_{len(state['accounts']) + 1}"
            state["accounts"][acc_id] = {
                "connected_account_id": acc_id,
                "user_id": body["user_id"],
                "toolkit": body["toolkit"],
                "external_account_id": external_account_id,
                "display_name": display_name,
                "status": "ACTIVE",
                "repositories": [{"repository_id": repository_id, "full_name": repo_full_name}],
            }
            cb = body["callback_url"]
            return httpx.Response(200, json={
                "connected_account_id": acc_id,
                "redirect_url": f"https://backend.composio.dev/connect/{acc_id}?callback={cb}",
            })
        if request.method == "GET" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            acc = state["accounts"].get(acc_id)
            if not acc:
                return httpx.Response(404, json={"detail": "Not found"})
            if acc_id in state["revoked_accounts"]:
                return httpx.Response(200, json={**acc, "status": "REVOKED"})
            return httpx.Response(200, json=acc)
        if request.method == "POST" and path.endswith("/revoke") and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 2)[-2]
            state["revoked_accounts"].add(acc_id)
            return httpx.Response(200, json={"status": "REVOKED", "connected_account_id": acc_id})
        if request.method == "DELETE" and "/connected_accounts/" in path:
            acc_id = path.rsplit("/", 1)[-1]
            state["revoked_accounts"].add(acc_id)
            return httpx.Response(204)
        if request.method == "POST" and "/tools/execute/" in path:
            slug = path.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode("utf-8"))
            acc_id = body.get("connected_account_id", "")
            args = body.get("arguments", {}) or {}
            state["tool_calls"].append({"slug": slug, "arguments": args})
            return _mock_tool_response(slug, args, acc_id)
        return httpx.Response(404, json={"detail": f"Unhandled path {path}"})

    transport = httpx.MockTransport(handler)
    register_approved_fixture_transport(transport, label="stateful-composio-harness")
    return transport, state


def create_composio_adapter_for_app(
    app_state: Any,
    *,
    session_manager: ComposioSessionManager | None = None,
    state_epoch_fn: Any = None,
    metrics: ManagedExecutionMetrics | None = None,
    execution_mode: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> ComposioSessionAdapter:
    """Construct a governed ComposioSessionAdapter using centralized app/env resolution."""
    from foundation.v3.managed_observability import get_app_managed_metrics

    mgr = (
        session_manager
        if session_manager is not None
        else (
            get_app_composio_session_manager(app_state)
            if app_state is not None
            else ComposioSessionManager()
        )
    )
    resolved_metrics = (
        metrics
        if metrics is not None
        else (
            get_app_managed_metrics(app_state)
            if app_state is not None
            else ManagedExecutionMetrics()
        )
    )
    return ComposioSessionAdapter(
        app_state=app_state,
        execution_mode=execution_mode,
        session_manager=mgr,
        state_epoch_fn=state_epoch_fn,
        metrics=resolved_metrics,
        environ=environ,
    )


def validate_managed_provider_adapter(adapter: Any) -> dict[str, Any]:
    """Verify that an adapter returned by a factory or resolver is an authentic governed adapter."""
    if type(adapter) is not ComposioSessionAdapter:
        raise ComposioDenied(
            "Managed provider adapter must be an exact ComposioSessionAdapter instance; failing closed."
        )
    diagnostics = adapter.provider_resolution
    if not isinstance(diagnostics, dict):
        raise ComposioDenied("Managed provider adapter is missing provider resolution diagnostics.")
    if diagnostics.get("classification") not in VALID_TRANSPORT_CLASSIFICATIONS:
        raise ComposioDenied("Managed provider adapter has an invalid transport classification.")
    if diagnostics.get("secrets_included") is not False:
        raise ComposioDenied("Managed provider adapter diagnostics violated secret-free invariant.")
    if adapter.live_boundary:
        adapter.ensure_live_boundary_ready()
    return diagnostics
