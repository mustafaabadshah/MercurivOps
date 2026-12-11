"""M61.1 cross-process credential authority freshness.

A genuinely separate, long-running worker process must observe revocation and
rotation performed by another process without restarting.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from foundation.v3.connection_broker import UniversalCredentialBroker

WORKER = """
import sys
from foundation.v3.connection_broker import UniversalCredentialBroker
b = UniversalCredentialBroker(sys.argv[1])
ref = sys.argv[2]
for line in sys.stdin:
    cmd = line.strip()
    if cmd == "resolve":
        try:
            _h, s = b.resolve_for_execution(
                ref, workspace_id="ws", owner_id="own", connection_id="conn", provider_id="mage",
            )
            print("OK:" + s, flush=True)
        except PermissionError:
            print("DENIED", flush=True)
    elif cmd == "quit":
        break
    else:
        print("UNKNOWN", flush=True)
"""


def _start_worker(vault: Path, ref: str) -> subprocess.Popen:
    repo = str(Path(__file__).resolve().parents[1])
    return subprocess.Popen(
        [sys.executable, "-c", WORKER, str(vault), ref],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=repo,
    )


def _ask(proc: subprocess.Popen, cmd: str) -> str:
    proc.stdin.write(cmd + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline().strip()
    assert line, f"worker produced no output (stderr: {proc.stderr.read()})"
    return line


def test_running_worker_observes_cross_process_revocation(tmp_path):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))
    ref = broker.store_secret(
        workspace_id="ws", owner_id="own", connection_id="conn", provider_id="mage",
        plaintext_secret="fresh-secret",
    )
    worker = _start_worker(vault, ref)
    try:
        assert worker.pid != os.getpid()
        assert _ask(worker, "resolve") == "OK:fresh-secret"
        # Another process revokes the credential after the worker already loaded it.
        UniversalCredentialBroker(str(vault)).revoke_secret(ref, workspace_id="ws", owner_id="own")
        assert _ask(worker, "resolve") == "DENIED"
    finally:
        worker.stdin.write("quit\n")
        worker.stdin.flush()
        worker.wait(timeout=15)


def test_running_worker_observes_cross_process_rotation(tmp_path):
    vault = tmp_path / "vault"
    broker = UniversalCredentialBroker(str(vault))
    ref = broker.store_secret(
        workspace_id="ws", owner_id="own", connection_id="conn", provider_id="mage",
        plaintext_secret="old-secret",
    )
    worker = _start_worker(vault, ref)
    try:
        assert _ask(worker, "resolve") == "OK:old-secret"
        UniversalCredentialBroker(str(vault)).rotate_secret(
            ref, workspace_id="ws", owner_id="own", connection_id="conn", new_plaintext_secret="new-secret",
        )
        assert _ask(worker, "resolve") == "OK:new-secret"
    finally:
        worker.stdin.write("quit\n")
        worker.stdin.flush()
        worker.wait(timeout=15)
