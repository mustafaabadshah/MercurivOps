"""M61.1 Task 6: shared broker cross-process concurrent-write safety."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from foundation.v3.connection_broker import UniversalCredentialBroker

REPO = Path(__file__).resolve().parents[1]
WORKER = r'''
import sys, json
from foundation.v3.connection_broker import UniversalCredentialBroker
vault, mode, prefix, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
broker = UniversalCredentialBroker(vault)
if mode == "store":
    for i in range(n):
        broker.store_secret(workspace_id="ws", owner_id="own",
                            connection_id=prefix + str(i), provider_id="mage",
                            plaintext_secret=prefix + str(i) + "-secret")
    print("stored", n)
elif mode == "revoke":
    data = json.load(open(vault + "/broker_records.json", encoding="utf-8"))
    refs = [k for i, k in enumerate(sorted(data)) if i % 2 == n]
    for r in refs:
        broker.revoke_secret(r, workspace_id="ws", owner_id="own")
    print("revoked", len(refs))
'''


def _spawn(vault, mode, prefix, n):
    return subprocess.Popen(
        [sys.executable, "-c", WORKER, str(vault), mode, prefix, str(n)],
        cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def test_concurrent_process_writes_do_not_lose_records(tmp_path):
    vault = tmp_path / "vault"
    procs = [_spawn(vault, "store", "p0-", 12), _spawn(vault, "store", "p1-", 12)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    data = json.loads((vault / "broker_records.json").read_text(encoding="utf-8"))
    assert len(data) == 24, f"lost updates: expected 24 records, found {len(data)}"
    broker = UniversalCredentialBroker(str(vault))
    for ref, rec in data.items():
        _, secret = broker.resolve_for_execution(
            ref, workspace_id="ws", owner_id="own",
            connection_id=rec["connection_id"], provider_id="mage",
        )
        assert secret == rec["connection_id"] + "-secret"
    # No plaintext secret in the durable store.
    raw = (vault / "broker_records.json").read_text(encoding="utf-8")
    assert "-secret" not in raw


def test_concurrent_process_revocations_all_effective(tmp_path):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))
    refs = [broker.store_secret(workspace_id="ws", owner_id="own", connection_id=f"c{i}",
                                provider_id="mage", plaintext_secret=f"c{i}-secret") for i in range(20)]
    procs = [_spawn(vault, "revoke", "", 0), _spawn(vault, "revoke", "", 1)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    reloaded = UniversalCredentialBroker(str(vault))
    for ref in refs:
        with pytest.raises(PermissionError):
            reloaded.resolve_for_execution(ref, workspace_id="ws", owner_id="own",
                                           connection_id="c" + str(refs.index(ref)), provider_id="mage")


def test_corrupt_store_fails_closed(tmp_path):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))
    ref = broker.store_secret(workspace_id="ws", owner_id="own", connection_id="c0",
                              provider_id="mage", plaintext_secret="s")
    (vault / "broker_records.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(PermissionError):
        UniversalCredentialBroker(str(vault)).resolve_for_execution(
            ref, workspace_id="ws", owner_id="own", connection_id="c0", provider_id="mage")


def test_a_starting_process_waits_for_a_write_in_progress(tmp_path):
    vault = tmp_path / "vault"
    writer = UniversalCredentialBroker(str(vault))
    starting = threading.Thread(target=UniversalCredentialBroker, args=(str(vault),))
    with writer._file_lock():
        starting.start()
        starting.join(timeout=1)
        assert starting.is_alive(), "the store was read while another writer held it"
    starting.join(timeout=30)
    assert not starting.is_alive()


def test_interrupted_first_save_does_not_quarantine_the_store(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))

    def stopped(*args, **kwargs):
        raise OSError("stopped while saving")

    monkeypatch.setattr(broker, "_write_recovery_generation", stopped)
    with pytest.raises(OSError):
        broker.store_secret(workspace_id="ws", owner_id="own", connection_id="c0",
                            provider_id="mage", plaintext_secret="s")
    UniversalCredentialBroker(str(vault))
