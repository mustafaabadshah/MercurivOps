"""Architecture v3.1 Universal Self-Service Connections, Resource Grants, Credential Broker & Custom MCP Quarantine."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field

from foundation.local_vault import broker_key
from foundation.v3.aws_engineering import AwsRoleBinding
from foundation.v3.azure_cloud import AzureIdentity
from foundation.v3.google_cloud import GcpIdentity
from foundation.v3.kubernetes import KubeIdentity

OwnershipScope = Literal["PERSONAL", "PROJECT", "ORGANIZATION"]
ConnectionRoute = Literal["DIRECT_PROVIDER", "LOCAL_AGENT", "FUTURE_ISOLATED_WORKER"]
ConnectionState = Literal[
    "DRAFT",
    "AUTHENTICATION_REQUIRED",
    "AUTHENTICATED",
    "RESOURCE_SELECTION_REQUIRED",
    "VERIFICATION_PENDING",
    "CONNECTED",
    "DEGRADED",
    "EXPIRED",
    "REVOKED",
    "FAILED",
]
McpCapabilityState = Literal[
    "DISCOVERED",
    "REVIEW_REQUIRED",
    "REVIEWED",
    "AUTHORIZED",
    "EXECUTABLE",
    "REVOKED",
]

AUTH_STRATEGY_REGISTRY: dict[str, dict[str, Any]] = {
    "github_app": {"provider": "github", "supports_short_lived": True, "live_callback_configured": False},
    "oauth2_pkce": {"provider": "github", "supports_short_lived": True, "live_callback_configured": False},
    "jenkins_api_token": {"provider": "jenkins", "supports_short_lived": False, "requires_rotation": True},
    "device_enrollment": {"provider": "local_agent", "supports_short_lived": True},
    "reviewed_mcp_stdio": {"provider": "mcp", "supports_short_lived": False},
    "aws_sts_external_id": {"provider": "aws", "supports_short_lived": True},
    "azure_workload_federation": {"provider": "azure_cloud", "supports_short_lived": True},
    "gcp_workload_federation": {"provider": "gcp", "supports_short_lived": True},
    "kubernetes_token": {"provider": "kubernetes", "supports_short_lived": True},
}

API_TOKEN_GENERIC_PROVIDERS = frozenset({"gitlab", "azure_devops", "container_registry", "ssh"})

# Auth strategies whose credentials are stored in the broker with execution purpose
# and are supported by the generic connection rotate_secret flow.
BROKER_ROTATION_AUTH_STRATEGIES = frozenset({"github_app", "api_token", "jenkins_api_token"})

DEDICATED_PROVIDER_AUTH_STRATEGIES: dict[str, tuple[str, ...]] = {
    "github": ("oauth2_pkce", "composio_managed"),
    "gitlab": ("oauth2_pkce",),
    "aws": ("aws_sts_external_id",),
    "azure_cloud": ("azure_workload_federation",),
    "gcp": ("gcp_workload_federation",),
    "kubernetes": ("kubernetes_token",),
    "mage": ("mage_api_key",),
    "ssh": ("private_key_brokered", "device_local_key", "password_brokered"),
}

# Authoritative generic v3.1 self-service provider -> auth strategy compatibility contract.
# Registry-backed entries are kept consistent with AUTH_STRATEGY_REGISTRY by
# validate_generic_provider_contract(); api_token is an explicit multi-provider
# generic strategy for providers that authenticate with scoped tokens.
GENERIC_SELF_SERVICE_PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    "github": {
        "provider_id": "github",
        "display_name": "GitHub",
        "category": "Development",
        "description": "Work with repositories, issues, and pull requests.",
        "auth_hint": "GitHub App or scoped personal access token",
        "canonical_auth_strategy": "github_app",
        "allowed_auth_strategies": ("github_app",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": False, "placeholder": "e.g. org/repo"},
        },
    },
    "gitlab": {
        "provider_id": "gitlab",
        "display_name": "GitLab",
        "category": "Development",
        "description": "Investigate projects and delivery pipelines.",
        "auth_hint": "Scoped API token",
        "canonical_auth_strategy": "api_token",
        "allowed_auth_strategies": ("api_token",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": False, "placeholder": "e.g. project/path"},
        },
    },
    "jenkins": {
        "provider_id": "jenkins",
        "display_name": "Jenkins",
        "category": "Development",
        "description": "Investigate builds and delivery pipelines.",
        "auth_hint": "Jenkins API token",
        "canonical_auth_strategy": "jenkins_api_token",
        "allowed_auth_strategies": ("jenkins_api_token",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": False, "placeholder": "e.g. controller URL or job/CI"},
        },
    },
    "azure_devops": {
        "provider_id": "azure_devops",
        "display_name": "Azure DevOps",
        "category": "Development",
        "description": "Work with builds and Azure Pipelines.",
        "auth_hint": "Scoped API token",
        "canonical_auth_strategy": "api_token",
        "allowed_auth_strategies": ("api_token",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": False, "placeholder": "e.g. organization/project"},
        },
    },
    "container_registry": {
        "provider_id": "container_registry",
        "display_name": "Container registry",
        "category": "Cloud",
        "description": "Work with images and container registries.",
        "auth_hint": "Registry credential",
        "canonical_auth_strategy": "api_token",
        "allowed_auth_strategies": ("api_token",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": False, "placeholder": "e.g. registry/team/repo"},
        },
    },
    "ssh": {
        "provider_id": "ssh",
        "display_name": "SSH server",
        "category": "Infrastructure",
        "description": "Verify and work with a trusted server via scoped token, or use project SSH for key/password auth.",
        "auth_hint": "Scoped SSH API token (project SSH supports key/password)",
        "canonical_auth_strategy": "api_token",
        "allowed_auth_strategies": ("api_token",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": True, "required": True, "placeholder": "Stored in broker"},
            "resource": {"supported": True, "required": True, "placeholder": "e.g. host:/absolute/path"},
        },
    },
    "local_agent": {
        "provider_id": "local_agent",
        "display_name": "Local agent",
        "category": "Infrastructure",
        "description": "Pair a device for approved local operations.",
        "auth_hint": "Device enrollment",
        "canonical_auth_strategy": "device_enrollment",
        "allowed_auth_strategies": ("device_enrollment",),
        "route": "LOCAL_AGENT",
        "fields": {
            "secret": {"supported": False, "required": False, "placeholder": ""},
            "resource": {"supported": False, "required": False, "placeholder": ""},
        },
    },
    "mcp": {
        "provider_id": "mcp",
        "display_name": "Custom MCP server",
        "category": "Custom MCP",
        "description": "Connect a reviewed server and its tools.",
        "auth_hint": "Reviewed MCP transport",
        "canonical_auth_strategy": "reviewed_mcp_stdio",
        "allowed_auth_strategies": ("reviewed_mcp_stdio",),
        "route": "DIRECT_PROVIDER",
        "fields": {
            "secret": {"supported": False, "required": False, "placeholder": ""},
            "resource": {"supported": False, "required": False, "placeholder": ""},
        },
    },
}


def generic_provider_metadata() -> list[dict[str, Any]]:
    providers: list[dict[str, Any]] = []
    for meta in GENERIC_SELF_SERVICE_PROVIDER_METADATA.values():
        providers.append({
            "provider_id": meta["provider_id"],
            "display_name": meta["display_name"],
            "category": meta["category"],
            "description": meta["description"],
            "auth_hint": meta["auth_hint"],
            "canonical_auth_strategy": meta["canonical_auth_strategy"],
            "allowed_auth_strategies": list(meta["allowed_auth_strategies"]),
            "route": meta["route"],
            "fields": {
                field_name: {
                    "supported": bool(field["supported"]),
                    "required": bool(field["required"]),
                    "placeholder": field["placeholder"],
                }
                for field_name, field in meta["fields"].items()
            },
        })
    return providers


def canonical_generic_auth_strategy(provider_id: str) -> str | None:
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA.get(provider_id)
    if meta is None:
        return None
    allowed = tuple(meta["allowed_auth_strategies"])
    if len(allowed) != 1:
        return None
    return allowed[0]


def resolve_generic_auth_strategy(provider_id: str, auth_strategy: str | None) -> str:
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA.get(provider_id)
    if meta is None:
        raise ValueError("Unsupported provider.")
    allowed = tuple(meta["allowed_auth_strategies"])
    if auth_strategy is None:
        canonical = canonical_generic_auth_strategy(provider_id)
        if canonical is None:
            raise ValueError("Provider requires an explicit authentication strategy.")
        auth_strategy = canonical
    if not isinstance(auth_strategy, str) or not auth_strategy or auth_strategy != auth_strategy.strip():
        raise ValueError("Unsupported authentication strategy.")
    if auth_strategy not in allowed:
        raise ValueError("Authentication strategy is not allowed for this provider.")
    registry_entry = AUTH_STRATEGY_REGISTRY.get(auth_strategy)
    if registry_entry is not None and registry_entry.get("provider") != provider_id:
        raise ValueError("Authentication strategy is not allowed for this provider.")
    if auth_strategy == "api_token" and provider_id not in API_TOKEN_GENERIC_PROVIDERS:
        raise ValueError("Authentication strategy is not allowed for this provider.")
    return auth_strategy


GENERIC_RESOURCE_MAX_LENGTH = 200


def validate_generic_connection_contract(
    provider_id: str,
    auth_strategy: str | None = None,
    *,
    route: str | None = None,
    secret: str | None = None,
    resources: list[str] | None = None,
) -> str:
    resolved_strategy = resolve_generic_auth_strategy(provider_id, auth_strategy)
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA[provider_id]
    if route != meta["route"]:
        raise ValueError("Connection route is not allowed for this provider.")
    secret_contract = meta["fields"]["secret"]
    if secret_contract["supported"]:
        if secret is not None and not isinstance(secret, str):
            raise ValueError("Credential value is invalid.")
        if secret_contract["required"] and (secret is None or not secret.strip()):
            raise ValueError("A credential is required for this provider.")
    elif secret is not None:
        raise ValueError("Credentials are not supported for this provider.")
    resource_contract = meta["fields"]["resource"]
    resource_values = list(resources) if resources is not None else []
    if resource_contract["supported"]:
        for value in resource_values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Resource identifiers cannot be empty.")
            if len(value) > GENERIC_RESOURCE_MAX_LENGTH:
                raise ValueError("Resource identifier is too long.")
        if resource_contract["required"] and not resource_values:
            raise ValueError("A resource is required for this provider.")
    elif resource_values:
        raise ValueError("Resources are not supported for this provider.")
    return resolved_strategy


def validate_generic_provider_contract() -> None:
    reserved = {
        strategy
        for strategies in DEDICATED_PROVIDER_AUTH_STRATEGIES.values()
        for strategy in strategies
    }
    for provider_id, meta in GENERIC_SELF_SERVICE_PROVIDER_METADATA.items():
        if meta["provider_id"] != provider_id:
            raise ValueError(f"Provider metadata id mismatch for {provider_id}.")
        allowed = tuple(meta["allowed_auth_strategies"])
        canonical = meta["canonical_auth_strategy"]
        if not allowed or canonical not in allowed or len(allowed) != 1 or canonical != allowed[0]:
            raise ValueError(f"Generic provider {provider_id} must define one canonical auth strategy.")
        if meta["route"] not in {"DIRECT_PROVIDER", "LOCAL_AGENT", "FUTURE_ISOLATED_WORKER"}:
            raise ValueError(f"Invalid route for {provider_id}.")
        if canonical in reserved:
            raise ValueError(f"Reserved strategy {canonical} cannot be generic.")
        registry_entry = AUTH_STRATEGY_REGISTRY.get(canonical)
        if registry_entry is not None and registry_entry.get("provider") != provider_id:
            raise ValueError(f"Registry provider mismatch for {provider_id}:{canonical}.")
        if canonical == "api_token" and provider_id not in API_TOKEN_GENERIC_PROVIDERS:
            raise ValueError(f"api_token is not allowed for {provider_id}.")
        if provider_id in API_TOKEN_GENERIC_PROVIDERS and canonical != "api_token":
            raise ValueError(f"{provider_id} must use api_token generically.")
        if set(meta["fields"]) != {"secret", "resource"}:
            raise ValueError(f"Field metadata incomplete for {provider_id}.")
        for field in meta["fields"].values():
            if not isinstance(field.get("supported"), bool) or not isinstance(field.get("required"), bool):
                raise ValueError(f"Invalid field metadata for {provider_id}.")
            if field["required"] and not field["supported"]:
                raise ValueError(f"Required field must be supported for {provider_id}.")


validate_generic_provider_contract()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class CredentialRotationPending(BaseModel):
    expected_version: int = Field(ge=1)
    previous_status: ConnectionState = "CONNECTED"
    previous_health_status: Literal["unknown", "healthy", "degraded", "revoked"] = "healthy"
    started_at: str = Field(default_factory=_now_iso)
    rotation_id: str = Field(min_length=1)


class SelfServiceConnectionView(BaseModel):
    connection_id: str
    provider_id: str
    provider_version: str = "1.0.0"
    display_name: str
    owner_id: str
    workspace_id: str
    project_id: str | None = None
    organization_id: str | None = None
    ownership_scope: OwnershipScope = "PERSONAL"
    route: ConnectionRoute = "DIRECT_PROVIDER"
    auth_strategy: str
    external_account_id: str | None = None
    credential_ref: str | None = None
    revision: int = 1
    status: ConnectionState = "DRAFT"
    health_status: Literal["unknown", "healthy", "degraded", "revoked"] = "unknown"
    maturity: str = "T3"
    authorized_resources: list[str] = Field(default_factory=list)
    supported_operations: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)
    verified_at: str | None = None
    revoked_at: str | None = None
    aws_role: AwsRoleBinding | None = None
    azure_identity: AzureIdentity | None = None
    gcp_identity: GcpIdentity | None = None
    kube_identity: KubeIdentity | None = None
    endpoints: list[str] = Field(default_factory=list)
    credential_version: int | None = Field(default=None, ge=1)
    recovery_generation: int | None = Field(default=None, ge=1)
    rotation_pending: CredentialRotationPending | None = None
    revocation_pending: bool = False


class ResourceGrantView(BaseModel):
    grant_id: str
    connection_id: str
    workspace_id: str
    project_id: str | None = None
    organization_id: str | None = None
    actor_id: str
    provider_id: str
    resource_id: str
    resource_label: str | None = None
    permitted_operations: list[str] = Field(default_factory=list)
    revision: int = 1
    status: Literal["ACTIVE", "REVOKED", "EXPIRED"] = "ACTIVE"
    expires_at: int | None = None
    granted_by: str | None = None
    source_grant_id: str | None = None
    subject_scope: Literal["USER", "PROJECT", "ORGANIZATION"] = "PROJECT"


class OAuthSetupTransaction(BaseModel):
    """CSRF & PKCE-bound setup transaction for external OAuth/App callbacks."""

    tx_id: str
    state: str
    code_verifier_hash: str
    user_id: str
    workspace_id: str
    provider_id: str
    connection_id: str
    redirect_uri: str
    expires_at: int
    consumed: bool = False


class CustomMcpServerView(BaseModel):
    server_id: str
    workspace_id: str
    project_id: str | None = None
    owner_id: str
    name: str
    transport: Literal["stdio_reviewed", "streamable_http"]
    endpoint_or_command: str
    ownership_scope: OwnershipScope = "PROJECT"
    status: McpCapabilityState = "DISCOVERED"
    discovered_tools: list[dict[str, Any]] = Field(default_factory=list)
    granted_tools: list[str] = Field(default_factory=list)
    schema_revision: int = 1


class CredentialHandle(BaseModel):
    """Execution-only handle; never serialized to model context or frontend."""

    credential_ref: str
    workspace_id: str
    connection_id: str
    provider_id: str
    secret_version: int
    aad_digest: str


class UniversalCredentialBroker:
    """Tenant- and connection-bound encrypted credential broker reusing local_vault."""

    def __init__(
        self,
        vault_dir: str | None = None,
        *,
        production_config: Any = None,
        managed_protector: Any = None,
        managed_store: Any = None,
        recovery_authority: Any = None,
    ):
        from foundation.persistence import persistence_mode
        from foundation.v3.production_credentials import ManagedEnvelopeBrokerBackend, ProductionCredentialConfig
        # A local encrypted directory is not a managed production key backend.
        # Do not even create/read a fallback key in production.
        production = persistence_mode() == "production"
        self._managed: ManagedEnvelopeBrokerBackend | None = None
        if production:
            cfg = production_config if production_config is not None else ProductionCredentialConfig.from_env()
            if cfg is not None and managed_protector is not None and managed_store is not None and recovery_authority is not None:
                self._managed = ManagedEnvelopeBrokerBackend(
                    config=cfg,
                    protector=managed_protector,
                    store=managed_store,
                    recovery_authority=recovery_authority,
                )
        raw_key = None if production else broker_key(Path(vault_dir) / "broker.key") if vault_dir else Fernet.generate_key()
        self._fernet = Fernet(raw_key) if raw_key is not None else None
        self._records_path: Path | None = None if production else (Path(vault_dir) / "broker_records.json" if vault_dir else None)
        self._generation_path: Path | None = None if production else (Path(vault_dir) / "recovery_generation.json" if vault_dir else None)
        self._lock = threading.RLock()
        self._loaded_digest = None
        # Read both files under the writers' lock, so a save in progress is never seen half done.
        with self._file_lock():
            self._recovery_generation: int = 1 if production else self._load_recovery_generation()
            self._records: dict[str, dict[str, Any]] = {} if production else self._load_records()

    def security_status(self):
        from foundation.persistence import persistence_mode
        if self._managed is not None:
            healthy, _reason = self._managed.health_check()
            return {
                "available": healthy,
                "backend": "MANAGED_ENVELOPE" if healthy else "UNAVAILABLE",
                "managed_key_protection": healthy,
                "production_ready": healthy,
            }
        available = self._fernet is not None and persistence_mode() != "production"
        return {"available": available,
                "backend": ("LOCAL_ENCRYPTED" if self._records_path else "EPHEMERAL_TEST") if available else "UNAVAILABLE",
                "managed_key_protection": False, "production_ready": False}

    def _read_store(self) -> bytes | None:
        if self._records_path is None or not self._records_path.is_file():
            return None
        try:
            return self._records_path.read_bytes()
        except OSError:
            raise PermissionError("Broker record store is unreadable.") from None

    def _require_configured_backend(self):
        from foundation.persistence import persistence_mode
        if self._managed is not None:
            return
        if persistence_mode() == "production" or self._fernet is None:
            raise PermissionError("A private credential store with qualified managed key protection is required for production credential use.")

    @contextlib.contextmanager
    def _file_lock(self):
        """Cross-process serialization for load->modify->persist mutations (thread RLock is in-process only)."""
        if self._records_path is None:
            yield
            return
        lock_path = self._records_path.with_name("broker_records.lock")
        handle = open(lock_path, "a+b")
        try:
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                handle.close()

    def _load_records(self) -> dict[str, dict[str, Any]]:
        raw = self._read_store()
        if raw is None:
            self._loaded_digest = None
            return {}
        try:
            loaded = json.loads(raw)
        except (ValueError, OSError):
            raise PermissionError("Broker record store is unreadable.") from None
        if not isinstance(loaded, dict):
            raise PermissionError("Broker record store is malformed.")
        self._loaded_digest = hashlib.sha256(raw).hexdigest()
        return loaded

    def _load_recovery_generation(self) -> int:
        if self._generation_path is None:
            return 1
        if not self._generation_path.is_file():
            if self._records_path is not None and self._records_path.is_file():
                raise PermissionError(
                    "RESTORE_QUARANTINED: Recovery generation authority is missing while credential records exist."
                )
            return 1
        try:
            data = json.loads(self._generation_path.read_bytes().decode("utf-8"))
            raw_gen = data.get("generation")
            if type(raw_gen) is not int or raw_gen < 1:
                raise ValueError("Invalid generation")
            return raw_gen
        except (ValueError, OSError, TypeError):
            raise PermissionError("Recovery generation authority is unreadable.") from None

    def _write_recovery_generation(self, generation: int, *, reason: str) -> None:
        if self._generation_path is None:
            return
        self._generation_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._generation_path.with_suffix(".json.tmp")
        tmp.write_bytes(json.dumps({
            "generation": generation,
            "reason": reason,
            "updated_at": int(time.time()),
        }).encode("utf-8"))
        tmp.replace(self._generation_path)

    def recovery_generation(self) -> int:
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.recovery_generation()
        with self._lock, self._file_lock():
            if self._generation_path is not None:
                self._recovery_generation = self._load_recovery_generation()
            return self._recovery_generation

    def advance_recovery_generation(self, *, reason: str = "restore") -> int:
        """Advance out-of-database recovery generation so restored stale credentials fail closed."""
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.advance_recovery_generation(reason=reason)
        with self._lock, self._file_lock():
            if self._generation_path is not None:
                self._recovery_generation = self._load_recovery_generation()
            self._recovery_generation += 1
            self._write_recovery_generation(self._recovery_generation, reason=reason)
            return self._recovery_generation

    def _reload(self) -> None:
        """Refresh only when the durable store's content changed, so a running worker sees
        cross-process revocation/rotation while preserving in-process state."""
        if self._generation_path is not None:
            self._recovery_generation = self._load_recovery_generation()
        if self._records_path is None:
            return
        raw = self._read_store()
        if raw is None:
            if self._loaded_digest is not None:
                self._records = self._load_records()
            return
        if hashlib.sha256(raw).hexdigest() == self._loaded_digest:
            return
        self._records = self._load_records()

    def _persist(self) -> None:
        if self._records_path is None:
            return
        data = json.dumps(self._records).encode("utf-8")
        self._records_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._records_path.with_suffix(".json.tmp")
        tmp.write_bytes(data)
        tmp.replace(self._records_path)
        self._loaded_digest = hashlib.sha256(data).hexdigest()

    @staticmethod
    def _aad_digest(workspace_id: str, owner_id: str, connection_id: str, provider_id: str) -> str:
        return hashlib.sha256(f"{workspace_id}:{owner_id}:{connection_id}:{provider_id}".encode()).hexdigest()

    def store_secret(
        self,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
        plaintext_secret: str,
        purpose: str = "execution",
        expires_at: int | None = None,
    ) -> str:
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.store_secret(
                workspace_id=workspace_id, owner_id=owner_id, connection_id=connection_id,
                provider_id=provider_id, plaintext_secret=plaintext_secret,
                purpose=purpose, expires_at=expires_at,
            )
        with self._lock, self._file_lock():
            if not plaintext_secret.strip():
                raise ValueError("Secret value cannot be empty.")
            if purpose not in {"execution", "oauth-verifier", "oauth-result"}:
                raise ValueError("Unsupported credential purpose.")
            if expires_at is not None and (type(expires_at) is not int or expires_at <= int(time.time())):
                raise ValueError("Credential expiry must be in the future.")
            self._reload()
            cred_ref = f"cred_{uuid.uuid4().hex}"
            aad = self._aad_digest(workspace_id, owner_id, connection_id, provider_id)
            gen = self._recovery_generation
            payload = json.dumps({"aad": aad, "version": 1, "secret": plaintext_secret,
                                  "purpose": purpose, "expires_at": expires_at,
                                  "recovery_generation": gen}).encode("utf-8")
            ciphertext = self._fernet.encrypt(payload).decode("ascii")
            self._records[cred_ref] = {
                "credential_ref": cred_ref,
                "workspace_id": workspace_id,
                "owner_id": owner_id,
                "connection_id": connection_id,
                "provider_id": provider_id,
                "aad": aad,
                "ciphertext": ciphertext,
                "version": 1,
                "revoked": False,
                "purpose": purpose,
                "expires_at": expires_at,
                "recovery_generation": gen,
            }
            # Generation first: records without it read as a tampered restore.
            if self._generation_path is not None and not self._generation_path.is_file():
                self._write_recovery_generation(self._recovery_generation, reason="initialized")
            self._persist()
            return cred_ref

    def rotate_secret(
        self,
        cred_ref: str,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        new_plaintext_secret: str,
        expected_version: int | None = None,
    ) -> int:
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.rotate_secret(
                cred_ref, workspace_id=workspace_id, owner_id=owner_id,
                connection_id=connection_id, new_plaintext_secret=new_plaintext_secret,
                expected_version=expected_version,
            )
        with self._lock, self._file_lock():
            self._reload()
            rec = self._records.get(cred_ref)
            if not rec or rec["revoked"]:
                raise PermissionError("Credential reference is missing or revoked.")
            if rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id or rec["connection_id"] != connection_id:
                raise PermissionError("Cross-tenant or foreign credential rotation denied.")
            if expected_version is not None and (type(expected_version) is not int or rec["version"] != expected_version):
                raise PermissionError("Stale credential rotation denied.")
            if not new_plaintext_secret.strip() or rec.get("purpose", "execution") != "execution":
                raise PermissionError("Credential rotation is unavailable for this purpose.")
            if int(rec.get("recovery_generation", 1)) < self._recovery_generation:
                raise PermissionError("RESTORE_QUARANTINED: Credential belongs to a stale recovery generation.")
            next_ver = int(rec["version"]) + 1
            gen = self._recovery_generation
            payload = json.dumps({"aad": rec["aad"], "version": next_ver, "secret": new_plaintext_secret,
                                  "purpose": rec.get("purpose", "execution"), "expires_at": rec.get("expires_at"),
                                  "recovery_generation": gen}).encode("utf-8")
            rec["ciphertext"] = self._fernet.encrypt(payload).decode("ascii")
            rec["version"] = next_ver
            rec["recovery_generation"] = gen
            self._persist()
            return next_ver

    def revoke_secret(self, cred_ref: str, *, workspace_id: str, owner_id: str) -> None:
        self._require_configured_backend()
        if self._managed is not None:
            self._managed.revoke_secret(cred_ref, workspace_id=workspace_id, owner_id=owner_id)
            return
        with self._lock, self._file_lock():
            self._reload()
            rec = self._records.get(cred_ref)
            if not rec:
                raise KeyError("Credential reference not found.")
            if rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id:
                raise PermissionError("Cross-tenant credential revocation denied.")
            rec["revoked"] = True
            self._persist()

    def credential_version(
        self,
        cred_ref: str,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
    ) -> int:
        """Return the current durable secret version without exposing plaintext.

        Used at governance boundaries to detect credential rotation between review
        and dispatch. Tenant/connection/AAD binding is enforced exactly as execution.
        """
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.credential_version(
                cred_ref, workspace_id=workspace_id, owner_id=owner_id,
                connection_id=connection_id, provider_id=provider_id,
            )
        with self._lock, self._file_lock():
            self._reload()
            rec = self._records.get(cred_ref)
            if not rec or rec["revoked"]:
                raise PermissionError("Credential reference is missing or revoked.")
            expected_aad = self._aad_digest(workspace_id, owner_id, connection_id, provider_id)
            if rec["workspace_id"] != workspace_id or rec["connection_id"] != connection_id or rec["aad"] != expected_aad:
                raise PermissionError("Tenant or connection AAD mismatch: credential substitution blocked.")
            if int(rec.get("recovery_generation", 1)) < self._recovery_generation:
                raise PermissionError("RESTORE_QUARANTINED: Credential belongs to a stale recovery generation.")
            return int(rec["version"])

    def resolve_for_execution(
        self,
        cred_ref: str,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
        expected_version: int | None = None,
    ) -> tuple[CredentialHandle, str]:
        self._require_configured_backend()
        if self._managed is not None:
            ver, sec, aad_sha = self._managed.resolve_for_execution(
                cred_ref, workspace_id=workspace_id, owner_id=owner_id,
                connection_id=connection_id, provider_id=provider_id,
                expected_version=expected_version,
            )
            return CredentialHandle(
                credential_ref=cred_ref, workspace_id=workspace_id, connection_id=connection_id,
                provider_id=provider_id, secret_version=ver, aad_digest=aad_sha,
            ), sec
        with self._lock, self._file_lock():
            self._reload()
            return self._resolve_locked(cred_ref, workspace_id, owner_id, connection_id, provider_id,
                                        "execution", expected_version)

    def _resolve_locked(self, cred_ref, workspace_id, owner_id, connection_id, provider_id, purpose, expected_version):
        rec = self._records.get(cred_ref)
        if not rec or rec["revoked"]:
            raise PermissionError("Credential reference is missing or revoked.")
        expected_aad = self._aad_digest(workspace_id, owner_id, connection_id, provider_id)
        if (rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id or rec["connection_id"] != connection_id
                or rec["provider_id"] != provider_id or rec["aad"] != expected_aad):
            raise PermissionError("Tenant or connection AAD mismatch: credential substitution blocked.")
        if (rec.get("purpose", "execution") != purpose
                or (expected_version is not None and (type(expected_version) is not int or rec["version"] != expected_version))
                or (rec.get("expires_at") is not None and int(time.time()) >= rec["expires_at"])):
            raise PermissionError("Credential purpose, version or expiry prevents resolution.")
        if int(rec.get("recovery_generation", 1)) < self._recovery_generation:
            raise PermissionError("RESTORE_QUARANTINED: Credential belongs to a stale recovery generation and must be reconciled or reconnected.")
        try:
            data = json.loads(self._fernet.decrypt(rec["ciphertext"].encode("ascii")).decode("utf-8"))
        except (InvalidToken, ValueError):
            raise PermissionError("Credential decryption failed.") from None
        if data.get("version") != rec["version"]:
            raise PermissionError("Authenticated credential version mismatch: stale ciphertext substitution blocked.")
        if int(data.get("recovery_generation", 1)) != int(rec.get("recovery_generation", 1)):
            raise PermissionError("RESTORE_QUARANTINED: Authenticated recovery generation mismatch.")
        if (data.get("aad") != expected_aad
                or data.get("purpose", "execution") != purpose or data.get("expires_at") != rec.get("expires_at")):
            raise PermissionError("Authenticated credential metadata mismatch.")
        return CredentialHandle(credential_ref=cred_ref, workspace_id=workspace_id, connection_id=connection_id,
                                provider_id=provider_id, secret_version=rec["version"], aad_digest=expected_aad), str(data["secret"])

    def take_secret(self, cred_ref, *, workspace_id, owner_id, connection_id, provider_id, purpose):
        """One-use OAuth handoff, settled outside database rollback authority."""
        self._require_configured_backend()
        if self._managed is not None:
            return self._managed.take_secret(
                cred_ref, workspace_id=workspace_id, owner_id=owner_id,
                connection_id=connection_id, provider_id=provider_id, purpose=purpose,
            )
        if purpose not in {"oauth-verifier", "oauth-result"}:
            raise PermissionError("Only bounded authorization handoffs may be consumed.")
        with self._lock, self._file_lock():
            self._reload()
            _, secret = self._resolve_locked(cred_ref, workspace_id, owner_id, connection_id, provider_id, purpose, 1)
            self._records[cred_ref]["revoked"] = True
            self._persist()
            return secret


def compute_effective_authority(
    *,
    actor_id: str,
    actor_role: str,
    workspace_id: str,
    connection: SelfServiceConnectionView,
    grant: ResourceGrantView | None,
    operation_id: str,
    kill_switch_state: str = "normal",
    source_grant: ResourceGrantView | None = None,
) -> tuple[bool, str]:
    """Enforce intersection of platform identity, scope, grant, connection health, and Emergency Halt."""
    if kill_switch_state != "normal":
        return False, f"Blocked by workspace control state '{kill_switch_state}'."
    if connection.workspace_id != workspace_id:
        return False, "Cross-workspace connection access denied."
    if connection.status in {"REVOKED", "EXPIRED", "FAILED"} or connection.revoked_at is not None:
        return False, f"Connection status '{connection.status}' prevents execution."
    if connection.ownership_scope == "PERSONAL" and connection.owner_id != actor_id:
        return False, "Personal connection cannot be accessed by another user."
    if grant is None or grant.status != "ACTIVE" or grant.workspace_id != workspace_id or grant.connection_id != connection.connection_id:
        return False, "No active resource grant covers this operation."
    if grant.subject_scope == "USER":
        if grant.actor_id != actor_id:
            return False, "Resource grant belongs to a different actor."
    elif grant.subject_scope == "PROJECT":
        if grant.project_id and grant.actor_id == f"project:{grant.project_id}":
            if connection.ownership_scope == "PERSONAL":
                return False, "Personal connection cannot be accessed by another user."
        elif grant.actor_id != actor_id:
            return False, "Resource grant belongs to a different actor."
    elif grant.subject_scope == "ORGANIZATION":
        if connection.ownership_scope != "ORGANIZATION" or grant.actor_id != f"workspace:{workspace_id}":
            return False, "Invalid or unauthorized organization-scoped resource grant."
    else:
        return False, "Unsupported grant subject scope."
    if grant.expires_at is not None and int(time.time()) >= grant.expires_at:
        return False, "Resource grant expired."
    if operation_id not in grant.permitted_operations:
        return False, f"Resource grant does not permit '{operation_id}'."
    if grant.source_grant_id is not None:
        if (
            source_grant is None
            or source_grant.grant_id != grant.source_grant_id
            or source_grant.source_grant_id is not None
            or source_grant.actor_id != connection.owner_id
            or grant.granted_by != connection.owner_id
            or source_grant.resource_id != grant.resource_id
            or source_grant.provider_id != grant.provider_id
        ):
            return False, "The account owner's source grant is unavailable."
        allowed, _ = compute_effective_authority(
            actor_id=connection.owner_id, actor_role="owner", workspace_id=workspace_id,
            connection=connection, grant=source_grant, operation_id=operation_id,
            kill_switch_state=kill_switch_state,
        )
        if not allowed:
            return False, "The account owner's source grant no longer authorizes this operation."
    if actor_role == "viewer" and operation_id.split(".")[-1] in {"create", "schedule", "stop", "cancel", "dispatch", "rerun"}:
        return False, "Viewer role cannot perform mutating operations."
    return True, "Authorized"


def check_resource_authority(db, *, grant: ResourceGrantView | None, **request) -> tuple[bool, str]:
    from foundation.authorization import authorize_grant
    return authorize_grant(db, grant=grant, **request)


def create_oauth_setup_tx(
    *,
    user_id: str,
    workspace_id: str,
    provider_id: str,
    connection_id: str,
    redirect_uri: str,
    code_verifier: str,
    ttl_seconds: int = 600,
) -> OAuthSetupTransaction:
    if not redirect_uri.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        raise ValueError("Unauthorized OAuth redirect URI.")
    return OAuthSetupTransaction(
        tx_id=f"oatx_{uuid.uuid4().hex[:12]}",
        state=secrets.token_urlsafe(24),
        code_verifier_hash=hashlib.sha256(code_verifier.encode("utf-8")).hexdigest(),
        user_id=user_id,
        workspace_id=workspace_id,
        provider_id=provider_id,
        connection_id=connection_id,
        redirect_uri=redirect_uri,
        expires_at=int(time.time()) + ttl_seconds,
    )


def verify_oauth_callback(
    tx: OAuthSetupTransaction,
    *,
    user_id: str,
    workspace_id: str,
    supplied_state: str,
    code_verifier: str,
    now: int | None = None,
) -> None:
    cur = now if now is not None else int(time.time())
    if tx.consumed:
        raise PermissionError("OAuth setup transaction already consumed.")
    if cur >= tx.expires_at:
        raise PermissionError("OAuth setup transaction expired.")
    if tx.user_id != user_id or tx.workspace_id != workspace_id:
        raise PermissionError("Cross-tenant or foreign OAuth callback rejected.")
    if not hmac.compare_digest(tx.state, supplied_state):
        raise PermissionError("OAuth state mismatch (CSRF check failed).")
    if not hmac.compare_digest(tx.code_verifier_hash, hashlib.sha256(code_verifier.encode("utf-8")).hexdigest()):
        raise PermissionError("PKCE code_verifier mismatch.")
    tx.consumed = True


def validate_private_route_request(
    *,
    route: ConnectionRoute,
    destination: str,
    enrolled_device_id: str | None,
    device_active: bool,
    destination_granted: bool,
) -> None:
    """Enforce enrolled Local Agent + explicit grant for private-network destinations."""
    low = destination.lower()
    if "169.254." in low or "metadata.google.internal" in low:
        raise PermissionError("Cloud metadata endpoints are blocked across all routes.")
    if route == "DIRECT_PROVIDER":
        if any(x in low for x in ("127.0.0.1", "localhost", "10.", "192.168.", "172.16.")):
            raise PermissionError("Direct SaaS route blocks private/loopback destinations; use enrolled LOCAL_AGENT route.")
        return
    if route == "LOCAL_AGENT":
        if not enrolled_device_id or not device_active or not destination_granted:
            raise PermissionError("LOCAL_AGENT private route requires an active enrolled device and explicit destination grant.")
        return
    raise PermissionError(f"Unsupported or unreviewed connection route '{route}'.")
