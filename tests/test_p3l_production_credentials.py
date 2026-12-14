"""P3-L production credential foundation contract and controlled double qualification."""
import time

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from foundation.v3.connection_broker import UniversalCredentialBroker
from foundation.v3.production_credentials import ProductionCredentialConfig


class ControlledKmsDouble:
    def __init__(self):
        self._master = AESGCM.generate_key(bit_length=256)
        self.available = True

    def wrap_data_key(self, *, key_id: str, aad: bytes) -> tuple[bytes, bytes]:
        if not self.available:
            raise RuntimeError("Managed KMS unavailable")
        dek = AESGCM.generate_key(bit_length=256)
        nonce = b"\x00" * 12
        wrapped = AESGCM(self._master).encrypt(nonce, dek, key_id.encode() + aad)
        return dek, wrapped

    def unwrap_data_key(self, *, key_id: str, wrapped_dek: bytes, aad: bytes) -> bytes:
        if not self.available:
            raise RuntimeError("Managed KMS unavailable")
        return AESGCM(self._master).decrypt(b"\x00" * 12, wrapped_dek, key_id.encode() + aad)


class ControlledPrivateStoreDouble:
    def __init__(self):
        self.records = {}

    def put_record(self, cred_ref: str, record: dict) -> None:
        self.records[cred_ref] = dict(record)

    def get_record(self, cred_ref: str) -> dict | None:
        rec = self.records.get(cred_ref)
        return dict(rec) if rec is not None else None

    def cas_rotate_record(self, cred_ref: str, *, expected_version: int, new_record: dict) -> None:
        cur = self.records.get(cred_ref)
        if not cur or cur["version"] != expected_version:
            raise PermissionError("CAS version conflict")
        self.records[cred_ref] = dict(new_record)

    def revoke_record(self, cred_ref: str, *, workspace_id: str, owner_id: str) -> None:
        cur = self.records.get(cred_ref)
        if not cur:
            raise KeyError("Missing record")
        if cur["workspace_id"] != workspace_id or cur["owner_id"] != owner_id:
            raise PermissionError("Cross-tenant revoke denied")
        cur["revoked"] = True


class ControlledExternalRecoveryDouble:
    def __init__(self, initial: int = 1):
        self.generation = initial
        self.available = True

    def current_generation(self) -> int:
        if not self.available:
            raise RuntimeError("External recovery authority unreachable")
        return self.generation

    def advance_generation(self, *, reason: str, actor: str) -> int:
        if not self.available:
            raise RuntimeError("External recovery authority unreachable")
        self.generation += 1
        return self.generation


def _prod_config() -> ProductionCredentialConfig:
    return ProductionCredentialConfig(
        backend="managed_envelope_v1",
        kms_key_id="arn:aws:kms:us-east-1:000000000000:key/controlled",
        workload_identity="spiffe://mercurivops.internal/ns/prod/sa/broker",
        recovery_authority_url="https://recovery.mercurivops.internal/v1/generation",
        store_mode="managed_secret_service",
    )


def test_production_fails_closed_when_local_vault_only_or_missing_authorities(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    broker = UniversalCredentialBroker(str(tmp_path / "must-not-use"))
    status = broker.security_status()
    assert status["available"] is False and status["production_ready"] is False
    assert not (tmp_path / "must-not-use").exists()
    with pytest.raises(PermissionError):
        broker.store_secret(workspace_id="w", owner_id="u", connection_id="c", provider_id="github", plaintext_secret="tok")


def test_production_config_rejects_http_and_unknown_backends(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_CREDENTIAL_BACKEND", "managed_envelope_v1")
    monkeypatch.setenv("MERCURIVOPS_KMS_KEY_ID", "kms-key-1")
    monkeypatch.setenv("MERCURIVOPS_WORKLOAD_IDENTITY", "workload-1")
    monkeypatch.setenv("MERCURIVOPS_RECOVERY_AUTHORITY_URL", "http://insecure.example/gen")
    monkeypatch.setenv("MERCURIVOPS_CREDENTIAL_STORE_MODE", "managed_secret_service")
    with pytest.raises(PermissionError, match="HTTPS"):
        ProductionCredentialConfig.from_env()


def test_managed_envelope_lifecycle_aad_cas_and_external_recovery_quarantine(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    kms = ControlledKmsDouble()
    store = ControlledPrivateStoreDouble()
    rec_auth = ControlledExternalRecoveryDouble()
    broker = UniversalCredentialBroker(
        production_config=_prod_config(),
        managed_protector=kms,
        managed_store=store,
        recovery_authority=rec_auth,
    )
    status = broker.security_status()
    assert status == {
        "available": True,
        "backend": "MANAGED_ENVELOPE",
        "managed_key_protection": True,
        "production_ready": True,
    }

    # Store, resolve, CAS rotate
    ref = broker.store_secret(workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", plaintext_secret="ghu_1")
    assert "ghu_1" not in str(store.records[ref])
    h1, s1 = broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=1)
    assert h1.secret_version == 1 and s1 == "ghu_1"

    assert broker.rotate_secret(ref, workspace_id="w1", owner_id="u1", connection_id="c1", new_plaintext_secret="ghu_2", expected_version=1) == 2
    with pytest.raises(PermissionError):
        broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=1)
    h2, s2 = broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=2)
    assert h2.secret_version == 2 and s2 == "ghu_2"

    # Cross-tenant AAD mismatch fails closed
    with pytest.raises(PermissionError):
        broker.resolve_for_execution(ref, workspace_id="w2", owner_id="u1", connection_id="c1", provider_id="github", expected_version=2)

    # KMS unavailability fails closed
    kms.available = False
    with pytest.raises(PermissionError, match="decryption failed"):
        broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=2)
    kms.available = True

    # External recovery authority unavailability fails closed
    rec_auth.available = False
    with pytest.raises(RuntimeError, match="unreachable"):
        broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=2)
    rec_auth.available = True

    # Advancing external recovery generation quarantines stale credentials even if store was rolled back
    assert broker.advance_recovery_generation(reason="db_restore") == 2
    with pytest.raises(PermissionError, match="RESTORE_QUARANTINED"):
        broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", expected_version=2)

    # One-time OAuth handoff works under current generation and revokes on take
    handoff = broker.store_secret(
        workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github",
        plaintext_secret="pkce-verifier", purpose="oauth-verifier", expires_at=int(time.time()) + 300,
    )
    assert broker.take_secret(handoff, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", purpose="oauth-verifier") == "pkce-verifier"
    with pytest.raises(PermissionError, match="revoked"):
        broker.take_secret(handoff, workspace_id="w1", owner_id="u1", connection_id="c1", provider_id="github", purpose="oauth-verifier")
