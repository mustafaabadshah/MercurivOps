"""P3-L / P6-forward production credential foundation: managed envelope protection, workload identity, and external recovery authority."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import uuid
from typing import Any, Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field


class ProductionCredentialConfig(BaseModel):
    """Explicit production credential configuration; local vaults/keys never satisfy this contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: str = Field(min_length=1)
    kms_key_id: str = Field(min_length=4)
    workload_identity: str = Field(min_length=4)
    recovery_authority_url: str = Field(min_length=8)
    store_mode: str = Field(min_length=1)

    @classmethod
    def from_env(cls) -> ProductionCredentialConfig | None:
        backend = os.getenv("MERCURIVOPS_CREDENTIAL_BACKEND", "").strip()
        kms_key_id = os.getenv("MERCURIVOPS_KMS_KEY_ID", "").strip()
        workload_identity = os.getenv("MERCURIVOPS_WORKLOAD_IDENTITY", "").strip()
        recovery_url = os.getenv("MERCURIVOPS_RECOVERY_AUTHORITY_URL", "").strip()
        store_mode = os.getenv("MERCURIVOPS_CREDENTIAL_STORE_MODE", "").strip()
        if not all((backend, kms_key_id, workload_identity, recovery_url, store_mode)):
            return None
        if backend != "managed_envelope_v1":
            raise PermissionError(f"Unsupported production credential backend '{backend}'.")
        if store_mode not in {"private_db_envelope", "managed_secret_service"}:
            raise PermissionError(f"Unsupported production credential store mode '{store_mode}'.")
        if not recovery_url.startswith("https://"):
            raise PermissionError("MERCURIVOPS_RECOVERY_AUTHORITY_URL must use HTTPS in production.")
        return cls(
            backend=backend,
            kms_key_id=kms_key_id,
            workload_identity=workload_identity,
            recovery_authority_url=recovery_url,
            store_mode=store_mode,
        )


class ManagedKeyProtector(Protocol):
    def wrap_data_key(self, *, key_id: str, aad: bytes) -> tuple[bytes, bytes]: ...
    def unwrap_data_key(self, *, key_id: str, wrapped_dek: bytes, aad: bytes) -> bytes: ...


class PrivateEnvelopeStore(Protocol):
    def put_record(self, cred_ref: str, record: dict[str, Any]) -> None: ...
    def get_record(self, cred_ref: str) -> dict[str, Any] | None: ...
    def cas_rotate_record(self, cred_ref: str, *, expected_version: int, new_record: dict[str, Any]) -> None: ...
    def revoke_record(self, cred_ref: str, *, workspace_id: str, owner_id: str) -> None: ...


class ExternalRecoveryAuthority(Protocol):
    def current_generation(self) -> int: ...
    def advance_generation(self, *, reason: str, actor: str) -> int: ...


def build_envelope_aad(
    *,
    workspace_id: str,
    owner_id: str,
    connection_id: str,
    provider_id: str,
    purpose: str,
    version: int,
    recovery_generation: int,
    kms_key_id: str,
    workload_identity: str,
) -> bytes:
    payload = {
        "workspace_id": workspace_id,
        "owner_id": owner_id,
        "connection_id": connection_id,
        "provider_id": provider_id,
        "purpose": purpose,
        "version": version,
        "recovery_generation": recovery_generation,
        "kms_key_id": kms_key_id,
        "workload_identity": workload_identity,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class ManagedEnvelopeBrokerBackend:
    """Provider-independent envelope-encrypted credential backend with external recovery-generation enforcement."""

    def __init__(
        self,
        *,
        config: ProductionCredentialConfig,
        protector: ManagedKeyProtector,
        store: PrivateEnvelopeStore,
        recovery_authority: ExternalRecoveryAuthority,
    ):
        self.config = config
        self.protector = protector
        self.store = store
        self.recovery_authority = recovery_authority
        self._lock = threading.RLock()

    def health_check(self) -> tuple[bool, str]:
        try:
            gen = self.recovery_authority.current_generation()
            if type(gen) is not int or gen < 1:
                return False, "Invalid recovery generation."
            return True, "healthy"
        except Exception as exc:
            return False, f"Recovery or key authority unavailable: {exc}"

    def recovery_generation(self) -> int:
        gen = self.recovery_authority.current_generation()
        if type(gen) is not int or gen < 1:
            raise PermissionError("RESTORE_QUARANTINED: External recovery authority returned invalid generation.")
        return gen

    def advance_recovery_generation(self, *, reason: str = "restore", actor: str = "system") -> int:
        return self.recovery_authority.advance_generation(reason=reason, actor=actor)

    def _encrypt_envelope(
        self,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
        purpose: str,
        version: int,
        recovery_generation: int,
        plaintext_secret: str,
        expires_at: int | None,
    ) -> dict[str, Any]:
        aad = build_envelope_aad(
            workspace_id=workspace_id,
            owner_id=owner_id,
            connection_id=connection_id,
            provider_id=provider_id,
            purpose=purpose,
            version=version,
            recovery_generation=recovery_generation,
            kms_key_id=self.config.kms_key_id,
            workload_identity=self.config.workload_identity,
        )
        dek, wrapped_dek = self.protector.wrap_data_key(key_id=self.config.kms_key_id, aad=aad)
        nonce = os.urandom(12)
        body = json.dumps({
            "secret": plaintext_secret,
            "expires_at": expires_at,
            "version": version,
            "recovery_generation": recovery_generation,
        }).encode("utf-8")
        ciphertext = AESGCM(dek).encrypt(nonce, body, aad)
        return {
            "workspace_id": workspace_id,
            "owner_id": owner_id,
            "connection_id": connection_id,
            "provider_id": provider_id,
            "purpose": purpose,
            "version": version,
            "recovery_generation": recovery_generation,
            "expires_at": expires_at,
            "revoked": False,
            "kms_key_id": self.config.kms_key_id,
            "workload_identity": self.config.workload_identity,
            "wrapped_dek_b64": base64.b64encode(wrapped_dek).decode("ascii"),
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            "aad_sha256": hashlib.sha256(aad).hexdigest(),
        }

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
        if not plaintext_secret.strip():
            raise ValueError("Secret value cannot be empty.")
        if purpose not in {"execution", "oauth-verifier", "oauth-result"}:
            raise ValueError("Unsupported credential purpose.")
        if expires_at is not None and (type(expires_at) is not int or expires_at <= int(time.time())):
            raise ValueError("Credential expiry must be in the future.")
        with self._lock:
            gen = self.recovery_generation()
            cred_ref = f"mcred_{uuid.uuid4().hex}"
            rec = self._encrypt_envelope(
                workspace_id=workspace_id,
                owner_id=owner_id,
                connection_id=connection_id,
                provider_id=provider_id,
                purpose=purpose,
                version=1,
                recovery_generation=gen,
                plaintext_secret=plaintext_secret,
                expires_at=expires_at,
            )
            rec["credential_ref"] = cred_ref
            self.store.put_record(cred_ref, rec)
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
        with self._lock:
            rec = self.store.get_record(cred_ref)
            if not rec or rec.get("revoked"):
                raise PermissionError("Credential reference is missing or revoked.")
            if rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id or rec["connection_id"] != connection_id:
                raise PermissionError("Cross-tenant or foreign credential rotation denied.")
            if expected_version is not None and (type(expected_version) is not int or rec["version"] != expected_version):
                raise PermissionError("Stale credential rotation denied.")
            if not new_plaintext_secret.strip() or rec.get("purpose", "execution") != "execution":
                raise PermissionError("Credential rotation is unavailable for this purpose.")
            gen = self.recovery_generation()
            if int(rec.get("recovery_generation", 0)) < gen:
                raise PermissionError("RESTORE_QUARANTINED: Credential belongs to a stale recovery generation.")
            next_ver = int(rec["version"]) + 1
            new_rec = self._encrypt_envelope(
                workspace_id=workspace_id,
                owner_id=owner_id,
                connection_id=connection_id,
                provider_id=rec["provider_id"],
                purpose=rec.get("purpose", "execution"),
                version=next_ver,
                recovery_generation=gen,
                plaintext_secret=new_plaintext_secret,
                expires_at=rec.get("expires_at"),
            )
            new_rec["credential_ref"] = cred_ref
            self.store.cas_rotate_record(cred_ref, expected_version=int(rec["version"]), new_record=new_rec)
            return next_ver

    def revoke_secret(self, cred_ref: str, *, workspace_id: str, owner_id: str) -> None:
        with self._lock:
            self.store.revoke_record(cred_ref, workspace_id=workspace_id, owner_id=owner_id)

    def credential_version(
        self,
        cred_ref: str,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
    ) -> int:
        with self._lock:
            rec = self.store.get_record(cred_ref)
            if not rec or rec.get("revoked"):
                raise PermissionError("Credential reference is missing or revoked.")
            if (rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id
                    or rec["connection_id"] != connection_id or rec["provider_id"] != provider_id):
                raise PermissionError("Tenant or connection AAD mismatch: credential substitution blocked.")
            gen = self.recovery_generation()
            if int(rec.get("recovery_generation", 0)) < gen:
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
        purpose: str = "execution",
    ) -> tuple[int, str, str]:
        with self._lock:
            rec = self.store.get_record(cred_ref)
            if not rec or rec.get("revoked"):
                raise PermissionError("Credential reference is missing or revoked.")
            if (rec["workspace_id"] != workspace_id or rec["owner_id"] != owner_id
                    or rec["connection_id"] != connection_id or rec["provider_id"] != provider_id):
                raise PermissionError("Tenant or connection AAD mismatch: credential substitution blocked.")
            if (rec.get("purpose", "execution") != purpose
                    or (expected_version is not None and (type(expected_version) is not int or rec["version"] != expected_version))
                    or (rec.get("expires_at") is not None and int(time.time()) >= rec["expires_at"])):
                raise PermissionError("Credential purpose, version or expiry prevents resolution.")
            gen = self.recovery_generation()
            if int(rec.get("recovery_generation", 0)) < gen:
                raise PermissionError("RESTORE_QUARANTINED: Credential belongs to a stale recovery generation.")
            aad = build_envelope_aad(
                workspace_id=workspace_id,
                owner_id=owner_id,
                connection_id=connection_id,
                provider_id=provider_id,
                purpose=purpose,
                version=int(rec["version"]),
                recovery_generation=int(rec["recovery_generation"]),
                kms_key_id=self.config.kms_key_id,
                workload_identity=self.config.workload_identity,
            )
            try:
                dek = self.protector.unwrap_data_key(
                    key_id=self.config.kms_key_id,
                    wrapped_dek=base64.b64decode(rec["wrapped_dek_b64"]),
                    aad=aad,
                )
                plaintext = AESGCM(dek).decrypt(
                    base64.b64decode(rec["nonce_b64"]),
                    base64.b64decode(rec["ciphertext_b64"]),
                    aad,
                ).decode("utf-8")
                data = json.loads(plaintext)
            except Exception:
                raise PermissionError("Managed envelope decryption failed.") from None
            if data.get("version") != rec["version"] or data.get("recovery_generation") != rec["recovery_generation"]:
                raise PermissionError("Authenticated envelope metadata mismatch.")
            return int(rec["version"]), str(data["secret"]), str(rec["aad_sha256"])

    def take_secret(
        self,
        cred_ref: str,
        *,
        workspace_id: str,
        owner_id: str,
        connection_id: str,
        provider_id: str,
        purpose: str,
    ) -> str:
        if purpose not in {"oauth-verifier", "oauth-result"}:
            raise PermissionError("Only bounded authorization handoffs may be consumed.")
        with self._lock:
            _, secret, _ = self.resolve_for_execution(
                cred_ref,
                workspace_id=workspace_id,
                owner_id=owner_id,
                connection_id=connection_id,
                provider_id=provider_id,
                expected_version=1,
                purpose=purpose,
            )
            self.store.revoke_record(cred_ref, workspace_id=workspace_id, owner_id=owner_id)
            return secret
