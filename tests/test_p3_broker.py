import json
import subprocess
import sys
import time

import pytest

from foundation.v3.connection_broker import UniversalCredentialBroker

SCOPE = {"workspace_id": "w", "owner_id": "u", "connection_id": "c", "provider_id": "github"}


def test_single_use_handoff_survives_restart_and_cannot_be_replayed_from_restored_metadata(tmp_path):
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    reference = broker.store_secret(**SCOPE, plaintext_secret="controlled-verifier", purpose="oauth-verifier",
                                    expires_at=int(time.time()) + 600)
    with pytest.raises(PermissionError, match="purpose"):
        broker.resolve_for_execution(reference, **SCOPE)
    restarted = UniversalCredentialBroker(str(tmp_path / "vault"))
    assert restarted.take_secret(reference, **SCOPE, purpose="oauth-verifier") == "controlled-verifier"
    restored_database_reference = reference
    with pytest.raises(PermissionError, match="revoked"):
        broker.take_secret(restored_database_reference, **SCOPE, purpose="oauth-verifier")
    assert "controlled-verifier" not in (tmp_path / "vault/broker_records.json").read_text()


def test_version_cas_prevents_stale_rotation_and_snapshot_resolution(tmp_path):
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    reference = broker.store_secret(**SCOPE, plaintext_secret="initial-controlled-token")
    assert broker.rotate_secret(reference, workspace_id="w", owner_id="u", connection_id="c",
                                new_plaintext_secret="new-controlled-token", expected_version=1) == 2
    with pytest.raises(PermissionError, match="Stale"):
        broker.rotate_secret(reference, workspace_id="w", owner_id="u", connection_id="c",
                             new_plaintext_secret="stale-controlled-token", expected_version=1)
    with pytest.raises(PermissionError, match="version"):
        broker.resolve_for_execution(reference, **SCOPE, expected_version=1)
    _, secret = broker.resolve_for_execution(reference, **SCOPE, expected_version=2)
    assert secret == "new-controlled-token"
    with pytest.raises(PermissionError):
        broker.resolve_for_execution(reference, **{**SCOPE, "owner_id": "foreign"})


def test_handoff_expiry_is_authenticated_and_expired_handoff_cannot_be_consumed(tmp_path, monkeypatch):
    from foundation.v3 import connection_broker as module
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    reference = broker.store_secret(**SCOPE, plaintext_secret="bounded-verifier", purpose="oauth-verifier",
                                    expires_at=int(time.time()) + 600)
    path = tmp_path / "vault/broker_records.json"
    data = json.loads(path.read_text())
    original_expiry = data[reference]["expires_at"]
    data[reference]["expires_at"] += 60_000
    path.write_text(json.dumps(data))
    with pytest.raises(PermissionError, match="metadata"):
        broker.take_secret(reference, **SCOPE, purpose="oauth-verifier")
    data[reference]["expires_at"] = original_expiry
    path.write_text(json.dumps(data))
    monkeypatch.setattr(module.time, "time", lambda: original_expiry + 1)
    with pytest.raises(PermissionError, match="expiry"):
        broker.take_secret(reference, **SCOPE, purpose="oauth-verifier")


def test_production_never_creates_or_uses_local_key_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    broker = UniversalCredentialBroker(str(tmp_path / "must-not-be-created"))
    assert not broker.security_status()["available"] and not broker.security_status()["production_ready"]
    with pytest.raises(PermissionError, match="managed key"):
        broker.store_secret(**SCOPE, plaintext_secret="controlled-not-stored")
    assert not (tmp_path / "must-not-be-created").exists()


def test_independent_processes_cannot_consume_one_authorization_twice(tmp_path):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))
    reference = broker.store_secret(**SCOPE, plaintext_secret="one-use-controlled-token", purpose="oauth-result",
                                    expires_at=int(time.time()) + 600)
    program = '''
import sys
from foundation.v3.connection_broker import UniversalCredentialBroker
try:
 UniversalCredentialBroker(sys.argv[1]).take_secret(sys.argv[2],workspace_id='w',owner_id='u',connection_id='c',provider_id='github',purpose='oauth-result')
 print('CONSUMED')
except PermissionError: print('DENIED')
'''
    children = [subprocess.Popen([sys.executable, "-B", "-c", program, str(vault), reference],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    results = []
    for child in children:
        output, error = child.communicate(timeout=30)
        assert child.returncode == 0, error
        results.append(output.strip())
    assert sorted(results) == ["CONSUMED", "DENIED"]
