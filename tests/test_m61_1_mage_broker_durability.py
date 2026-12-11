"""M61.1 durable credential lifecycle: encrypted records survive broker/app restart."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from foundation.v3.connection_broker import UniversalCredentialBroker


def _broker(tmp_path):
    return UniversalCredentialBroker(str(tmp_path / "vault"))


def test_secret_survives_restart(tmp_path):
    first = _broker(tmp_path)
    ref = first.store_secret(
        workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        provider_id="mage", plaintext_secret="synthetic-api-key",
    )
    # New instance == application/worker restart, same authorized storage.
    restarted = _broker(tmp_path)
    _handle, secret = restarted.resolve_for_execution(
        ref, workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1", provider_id="mage",
    )
    assert secret == "synthetic-api-key"
    # Ciphertext is stored, plaintext never persisted.
    stored = (tmp_path / "vault" / "broker_records.json").read_text(encoding="utf-8")
    assert "synthetic-api-key" not in stored


def test_foreign_tenant_denied_after_restart(tmp_path):
    first = _broker(tmp_path)
    ref = first.store_secret(
        workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        provider_id="mage", plaintext_secret="synthetic-api-key",
    )
    restarted = _broker(tmp_path)
    with pytest.raises(PermissionError):
        restarted.resolve_for_execution(
            ref, workspace_id="ws-2", owner_id="owner-1", connection_id="conn-1", provider_id="mage",
        )


def test_revocation_survives_restart(tmp_path):
    first = _broker(tmp_path)
    ref = first.store_secret(
        workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        provider_id="mage", plaintext_secret="synthetic-api-key",
    )
    first.revoke_secret(ref, workspace_id="ws-1", owner_id="owner-1")
    restarted = _broker(tmp_path)
    with pytest.raises(PermissionError):
        restarted.resolve_for_execution(
            ref, workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1", provider_id="mage",
        )


def test_rotation_survives_restart(tmp_path):
    first = _broker(tmp_path)
    ref = first.store_secret(
        workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        provider_id="mage", plaintext_secret="old-key",
    )
    first.rotate_secret(
        ref, workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        new_plaintext_secret="new-key",
    )
    restarted = _broker(tmp_path)
    _, secret = restarted.resolve_for_execution(
        ref, workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1", provider_id="mage",
    )
    assert secret == "new-key"


def test_independent_process_resolves_secret(tmp_path):
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    ref = broker.store_secret(
        workspace_id="ws-1", owner_id="owner-1", connection_id="conn-1",
        provider_id="mage", plaintext_secret="proc-secret",
    )
    script = (
        "import sys\n"
        "from foundation.v3.connection_broker import UniversalCredentialBroker\n"
        "b = UniversalCredentialBroker(sys.argv[1])\n"
        "_, s = b.resolve_for_execution(sys.argv[2], workspace_id='ws-1', owner_id='owner-1', "
        "connection_id='conn-1', provider_id='mage')\n"
        "print(s)\n"
    )
    repo = str(Path(__file__).resolve().parents[1])
    out = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "vault"), ref],
        capture_output=True, text=True, cwd=repo,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "proc-secret"
